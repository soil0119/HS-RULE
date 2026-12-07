import logging
import math
import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Protocol, Self

from pydantic import (AfterValidator, BaseModel, ConfigDict, Discriminator, Field, FiniteFloat, Tag, ValidationError,
                      model_validator)

from hsrule_web.documents import DOCUMENT_ID_PATTERN, DocumentMetadata, MAX_PDF_BYTES
from hsrule_web.errors import APIError
from hsrule_web.official import (REGULATION_ID_PATTERN, REVISION_ID_PATTERN, article_path, official_url,
                                 revision_path)

logger = logging.getLogger("hsrule.web")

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


class OfficialExcerptReference(BaseModel):
    """질의와 충돌 분석이 공통으로 검증하는 공식 규정의 발췌 위치와 해시."""

    regulation_id: Annotated[str, Field(pattern=REGULATION_ID_PATTERN)]
    revision_id: Annotated[str, Field(pattern=REVISION_ID_PATTERN)]
    source_start: int = Field(strict=True, ge=0, le=MAX_SOURCE_OFFSET)
    source_end: int = Field(strict=True, ge=1, le=MAX_SOURCE_OFFSET)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_id: Text | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.source_end <= self.source_start:
            raise ValueError("Invalid text range")
        if self.revision_id.split(":")[0] != self.regulation_id:
            raise ValueError("Revision does not belong to the regulation")
        return self


class OfficialSourceReference(OfficialExcerptReference):
    """질의용 공식 인용. 제목·URL은 서버가 만들고, 머리말·별표는 조문 밖 라벨을 사용한다."""

    source_kind: Literal["official_html"]
    article_id: Text = Field(default="", max_length=200)
    score: FiniteFloat | None = Field(default=None, strict=True)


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


# --- 충돌 분석 (#67). 어댑터 출력(…Reference)은 형식을 검사하고, 응답은 서버가 원천 DB로 확인해 만든다. ----------

Severity = Literal["높음", "보통", "낮음", "high", "medium", "low"]
Count = Annotated[int, Field(strict=True, ge=0)]
Excerpt = Annotated[Text, Field(min_length=1, max_length=400)]
PassageLabel = Annotated[str, Field(pattern=r"^P[1-9][0-9]{0,5}$")]


class ConflictLimits(BaseModel):
    max_text_chars: Count
    passage_chars: Count
    batch_chars: Count
    max_batches: Count
    candidates_per_passage: Count
    max_total_seconds: FiniteFloat = Field(ge=0)


class ExcludedFinding(BaseModel):
    document_passage: PassageLabel | None
    reason: Literal["unknown_passage", "invalid_severity", "unmatched_regulation", "procedure_not_excluded"]


class ConflictScope(BaseModel):
    """처리 범위와 검증에서 제외된 지적을 기록한다."""
    characters_total: Count
    characters_analyzed: Count
    passages_total: Count
    passages_analyzed: Count
    passages_without_candidates: Count
    batches_total: Count
    batches_analyzed: Count
    truncated: bool = Field(strict=True)
    stopped_for_time: bool = Field(strict=True)
    stopped_for_rate_limit: bool = Field(default=False, strict=True)
    dropped_findings: Count
    excluded_findings: list[ExcludedFinding] = Field(default_factory=list, max_length=50)
    dropped_recommendations: Count
    limits: ConflictLimits

    @model_validator(mode="after")
    def check_counts(self) -> Self:
        if not (self.characters_analyzed <= self.characters_total and self.passages_analyzed <= self.passages_total
                and self.passages_without_candidates <= self.passages_analyzed
                and self.batches_analyzed <= self.batches_total):
            raise ValueError("Inconsistent analysis scope")
        if (self.stopped_for_time or self.stopped_for_rate_limit) and not self.truncated:
            raise ValueError("Stopped analysis must be marked truncated")
        if (len(self.excluded_findings) > self.dropped_findings
                or any(item.document_passage and int(item.document_passage[1:]) > self.passages_analyzed
                       for item in self.excluded_findings)):
            raise ValueError("Inconsistent excluded findings")
        return self

    def is_complete(self) -> bool:
        return (not self.truncated and not self.stopped_for_time and self.passages_analyzed == self.passages_total
                and self.passages_without_candidates == 0 and self.dropped_findings == 0)


class EvidenceReference(OfficialExcerptReference):
    """어댑터의 충돌 근거. 서버는 원천 DB에서 발췌·제목·URL을 구성한다."""

    regulation_excerpt: Excerpt


