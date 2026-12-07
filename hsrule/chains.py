"""LangChain Retriever·Runnable·대화 이력·한영 답변 체인 (#27)."""
import math
import re
import time
from typing import Any, Callable

from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import RunnableLambda, RunnablePassthrough

from hsrule import prompts
from hsrule.conditions import detect_conditions
from hsrule.official_retrieval import MAX_LEXICAL_QUERY_CHARS, query_articles
from hsrule.rag_config import message_text

LANGUAGES = ("ko", "en")
# 입력·문맥·시간 상한 (#27). 바꾸면 docs/rag-retrieval.md의 상한 표도 함께 고친다.
MAX_HISTORY_CHARS = 4000   # 이력 한 건의 길이 상한 (웹 API 계약과 같다)
MAX_QUESTION_CHARS = 2000  # 질문 길이 상한 (웹 API 계약과 같다)
MAX_CONTEXT_TOKENS = 2048  # 이력+근거가 함께 쓰는 문맥 토큰 상한 (추정)
HISTORY_SHARE = 0.5        # 문맥 상한 중 이력이 쓸 수 있는 최대 비율. 나머지는 항상 근거 몫으로 남는다 (#50)
# 요청 하나의 공유 예산(#50): 시스템 지시 + 질문 + 이력 + 근거 + 출력 여유 <= MAX_REQUEST_TOKENS.
# Groq 무료 한도(gpt-oss-120b 분당 8K 토큰) 안에서 요청 하나가 한도를 혼자 넘지 않도록 잡은 추정값이다.
# 토큰 수는 임베딩 토크나이저로 센 추정이며 답변 모델의 토크나이저와 다르다(여유를 둔 이유).
MAX_REQUEST_TOKENS = 7000
OUTPUT_RESERVE_TOKENS = 2048  # 모델 출력(추론 포함) 몫. Groq에는 max_tokens로 강제한다(rag_config.create_llm)
MAX_TOTAL_SECONDS = 120    # 한 질의가 외부 모델 호출에 쓸 수 있는 전체 시간
MIN_CALL_SECONDS = 1.0     # 남은 시간이 이보다 적으면 모델 호출(재시도 포함)을 새로 시작하지 않는다 (#51)
MODEL_ATTEMPTS = 3         # 일시 오류(429·5xx·연결 실패)에 대한 재시도를 포함한 모델 호출 시도 수 (#51)
MAX_BACKOFF_SECONDS = 8.0
RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
# 요청은 맞았지만 이번 생성 결과를 provider가 해석하지 못한 400. gpt-oss(Groq)에서 가끔 나고 다시 보내면 대개 통과한다.
GENERATION_FAILURE_CODES = frozenset({"output_parse_failed", "tool_use_failed", "json_validate_failed"})
# 기본 temperature 0이면 같은 요청이 같은 출력을 내므로, 생성 실패 뒤에는 샘플링을 조금 바꿔 다시 보낸다.
GENERATION_RETRY_TEMPERATURE = 0.7

# 프롬프트 문구는 hsrule/prompts.py의 버전에 있다(#78). 아래 두 이름은 첫 버전(2026-11-27)을 가리킨다.
CONDENSE_SYSTEM = prompts.CONDENSE_V1
ANSWER_SYSTEM = prompts.ANSWER_V1
NO_EVIDENCE = {"ko": "(검색된 근거가 없습니다)", "en": "(no evidence was retrieved)"}


def to_messages(history: list[dict] | None, limit: int = 12) -> list:
    """웹 API의 {role, content} 이력을 LangChain 메시지로 바꾼다. 최근 limit개만 쓴다."""
    messages = []
    for item in (history or [])[-limit:]:
        text = str(item.get("content", ""))[:MAX_HISTORY_CHARS]
        if item.get("role") == "user":
            messages.append(HumanMessage(text))
        elif item.get("role") == "assistant":
            messages.append(AIMessage(text))
        else:
            raise ValueError("대화 이력의 role은 user 또는 assistant여야 합니다.")
    return messages


