"""Authenticated collection job handoff, without crawling inside the web process."""
import sqlite3
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from hsrule_crawler.collection_jobs import CollectionBusy, CollectionJobs, WorkerOffline
from hsrule_web.auth import require_admin
from hsrule_web.errors import APIError

router = APIRouter(dependencies=[Depends(require_admin)])
COLLECTION_PATH = "/admin/collection/jobs"


class CollectionJob(BaseModel):
    id: str
    status: Literal["queued", "running", "succeeded", "partial", "failed"]
    requested_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    run_id: str | None = None
    targets: int | None = None
    succeeded: int | None = None
    failed: int | None = None
    error: Literal["interrupted", "timeout", "collection_failed"] | None = None


class CollectionStatus(BaseModel):
    worker_online: bool
    latest: CollectionJob | None


@router.get(COLLECTION_PATH, response_model=CollectionStatus)
def status(request: Request):
    directory = request.app.state.settings.collection_jobs_dir
    if directory is None:
        return {"worker_online": False, "latest": None}
    try:
        return CollectionJobs(directory).status()
    except (sqlite3.Error, ValueError):
        raise APIError(503, "collection_status_unavailable", "수집 작업 상태를 조회할 수 없습니다.") from None


@router.post(COLLECTION_PATH, response_model=CollectionStatus, status_code=202)
def enqueue(request: Request):
    directory = request.app.state.settings.collection_jobs_dir
    try:
        if directory is None:
            raise WorkerOffline
        return CollectionJobs(directory).enqueue()
    except WorkerOffline:
        raise APIError(503, "collection_worker_offline", "수집 작업자가 연결되지 않았습니다.") from None
    except CollectionBusy:
        raise APIError(409, "collection_job_in_progress", "대기 중이거나 실행 중인 수집 작업이 있습니다.") from None
    except (sqlite3.Error, ValueError):
        raise APIError(503, "collection_status_unavailable", "수집 작업 상태를 조회할 수 없습니다.") from None
