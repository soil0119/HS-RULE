"""Admin checks of the current published official-regulation retriever."""

from datetime import datetime
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from psycopg2.extras import Json
from pydantic import BaseModel

from hsrule_web.auth import require_admin
from hsrule_web.errors import APIError
from hsrule_web.rag_settings import unavailable

EVALUATION_PATH = "/admin/rag-evaluations"
PROFILE = "official-retrieval-smoke-v1"
CASES = (
    ("term-structure", "한성대학교 학칙 제9조의 학기 구분", "20", "제9조"),
    ("grade-table", "한성대학교 학칙 제32조의 A+ 성적 등급과 평점", "20", "제32조"),
    ("course-limit", "수강신청에 관한 세칙 제5조의 수강신청 한도", "112", "제5조"),
)


class EvaluationCase(BaseModel):
    id: str
    regulation_id: str
    article: str
    rank: int | None
    elapsed_ms: int


class EvaluationReport(BaseModel):
    id: str
    profile: str
    settings_revision: int
    snapshot_id: str
    cases: list[EvaluationCase]
    ran_at: datetime


router = APIRouter(dependencies=[Depends(require_admin)])
COLUMNS = "id, profile, settings_revision, snapshot_id, cases, ran_at"


def evaluation_store(request: Request):
    store = request.app.state.rag_settings_store
    if store is None:
        raise unavailable()
    return store


def current_snapshot(cursor) -> str | None:
    cursor.execute("SELECT run_id FROM src_snapshots ORDER BY generated_at DESC LIMIT 1")
    row = cursor.fetchone()
    return row["run_id"] if row else None


@router.get(EVALUATION_PATH, response_model=EvaluationReport | None)
def latest_evaluation(request: Request):
    with evaluation_store(request)._cursor() as cursor:
        cursor.execute(f"SELECT {COLUMNS} FROM web_rag_evaluations ORDER BY ran_at DESC, id DESC LIMIT 1")
        return cursor.fetchone()


@router.post(EVALUATION_PATH, response_model=EvaluationReport, status_code=201, max_body_size=1024)
def run_evaluation(request: Request):
    active = request.app.state.active_rag_settings
    search = getattr(request.app.state.rag_backend, "search_official_for_evaluation", None)
    if active is None or search is None:
        raise APIError(503, "rag_not_connected", "규정 검색 및 분석 서비스가 연결되지 않았습니다.")
    with evaluation_store(request)._cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('web_rag_evaluations', 0)) AS acquired")
        if not cursor.fetchone()["acquired"]:
            raise APIError(429, "request_limit", "이미 평가가 진행 중입니다.", {"Retry-After": "5"})
        cursor.execute("SELECT 1 FROM web_rag_evaluations WHERE ran_at > now() - interval '30 seconds' LIMIT 1")
        if cursor.fetchone():
            raise APIError(429, "request_limit", "잠시 후 평가를 다시 실행해 주세요.", {"Retry-After": "30"})
        snapshot = current_snapshot(cursor)
        if snapshot is None:
            raise APIError(503, "rag_index_not_ready", "공식 규정 스냅샷이 준비되지 않았습니다.")
        results = []
        try:
            for case_id, question, regulation, article in CASES:
                start = monotonic()
                hits = search(question)
                rank = next((index for index, key in enumerate(hits, 1) if key == (regulation, article)), None)
                results.append(EvaluationCase(
                    id=case_id, regulation_id=regulation, article=article, rank=rank,
                    elapsed_ms=round((monotonic() - start) * 1000),
                ))
        except Exception:
            raise APIError(503, "rag_evaluation_unavailable", "규정 검색 평가를 실행할 수 없습니다.") from None
        if current_snapshot(cursor) != snapshot:
            raise APIError(409, "rag_evaluation_snapshot_changed", "평가 중 규정 스냅샷이 변경됐습니다.")
        cursor.execute(f"""
            INSERT INTO web_rag_evaluations (id, profile, settings_revision, snapshot_id, cases)
            VALUES (%s, %s, %s, %s, %s) RETURNING {COLUMNS}
        """, (uuid4().hex, PROFILE, active.revision, snapshot, Json([row.model_dump() for row in results])))
        return cursor.fetchone()