class FindingEvidenceReference(EvidenceReference):
    document_passage: PassageLabel
    document_excerpt: Excerpt


class ConflictItemReference(BaseModel):
    article: Text = Field(default="", max_length=200)
    issue: Annotated[Text, Field(min_length=1, max_length=4000), AfterValidator(non_blank)]
    severity: Severity
    evidence: FindingEvidenceReference


class RecommendationReference(BaseModel):
    text: Annotated[Text, Field(min_length=1, max_length=1000), AfterValidator(non_blank)]
    article: Text = Field(default="", max_length=200)
    evidence: EvidenceReference


class ConflictResult(BaseModel):
    """어댑터 출력. scope와 근거는 필수다(근거 없는 지적·권고, 처리 범위 없는 결과는 받지 않는다)."""
    summary: Annotated[Text, Field(min_length=1, max_length=10_000)]
    conflicts: list[ConflictItemReference] = Field(max_length=50)
    recommendation_details: list[RecommendationReference] = Field(max_length=10)
    scope: ConflictScope


class Evidence(BaseModel):
    """서버가 확인한 규정 근거. 제목·URL은 원천 DB 기준이고, 조문 밖 구간(머리말·별표)이면 article이 없다."""
    regulation_id: str
    revision_id: str
    history: int
    title: str
    article: str | None
    url: str  # 공식 사이트 원문
    api_url: str  # 조문(없으면 개정 본문) 조회 경로
    revision_api_url: str | None = None  # 인용에 조문 밖 문맥이 포함된 경우
    start: int
    end: int
    chunk_id: str | None = None
    regulation_excerpt: str


class FindingEvidence(Evidence):
    document_passage: str
    document_excerpt: str


class ConflictItem(BaseModel):
    regulation: str  # 원천 DB 규정 제목
    article: str  # 원천 DB 조문 라벨(조문 밖이면 빈 문자열)
    issue: str
    severity: Severity
    evidence: FindingEvidence


class RecommendationDetail(BaseModel):
    text: str
    regulation: str
    article: str
    evidence: Evidence


class ConflictScopeResponse(ConflictScope):
    complete: bool  # 모든 문단을 후보와 비교했는지. false면 충돌이 없어도 '충돌 없음'이라고 표시하지 않는다


class ConflictResponse(BaseModel):
    filename: str
    summary: str
    conflicts: list[ConflictItem]
    recommendations: str  # 기존 화면용 문자열. recommendation_details로 서버가 만든다
    recommendation_details: list[RecommendationDetail]
    scope: ConflictScopeResponse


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


RAG_RETRY_AFTER = "30"  # 공급자가 대기 시간을 보내지 않은 경우의 재시도 간격(초).


def rag_error(error: Exception) -> APIError:
    """어댑터 예외를 원인별 API 오류로 바꾼다(#20). 예외 문구는 응답에 넣지 않는다(원문·비밀값이 섞일 수 있음).

    hsrule.answering.RagError는 code(계약 코드)와 reason(timeout·rate_limit·json·provider·scope)을 가진다.
    웹 서버가 RAG 패키지 없이도 뜨도록 클래스를 import하지 않고 두 속성만 본다.
    """
    code, reason = getattr(error, "code", None), getattr(error, "reason", None)
    if reason == "timeout":
        return APIError(504, "rag_timeout", "검색 또는 분석이 제한 시간 안에 끝나지 않았습니다.")
    if reason == "rate_limit":
        seconds = getattr(error, "retry_after", None)
        retry_after = RAG_RETRY_AFTER if seconds is None else str(math.ceil(seconds))
        return APIError(503, "rag_rate_limited", "모델 호출 한도를 넘었습니다. 잠시 뒤 다시 시도해 주세요.",
                        {"Retry-After": retry_after})
    if code == "rag_invalid_response":
        return invalid_rag_response()
    return APIError(502, "rag_backend_error", "검색 또는 분석 서비스에 문제가 발생했습니다.")


def call_rag(method, result_type, *args, **kwargs):
    try:
        payload = method(*args, **kwargs)
    except Exception as error:
        logger.warning("RAG 호출 실패: %s (code=%s, reason=%s)", type(error).__name__,
                       getattr(error, "code", None), getattr(error, "reason", None))
        raise rag_error(error) from None
    try:
        return result_type.model_validate(payload)
    except ValidationError:
        raise invalid_rag_response() from None