class RegulationRetriever(BaseRetriever):
    """HybridRetriever(#26)를 LangChain Retriever로 감싼다. 권한·개정 범위는 호출 설정을 따른다."""

    searcher: Any
    include_private: bool = False
    regulation_ids: list[str] | None = None
    revision_ids: list[str] | None = None
    k: int | None = None
    focus_question: bool = True

    timeout_ms: int | None = None
    time_left: Callable[[], float] | None = None

    def _get_relevant_documents(self, query: str, *, run_manager=None) -> list[Document]:
        options = {}
        if self.timeout_ms is not None and accepts(self.searcher.search, "timeout_ms"):
            options["timeout_ms"] = self.timeout_ms  # 요청 마감에 맞춘 DB 질의 시간 상한(#51)
        if self.time_left is not None and accepts(self.searcher.search, "time_left"):
            options["time_left"] = self.time_left
        if accepts(self.searcher.search, "include_numbered_continuation"):
            options["include_numbered_continuation"] = True
        if self.focus_question and accepts(self.searcher.search, "focus_question"):
            options["focus_question"] = True
        hits = self.searcher.search(query, include_private=self.include_private, k=self.k,
                                    regulation_ids=self.regulation_ids, revision_ids=self.revision_ids, **options)
        return [Document(page_content=hit["content"], metadata={
            "chunk_id": hit["id"], "regulation_id": hit["regulation_id"], "revision_id": hit["revision_id"],
            "title": hit["title"], "article_id": hit["article_id"], "official_url": hit["official_url"],
            "source_start": hit["source_start"], "source_end": hit["source_end"],
            "visibility": hit.get("visibility", "public"),
            "found_by": hit.get("found_by", []), "fused_score": hit.get("fused_score", 0.0),
            "cosine": hit.get("cosine"), "source_kind": hit.get("source_kind", "official_html"),
            "page_start": hit.get("page_start"), "page_end": hit.get("page_end"),
        }) for hit in hits]


def accepts(function, name: str) -> bool:
    """검색기 대역·이전 구현이 새 인자를 모르면 넘기지 않는다."""
    import inspect

    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())


def label_documents(docs: list[Document]) -> list[Document]:
    """요청마다 S1, S2... 후보 라벨을 붙인다. 모델은 이 라벨로만 인용한다(#28)."""
    return [Document(page_content=d.page_content, metadata=dict(d.metadata, label=f"S{i}"))
            for i, d in enumerate(docs, 1)]


def format_evidence(docs: list[Document], language: str) -> str:
    if not docs:
        return NO_EVIDENCE[language]
    blocks = []
    for doc in docs:
        meta = doc.metadata
        if meta.get("source_kind") == "pdf":  # 업로드 문서는 개정 대신 실제 페이지를 보인다(#28)
            pages = (f"p. {meta['page_start']}" if meta["page_start"] == meta["page_end"]
                     else f"p. {meta['page_start']}-{meta['page_end']}")
            where = f"(업로드 문서 {pages})"
        else:
            where = f"(개정 {meta['revision_id']})"
        blocks.append(f"[{meta['label']}] {meta['title']} {meta['article_id']} {where}\n{doc.page_content}")
    return "\n\n".join(blocks)


def _char_estimate(text: str) -> int:
    # 토크나이저가 없을 때의 보수적 추정. 한국어는 글자당 한 토큰을 넘기기 쉽다.
    return len(text)


def make_token_counter(searcher=None):
    """문맥 상한 계산용 토큰 수 세기. 임베딩 토크나이저를 쓰며 답변 모델의 토크나이저와는 다르다.

    토크나이저는 처음 셀 때 가져온다. 앱 시작(백엔드 생성) 때 임베딩 모델을 내려받지 않게 하기 위해서다(#27).
    가져오지 못하면 글자 수 추정으로 센다.
    """
    embeddings = getattr(searcher, "embeddings", None)
    if embeddings is None:
        return _char_estimate
    state = {}

    def count(text: str) -> int:
        if "tokenizer" not in state:
            try:
                state["tokenizer"] = getattr(embeddings, "tokenizer", None)
            except Exception:
                state["tokenizer"] = None
        tokenizer = state["tokenizer"]
        if tokenizer is None:
            return _char_estimate(text)
        try:
            return len(tokenizer.encode(text))
        except Exception:
            return _char_estimate(text)

    return count


