"""구조화 출력·후보 기반 조항 인용·오류 계약 (#28).

모델은 검색된 후보 라벨(S1, S2...)로만 인용할 수 있다. 서버가 후보 메타데이터에서 출처를 만들고,
후보에 없는 인용·근거 없는 답변은 거부한다. 페이지 번호는 만들지 않는다.
"""
import hashlib
import json
import re

from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field, ValidationError

from hsrule.chains import (RegulationChain, is_generation_failure, is_rate_limited, is_timeout_error,
                           provider_retry_after)
from hsrule.conditions import (DEFAULT_QUESTIONS, GROUNDING_NOTICE, attach_questions, check_grounding, clarification,
                               detect_conditions, format_conditions, has_admission_credit_branches)
from hsrule.official_retrieval import query_articles

REFUSAL = {
    "ko": "제공된 공식 규정에서 이 질문에 해당하는 근거를 찾지 못했습니다. 담당 부서에 문의해 주세요.",
    "en": "I could not find a basis for this question in the official regulations provided. Please contact the relevant office.",
}
JSON_INSTRUCTION = (
    '\n\n출력 형식: 아래 JSON 객체 하나만 출력한다(설명·코드블록 금지).\n'
    '{"found": true|false, "answer": "답변", "citations": ["S1"], "followups": ["후속 질문"], '
    '"needs_clarification": false, "clarifying_questions": [], "missing_conditions": []}\n'
    "- found는 [근거]만으로 답할 수 있을 때만 true. false이면 citations는 빈 배열이다.\n"
    "- citations에는 답변에 실제로 사용한 [근거]의 라벨만 넣는다. 없는 라벨을 만들지 않는다.\n"
    "- followups는 최대 3개.\n"
    "- needs_clarification: [근거]의 규정이 입학년도·과정(학부/대학원/학석사연계)·학적 상태·소속 학과·적용 시점에 "
    "따라 달라지는데 질문과 대화 이력, [사용자가 밝힌 조건]에 그 조건이 없을 때만 true. 이때 answer에는 근거로 "
    "확인되는 조건별 규정을 짧게 설명하고, clarifying_questions(최대 2개)로 판단에 필요한 조건만 묻는다. "
    "이름·연락처·학번 전체 같은 개인정보는 묻지 않는다. 이미 밝힌 조건은 다시 묻지 않는다. "
    "조건별 규정을 [근거]로 설명했다면 needs_clarification이 true여도 found는 true이고 citations에 그 라벨을 넣는다.\n"
    "- missing_conditions: admission_year, program, student_status, department, effective_date 중 빠진 조건."
)
CONDITIONS_ALLOWANCE = "\n\n[사용자가 밝힌 조건] 입학년도: 2014, 과정: 학석사연계, 학적 상태: 휴학, 학과: AI·소프트웨어학과"
REPAIR_INSTRUCTION = {
    "ko": "검증 결과: 답변의 수치·조항 {values}는 인용한 [근거]에서 확인되지 않는다. 인용한 근거에 적힌 수치·조항만 "
          "쓰거나(그 조항을 근거로 쓴다면 citations에 그 라벨을 넣는다) 확인되지 않는 내용을 빼고, 같은 JSON 형식으로 "
          "다시 출력하라.",
    "en": "Check result: the figures or articles {values} in your answer are not in the cited [Evidence]. Use only "
          "figures and articles written in the cited evidence (if you rely on an article, put its label in citations) "
          "or remove the unsupported content, and output the same JSON format again.",
}


