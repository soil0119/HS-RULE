"""Versioned operator settings for the running RAG adapter."""

import logging
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

import psycopg2
from fastapi import APIRouter, Depends, Query, Request
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel, ConfigDict, Field

from hsrule_web.auth import require_admin
from hsrule_web.errors import APIError
from hsrule_web.official import session_dsn

log = logging.getLogger("hsrule.web")

RAG_SETTINGS_PATH = "/admin/rag-settings"
RAG_SETTINGS_BODY_LIMIT = 4096
HISTORY_PAGE_SIZE = 10
MAX_REVISION = 2**53 - 1
router = APIRouter(dependencies=[Depends(require_admin)])


class RagSettingsValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    retrieval_k: int = Field(ge=1, le=12)
    min_cosine: float = Field(ge=0, le=1)
    temperature: float | None = Field(default=None, ge=0, le=1)


class RagSettingsUpdate(RagSettingsValues):
    revision: int = Field(ge=0, le=MAX_REVISION)


class SavedRagSettings(RagSettingsValues):
    revision: int
    updated_at: datetime
    updated_by: Literal["admin"]


class RagSettingsHistory(BaseModel):
    items: list[SavedRagSettings]
    next_before: int | None


@dataclass(frozen=True)
class ActiveRagSettings:
    revision: int
    values: RagSettingsValues
    supports_temperature: bool


class RagSettingsCapabilities(BaseModel):
    temperature: bool


class RagSettingsResponse(BaseModel):
    revision: int
    effective_revision: int
    effective: RagSettingsValues
    saved: RagSettingsValues | None
    pending: bool
    capabilities: RagSettingsCapabilities
    updated_at: datetime | None
    updated_by: Literal["admin"] | None


def unavailable() -> APIError:
    return APIError(503, "rag_settings_unavailable", "RAG 설정 저장소를 사용할 수 없습니다.")


class RagSettingsStore:
    def __init__(self, database_url: str):
        self.database_url = database_url

    @contextmanager
    def _cursor(self):
        try:
            with closing(psycopg2.connect(session_dsn(self.database_url))) as conn:
                with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    yield cursor
        except psycopg2.Error:
            raise unavailable() from None

    def latest(self) -> SavedRagSettings | None:
        with self._cursor() as cursor:
            cursor.execute("""
                SELECT revision, retrieval_k, min_cosine, temperature, updated_at, updated_by
                FROM web_rag_settings ORDER BY revision DESC LIMIT 1
            """)
            row = cursor.fetchone()
        return SavedRagSettings(**row) if row else None

    def history(self, before: int) -> RagSettingsHistory:
        with self._cursor() as cursor:
            cursor.execute("""
                SELECT revision, retrieval_k, min_cosine, temperature, updated_at, updated_by
                FROM web_rag_settings WHERE revision < %s ORDER BY revision DESC LIMIT %s
            """, (before, HISTORY_PAGE_SIZE + 1))
            rows = cursor.fetchall()
        items = [SavedRagSettings(**row) for row in rows[:HISTORY_PAGE_SIZE]]
        return RagSettingsHistory(
            items=items, next_before=items[-1].revision if len(rows) > HISTORY_PAGE_SIZE else None,
        )

    def save(self, update: RagSettingsUpdate) -> SavedRagSettings:
        # The primary key chooses one winner when requests read the same revision concurrently.
        with self._cursor() as cursor:
            cursor.execute("""
                INSERT INTO web_rag_settings (revision, retrieval_k, min_cosine, temperature)
                SELECT COALESCE(MAX(revision), 0) + 1, %s, %s, %s FROM web_rag_settings
                HAVING COALESCE(MAX(revision), 0) = %s
                ON CONFLICT (revision) DO NOTHING
                RETURNING revision, retrieval_k, min_cosine, temperature, updated_at, updated_by
            """, (update.retrieval_k, update.min_cosine, update.temperature, update.revision))
            row = cursor.fetchone()
        if row is None:
            raise APIError(409, "rag_settings_conflict", "다른 변경이 저장됐습니다. 최신 버전을 확인하세요.")
        return SavedRagSettings(**row)


def configured_settings(request: Request) -> tuple[RagSettingsStore, ActiveRagSettings]:
    store = request.app.state.rag_settings_store
    active = request.app.state.active_rag_settings
    if store is None:
        raise unavailable()
    if active is None:
        raise APIError(503, "rag_not_connected", "규정 검색 및 분석 서비스가 연결되지 않았습니다.")
    return store, active


def response_for(active: ActiveRagSettings, saved: SavedRagSettings | None) -> RagSettingsResponse:
    revision = saved.revision if saved else 0
    return RagSettingsResponse(
        revision=revision, effective_revision=active.revision, effective=active.values,
        saved=saved, pending=revision != active.revision,
        capabilities=RagSettingsCapabilities(temperature=active.supports_temperature),
        updated_at=saved.updated_at if saved else None, updated_by=saved.updated_by if saved else None,
    )


@router.get(RAG_SETTINGS_PATH, response_model=RagSettingsResponse)
def read_rag_settings(request: Request):
    with request.app.state.rag_settings_lock:
        store, active = configured_settings(request)
        return response_for(active, store.latest())


@router.get(RAG_SETTINGS_PATH + "/history", response_model=RagSettingsHistory)
def read_rag_settings_history(
    request: Request, before: Annotated[int | None, Query(ge=1, le=MAX_REVISION)] = None,
):
    store, _ = configured_settings(request)
    return store.history(before if before is not None else MAX_REVISION + 1)


@router.put(RAG_SETTINGS_PATH, response_model=RagSettingsResponse, max_body_size=RAG_SETTINGS_BODY_LIMIT)
def update_rag_settings(request: Request, update: RagSettingsUpdate, apply_now: bool = False):
    state = request.app.state
    with state.rag_settings_lock:
        store, active = configured_settings(request)
        if update.temperature is not None and not active.supports_temperature:
            raise APIError(422, "invalid_input", "현재 모델은 온도 설정을 지원하지 않습니다.")
        if not apply_now:
            return response_for(active, store.save(update))

        values = RagSettingsValues(
            retrieval_k=update.retrieval_k,
            min_cosine=update.min_cosine,
            temperature=(update.temperature if update.temperature is not None else 0.0)
            if active.supports_temperature else None,
        )
        retune = getattr(state.rag_backend, "with_tuning", None)
        if retune is None:
            raise unavailable()
        try:
            backend = retune(**values.model_dump())
        except Exception as error:
            log.warning("RAG 설정 적용 실패: %s", type(error).__name__)
            raise unavailable() from None
        saved = store.save(update)
        active = ActiveRagSettings(saved.revision, values, active.supports_temperature)
        state.rag_backend = backend
        state.active_rag_settings = active
        return response_for(active, saved)