def fit_context(docs: list[Document], language: str, budget: int, count) -> tuple[list[Document], int]:
    """상한 안에 들어가는 근거만 순위 순으로 남긴다. 근거 본문을 잘라 쓰지는 않는다."""
    kept, used = [], 0
    for doc in docs:
        cost = count(format_evidence([doc], language))
        if kept and used + cost > budget:
            continue
        if not kept and cost > budget:
            continue  # 한 건도 들어가지 않으면 근거 없음으로 처리한다
        kept.append(doc)
        used += cost
    return kept, len(docs) - len(kept)


def fit_history(history: list, budget: int, count) -> tuple[list, int]:
    """최근 대화부터 예산 안에 남긴다(#50). 가장 최근 한 건도 넘치면 그 한 건을 잘라 남긴다.

    반환: (남긴 메시지, 사용한 토큰 추정). 오래된 메시지부터 버리며 중간을 건너뛰지 않는다.
    """
    kept, used = [], 0
    for message in reversed(history):
        text = str(message.content)
        cost = count(text)
        if used + cost <= budget:
            kept.append(message)
            used += cost
            continue
        if not kept and budget > 0 and text:
            keep = max(1, int(len(text) * budget / cost))
            while keep > 1 and count(text[:keep]) > budget:
                keep = int(keep * 0.9)
            cut = text[:keep]
            if count(cut) <= budget:
                kept.append(type(message)(cut))
                used += count(cut)
        break
    kept.reverse()
    return kept, used


_CONTINUATION = re.compile(r"^(?:그\s*조건\s*(?:에서는|이라면)|in\s+that\s+case\b)", re.I)


def preserve_terms(question: str, query: str, previous_question: str = "") -> str:
    """검색기가 인식하는 조 번호와 사용자 조건을 재작성 뒤에도 유지한다(#78)."""
    lexical_query = query[:MAX_LEXICAL_QUERY_CHARS]
    articles = set(query_articles(lexical_query))
    extra = [article for article in query_articles(question) if article not in articles]
    asked = detect_conditions([previous_question]) | detect_conditions([question])
    kept = detect_conditions([lexical_query])
    for key, values in asked.items():
        for value in values:
            if value not in kept.get(key, []):
                extra.append(f"{value}학년도 입학" if key == "admission_year" else value)
    if not extra:
        return query[:MAX_QUESTION_CHARS]
    terms = " ".join(extra)
    if len(query) + len(terms) + 1 <= MAX_LEXICAL_QUERY_CHARS:
        return f"{query} {terms}".strip()
    return f"{terms} {query}"[:MAX_QUESTION_CHARS]


class ChainTimeout(RuntimeError):
    """한 질의에 허용된 시간을 넘겼다."""


class DeadlineReached(ChainTimeout):
    """요청 마감이 가까워 모델 호출을 새로 시작하지 않았다(#51)."""


