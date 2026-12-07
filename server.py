import logging
import re
from dataclasses import replace
from inspect import signature
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from anyio import CancelScope, Event, create_task_group, move_on_after
from fastapi import Depends, FastAPI, File, Form, Path, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hsrule_web.auth import LoginLimiter, LoginRequest, LoginResponse, issue_token, optional_admin, require_admin
from hsrule_web.collection_jobs import COLLECTION_PATH, router as collection_jobs_router
from hsrule_web.contracts import (
    MAX_JSON_BODY, MAX_MULTIPART_BODY, AdminRulesResponse, DeleteResponse, HealthResponse, OfficialArticleDetail,
    OfficialListing, OfficialRegulationDetail, UploadListing, OfficialRegulationsResponse, OfficialRevisionDetail, OfficialRuleItem,
    OfficialQuerySource, OfficialSourceReference, PdfQuerySource, QueryRequest, QueryResponse, RagAnswer, RagBackend,
    RuleChapter, RuleItem, RulesResponse, SourceReference, UploadResponse, call_rag, invalid_rag_response, require_rag,
    source_url,
)
from hsrule_web.documents import DOCUMENT_ID_PATTERN, DocumentMetadata, DocumentStore, Visibility, read_upload
from hsrule_web.errors import APIError, error_response
from hsrule_web.file_response import SourcePDFResponse
from hsrule_web.official import (
    LISTED_STATUSES, MAX_HISTORY, REGULATION_ID_PATTERN, OfficialSource, article_item, listed, not_found,
    regulation_summary, require_official, revision_meta, session_dsn, snapshot_info, verify_citation,
)
from hsrule_web.query_budget import QueryBudget
from hsrule_web.rag_evaluations import EVALUATION_PATH, router as rag_evaluations_router
from hsrule_web.rag_settings import (
    ActiveRagSettings, RAG_SETTINGS_BODY_LIMIT, RAG_SETTINGS_PATH, RagSettingsStore, RagSettingsValues,
    router as rag_settings_router,
)
from hsrule_web.settings import BASE_DIR, Settings, rag_env_values
from routers.teacher import router as teacher_router

NO_CACHE = {"Cache-Control": "no-store"}
DEV_ORIGIN = re.compile(r"https?://(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?")
EXPOSE_HEADERS = ["X-Request-ID", "Content-Disposition", "Content-Range", "Retry-After"]
LOGIN_BODY = 16 * 1024
QUERY_REQUEST_SECONDS = 105  # UI 120초와 운영 프록시 125초 안에 JSON 응답을 보낸다.
CONFLICT_REQUEST_SECONDS = 105  # 120초 UI / 125초 운영 프록시 전에 근거 확인과 응답 시간 확보
BODY_LIMITS = {
    "/login": LOGIN_BODY,
    RAG_SETTINGS_PATH: RAG_SETTINGS_BODY_LIMIT,
    EVALUATION_PATH: 1024,
    "/query": MAX_JSON_BODY,
    "/export/pdf": MAX_JSON_BODY,
    "/export/docx": MAX_JSON_BODY,
    "/conflict/": MAX_MULTIPART_BODY,
    "/upload-regulation": MAX_MULTIPART_BODY,
}
DocumentId = Annotated[str, Path(pattern=DOCUMENT_ID_PATTERN)]
RegulationId = Annotated[str, Path(pattern=REGULATION_ID_PATTERN)]
History = Annotated[int, Path(ge=1, le=MAX_HISTORY)]
ArticleLabel = Annotated[str, Path(min_length=1, max_length=64)]
OFFICIAL_CHAPTER_FALLBACK = "공식 규정"
log = logging.getLogger("hsrule.web")


