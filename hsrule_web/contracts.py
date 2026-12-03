import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (AfterValidator, BaseModel, ConfigDict, Discriminator, Field, FiniteFloat, Tag, ValidationError,
                      model_validator)

from hsrule_web.documents import DOCUMENT_ID_PATTERN, DocumentMetadata, MAX_PDF_BYTES
from hsrule_web.errors import APIError
from hsrule_web.official import (REGULATION_ID_PATTERN, REVISION_ID_PATTERN, article_path, official_url,
                                 revision_path)

Locale = Literal["ko", "en"]
MAX_SOURCE_OFFSET = 2_147_483_647  # PostgreSQL substring accepts integer character offsets.
MAX_JSON_BODY = 1024 * 1024
MAX_MULTIPART_BODY = MAX_PDF_BYTES + 64 * 1024
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def validate_text(value: str) -> str:
    if INVALID_TEXT.search(value):
        raise ValueError("Invalid text character")
    return value


def non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("Text must not be blank")
    return value


DocumentId = Annotated[str, Field(pattern=DOCUMENT_ID_PATTERN)]
Text = Annotated[str, AfterValidator(validate_text)]
Question = Annotated[Text, Field(min_length=1, max_length=2000), AfterValidator(non_blank)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(InputModel):
    role: Literal["user", "assistant"]
    content: Annotated[Text, Field(min_length=1, max_length=4000), AfterValidator(non_blank)]


class QueryRequest(InputModel):
    question: Question
    messages: list[Message] = Field(default_factory=list, max_length=12)
    language: Locale = "ko"


class SourceReference(BaseModel):
    """어댑터가 내는 업로드 PDF 출처. 출처 단위는 문서·페이지다."""
    document_id: DocumentId
    page_start: int = Field(strict=True, ge=1, le=1000)
    page_end: int = Field(strict=True, ge=1, le=1000)
    chunk_id: Text | None = Field(default=None, min_length=1, max_length=256)
    score: FiniteFloat | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.page_end < self.page_start:
            raise ValueError("Invalid page range")
        return self


class OfficialSourceReference(BaseModel):
    """어댑터가 내는 공식 규정 출처(#66, docs/rag-contract.md). 페이지가 없고 개정 본문의 문자 범위를 가리킨다.

    제목·URL은 받지 않는다(서버가 원천 DB에서 만든다). 조문 라벨(`article_id`)은 원천 DB 라벨과 같은 값이고,
    머리말·별표처럼 조문 밖 구간이면 빈 문자열이나 '별표/서식'이다.
    """
    source_kind: Literal["official_html"]
    regulation_id: Annotated[str, Field(pattern=REGULATION_ID_PATTERN)]
    revision_id: Annotated[str, Field(pattern=REVISION_ID_PATTERN)]
    article_id: Text = Field(default="", max_length=200)
    source_start: int = Field(strict=True, ge=0, le=MAX_SOURCE_OFFSET)
    source_end: int = Field(strict=True, ge=1, le=MAX_SOURCE_OFFSET)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_id: Text | None = Field(default=None, min_length=1, max_length=256)
    score: FiniteFloat | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.source_end <= self.source_start:
            raise ValueError("Invalid text range")
        if self.revision_id.split(":")[0] != self.regulation_id:
            raise ValueError("Revision does not belong to the regulation")
        return self


def source_kind(value) -> str:
    """출처 형식 구분. 어댑터는 `source_kind`, 응답·내보내기 요청은 `kind`를 쓴다. 표시가 없으면 기존 PDF 형식이다."""
    if isinstance(value, dict):
        kind = value.get("kind", value.get("source_kind"))
    else:
        kind = getattr(value, "kind", None) or getattr(value, "source_kind", None)
    return "official_html" if kind == "official_html" else "pdf"


AnySourceReference = Annotated[
    Annotated[SourceReference, Tag("pdf")] | Annotated[OfficialSourceReference, Tag("official_html")],
    Discriminator(source_kind),
]


def source_url(document_id: str, page: int | None = None) -> str:
    url = f"/documents/{document_id}/file"
    return f"{url}#page={page}" if page is not None else url


class PdfQuerySource(SourceReference):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["pdf"] = "pdf"
    title: Text = Field(min_length=1, max_length=200)
    url: str = Field(max_length=100)

    @model_validator(mode="after")
    def check_url(self) -> Self:
        if self.url != source_url(self.document_id, self.page_start):
            raise ValueError("Invalid source URL")
        return self


class OfficialQuerySource(BaseModel):
    """질의 응답의 공식 규정 출처. 서버가 원천 DB(#18)로 규정·개정·조문·문자 범위·공개 범위를 확인해 만든다."""
    model_config = ConfigDict(extra="forbid")

    kind: Literal["official_html"] = "official_html"
    regulation_id: Annotated[str, Field(pattern=REGULATION_ID_PATTERN)]
    revision_id: Annotated[str, Field(pattern=REVISION_ID_PATTERN)]
    history: int = Field(strict=True, ge=1)
    title: Text = Field(min_length=1, max_length=200)
    article: Text | None = Field(default=None, min_length=1, max_length=200)  # 원천 DB 조문 라벨. 조문 밖 구간이면 없음
    start: int = Field(strict=True, ge=0)  # 개정 본문의 문자(코드 포인트) 위치
    end: int = Field(strict=True, ge=1)
    effective_date: date | None = None
    url: str = Field(max_length=200)  # 공식 사이트 원문
    api_url: str = Field(max_length=300)  # 이 API의 조문(없으면 개정 본문) 조회 경로
    revision_api_url: str | None = Field(default=None, max_length=100)  # 조문 경계 밖까지 인용한 경우
    chunk_id: Text | None = Field(default=None, min_length=1, max_length=256)
    score: FiniteFloat | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def check_links(self) -> Self:
        regulation_id, history = self.revision_id.split(":")
        if regulation_id != self.regulation_id or int(history) != self.history or self.end <= self.start:
            raise ValueError("Invalid official source")
        if self.url != official_url(int(self.regulation_id), self.history):
            raise ValueError("Invalid source URL")
        expected = (article_path(self.regulation_id, self.history, self.article) if self.article
                    else revision_path(self.regulation_id, self.history))
        if self.api_url != expected:
            raise ValueError("Invalid source API URL")
        if self.revision_api_url is not None and self.revision_api_url != revision_path(self.regulation_id, self.history):
            raise ValueError("Invalid source revision API URL")
        return self


QuerySource = Annotated[
    Annotated[PdfQuerySource, Tag("pdf")] | Annotated[OfficialQuerySource, Tag("official_html")],
    Discriminator(source_kind),
]


class AnswerFields(BaseModel):
    answer: Text = Field(min_length=1, max_length=30_000)
    found: bool = Field(strict=True)
    followups: list[Annotated[Text, Field(min_length=1, max_length=2000)]] = Field(max_length=12)
    dept: Text | None = Field(default=None, max_length=200)
    dept_phone: Text | None = Field(default=None, max_length=100)


class RagAnswer(AnswerFields):
    sources: list[AnySourceReference] = Field(max_length=50)


class QueryResponse(AnswerFields):
    sources: list[QuerySource]


class RuleItem(DocumentMetadata):
    """업로드 PDF 목록 항목. 출처 단위는 문서·페이지다."""
    kind: Literal["pdf"] = "pdf"
    name: str
    url: str
    code: str = ""
    dept: str = ""
    uploaded: bool = True


# --- 공식 규정(#19). 출처 단위는 규정·개정·조문(라벨)·문자 범위이고 페이지가 없다. -------------------------

OfficialStatus = Literal["in_force", "abolition_scheduled", "abolished"]
RevisionStatus = Literal["current", "upcoming", "superseded", "abolition"]


class OfficialSnapshotInfo(BaseModel):
    """조회 결과의 기준인 마지막 반영 스냅샷(#17). complete=false면 일부 규정이 직전 수집본이거나 빠졌을 수 있다."""
    run_id: str
    generated_at: datetime
    today: date
    complete: bool
    incomplete_reasons: list[str]
    regulation_count: int
    saved_at: datetime


class OfficialRevisionMeta(BaseModel):
    revision_id: str
    history: int
    kind: str
    status: RevisionStatus
    effective_date: date
    promulgation_date: date | None
    has_text: bool
    official_url: str
    api_url: str | None


class OfficialRegulationSummary(BaseModel):
    regulation_id: str
    code: str
    title: str
    department: str
    path: list[str]
    former_names: list[str]
    visibility: Literal["public", "private"]
    status: OfficialStatus
    latest_history: int
    listed: bool | None  # 마지막 반영 스냅샷에 실렸는지. 반영한 적이 없으면 null
    last_seen_at: datetime
    current: OfficialRevisionMeta | None
    official_url: str
    api_url: str


class OfficialRuleItem(BaseModel):
    """`GET /rules`의 공식 규정 항목. 기존 화면이 쓰는 name·code·dept·url을 그대로 채운다."""
    kind: Literal["official"] = "official"
    regulation_id: str
    title: str
    name: str
    code: str
    dept: str
    status: OfficialStatus
    revision_id: str | None
    effective_date: date | None
    url: str  # 공식 사이트 원문(서버가 공식 호스트로 구성)
    api_url: str
    uploaded: Literal[False] = False


class OfficialListing(BaseModel):
    available: bool
    snapshot: OfficialSnapshotInfo | None = None
    total: int = 0


class UploadListing(BaseModel):
    available: bool
    total: int = 0


class OfficialRegulationsResponse(BaseModel):
    snapshot: OfficialSnapshotInfo | None
    regulations: list[OfficialRegulationSummary]
    total: int


class OfficialRegulationDetail(OfficialRegulationSummary):
    snapshot: OfficialSnapshotInfo | None
    revisions: list[OfficialRevisionMeta]


class OfficialArticle(BaseModel):
    label: str
    kind: Literal["article", "addendum"]
    heading: str
    chapter: str
    site_article_id: str
    start: int  # text의 문자(코드 포인트) 위치
    end: int
    deleted: bool
    api_url: str


class OfficialAttachment(BaseModel):
    name: str
    file_id: str


class OfficialRevisionDetail(BaseModel):
    snapshot: OfficialSnapshotInfo | None
    regulation_id: str
    title: str
    status: OfficialStatus
    listed: bool | None
    revision: OfficialRevisionMeta
    text: str
    content_hash: str
    fetched_at: datetime
    articles: list[OfficialArticle]
    attachments: list[OfficialAttachment]
    warnings: list[str]


class OfficialArticleDetail(BaseModel):
    snapshot: OfficialSnapshotInfo | None
    regulation_id: str
    title: str
    revision: OfficialRevisionMeta
    article: OfficialArticle
    text: str  # revision 본문의 [start:end]


class RuleChapter(BaseModel):
    chapter: str
    rules: list[Annotated[RuleItem | OfficialRuleItem, Field(discriminator="kind")]]


class RulesResponse(BaseModel):
    chapters: list[RuleChapter]
    total: int
    official: OfficialListing = Field(default_factory=lambda: OfficialListing(available=False))
    uploads: UploadListing = Field(default_factory=lambda: UploadListing(available=True))


class AdminRulesResponse(BaseModel):
    rules: list[DocumentMetadata]


class UploadResponse(BaseModel):
    success: Literal[True] = True
    document: DocumentMetadata


class DeleteResponse(BaseModel):
    success: Literal[True] = True
    document_id: DocumentId


class HealthResponse(BaseModel):
    ok: Literal[True] = True


class ConflictItem(BaseModel):
    regulation: Text = Field(max_length=200)
    article: Text = Field(max_length=200)
    issue: Text = Field(max_length=4000)
    severity: Literal["높음", "보통", "낮음", "high", "medium", "low"]


class ConflictResult(BaseModel):
    summary: Text = Field(max_length=10_000)
    conflicts: list[ConflictItem] = Field(max_length=50)
    recommendations: Text = Field(max_length=10_000)


class ConflictResponse(ConflictResult):
    filename: str


class ExportRequest(InputModel):
    title: Text = Field(default="규정 답변 리포트", max_length=200)
    content: Annotated[Text, Field(min_length=1, max_length=30_000), AfterValidator(non_blank)]
    sources: list[QuerySource] = Field(default_factory=list, max_length=50)
    question: Text = Field(default="", max_length=2000)


class RagBackend(Protocol):
    def answer(self, question: str, messages: list[dict[str, str]], include_private: bool = False,
               *, language: Locale = "ko") -> dict[str, Any]: ...

    def analyze_conflict(self, text: str, filename: str, include_private: bool = True,
                         *, language: Locale = "ko") -> dict[str, Any]: ...


def require_rag(backend: RagBackend | None) -> RagBackend:
    if backend is None:
        raise APIError(503, "rag_not_connected", "규정 검색 및 분석 서비스가 연결되지 않았습니다.")
    return backend


def invalid_rag_response() -> APIError:
    return APIError(502, "rag_invalid_response", "검색 또는 분석 결과의 형식이 올바르지 않습니다.")


def call_rag(method, result_type, *args, **kwargs):
    try:
        payload = method(*args, **kwargs)
    except Exception:
        raise APIError(502, "rag_backend_error", "검색 또는 분석 서비스에 문제가 발생했습니다.") from None
    try:
        return result_type.model_validate(payload)
    except ValidationError:
        raise invalid_rag_response() from None