class RagError(RuntimeError):
    """웹 API 오류 계약: rag_backend_error(502), rag_invalid_response(502).

    `code`는 웹 API가 그대로 쓰는 계약 코드이고, `reason`은 원인을 구분하는 내부 값
    (timeout·provider·json·scope)이다. provider 예외의 본문은 메시지에 담지 않는다.
    원문·비밀값이 섞여 들어갈 수 있기 때문이다.
    """

    def __init__(self, code: str, message: str, reason: str = "", *, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.reason = reason or code
        self.retry_after = retry_after

    @classmethod
    def rate_limited(cls, error):
        return cls("rag_backend_error", "모델 호출 한도를 넘었습니다.", "rate_limit",
                   retry_after=provider_retry_after(error))


class ModelAnswer(BaseModel):
    found: bool
    answer: str = Field(min_length=1, max_length=6000)
    citations: list[str] = Field(default_factory=list)
    followups: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarifying_questions: list[str] = Field(default_factory=list, max_length=10)
    missing_conditions: list[str] = Field(default_factory=list, max_length=10)


def extract_json(text: str) -> dict:
    """모델 출력에서 첫 JSON 객체를 꺼낸다(코드블록·앞뒤 설명을 허용)."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("JSON 객체가 없습니다.")
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("JSON 객체가 아닙니다.")
    return value


def source_of(doc) -> dict:
    """출처를 만든다.

    공식 HTML 규정이므로 조항 ID와 원문 오프셋을 쓰고 페이지는 만들지 않는다(`source_kind`).
    표시용 URL 생성은 웹 API 계약에 맡기고 여기서는 공식 URL만 전달한다.
    `score`는 벡터 검색의 코사인 유사도만 담고, 없으면 None이다(RRF 값을 유사도로 쓰지 않는다).
    """
    meta = doc.metadata
    if meta.get("source_kind") == "pdf":
        # 업로드 PDF(#28): 서버 PDF 출처 계약 {document_id, page_start, page_end, chunk_id, score}.
        # 실제 페이지를 쓰고 URL은 서버가 만든다(여기 url은 로컬 도구 표시용이며 서버가 다시 확인한다).
        document_id = meta["regulation_id"].removeprefix("pdf-")
        return {"label": meta["label"], "chunk_id": meta["chunk_id"], "source_kind": "pdf",
                "document_id": document_id, "page_start": meta["page_start"], "page_end": meta["page_end"],
                "regulation_id": meta["regulation_id"], "revision_id": meta["revision_id"], "title": meta["title"],
                "article_id": meta["article_id"], "url": f"/documents/{document_id}/file#page={meta['page_start']}",
                "score": meta.get("cosine")}
    return {"label": meta["label"], "chunk_id": meta["chunk_id"], "regulation_id": meta["regulation_id"],
            "revision_id": meta["revision_id"], "title": meta["title"], "article_id": meta["article_id"],
            "url": meta["official_url"], "source_kind": "official_html",
            "source_start": meta["source_start"], "source_end": meta["source_end"],
            "source_sha256": hashlib.sha256(doc.page_content.encode("utf-8")).hexdigest(),
            "score": meta.get("cosine")}


def validate(parsed: ModelAnswer, docs, *, include_private: bool = False) -> tuple[list[str], list[str]]:
    """(유효 인용 라벨, 버린 라벨)을 반환한다. 근거를 찾았다는 답은 유효 인용이 있어야 한다."""
    valid = {doc.metadata["label"] for doc in docs}
    kept = [label for label in dict.fromkeys(parsed.citations) if label in valid]
    dropped = [label for label in dict.fromkeys(parsed.citations) if label not in valid]
    if parsed.found and not kept:
        raise RagError("rag_invalid_response", "근거를 찾았다고 했지만 검색 후보에 해당하는 인용이 없습니다.",
                       "citation")
    if not include_private:  # 검색 단계의 권한 필터를 답변 단계에서 한 번 더 확인한다.
        by_label = {doc.metadata["label"]: doc for doc in docs}
        leaked = [label for label in kept if by_label[label].metadata.get("visibility") != "public"]
        if leaked:
            raise RagError("rag_invalid_response", "공개 질의의 출처에 비공개 자료가 섞였습니다.", "scope")
    return kept, dropped


_BARE_ARTICLE = re.compile(
    r"(?:제?\s*\d+\s*조(?:\s*의\s*\d+)?(?:의?\s*(?:내용|본문|원문))?(?:을|를|는|은|가|이)?"
    r"(?:\s*(?:알려\s*(?:줘요?|주세요)|보여\s*주세요|뭐야|무엇인가요))?"
    r"|(?:(?:what does|what is|show me|read|quote)\s+)?(?:article|art\.?)\s*\d+"
    r"(?:\s*-\s*\d+)?(?:\s+say)?)\s*[?.!]*",
    re.IGNORECASE,
)


def ask_which_regulation(query: str, docs, language: str, include_private: bool) -> str | None:
    """A bare article number cannot identify which of the matching official regulations applies."""
    if not _BARE_ARTICLE.fullmatch(query.strip()):
        return None
    article_ids = query_articles(query)
    if len(article_ids) != 1:
        return None
    article = article_ids[0]
    regulations = {
        doc.metadata["regulation_id"] for doc in docs
        if doc.metadata["article_id"] == article and doc.metadata["source_kind"] == "official_html"
        and (include_private or doc.metadata["visibility"] == "public")
    }
    if len(regulations) < 2:
        return None
    if language == "ko":
        return f"어느 규정의 {article}를 찾으시나요? 규정명을 알려 주세요."
    number = article.removeprefix("제").replace("조의", "-").removesuffix("조")
    return f"Which regulation does Article {number} refer to? Please enter its name."


class CitedAnswerer:
    def __init__(self, llm, searcher, *, k: int = 6, history_limit: int = 12, max_parse_attempts: int = 2,
                 prompt_version: str | None = None):
        self.chain = RegulationChain(llm, searcher, k=k, history_limit=history_limit, prompt_version=prompt_version)
        # 형식 지시와 조건 요약도 같은 요청 예산에 든다(#50). 조건 요약은 길어야 수십 토큰이라 여유로 둔다.
        self.chain.extra_system = JSON_INSTRUCTION + CONDITIONS_ALLOWANCE
        self.llm, self.max_parse_attempts = llm, max_parse_attempts

    def answer(self, question: str, messages: list[dict] | None = None, *, include_private: bool = False,
               language: str = "ko", budget=None) -> dict:
        """답변 결과: answer·found·sources·followups와 함께 clarification(추가 질문)·grounding(수치 검사)을 준다.

        웹 API가 아직 구조화 필드를 쓰지 않아도 보이도록, 추가 질문과 근거 미확인 안내는 answer 본문에도 넣는다.
        """
        try:
            state = self.chain.prepare(question, messages, include_private=include_private, language=language,
                                       budget=budget)
        except ValueError:
            raise
        except Exception as exc:
            if is_timeout_error(exc):  # 마감 도달·provider 시간 초과 모두 시간 초과로 구분한다.
                raise RagError("rag_backend_error", "검색 또는 질문 재작성이 시간 안에 끝나지 않았습니다.",
                               "timeout") from exc
            if is_rate_limited(exc):
                raise RagError.rate_limited(exc) from exc
            if is_generation_failure(exc):
                raise RagError("rag_invalid_response", "질문 재작성 모델의 출력 형식 오류가 반복됐습니다.", "json") from exc
            raise RagError("rag_backend_error", "검색 단계에서 오류가 발생했습니다.", "provider") from exc
        docs = state["docs"]
        user_texts = [state["question"], *(message.content for message in reversed(state["history"])
                                          if isinstance(message, HumanMessage))]
        provided = {}
        for text in user_texts:
            for key, values in detect_conditions([text]).items():
                provided.setdefault(key, values)
        interpreted_question = state["search_query"] if state["history"] else state["question"]
        which_regulation = ask_which_regulation(interpreted_question, docs, language, include_private)
        if not docs or which_regulation:
            return {
                "answer": which_regulation or REFUSAL[language], "found": False, "sources": [], "followups": [],
                "reason": "ambiguous_article" if which_regulation else "no_evidence",
                "clarification": {"needed": bool(which_regulation), "questions": [which_regulation] if which_regulation else [],
                                  "missing": [], "dropped_personal_questions": 0},
                "usage": dict(state["usage"]),
                "grounding": {"checked": 0, "unsupported": [], "unsupported_articles": [],
                              "verified": True, "repaired": False},
            }
        state["provided_conditions"] = provided
        parsed, messages_used = self._ask(state)
        kept, dropped = validate(parsed, docs, include_private=include_private)
        partial_answer = not parsed.found and parsed.needs_clarification and bool(kept)
        if partial_answer:
            # 조건 확인과 조문 설명이 함께 나온 답변은 근거 검사를 통과하면 사용할 수 있다.
            parsed = parsed.model_copy(update={"found": True})
        by_label = {doc.metadata["label"]: doc for doc in docs}
        grounding = {"checked": 0, "unsupported": [], "unsupported_articles": [], "verified": True, "repaired": False}
        if parsed.found:
            parsed, kept, dropped, grounding = self._ground(state, parsed, kept, dropped, by_label, user_texts,
                                                            messages_used, include_private)
        if partial_answer and not grounding["verified"]:
            parsed = parsed.model_copy(update={"found": False})
        asked = clarification(parsed.needs_clarification, parsed.clarifying_questions if parsed.found else [],
                              parsed.missing_conditions,
                              provided, language)
        if (parsed.found and not asked["needed"] and "admission_year" not in provided
                and has_admission_credit_branches(interpreted_question, [
                    doc for doc in docs if doc.metadata["source_kind"] == "official_html"
                    and (include_private or doc.metadata["visibility"] == "public")
                ], kept)):
            asked.update(needed=True, missing=["admission_year"], questions=[DEFAULT_QUESTIONS[language]["admission_year"]])
        text = parsed.answer if parsed.found else REFUSAL[language]
        if asked["needed"]:
            text = attach_questions(text, asked["questions"], language)
        if parsed.found and not grounding["verified"]:
            text = text.rstrip() + "\n\n" + GROUNDING_NOTICE[language].format(values=", ".join(grounding["unsupported"]))
        base = {"answer": text, "clarification": asked, "grounding": grounding, "usage": dict(state["usage"])}
        if not parsed.found:
            return dict(base, found=False, sources=[], followups=[])
        return dict(base, found=True, sources=[source_of(by_label[l]) for l in kept], dropped_citations=dropped,
                    followups=[f.strip() for f in parsed.followups if f.strip()][:3])

    def _ground(self, state, parsed, kept, dropped, by_label, user_texts, messages, include_private):
        """답변 수치를 인용 근거와 대조하고, 어긋나면 한 번만 고쳐 쓰게 한다(#78).

        고쳐 쓰기가 실패하거나(시간·provider·형식) 그래도 어긋나면 처음 답변을 쓰고 verified=False로 표시한다.
        """
        def check(answer, labels):
            return check_grounding(answer, [by_label[l].page_content for l in labels], user_texts,
                                   cited_labels=[by_label[l].metadata["article_id"] for l in labels])

        result = dict(check(parsed.answer, kept), repaired=False)
        if result["verified"]:
            return parsed, kept, dropped, result
        repair = messages + [AIMessage(parsed.model_dump_json()), HumanMessage(
            REPAIR_INSTRUCTION[state["language"]].format(values=", ".join(result["unsupported"])))]
        try:
            fixed, _ = self._ask(state, repair)
            fixed_kept, fixed_dropped = validate(fixed, list(by_label.values()), include_private=include_private)
        except RagError:
            return parsed, kept, dropped, result
        if not fixed.found:  # 고쳐 쓰다 근거 없음으로 바뀌면 처음 답변의 미확인 표시를 유지한다.
            return parsed, kept, dropped, result
        fixed_result = dict(check(fixed.answer, fixed_kept), repaired=True)
        if fixed_result["verified"]:
            return fixed, fixed_kept, fixed_dropped, fixed_result
        return parsed, kept, dropped, result

    def _ask(self, state: dict, messages: list | None = None) -> tuple[ModelAnswer, list]:
        if messages is None:
            system = (self.chain.prompts["answer"][state["language"]] + JSON_INSTRUCTION
                      + format_conditions(state.get("provided_conditions", {}), state["language"]))
            messages = self.chain._answer_prompt.format_messages(
                system=system, evidence=state["evidence"], history=state["history"], question=state["question"])
        last_error = None
        for _ in range(self.max_parse_attempts):
            try:
                text = self.chain.call_model(state, messages)
            except Exception as exc:
                if is_timeout_error(exc):
                    raise RagError("rag_backend_error", "답변 모델이 시간 안에 응답하지 않았습니다.", "timeout") from exc
                if is_rate_limited(exc):
                    raise RagError.rate_limited(exc) from exc
                if is_generation_failure(exc):
                    raise RagError("rag_invalid_response", "답변 모델의 출력 형식 오류가 반복됐습니다.", "json") from exc
                # provider 예외 본문에는 원문이나 키가 섞일 수 있으므로 메시지에 담지 않는다.
                raise RagError("rag_backend_error", "답변 모델 호출에 실패했습니다.", "provider") from exc
            try:
                return ModelAnswer.model_validate(extract_json(text)), messages
            except (ValueError, ValidationError) as exc:
                last_error = exc
                messages = messages + [HumanMessage("형식 오류: 지정한 JSON 객체만 다시 출력하라. " + str(exc)[:200])]
        raise RagError("rag_invalid_response", "답변 모델이 올바른 JSON을 반환하지 않았습니다.", "json") from last_error