def create_app(
    settings: Settings | None = None,
    document_store: DocumentStore | None = None,
    rag_backend: RagBackend | None = None,
    official_source: OfficialSource | None = None,
) -> FastAPI:
    # Explicit settings are used for dependency injection and do not auto-configure RAG.
    from_environment = settings is None
    settings = Settings.from_env() if from_environment else settings
    rag_settings_store = RagSettingsStore(settings.database_url) if settings.database_url else None
    active_rag_settings = None
    if from_environment and rag_backend is None:
        rag_backend, active_rag_settings = rag_backend_from_env(settings, rag_settings_store)
    if document_store is None and settings.database_url:
        document_store = DocumentStore(settings.database_url, settings.upload_dir)
    if official_source is None and settings.database_url:
        official_source = OfficialSource(settings.database_url)
    allowed_hosts = settings.hosts
    public_origin = settings.origin
    app = FastAPI(form_limits={"max_files": 1, "max_fields": 2, "max_part_size": 4096})
    app.state.settings = settings
    app.state.document_store = document_store
    app.state.rag_backend = rag_backend
    app.state.rag_settings_store = rag_settings_store
    app.state.active_rag_settings = active_rag_settings
    app.state.rag_settings_lock = Lock()
    app.state.official_source = official_source
    login_limiter = LoginLimiter()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[public_origin],
        allow_origin_regex=DEV_ORIGIN.pattern,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Range"],
        expose_headers=EXPOSE_HEADERS,
    )
    app.include_router(teacher_router)
    app.include_router(rag_settings_router)
    app.include_router(collection_jobs_router)
    app.include_router(rag_evaluations_router)

    @app.middleware("http")
    async def request_boundary(request: Request, call_next):
        request.state.request_id = uuid4().hex
        try:
            path = request.url.path
            if path == "/conflict/" and request.method == "POST":
                request.state.conflict_deadline = monotonic() + CONFLICT_REQUEST_SECONDS
            # Route body limits also count streamed requests without Content-Length.
            limit = BODY_LIMITS.get(path) if request.method in ("POST", "PUT") else None
            length = request.headers.get("content-length")
            if limit and length is not None:
                if not length.isascii() or not length.isdecimal() or len(length) > 12:
                    raise APIError(400, "invalid_input", "본문 길이 형식이 올바르지 않습니다.")
                if int(length) > limit:
                    raise body_too_large()
            response = await call_next(request)
            if (request.method == "OPTIONS" and "access-control-request-method" in request.headers
                    and response.status_code == 400):
                response = error_response(request, APIError(
                    400, "cors_not_allowed", "허용되지 않은 교차 출처 요청입니다."
                ))
            elif (path.startswith("/documents/") and path.endswith("/file") and "range" in request.headers
                    and response.status_code in (400, 416)):
                range_header = response.headers.get("Content-Range")
                range_headers = {"Content-Range": range_header} if range_header else None
                response = error_response(request, APIError(
                    response.status_code, "invalid_range", "PDF 바이트 범위가 올바르지 않습니다.", range_headers
                ))
        except APIError as error:
            response = error_response(request, error)
        except Exception:
            response = error_response(request, APIError(500, "internal_error", "요청을 처리하지 못했습니다."))
        set_response_headers(request, response, public_origin)
        return response

    app.add_middleware(RequestAdmission, allowed_hosts=allowed_hosts, public_origin=public_origin)

    @app.exception_handler(APIError)
    async def handle_api_error(request: Request, error: APIError):
        return error_response(request, error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, error: RequestValidationError):
        return error_response(request, APIError(422, "invalid_input", "요청 형식 또는 값이 올바르지 않습니다."))

    @app.exception_handler(HTTPException)
    async def handle_http_error(request: Request, error: HTTPException):
        if error.status_code == 413:
            return error_response(request, body_too_large())
        detail = "요청한 항목을 찾을 수 없습니다." if error.status_code == 404 else "요청을 처리하지 못했습니다."
        return error_response(request, APIError(error.status_code, "http_error", detail, error.headers))

    def get_store() -> DocumentStore:
        if document_store is None:
            raise APIError(503, "documents_not_configured", "문서 보관소가 설정되지 않았습니다.")
        return document_store

    def with_index_status(documents: list[DocumentMetadata]) -> list[DocumentMetadata]:
        if rag_backend is not None and isinstance(document_store, DocumentStore):
            return document_store.with_index_status(documents)
        return documents

    def find_document(document_id: str, admin: bool) -> DocumentMetadata:
        document = get_store().get(document_id, include_private=admin)
        if document is None or (not admin and document.metadata.visibility != "public"):
            raise document_not_found()
        return document.metadata

    def static_file(filename: str):
        path = BASE_DIR / filename
        if not path.is_file():
            raise APIError(404, "file_not_found", "요청한 파일을 찾을 수 없습니다.")
        return FileResponse(path, headers=NO_CACHE)

    @app.get("/")
    def root():
        return static_file("index.html")

    @app.get("/login-page")
    def login_page():
        return static_file("login.html")

    @app.get("/upload")
    def upload_page():
        return static_file("upload.html")

    @app.get("/HSU_logo.png")
    def logo():
        return static_file("HSU_logo.png")

    @app.get("/health/live", response_model=HealthResponse)
    def live():
        return HealthResponse()

    @app.get("/health", response_model=HealthResponse)
    def readiness():
        if (not settings.admin_enabled or rag_backend is None or document_store is None
                or not document_store.health()
                # 원천 DB가 있으면 RAG 색인에 현재 개정 청크가 있어야 한다. 빈 색인은 모든 질문을 '근거 없음'으로 만든다.
                or (official_source is not None and not official_source.index_ready())):
            raise APIError(503, "not_ready", "서비스에 필요한 설정 또는 연결이 준비되지 않았습니다.")
        return HealthResponse()

    @app.post("/login", response_model=LoginResponse, max_body_size=LOGIN_BODY)
    def login(data: LoginRequest, request: Request):
        if not settings.admin_enabled:
            raise APIError(503, "admin_not_configured", "관리자 로그인이 설정되지 않았습니다.")
        login_limiter.reserve(request.client.host if request.client else "")
        return LoginResponse(token=issue_token(settings, data))

    def get_official() -> OfficialSource:
        return require_official(official_source)

    @app.get("/rules", response_model=RulesResponse)
    def rules():
        """공식 규정(편별)과 공개 업로드 PDF('업로드 규정')를 함께 낸다. 공식 저장소를 쓸 수 없으면
        업로드 PDF만 내고 official.available=false로 알린다(목록 전체가 실패하지 않게)."""
        chapters, total, official = [], 0, OfficialListing(available=False)
        if official_source is not None:
            try:
                snapshot, rows = official_source.regulations(include_private=False)
            except APIError:
                snapshot, rows = None, None
            if rows is not None:
                grouped: dict[str, list[OfficialRuleItem]] = {}
                for row in sorted(rows, key=code_key):
                    summary = regulation_summary(row, snapshot)
                    current = summary["current"]
                    grouped.setdefault(row["path"][0] if row["path"] else OFFICIAL_CHAPTER_FALLBACK, []).append(
                        OfficialRuleItem(regulation_id=summary["regulation_id"], title=summary["title"],
                                         name=summary["title"], code=summary["code"], dept=summary["department"],
                                         status=summary["status"], url=summary["official_url"],
                                         api_url=summary["api_url"],
                                         revision_id=current["revision_id"] if current else None,
                                         effective_date=current["effective_date"] if current else None))
                chapters = [RuleChapter(chapter=name, rules=items) for name, items in grouped.items()]
                total = len(rows)
                official = OfficialListing(available=True, snapshot=snapshot_info(snapshot), total=total)
        if official_source is None:
            public_documents = get_store().list()  # 공식 저장소가 없으면 예전처럼 PDF 목록 오류를 그대로 낸다
        else:
            try:
                public_documents = get_store().list()
            except APIError:
                # 업로드 PDF 저장소 장애가 공식 목록까지 막지 않게 한다. 둘 다 쓸 수 없으면 실패로 알린다.
                if not official.available:
                    raise
                public_documents = None
        entries = [
            RuleItem(**metadata.model_dump(), name=metadata.title, url=source_url(metadata.id))
            for metadata in with_index_status(public_documents or []) if metadata.visibility == "public"
        ]
        if entries:
            chapters.append(RuleChapter(chapter="업로드 규정", rules=entries))
        return RulesResponse(chapters=chapters, total=total + len(entries), official=official,
                             uploads=UploadListing(available=public_documents is not None, total=len(entries)))

    @app.get("/official/regulations", response_model=OfficialRegulationsResponse)
    def official_regulations(status: Literal["listed", "abolished", "all"] = "listed",
                             admin: bool = Depends(optional_admin)):
        """기본(listed)은 마지막 반영 스냅샷에 실린 시행 중·폐지 예정 규정이다. all은 목록에서 사라진 규정도 포함한다."""
        statuses = {"listed": LISTED_STATUSES, "abolished": ("abolished",),
                    "all": (*LISTED_STATUSES, "abolished")}[status]
        snapshot, rows = get_official().regulations(include_private=admin, statuses=statuses,
                                                    listed_only=status != "all")
        regulations = [regulation_summary(row, snapshot) for row in sorted(rows, key=code_key)]
        return OfficialRegulationsResponse(snapshot=snapshot_info(snapshot), regulations=regulations,
                                           total=len(regulations))

    @app.get("/official/regulations/{regulation_id}", response_model=OfficialRegulationDetail)
    def official_regulation(regulation_id: RegulationId, admin: bool = Depends(optional_admin)):
        snapshot, row, revisions = get_official().regulation(regulation_id, include_private=admin)
        current = next((r for r in revisions if r["status"] == "current"), None)
        if current is not None:
            row = row | {"current_history": current["history"], "current_kind": current["kind"],
                         "current_effective_date": current["effective_date"],
                         "current_promulgation_date": current["promulgation_date"]}
        return OfficialRegulationDetail(**regulation_summary(row, snapshot), snapshot=snapshot_info(snapshot),
                                        revisions=[revision_meta(regulation_id, r) for r in revisions])

    def official_revision_response(regulation_id: str, history: int | None, admin: bool) -> OfficialRevisionDetail:
        snapshot, regulation, revision, articles, attachments = get_official().revision(
            regulation_id, history, include_private=admin)
        return OfficialRevisionDetail(
            snapshot=snapshot_info(snapshot), regulation_id=regulation_id, title=regulation["title"],
            status=regulation["status"], listed=listed(regulation, snapshot),
            revision=revision_meta(regulation_id, revision), text=revision["text"],
            content_hash=revision["content_hash"], fetched_at=revision["fetched_at"],
            articles=[article_item(regulation_id, revision["history"], a) for a in articles],
            attachments=attachments, warnings=list(revision["warnings"]))

    @app.get("/official/regulations/{regulation_id}/current", response_model=OfficialRevisionDetail)
    def official_current(regulation_id: RegulationId, admin: bool = Depends(optional_admin)):
        return official_revision_response(regulation_id, None, admin)

    @app.get("/official/regulations/{regulation_id}/revisions/{history}", response_model=OfficialRevisionDetail)
    def official_revision(regulation_id: RegulationId, history: History, admin: bool = Depends(optional_admin)):
        return official_revision_response(regulation_id, history, admin)

    @app.get("/official/regulations/{regulation_id}/revisions/{history}/articles/{label}",
             response_model=OfficialArticleDetail)
    def official_article(regulation_id: RegulationId, history: History, label: ArticleLabel,
                         admin: bool = Depends(optional_admin)):
        detail = official_revision_response(regulation_id, history, admin)
        article = next((a for a in detail.articles if a.label == label), None)
        if article is None:
            raise not_found("article")
        return OfficialArticleDetail(snapshot=detail.snapshot, regulation_id=regulation_id, title=detail.title,
                                     revision=detail.revision, article=article,
                                     text=detail.text[article.start:article.end])

    @app.get("/uploaded-rules", response_model=AdminRulesResponse, dependencies=[Depends(require_admin)])
    def uploaded_rules():
        return AdminRulesResponse(rules=with_index_status(get_store().list(include_private=True)))

    @app.post("/upload-regulation", response_model=UploadResponse, status_code=201,
              dependencies=[Depends(require_admin)], max_body_size=MAX_MULTIPART_BODY)
    def upload_document(
        file: Annotated[UploadFile, File()],
        title: Annotated[str | None, Form(max_length=200)] = None,
        visibility: Annotated[Visibility, Form()] = "private",
    ):
        metadata = get_store().save(read_upload(file.file), file.filename or "", title=title, visibility=visibility)
        return UploadResponse(document=with_index_status([metadata])[0])

    @app.delete("/uploaded-rules/{document_id}", response_model=DeleteResponse,
                dependencies=[Depends(require_admin)])
    def delete_document(document_id: DocumentId):
        if not get_store().delete(document_id):
            raise document_not_found()
        return DeleteResponse(document_id=document_id)

    @app.get("/documents/{document_id}", response_model=DocumentMetadata)
    def document_metadata(document_id: DocumentId, admin: bool = Depends(optional_admin)):
        return with_index_status([find_document(document_id, admin)])[0]

    @app.get("/documents/{document_id}/file", response_class=SourcePDFResponse)
    def document_file(document_id: DocumentId, admin: bool = Depends(optional_admin)):
        metadata = find_document(document_id, admin)
        path = get_store().file_path(document_id)
        return SourcePDFResponse(path, media_type="application/pdf", filename=metadata.filename,
                                 content_disposition_type="inline", headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/query", response_model=QueryResponse, response_model_exclude_none=True, max_body_size=MAX_JSON_BODY)
    def query(data: QueryRequest, request: Request):
        backend = require_rag(request.app.state.rag_backend)
        if document_store is None and official_source is None:
            get_store()  # 출처를 확인할 저장소가 없으면 모델을 부르기 전에 503
        budget = request.state.query_budget
        options = {"budget": budget} if "budget" in signature(backend.answer).parameters else {}
        result = call_rag(backend.answer, RagAnswer, data.question.strip(),
                          [message.model_dump() for message in data.messages],
                          include_private=False, language=data.language, **options)
        budget.remaining()  # 마감 또는 연결 종료 후에는 근거 확인을 시작하지 않는다.
        # 출처는 형식별 저장소로 확인한다. 쓰지 않는 저장소가 설정되지 않았거나 고장이어도 답변은 낸다.
        official = [ref for ref in result.sources if isinstance(ref, OfficialSourceReference)]
        pdfs = [ref for ref in result.sources if isinstance(ref, SourceReference)]
        verified = verified_sources(get_store(), pdfs, budget) if pdfs else {}
        if official:
            budget.remaining()
            verified.update(verified_official_sources(get_official(), official, include_private=False))
        sources = [verified[id(ref)] for ref in result.sources]
        if result.found and not sources:
            raise invalid_rag_response()
        return QueryResponse(**result.model_dump(exclude={"sources"}), sources=sources)

    return app


def rag_backend_from_env(settings: Settings, store: RagSettingsStore | None):
    """Build the adapter and its active configuration snapshot without changing saved state."""
    if store is None:
        log.warning("DATABASE_URL이 없어 RAG 어댑터를 연결하지 않습니다. /query는 503 rag_not_connected입니다.")
        return None, None
    try:
        from hsrule.adapter import create_backend_from_env
        from hsrule.rag_config import RagConfigError, RagSettings
    except ImportError:
        log.warning("RAG 패키지가 설치되지 않아 RAG 어댑터를 연결하지 않습니다. /query는 503 rag_not_connected입니다.")
        return None, None
    try:
        env = rag_env_values()
    except (OSError, UnicodeError):
        log.warning("HSRULE_RAG_ENV_FILE을 읽지 못해 RAG 어댑터를 연결하지 않습니다.")
        return None, None
    try:
        config = RagSettings.from_env(env)
        try:
            saved = store.latest()
        except APIError:
            saved = None
            log.warning("RAG 설정 저장소를 읽을 수 없어 환경 설정으로 시작합니다.")
        supports_temperature = config.supports_temperature
        if saved is not None:
            temperature = config.temperature
            if supports_temperature and saved.temperature is not None:
                temperature = saved.temperature
            config = replace(config, retrieval_k=saved.retrieval_k, min_cosine=saved.min_cosine,
                             temperature=temperature)
        backend = create_backend_from_env(session_dsn(settings.database_url), env=env, settings=config)
        active = ActiveRagSettings(
            revision=saved.revision if saved else 0,
            values=RagSettingsValues(retrieval_k=config.retrieval_k, min_cosine=config.min_cosine,
                                     temperature=config.temperature if supports_temperature else None),
            supports_temperature=supports_temperature,
        )
        return backend, active
    except RagConfigError as error:
        log.warning("RAG 설정이 올바르지 않아 RAG 어댑터를 연결하지 않습니다: %s", error)
    except ImportError:
        log.warning("선택한 LLM 제공자 패키지가 설치되지 않아 RAG 어댑터를 연결하지 않습니다.")
    return None, None


def code_key(row: dict) -> tuple:
    """'2-1-10'이 '2-1-2' 뒤에 오도록 규정 코드를 숫자로 정렬한다. 코드가 없거나 숫자가 아니면 뒤로 보낸다."""
    parts = row["code"].split("-") if row.get("code") else []
    numbers = tuple(int(part) for part in parts if part.isdigit())
    return (len(numbers) != len(parts) or not parts, numbers, int(row["regulation_id"]))


def set_response_headers(request: Request, response, public_origin: str) -> None:
    # Middleware-generated errors still need the allowed-origin headers for browsers.
    origin = request.headers.get("origin")
    if (response.status_code >= 400 and "access-control-request-method" not in request.headers and origin
            and (origin == public_origin or DEV_ORIGIN.fullmatch(origin))):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Expose-Headers"] = ", ".join(EXPOSE_HEADERS)
        if "Vary" not in response.headers:
            response.headers.add_vary_header("Origin")
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"


class RequestAdmission:
    def __init__(self, app: ASGIApp, allowed_hosts: tuple[str, ...], public_origin: str):
        self.app = app
        self.allowed_hosts = allowed_hosts
        self.public_origin = public_origin
        # ponytail: this ceiling covers all admitted ASGI work per worker.
        self.slots = BoundedSemaphore(8)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            if not valid_host(request.headers.get("host", ""), self.allowed_hosts):
                raise APIError(400, "invalid_host", "허용되지 않은 호스트입니다.")
            path = scope["path"]
            limited = (request.method in ("POST", "DELETE") or path in ("/health", "/rules", "/uploaded-rules",
                       RAG_SETTINGS_PATH, COLLECTION_PATH, EVALUATION_PATH)
                       or path.startswith(("/documents/", "/official/", RAG_SETTINGS_PATH + "/")))
            if limited and not self.slots.acquire(blocking=False):
                raise APIError(429, "request_limit", "요청이 많습니다. 잠시 후 다시 시도해 주세요.",
                               {"Retry-After": "1"})
        except APIError as error:
            request.state.request_id = uuid4().hex
            response = error_response(request, error)
            set_response_headers(request, response, self.public_origin)
            await response(scope, receive, send)
            return
        try:
            if path == "/query" and request.method == "POST":
                await self.query(request, receive, send)
            else:
                await self.app(scope, receive, send)
        finally:
            if limited:
                self.slots.release()

    async def query(self, request: Request, receive: Receive, send: Send) -> None:
        request.state.query_budget = QueryBudget(monotonic() + QUERY_REQUEST_SECONDS)
        body_received, disconnected, finished = Event(), Event(), Event()
        work = CancelScope()
        response_started = False

        async def read_request() -> Message:
            if body_received.is_set():
                await disconnected.wait()
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected.set()
                work.cancel()
            elif not message.get("more_body", False):
                body_received.set()
            return message

        async def watch_disconnect() -> None:
            # The app reads the body first. Only this watcher reads ASGI messages after that.
            await body_received.wait()
            if (await receive())["type"] == "http.disconnect":
                disconnected.set()
                work.cancel()

        async def send_response(message: Message) -> None:
            nonlocal response_started
            if not work.cancel_called:
                if message["type"] == "http.response.start":
                    response_started = True
                await send(message)

        async def run_query() -> None:
            try:
                with work:
                    await self.app(request.scope, read_request, send_response)
            finally:
                finished.set()

        async with create_task_group() as tasks:
            tasks.start_soon(run_query)
            tasks.start_soon(watch_disconnect)
            with move_on_after(QUERY_REQUEST_SECONDS) as timer:
                await finished.wait()
            if timer.cancel_called:
                work.cancel()
                if not disconnected.is_set() and not response_started:
                    if not hasattr(request.state, "request_id"):
                        request.state.request_id = uuid4().hex
                    response = error_response(request, APIError(
                        504, "rag_timeout", "질의가 제한 시간 안에 끝나지 않았습니다."
                    ))
                    set_response_headers(request, response, self.public_origin)
                    await response(request.scope, receive, send)
            # Wait for any synchronous stage already in progress before releasing the admission slot.
            tasks.cancel_scope.cancel()


def valid_host(authority: str, allowed_hosts: tuple[str, ...]) -> bool:
    try:
        parsed = urlsplit(f"//{authority}")
        return (parsed.netloc == authority and "@" not in authority and not authority.endswith(":")
                and parsed.port != 0 and parsed.hostname in allowed_hosts)
    except ValueError:
        return False


def verified_official_sources(official: OfficialSource, references: list[OfficialSourceReference], *,
                              include_private: bool) -> dict[int, OfficialQuerySource]:
    """공식 출처를 원천 DB로 확인한다(#66). 하나라도 허용되지 않으면 전체 응답을 502로 거부한다."""
    revisions = official.cited_revisions([(ref.revision_id, ref.source_start, ref.source_end) for ref in references])
    sources = {}
    for reference in references:
        item = verify_citation(reference, revisions.get(reference.revision_id),
                               article_id=reference.article_id, include_private=include_private)
        if item is None:
            raise invalid_rag_response()
        sources[id(reference)] = OfficialQuerySource(**item, score=reference.score)
    return sources


def verified_sources(store: DocumentStore, references: list[SourceReference],
                     budget: QueryBudget) -> dict[int, PdfQuerySource]:
    sources = {}
    metadata_cache: dict[str, DocumentMetadata] = {}
    for reference in references:
        document_id = reference.document_id
        if document_id not in metadata_cache:
            budget.remaining()
            document = store.get(document_id)
            if (document is None or document.metadata.visibility != "public"
                    or not store.file_path(document_id).is_file()):
                raise invalid_rag_response()
            metadata_cache[document_id] = document.metadata
        metadata = metadata_cache[document_id]
        if reference.page_end > metadata.page_count:
            raise invalid_rag_response()
        sources[id(reference)] = PdfQuerySource(**reference.model_dump(), title=metadata.title,
                                                url=source_url(document_id, reference.page_start))
    return sources


def body_too_large():
    return APIError(413, "request_too_large", "요청 본문 크기가 허용 한도를 초과했습니다.")


def document_not_found():
    return APIError(404, "document_not_found", "해당 문서를 찾을 수 없습니다.")


def __getattr__(name: str):
    """`server:app`(개발 실행·README)은 처음 접근할 때 만든다(#20).

    import만으로 앱을 만들면 운영 실행(`uvicorn server:create_app --factory`)에서 앱·RAG 어댑터·DB 객체가
    한 벌 더 생기고 설정 경고도 두 번 남는다.
    """
    if name == "app":
        application = globals()["app"] = create_app()
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=8080, proxy_headers=False)
