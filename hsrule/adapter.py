"""웹 API가 주입하는 RagBackend 어댑터 (#10). hsrule_web.contracts.RagBackend 계약을 따른다."""
from dataclasses import replace

from hsrule.answering import CitedAnswerer
from hsrule.conflict import ConflictAnalyzer


ANSWER_KEYS = ("answer", "sources", "found", "followups")


class RegulationAdapter:
    def __init__(self, llm, searcher, *, k: int = 6, history_limit: int = 12, prompt_version: str | None = None, settings=None):
        self._answerer = CitedAnswerer(llm, searcher, k=k, history_limit=history_limit, prompt_version=prompt_version)
        self._conflicts = ConflictAnalyzer(llm, searcher)
        self._searcher, self._k, self._history_limit = searcher, k, history_limit
        self._settings = settings

    def with_tuning(self, *, retrieval_k: int, min_cosine: float, temperature: float | None):
        """Reuse the prewarmed embedding model and build a new adapter for later requests."""
        from hsrule.rag_config import RagConfigError

        if self._settings is None:
            raise RagConfigError("런타임 설정을 지원해야 합니다.")
        settings = replace(self._settings, retrieval_k=retrieval_k, min_cosine=min_cosine,
                           temperature=temperature if temperature is not None else 0.0)
        return create_regulation_adapter(self._searcher.repository, self._searcher.embeddings, settings=settings)

    def answer_details(self, question, messages, include_private=False, *, language="ko", budget=None) -> dict:
        """웹 API와 같은 경로의 전체 결과. 로컬 시연·평가가 쓴다(#49·#76).

        answer()는 이 결과에서 계약 키만 고른다. 추가 질문·수치 검사·호출 수 같은 진단 값은
        웹 응답 계약에 없으므로 여기서만 본다.
        """
        return self._answerer.answer(question, messages, include_private=include_private, language=language,
                                     budget=budget)

    def answer(self, question, messages, include_private=False, *, language="ko", budget=None) -> dict:
        result = self.answer_details(question, messages, include_private, language=language, budget=budget)
        return {key: result[key] for key in ANSWER_KEYS}

    def describe(self) -> dict:
        """기록용 설정 요약: 검색·문맥·시간 상한. 키·비밀값은 담지 않는다."""
        from hsrule.chains import HISTORY_SHARE, MAX_CONTEXT_TOKENS, MAX_TOTAL_SECONDS

        limits = dict(getattr(self._searcher, "limits", {}) or {})
        weights = getattr(self._searcher, "weights", None)
        return {"k": self._k, "history_limit": self._history_limit, "retriever": limits,
                "prompt_version": self._answerer.chain.prompts["version"],
                "weights": dict(weights) if isinstance(weights, dict) else None,
                "max_context_tokens": MAX_CONTEXT_TOKENS, "history_share": HISTORY_SHARE,
                "max_total_seconds": MAX_TOTAL_SECONDS}

    def search_official_for_evaluation(self, question: str) -> list[tuple[str, str]]:
        hits = self._searcher.search(question, k=self._k, official_only=True, timeout_ms=2000)
        return [(hit["regulation_id"], hit["article_id"]) for hit in hits]

    def analyze_conflict(self, text, filename, include_private=True, *, language="ko", deadline=None) -> dict:
        result = self._conflicts.analyze(text, filename, include_private=include_private, language=language,
                                         deadline=deadline)
        payload = {key: result[key] for key in ("summary", "conflicts", "scope")}
        # 웹 API의 ConflictResult.recommendations는 문자열이다(최대 10,000자).
        # 근거 조항을 괄호로 함께 적고, 구조화된 원본은 recommendation_details에 둔다.
        label = "근거" if language == "ko" else "basis"
        payload["recommendations"] = "\n".join(
            f"- {item['text']} ({label}: {item['regulation']} {item['article']})"
            for item in result["recommendations"])[:10_000]
        payload["recommendation_details"] = result["recommendations"]
        return payload


def create_regulation_adapter(repository, embeddings=None, settings=None, llm=None) -> RegulationAdapter:
    """설정(LLM_PROVIDER·GEMINI_MODEL·GROQ_MODEL 등)과 저장소로 어댑터를 만든다. 테스트에서는 llm·embeddings를 주입한다."""
    from hsrule.embeddings import LocalEmbeddings
    from hsrule.official_retrieval import HybridRetriever, MIN_COSINE
    from hsrule.rag_config import RagSettings, create_llm

    settings = settings or RagSettings.from_env()
    embeddings = embeddings or LocalEmbeddings()
    retriever = HybridRetriever(repository, embeddings, k=settings.retrieval_k,
                                min_cosine=getattr(settings, "min_cosine", MIN_COSINE))
    return RegulationAdapter(llm or create_llm(settings), retriever,
                             k=settings.retrieval_k, history_limit=settings.history_limit,
                             prompt_version=getattr(settings, "prompt_version", None),
                             settings=settings if llm is None else None)


def create_backend_from_env(database_url: str | None = None, env=None, *, settings=None) -> RegulationAdapter:
    """웹 앱(create_app)에 넣을 RAG 백엔드를 환경 설정으로 만든다(#27, 앱 주입은 #20).

    LLM_PROVIDER·GROQ_*/GEMINI_*·RAG_RETRIEVAL_K·RAG_PROMPT_VERSION과 DATABASE_URL을 읽는다. 설정이 빠지면
    RagConfigError를 낸다(앱은 이때 RAG 없이 시작해 /query가 503을 낸다). 임베딩 모델은 기본적으로 첫 질문 때
    불러온다. HSRULE_PREWARM_EMBEDDINGS=1이면 준비된 모델을 앱 시작 중에 불러와 실행한다.
    """
    import os

    from hsrule.embeddings import LocalEmbeddings
    from hsrule.official_repository import OfficialRepository
    from hsrule.rag_config import RagConfigError, RagSettings

    values = os.environ if env is None else env
    settings = settings or RagSettings.from_env(values)
    url = (database_url or values.get("DATABASE_URL", "")).strip()
    if not url:
        raise RagConfigError("DATABASE_URL이 설정되지 않았습니다.")
    embeddings = LocalEmbeddings()
    backend = create_regulation_adapter(OfficialRepository(url, require_stored_pdfs=True),
                                        embeddings=embeddings, settings=settings)
    if values.get("HSRULE_PREWARM_EMBEDDINGS") == "1":
        embeddings.embed_query("규정 임베딩 준비")
    return backend
