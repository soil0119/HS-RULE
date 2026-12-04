"""한국어 키워드·벡터 결합 검색과 권한·개정 필터 (#26)."""
import re

from hsrule.official_chunking import title_catalog
from hsrule.official_repository import normalize_search_text

ARTICLE_QUERY = re.compile(r"제?\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
# 영어 질의의 조 번호(Article 34, Art. 3-2)도 조항 ID로 맞춘다(#77, 실제 평가 english-article-34 실패).
ARTICLE_QUERY_EN = re.compile(r"\bArt(?:icle|\.)?\s*(\d+)(?:\s*-\s*(\d+))?\b", re.I)
# 본칙 조문 끝의 개정 날짜 주석('(2016. 2. 3)', '(2015.12.10)')과 같은 날 공포된 부칙 라벨을 잇는다(#77).
AMENDMENT_NOTE = re.compile(r"[(（]\s*(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*[)）]")
# 성적 표의 A⁺·D⁺ 같은 등급 기호를 한 낱말로 잡는다. 정규화는 저장소가 NFKC로 처리한다.
HANGUL_OR_WORD = re.compile(r"[가-힣A-Za-z0-9]+[+＋⁺]?")
GRADE = re.compile(r"^[A-Za-z][+＋⁺]?$")
# 조사·어미를 어절 끝에서 한 번 떼어 내 키워드 일치율을 높인다(형태소 분석기는 쓰지 않는다).
SUFFIXES = ("에서는", "으로는", "에게는", "입니까", "인가요", "하나요", "할까요", "에서", "으로", "에게", "까지",
            "부터", "라고", "이란", "이며", "하는", "하면", "해요", "은", "는", "이", "가", "을", "를", "의", "에",
            "로", "과", "와", "도", "만", "인", "란", "나요", "요", "죠")
STOPWORDS = {"어떻게", "무엇", "뭐", "언제", "어디", "있나요", "되나요", "알려줘", "알려주세요", "대해", "관련", "규정", "학칙"}
MAX_LEXICAL_QUERY_CHARS = 1024


def query_terms(query: str) -> list[str]:
    terms = []
    for word in HANGUL_OR_WORD.findall(query[:MAX_LEXICAL_QUERY_CHARS]):
        for suffix in SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 2:
                word = word[:-len(suffix)]
                break
        if GRADE.match(word):  # A, A+, F 같은 등급 기호는 한 글자여도 검색에 쓴다.
            terms.append(word)
        elif len(word) >= 2 and word not in STOPWORDS and not word.isdigit():
            terms.append(word)
    return list(dict.fromkeys(terms))[:12]


def query_articles(query: str) -> list[str]:
    """질의 속 조 번호(제32조, 32조, 제3조의2, Article 34, Art. 3-2)를 조항 ID 형식으로 정규화한다."""
    text = query[:MAX_LEXICAL_QUERY_CHARS]
    matches = sorted(list(ARTICLE_QUERY.finditer(text)) + list(ARTICLE_QUERY_EN.finditer(text)), key=lambda m: m.start())
    return list(dict.fromkeys(
        f"제{m.group(1)}조" + (f"의{m.group(2)}" if m.group(2) else "") for m in matches
    ))[:5]


_TITLE_EDGES = " \t\r\n「」『』〈〉《》“”‘’\"'()"
_ENGLISH_TITLE_PREFIX = re.compile(r"\s+(?:of|in|under)\s+(?:the\s+)?")


def _title_at_edge(fragment: str, catalog: dict[str, str], *, before: bool) -> str | None:
    fragment = fragment.strip(_TITLE_EDGES)
    words = list(re.finditer(r"\w+", fragment))
    # 단어 경계에서 가장 긴 제목을 먼저 확인해 '대학원 학칙'을 '학칙'으로 오인하지 않는다.
    boundaries = (fragment[word.start():] for word in words) if before else (
        fragment[:word.end()] for word in reversed(words)
    )
    for phrase in boundaries:
        title = "".join(phrase.strip(_TITLE_EDGES).split())
        if title in catalog:
            return catalog[title]
        if before and title.endswith("의") and title[:-1] in catalog:
            return catalog[title[:-1]]
    return None


def _named_regulation(query: str, revisions: list[dict]) -> str | None:
    names = {normalize_search_text(name): rid for name, rid in title_catalog(revisions).items()}
    main_rules = names.get("한성대학교학칙")
    if main_rules:
        names.setdefault("hansunguniversityacademicregulations", main_rules)
        names.setdefault("academicregulationsofhansunguniversity", main_rules)
    query = normalize_search_text(query[:MAX_LEXICAL_QUERY_CHARS])
    named = set()
    for pattern in (ARTICLE_QUERY, ARTICLE_QUERY_EN):
        for match in pattern.finditer(query):
            before = _title_at_edge(query[max(0, match.start() - 100):match.start()], names, before=True)
            if before:
                named.add(before)
            if pattern is ARTICLE_QUERY_EN:
                right = query[match.end():match.end() + 120]
                prefix = _ENGLISH_TITLE_PREFIX.match(right)
                if prefix and (after := _title_at_edge(right[prefix.end():], names, before=False)):
                    named.add(after)
    return next(iter(named)) if len(named) == 1 else None


def amendment_dates(content: str) -> list[str]:
    """조문 본문의 개정 날짜 주석을 부칙 라벨 날짜 형식(2016.2.3)으로 돌려준다."""
    return list(dict.fromkeys(f"{int(y)}.{int(m)}.{int(d)}" for y, m, d in AMENDMENT_NOTE.findall(content)))


def fuse(rankings: list[tuple[str, float, list[dict]]], rrf_k: int = 60) -> list[dict]:
    """가중 RRF로 여러 검색 결과를 합친다.

    `fused_score`는 순위 기반 RRF 점수이고 유사도가 아니다. 각 검색의 원점수는 종류와 함께
    `scores[이름] = {"kind": ..., "value": ...}`에 남긴다. 조항 완전 일치처럼 유사도가 없는
    검색은 value가 None이며, 고정 상수를 유사도처럼 쓰지 않는다. `cosine`에는 벡터 검색의
    코사인 유사도만 담긴다.
    """
    merged: dict[str, dict] = {}
    for name, weight, rows in rankings:
        for rank, row in enumerate(rows, 1):
            entry = merged.setdefault(row["id"], dict(row, fused_score=0.0, found_by=[], scores={}, cosine=None))
            entry["fused_score"] += weight / (rrf_k + rank)
            entry["found_by"].append(name)
            value = None if row.get("score") is None else float(row["score"])
            entry["scores"][name] = {"kind": row.get("score_kind", name), "value": value}
            if row.get("score_kind") == "cosine":
                entry["cosine"] = value
    return sorted(merged.values(), key=lambda e: (-e["fused_score"], e["id"]))


# 검색 상한과 근거 없음 기준 (#26). 값을 바꾸면 docs/rag-retrieval.md도 함께 고친다.
MAX_K = 12                 # 한 질의가 돌려줄 근거 수 상한
MAX_CANDIDATES = 50        # 각 검색이 가져올 후보 수 상한
MAX_QUERY_CHARS = 2000     # 질의 길이 상한 (웹 API의 질문 한도와 같다)
MIN_COSINE = 0.25          # 벡터 검색만으로 걸린 후보의 최소 코사인 유사도


class HybridRetriever:
    """조항 완전 일치 + 한국어 키워드 + 벡터 후보를 순위 기반(RRF)으로 결합한다.

    상한: k <= MAX_K, 후보 <= MAX_CANDIDATES, 질의 <= MAX_QUERY_CHARS, DB 질의 시간은
    OfficialRepository.SEARCH_TIMEOUT_MS. 근거 없음 기준: 조항 일치나 키워드 일치가 없고
    코사인 유사도가 min_cosine 미만인 후보는 버린다. 모두 버려지면 근거 없음이다.
    """

    def __init__(self, repository, embeddings, *, k: int = 6, candidates: int = 20,
                 weights: dict | None = None, expand_references: bool = True,
                 min_cosine: float = MIN_COSINE, expand_addenda: bool = False):
        self.repository, self.embeddings = repository, embeddings
        self.k, self.candidates = min(k, MAX_K), min(candidates, MAX_CANDIDATES)
        self.expand_references, self.min_cosine = expand_references, min_cosine
        self.expand_addenda = expand_addenda
        self.weights = {"article": 3.0, "keyword": 1.0, "vector": 1.0, **(weights or {})}

    @property
    def limits(self) -> dict:
        return {"k": self.k, "candidates": self.candidates, "max_query_chars": MAX_QUERY_CHARS,
                "min_cosine": self.min_cosine, "search_timeout_ms": self.repository.SEARCH_TIMEOUT_MS,
                "expand_addenda": self.expand_addenda}

    def _supported(self, hit: dict) -> bool:
        if "article" in hit["found_by"] or "keyword" in hit["found_by"]:
            return True
        return hit["cosine"] is not None and hit["cosine"] >= self.min_cosine

    def search(self, query: str, *, include_private: bool = False, regulation_ids=None, revision_ids=None,
               k: int | None = None, timeout_ms: int | None = None, official_only: bool = False,
               time_left=None) -> list[dict]:
        """공개 질의에서는 각 검색 단계 전에 연결과 남은 시간을 다시 확인한다."""
        expansion_scope = {"include_private": include_private, "timeout_ms": timeout_ms}
        if official_only:
            expansion_scope["official_only"] = True
        scope = {**expansion_scope, "regulation_ids": regulation_ids, "revision_ids": revision_ids}
        query = query.strip()[:MAX_QUERY_CHARS]
        if not query:
            return []

        def step_scope(base_scope):
            if time_left is None:
                return base_scope
            seconds = time_left()
            if seconds <= 0:
                raise TimeoutError("검색에 허용된 시간을 넘겼습니다.")
            return {**base_scope, "timeout_ms": max(1, int(seconds * 1000))}

        limit = min(k or self.k, MAX_K)
        rankings = []
        articles = query_articles(query)
        if len(articles) == 1 and regulation_ids is None and revision_ids is None:
            titles = self.repository.searchable_regulation_titles(**step_scope(
                {"include_private": include_private, "timeout_ms": timeout_ms}))
            named = _named_regulation(query, titles)
            if named:
                scope["regulation_ids"] = [named]
        if articles:
            rankings.append(("article", self.weights["article"],
                             self.repository.article_candidates(articles, limit=self.candidates, **step_scope(scope))))
        rankings.append(("keyword", self.weights["keyword"],
                         self.repository.keyword_candidates(query_terms(query), limit=self.candidates,
                                                            **step_scope(scope))))
        if time_left is not None:
            step_scope(scope)  # 임베딩 전에 마감과 연결 확인
        rankings.append(("vector", self.weights["vector"], self.repository.vector_candidates(
            self.embeddings.embed_query(query), limit=self.candidates, **step_scope(scope))))
        hits = [hit for hit in fuse(rankings) if self._supported(hit)][:limit]
        if self.expand_references:
            hits += self._referenced(hits, expansion_scope, limit, step_scope)
        if self.expand_addenda:
            hits += self._amending_addenda(hits, expansion_scope, limit, step_scope)
        return hits

    def _amending_addenda(self, hits: list[dict], scope: dict, k: int, step_scope) -> list[dict]:
        """상위 본칙 조문을 개정한 부칙(시행일·경과조치)을 같은 개정 안에서 덧붙인다(#77 실험, 기본 꺼짐).

        본칙 조문 끝의 '(2016. 2. 3)' 같은 개정 날짜 주석과 '부칙(2016.2.3공포)' 라벨의 날짜가 같으면 그 부칙의
        조를 잇는다. '졸업학점 130학점은 언제부터 시행됐나?'처럼 본칙만 찾고 시행일 부칙을 놓치는 경우를 겨냥한다.
        """
        have, extra = {hit["id"] for hit in hits}, []
        budget = max(2, k // 2)
        for hit in hits[:3]:
            if hit.get("kind", "article") != "article" or hit["article_id"].startswith("부칙"):
                continue
            for date in amendment_dates(hit["content"]):
                rows = self.repository.addendum_candidates(
                    hit["regulation_id"], hit["revision_id"], date, limit=budget, **step_scope(scope))
                for row in rows:
                    if row["id"] not in have and len(extra) < budget:
                        have.add(row["id"])
                        extra.append(dict(row, fused_score=0.0, found_by=["addendum"], cosine=None,
                                          scores={"addendum": {"kind": "exact", "value": None}}))
        return extra

    def _referenced(self, hits: list[dict], scope: dict, k: int, step_scope) -> list[dict]:
        """상위 근거가 인용한 다른 조를 같은 개정 안에서 덧붙인다(교차 참조). 이미 있는 청크는 제외한다."""
        have = {hit["id"] for hit in hits}
        extra = []
        for hit in hits[:3]:
            wanted = [ref for ref in hit["refs"] if ref.startswith("제")]
            if not wanted:
                continue
            for row in self.repository.article_candidates(
                    wanted, limit=2 * len(wanted), regulation_ids=[hit["regulation_id"]],
                    revision_ids=[hit["revision_id"]], **step_scope(scope)):
                if row["id"] not in have and len(extra) < max(2, k // 2):
                    have.add(row["id"])
                    extra.append(dict(row, fused_score=0.0, found_by=["reference"], cosine=None,
                                      scores={"reference": {"kind": "exact", "value": None}}))
        return extra