def _error_chain(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def is_timeout_error(exc) -> bool:
    """provider·HTTP 라이브러리의 시간 초과 예외도 시간 초과로 본다(httpx·groq·google-genai는 TimeoutError가 아니다)."""
    return any(isinstance(item, (TimeoutError, ChainTimeout)) or "timeout" in type(item).__name__.lower()
               for item in _error_chain(exc))


def _status_code(exc) -> int | None:
    for item in _error_chain(exc):
        for attribute in ("status_code", "code"):
            value = getattr(item, attribute, None)
            if isinstance(value, int) and 100 <= value < 600:
                return value
    return None


def _error_code(exc) -> str:
    """provider 오류 본문의 코드·종류(예: rate_limit_exceeded). 메시지 본문은 읽지 않는다."""
    for item in _error_chain(exc):
        body = getattr(item, "body", None)
        if not isinstance(body, dict):
            body = getattr(item, "details", None) if isinstance(getattr(item, "details", None), dict) else None
        if isinstance(body, dict):
            error = body.get("error", body)
            if isinstance(error, dict):
                for key in ("code", "type", "status"):
                    value = error.get(key)
                    if isinstance(value, str) and value:
                        return value[:60]
        status = getattr(item, "status", None)
        if isinstance(status, str) and status:
            return status[:60]
    return ""


def failed_generation(exc, limit: int = 300) -> str:
    """Groq가 출력 해석 실패 때 돌려주는 모델 원출력(failed_generation) 앞부분. 진단용으로만 화면에 보인다."""
    for item in _error_chain(exc):
        body = getattr(item, "body", None)
        if isinstance(body, dict):
            error = body.get("error", body)
            value = error.get("failed_generation") if isinstance(error, dict) else None
            if isinstance(value, str):
                return " ".join(value.split())[:limit]
    return ""


def provider_detail(exc) -> str:
    """사용자에게 보여 줄 provider 오류 요약: HTTP 상태와 오류 코드. 키·원문이 섞일 수 있는 메시지는 쓰지 않는다."""
    status, code = _status_code(exc), _error_code(exc)
    parts = [f"HTTP {status}" if status else "", code]
    return ", ".join(part for part in parts if part) or type(exc).__name__


def is_rate_limited(exc) -> bool:
    """무료 한도 초과인지 본다. 키·모델 설정 오류나 일반 provider 오류와 구분해 알린다(#76).

    429 외에, 한 요청이 분당 토큰 한도를 넘으면 Groq처럼 413과 rate_limit_exceeded로 답하는 provider도 있다.
    """
    status = _status_code(exc)
    if status == 429 or (status == 413 and "rate_limit" in _error_code(exc)):
        return True
    return any(name in type(item).__name__.lower() for item in _error_chain(exc)
               for name in ("ratelimit", "resourceexhausted"))


def new_usage() -> dict:
    """한 요청의 모델 호출 기록. 무료 한도는 질문 수가 아니라 재작성·재시도를 포함한 호출·토큰 기준이다."""
    return {"calls": 0, "retries": 0, "input_tokens": 0, "output_tokens": 0}


def is_generation_failure(exc) -> bool:
    """provider가 모델 출력을 해석하지 못한 400(Groq output_parse_failed 등). 키·모델 설정 오류와 다르다."""
    return _status_code(exc) == 400 and _error_code(exc) in GENERATION_FAILURE_CODES


def is_retryable_error(exc) -> bool:
    """429·5xx·연결 실패·생성 결과 해석 실패만 다시 시도한다. 시간 초과는 남은 시간을 이미 다 썼으므로 다시 시도하지 않는다."""
    if is_timeout_error(exc):
        return False
    if is_generation_failure(exc):
        return True
    status = _status_code(exc)
    if status is not None:
        return status in RETRYABLE_STATUS
    return any("connect" in type(item).__name__.lower() for item in _error_chain(exc))


def provider_retry_after(exc) -> float | None:
    for item in _error_chain(exc):
        headers = getattr(getattr(item, "response", None), "headers", None)
        try:
            value = headers.get("retry-after") if headers is not None else None
            if value is not None:
                seconds = float(value)
                if math.isfinite(seconds) and seconds >= 0:
                    return seconds
        except (TypeError, ValueError, AttributeError):
            continue
    return None


def invoke_within(llm, messages, remaining, *, sleep=time.sleep, attempts: int = MODEL_ATTEMPTS,
                  usage: dict | None = None, budget=None) -> str:
    """요청 마감 안에서 모델을 호출하고 응답 문자열을 돌려준다(#51).

    - 호출·재시도 직전에 남은 시간을 확인하고, MIN_CALL_SECONDS보다 적으면 DeadlineReached를 낸다.
    - 남은 시간을 호출별 timeout으로 넘긴다(provider 자체 재시도는 create_llm에서 끈다).
    - 429·5xx·연결 실패만 남은 시간 안에서 다시 시도한다. 대기(Retry-After 또는 지수 대기)가 마감을 넘기면
      기다리지 않고 원래 오류를 올린다.
    - provider가 출력을 해석하지 못한 400(output_parse_failed 등)도 다시 시도하되, temperature를 바꿔 보낸다.
    - usage가 주어지면 호출·재시도 수와 provider가 알려 준 입력·출력 토큰을 더한다.
    """
    model = llm
    for attempt in range(1, attempts + 1):
        left = remaining()
        if left < MIN_CALL_SECONDS:
            raise DeadlineReached("질의에 허용된 시간을 넘겼습니다.")
        bound = model.bind(timeout=left) if hasattr(model, "bind") else model
        if usage is not None:
            usage["calls"] += 1
        try:
            message = budget.invoke(bound, messages) if budget is not None else bound.invoke(messages)
        except Exception as exc:
            if attempt == attempts or not is_retryable_error(exc):
                raise
            wait = provider_retry_after(exc)  # provider가 알려 준 대기 시간을 지킨다.
            if wait is None:
                wait = min(MAX_BACKOFF_SECONDS, 0.5 * 2 ** (attempt - 1))
            if remaining() - wait < MIN_CALL_SECONDS:
                raise
            if usage is not None:
                usage["retries"] += 1
            if is_generation_failure(exc) and hasattr(llm, "bind"):
                model = llm.bind(temperature=GENERATION_RETRY_TEMPERATURE)
            (budget.sleep if budget is not None else sleep)(wait)
            continue
        if usage is not None:
            metadata = getattr(message, "usage_metadata", None) or {}
            usage["input_tokens"] += int(metadata.get("input_tokens") or 0)
            usage["output_tokens"] += int(metadata.get("output_tokens") or 0)
        return message_text(message.content)
    raise AssertionError("unreachable")


class RegulationChain:
    """질문 → (이력 반영 검색 질문) → 검색 → 근거 기반 한·영 답변."""

    def __init__(self, llm, searcher, *, k: int = 6, history_limit: int = 12,
                 max_context_tokens: int = MAX_CONTEXT_TOKENS, max_total_seconds: float = MAX_TOTAL_SECONDS,
                 token_counter=None, clock=time.monotonic, sleep=time.sleep, prompt_version: str | None = None,
                 max_request_tokens: int = MAX_REQUEST_TOKENS, output_reserve: int = OUTPUT_RESERVE_TOKENS):
        self.llm, self.searcher, self.k, self.history_limit = llm, searcher, k, history_limit
        self.max_request_tokens, self.output_reserve = max_request_tokens, output_reserve
        # 답변 단계가 시스템 지시 뒤에 붙이는 고정 문구(형식 지시 등). CitedAnswerer가 채운다.
        self.extra_system = ""
        self.prompts = prompts.get(prompt_version)
        self.max_context_tokens, self.max_total_seconds = max_context_tokens, max_total_seconds
        self.count_tokens = token_counter or make_token_counter(searcher)
        self.clock, self.sleep = clock, sleep
        self._condense_prompt = ChatPromptTemplate.from_messages(
            [("system", self.prompts["condense"]), MessagesPlaceholder("history"), ("human", "{question}")])
        self._answer_prompt = ChatPromptTemplate.from_messages([
            ("system", "{system}\n\n[근거 / Evidence]\n{evidence}"),
            MessagesPlaceholder("history"), ("human", "{question}")])
        self.chain = (
            RunnablePassthrough.assign(search_query=RunnableLambda(self._search_query))
            | RunnablePassthrough.assign(docs=RunnableLambda(self._retrieve))
            | RunnablePassthrough.assign(evidence=RunnableLambda(
                lambda x: format_evidence(x["docs"], x["language"])))
            | RunnablePassthrough.assign(answer=RunnableLambda(self._generate))
        )

    def _search_query(self, inputs: dict) -> str:
        question, history = inputs["question"], inputs["history"]
        if not history:
            return preserve_terms(question, question)
        messages = self._condense_prompt.format_messages(history=history, question=question)
        rewritten = self.call_model(inputs, messages).strip()
        previous_question = ""
        if _CONTINUATION.match(question):
            previous_question = next((message.content for message in reversed(history)
                                      if isinstance(message, HumanMessage)), "")
        return preserve_terms(question, rewritten or question, previous_question)

    def _retrieve(self, inputs: dict) -> list[Document]:
        # 재작성이 마감을 거의 다 썼으면 검색을 시작하지 않는다(#51). DB 질의 상한도 남은 시간에 맞춘다.
        left = self.remaining_seconds(inputs)
        if left < MIN_CALL_SECONDS:
            raise DeadlineReached("질의에 허용된 시간을 넘겼습니다.")
        budget = inputs.get("query_budget")
        retriever = RegulationRetriever(searcher=self.searcher, include_private=inputs["include_private"],
                                        k=self.k, timeout_ms=max(1, int(left * 1000)),
                                        focus_question=not inputs["history"],
                                        time_left=budget.remaining if budget is not None else None)
        docs = label_documents(retriever.invoke(inputs["search_query"]))
        if budget is not None:
            budget.remaining()
        kept, dropped = fit_context(docs, inputs["language"], inputs["evidence_budget"], self.count_tokens)
        inputs["dropped_for_context"] = dropped
        return kept

    def remaining_seconds(self, inputs: dict) -> float:
        remaining = self.max_total_seconds - (self.clock() - inputs["started_at"])
        budget = inputs.get("query_budget")
        return remaining if budget is None else min(remaining, budget.remaining())

    def call_model(self, inputs: dict, messages: list) -> str:
        """재작성·답변·형식 재시도 등 모든 모델 호출이 같은 요청 마감을 공유한다(#51)."""
        return invoke_within(self.llm, messages, lambda: self.remaining_seconds(inputs), sleep=self.sleep,
                             usage=inputs.setdefault("usage", new_usage()), budget=inputs.get("query_budget"))

    def _generate(self, inputs: dict) -> str:
        return self.call_model(inputs, self._answer_prompt.format_messages(
            system=self.prompts["answer"][inputs["language"]], evidence=inputs["evidence"],
            history=inputs["history"], question=inputs["question"]))

    def _new_state(self, question: str, messages: list[dict] | None, include_private: bool, language: str) -> dict:
        """prepare와 invoke가 공유하는 요청 상태. 시작 시각을 한 번 기록하고 문맥 예산을 나눈다(#49·#50)."""
        if language not in LANGUAGES:
            raise ValueError("language는 ko 또는 en이어야 합니다.")
        if not question.strip():
            raise ValueError("질문이 비어 있습니다.")
        question = question.strip()[:MAX_QUESTION_CHARS]
        budget = self.request_budget(question, language)
        # 이력은 문맥 몫의 HISTORY_SHARE까지만 쓰므로 긴 대화가 근거를 모두 밀어내지 못한다.
        history, history_cost = fit_history(to_messages(messages, self.history_limit),
                                            int(budget["context"] * HISTORY_SHARE), self.count_tokens)
        budget.update(history=history_cost, evidence=max(0, budget["context"] - history_cost))
        return {"question": question, "history": history,
                "include_private": include_private, "language": language, "started_at": self.clock(),
                "dropped_for_context": 0, "evidence_budget": budget["evidence"], "budget": budget,
                "usage": new_usage()}

    def request_budget(self, question: str, language: str) -> dict:
        """요청 하나의 공유 예산(#50). 시스템 지시·질문·출력 여유를 먼저 빼고 남은 만큼만 이력+근거에 준다.

        문맥(이력+근거)은 max_context_tokens를 넘지 않는다. 질문이 길어 남는 몫이 줄면 근거가 줄고,
        0 이하이면 근거 없이 거절된다(무제한 요청을 만들지 않는다).
        """
        system = self.count_tokens(self.prompts["answer"][language] + self.extra_system)
        asked = self.count_tokens(question)
        available = self.max_request_tokens - self.output_reserve - system - asked
        return {"request": self.max_request_tokens, "output_reserve": self.output_reserve, "system": system,
                "question": asked, "context": max(0, min(self.max_context_tokens, available))}

    def prepare(self, question: str, messages: list[dict] | None = None, *, include_private: bool = False,
                language: str = "ko", budget=None) -> dict:
        """답변 생성 전까지(검색 질문 → 검색 → 근거 문자열)만 실행한다."""
        inputs = self._new_state(question, messages, include_private, language)
        if budget is not None:
            inputs["query_budget"] = budget
        inputs["search_query"] = self._search_query(inputs)
        inputs["docs"] = self._retrieve(inputs)
        inputs["evidence"] = format_evidence(inputs["docs"], language)
        return inputs

    def invoke(self, question: str, messages: list[dict] | None = None, *, include_private: bool = False,
               language: str = "ko") -> dict:
        return self.chain.invoke(self._new_state(question, messages, include_private, language))
