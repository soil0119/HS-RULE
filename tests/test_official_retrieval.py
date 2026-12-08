import os
import unittest
from pathlib import Path
from unittest.mock import patch

from hsrule.chains import RegulationRetriever
from hsrule.official_indexer import index_regulation
from hsrule.official_repository import OfficialRepository
from hsrule.official_retrieval import (MAX_CANDIDATES, MAX_K, HybridRetriever, _academic_topic, _named_regulation,
                                       fuse, query_articles, query_terms)
from tests.fakes import FakeEmbeddings

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
TEXT = (Path(__file__).with_name("fixtures") / "hansung_rules_excerpt.txt").read_text(encoding="utf-8")
NEW = TEXT.replace("조기졸업을 할 수 있다. (2022.1.27.) 단,", "조기졸업을 할 수 있다. 개정됨 단,")


def reg(reg_id="20", rev="20:1", text=TEXT, visibility="public"):
    return {"regulation_id": reg_id, "revision_id": rev, "title": "한성대학교 학칙", "visibility": visibility,
            "official_url": f"https://rule.example/{reg_id}", "text": text}


class QueryParsingTests(unittest.TestCase):
    def test_academic_topics_match_requests_with_distinct_official_evidence(self):
        cases = {
            "과목 점수를 평점으로 어떻게 환산하나요?": ("제32조", ""),
            "평점이 3.5가 되려면 과목 점수가 몇 점이어야 해요?": ("제32조", ""),
            "B＋ 성적은 점수로 몇 점부터인가요?": ("제32조", ""),
            "What grade points does an A⁺ earn?": ("제32조", ""),
            "C++ 시험 성적은 어디에 입력하나요?": None,
            "A+ 성적이면 교환학생 자격이 되나요?": None,
            "교환 학생의 A+ 성적은 몇 점인가요?": None,
            "계약학과 학생의 A+ 성적은 몇 점인가요?": None,
            "학·석사 연계과정 학생의 B+ 성적은 몇 점인가요?": None,
            "석사과정 A+ 성적은 몇 점인가요?": None,
            "What is the A+ score for a combined bachelor's-master's program?": None,
            "What is the A+ score for a transfer student?": None,
            "졸업에 필요한 학점은 몇 학점인가요? A+ 받은 교양도 포함되나요?": ("제34조", "경과조치"),
            "미래 플러스 대학에서 A+ 성적은 몇 점인가요?": None,
            "What score earns an A+ at Mirae Plus College?": None,
            "입학정원은 어떤 별표를 참고하나요?": ("제3조", ""),
            "How many semesters are required for early graduation?": ("제40조", ""),
            "What are the early graduation rules for graduate students?": None,
            "조기 졸업할 때 계절학기 수강 횟수에 제한이 있나요?": ("제40조", ""),
            "일반 학부생의 조기졸업 평점 기준은 무엇인가요?": ("제40조", ""),
            "학석사연계과정생의 조기졸업 평점 기준은 무엇인가요?": None,
            "대학원생의 조기졸업 요건은 무엇인가요?": None,
            "2014학번인데 졸업하려면 몇 학점이 필요한가요?": ("제34조", "경과조치"),
            "한 학기에 최대 몇 학점까지 들을 수 있어요?": ("제33조", "경과조치"),
            "졸업학점 130학점 규정은 언제부터 시행됐나요?": ("제34조", "시행일"),
            "대학원 장학금 평점이 몇 점인가요?": None,
            "What GPA do I need as an exchange student?": None,
            "학생생활관의 별표는 무엇인가요?": None,
        }
        for question, expectation in cases.items():
            with self.subTest(question=question):
                self.assertEqual(_academic_topic(question), expectation)

    def test_named_article_accepts_verified_body_headings_for_their_current_revision(self):
        rows = [
            {"regulation_id": "253", "revision_id": "253:1045",
             "title": "산학협력단 부설 연구원 설립 및 운영에 관한 규정"},
            {"regulation_id": "288", "revision_id": "288:963",
             "title": "한성대학교 특화산업 기업협업센터 규정"},
        ]
        for question, expected in (
            ("한성대학교 산학협력단 부설 연구기관 설립 및 운영에 관한 규정 제5조", "253"),
            ("한성대학교 특화산업 기업협업센터(ICC) 규정 제2조", "288"),
        ):
            with self.subTest(question=question):
                self.assertEqual(_named_regulation(question, rows), expected)
                self.assertIsNone(_named_regulation(question, [r | {"revision_id": "unknown"} for r in rows]))
                title = question.rsplit(" ", 1)[0]
                if expected == "253":
                    title = title.removeprefix("한성대학교 ")
                colliding_name = {"regulation_id": "999", "revision_id": "999:1", "title": title}
                self.assertIsNone(_named_regulation(question, rows + [colliding_name]))

    def test_articles_and_terms(self):
        self.assertEqual(query_articles("제 32 조와 제3조의2, 40조는?"), ["제32조", "제3조의2", "제40조"])
        self.assertEqual(query_articles("제34조의 2014학번 기준과 제3조의 2에 따른 절차"), ["제34조", "제3조의2"])
        self.assertEqual(query_articles("휴학은 어떻게 하나요"), [])
        self.assertIn("조기졸업", query_terms("조기졸업은 어떻게 신청하나요?"))
        self.assertNotIn("어떻게", query_terms("조기졸업은 어떻게 신청하나요?"))
        self.assertIn("A+", query_terms("A+ 학점 기준"))
        self.assertIn("A⁺", query_terms("A⁺ 학점 기준"))
        self.assertNotIn("은", query_terms("학점은"))

    def test_fuse_prefers_items_found_by_several_retrievers(self):
        a, b, c = ({"id": x, "score": 1.0} for x in "abc")
        fused = fuse([("keyword", 1.0, [a, b]), ("vector", 1.0, [c, b])])
        self.assertEqual(fused[0]["id"], "b")
        self.assertEqual(sorted(fused[0]["found_by"]), ["keyword", "vector"])

    def test_fuse_keeps_score_kinds_and_never_invents_a_similarity(self):
        exact = {"id": "x", "score": None, "score_kind": "exact"}
        lexical = {"id": "x", "score": 3.5, "score_kind": "lexical"}
        vector = {"id": "x", "score": 0.81, "score_kind": "cosine"}
        entry = fuse([("article", 3.0, [exact]), ("keyword", 1.0, [lexical]), ("vector", 1.0, [vector])])[0]
        self.assertEqual(entry["scores"]["article"], {"kind": "exact", "value": None})
        self.assertEqual(entry["scores"]["keyword"], {"kind": "lexical", "value": 3.5})
        self.assertEqual(entry["cosine"], 0.81)
        self.assertNotEqual(entry["fused_score"], 1.0)  # RRF 점수는 유사도가 아니다
        only_exact = fuse([("article", 3.0, [exact])])[0]
        self.assertIsNone(only_exact["cosine"])


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = OfficialRepository(URL)
        cls.repo.initialize()
        with cls.repo.cursor() as cursor:
            cursor.execute("TRUNCATE hs_reg_revisions CASCADE")
        cls.emb = FakeEmbeddings(TEXT)
        index_regulation(reg(), cls.repo, cls.emb)
        index_regulation(reg("99", "99:1", "내부 인사 규정\n제 1 조 (비공개)\n비공개 인사 기준을 정한다.\n",
                             visibility="private"), cls.repo, cls.emb)
        cls.retriever = HybridRetriever(cls.repo, cls.emb, k=5)

    def ids(self, hits):
        return [h["article_id"] for h in hits]

    def test_exact_article_comes_first(self):
        hits = self.retriever.search("제32조 성적분류는?")
        self.assertEqual(hits[0]["article_id"], "제32조")
        self.assertIn("article", hits[0]["found_by"])
        self.assertEqual(hits[0]["official_url"], "https://rule.example/20")
        self.assertEqual(hits[0]["revision_id"], "20:1")

    def test_named_article_finds_the_right_regulation_before_candidate_limit(self):
        other = reg("10", "10:1", "제 32 조 (직원 근무)\n직원 근무 성적분류 기준을 둔다.\n")
        other["title"] = "한성대학교 직원복무규정"
        index_regulation(other, self.repo, self.emb)
        self.addCleanup(self.repo.delete_revision, "10:1")
        retriever = HybridRetriever(self.repo, self.emb, k=1, candidates=1, expand_references=False)

        cases = (
            ("「한성대학교 학칙」 제32조에 따르면 성적분류는?", "20"),
            ("한성대 학칙의 제32조는?", "20"),
            ("What does Article 32 of the Hansung University Academic Regulations say?", "20"),
            ("한성대학교 직원복무규정 제32조는?", "10"),
            ("제32조는?", "10"),
        )
        for question, expected_id in cases:
            with self.subTest(question=question):
                hit, = retriever.search(question)
                self.assertEqual((hit["regulation_id"], hit["article_id"]), (expected_id, "제32조"))
        hits = retriever.search(cases[0][0], regulation_ids=["10"])
        self.assertEqual([hit["regulation_id"] for hit in hits], ["10"])

    def test_keyword_finds_synonym_free_term(self):
        hits = self.retriever.search("조기졸업 신청은 언제까지 해야 하나요")
        self.assertIn("제40조", self.ids(hits)[:3])

    def test_cross_reference_expansion(self):
        hits = self.retriever.search("제3조 입학정원")
        self.assertEqual(hits[0]["article_id"], "제3조")
        retriever = HybridRetriever(self.repo, self.emb, k=2)
        hits = retriever.search("조기졸업 학석사연계과정 요건")
        self.assertTrue(any(h["found_by"] == ["reference"] for h in hits) or "제40조" in self.ids(hits))

    def test_requirement_search_keeps_the_next_numbered_items_from_the_same_article(self):
        body = TEXT.replace(
            "2. 대학원 제1학기 등록을 필한 자",
            "2. 대학원 제1학기를 등록하고 대학원에서 요구하는 공통 연구 과목의 이수 기준을 충족하며 "
            "이수한 학점과 등록 내역을 담당 부서에 제출하고 최종 확인을 받은 자",
        )
        revision = reg("650", "650:1", text=body)
        index_regulation(revision, self.repo, self.emb)
        self.addCleanup(self.repo.delete_revision, revision["revision_id"])
        chunks = self.repo.article_candidates(["제40조"], regulation_ids=["650"])
        anchor = next(row for row in chunks if "\n1. 대학원 과목" in row["content"])
        self.assertNotIn("연구활동계획서", anchor["content"])
        retriever = HybridRetriever(self.repo, self.emb, k=1, expand_references=False)
        answer_retriever = RegulationRetriever(searcher=retriever, regulation_ids=["650"])
        with patch.object(self.repo, "keyword_candidates", return_value=[anchor]), \
                patch.object(self.repo, "vector_candidates", return_value=[]):
            query = "학석사연계과정생 조기졸업 인정 요건"
            results = answer_retriever.invoke(query)
            english = answer_retriever.invoke("What do students in the combined program need to graduate early?")
            specific = answer_retriever.invoke("학석사연계과정생 조기졸업 요건 중 평점은 몇 점인가요?")
            ordinary = retriever.search(query, regulation_ids=["650"])
        self.assertEqual([row["id"] for row in ordinary], [anchor["id"]])
        self.assertEqual([doc.metadata["chunk_id"] for doc in specific], [anchor["id"]])
        self.assertEqual([doc.metadata["article_id"] for doc in results], ["제40조", "제40조"])
        self.assertEqual(results[1].metadata["revision_id"], anchor["revision_id"])
        self.assertIn("연구활동계획서 2회", results[1].page_content)
        self.assertEqual(english[1].metadata["chunk_id"], results[1].metadata["chunk_id"])

    def test_private_and_deleted_are_filtered(self):
        self.assertNotIn("99", {h["regulation_id"] for h in self.retriever.search("비공개 인사 기준")})
        with_private = self.retriever.search("비공개 인사 기준", include_private=True)
        self.assertEqual(with_private[0]["regulation_id"], "99")
        self.assertNotIn("제17조", self.ids(self.retriever.search("제17조 입학생 등록 및 구비서류")))
        deleted = self.repo.article_candidates(["제17조"], include_deleted=True)
        self.assertTrue(deleted and deleted[0]["deleted"])

    def test_revision_filter_current_vs_explicit(self):
        index_regulation(reg(rev="20:2", text=NEW), self.repo, self.emb)
        try:
            current = self.retriever.search("제40조 조기졸업")
            self.assertEqual({h["revision_id"] for h in current}, {"20:2"})
            old = self.retriever.search("제40조 조기졸업", revision_ids=["20:1"])
            self.assertEqual({h["revision_id"] for h in old}, {"20:1"})
            self.assertTrue(all(h["is_current"] is False for h in old))
        finally:
            self.repo.delete_revision("20:2")
            index_regulation(reg(), self.repo, self.emb, force=True)

    def test_empty_query_and_limit(self):
        self.assertEqual(self.retriever.search("   "), [])
        self.assertLessEqual(len(self.retriever.search("학점", k=3)), 3 + 3)

    def test_limits_are_capped_and_reported(self):
        retriever = HybridRetriever(self.repo, self.emb, k=99, candidates=999)
        self.assertEqual(retriever.k, MAX_K)
        self.assertEqual(retriever.candidates, MAX_CANDIDATES)
        self.assertEqual(retriever.limits["search_timeout_ms"], self.repo.SEARCH_TIMEOUT_MS)
        core = [h for h in retriever.search("학점", k=99) if h["found_by"] != ["reference"]]
        self.assertLessEqual(len(core), MAX_K)
        long_query = "조기졸업 " * 2000
        self.assertTrue(retriever.search(long_query))  # 길이 상한에서 잘리고도 동작한다

    def test_weak_vector_only_candidates_count_as_no_evidence(self):
        strict = HybridRetriever(self.repo, self.emb, k=5, min_cosine=0.99)
        hits = strict.search("학생식당 운영 시간과 메뉴 가격")
        self.assertEqual([h for h in hits if h["found_by"] == ["vector"]], [])
        loose = HybridRetriever(self.repo, self.emb, k=5, min_cosine=0.0)
        self.assertTrue(loose.search("학생식당 운영 시간과 메뉴 가격"))
        exact = strict.search("제40조")
        self.assertTrue(exact)  # 조항 일치는 유사도 기준을 적용하지 않는다

    def test_short_query_and_wrong_regulation_name(self):
        self.assertTrue(any(h["article_id"] == "제40조" for h in self.retriever.search("조기졸업")))
        wrong_name = self.retriever.search("한성대 학사규정 조기졸업 요건")
        self.assertIn("제40조", [h["article_id"] for h in wrong_name])
        grades = self.retriever.search("성적처리지침에서 A+ 기준이 뭔가요?")
        self.assertIn("제32조", [h["article_id"] for h in grades])

    def test_mixing_two_revisions_of_one_regulation_is_rejected(self):
        index_regulation(reg(rev="20:2", text=NEW), self.repo, self.emb)
        try:
            with self.assertRaises(ValueError):
                self.retriever.search("조기졸업", revision_ids=["20:1", "20:2"])
        finally:
            self.repo.delete_revision("20:2")
            index_regulation(reg(), self.repo, self.emb, force=True)

    def test_retriever_vector_query_uses_the_partial_index(self):
        with self.repo.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute(f"""
                EXPLAIN SELECT {self.repo._CANDIDATE}, 1 - (c.embedding <=> %s::vector) AS score
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                WHERE c.searchable AND c.visibility = 'public' AND NOT c.deleted
                ORDER BY c.embedding <=> %s::vector LIMIT 20
            """, (str([1.0] + [0.0] * 383), str([1.0] + [0.0] * 383)))
            plan = "\n".join(row["QUERY PLAN"] for row in cursor.fetchall())
        self.assertIn("hs_reg_chunks_embedding", plan)


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class TopicRetrievalTests(unittest.TestCase):
    def test_single_topic_answers_use_the_applicable_official_article(self):
        repo = OfficialRepository(URL)
        repo.initialize()
        embeddings = FakeEmbeddings(TEXT)
        records = (
            ("112", "수강신청에 관한 세칙", "제9조", "재수강 과목의 수강신청", "재수강은 3학점 이내, 성적은 C+ 이하이다."),
            ("117", "교환학생제 시행세칙", "제3조", "지원자격", "교환학생 지원자격은 평점평균 2.5 이상이다."),
            ("166", "장학금규정", "제20조", "장학금의 반환", "자퇴하면 별표 2에 따라 장학금을 반환한다."),
            ("104", "학사운영규정", "제24조", "부정행위자의 처리", "시험 부정행위를 보고한다."),
            ("104", "학사운영규정", "제44조", "학사경고자 관리", "학사경고를 받으면 상담을 받는다."),
        )
        for reg_id, title, article, heading, body in records[:3]:
            record = reg(reg_id, f"{reg_id}:1", f"{article} ({heading})\n{body}\n")
            index_regulation(record | {"title": title}, repo, embeddings)
            self.addCleanup(repo.delete_revision, record["revision_id"])
        affairs = reg("104", "104:1", "제14장 학사관리\n" + "\n".join(
            f"{article} ({heading})\n{body}" for _, _, article, heading, body in records[3:]))
        index_regulation(affairs | {"title": "학사운영규정"}, repo, embeddings)
        self.addCleanup(repo.delete_revision, "104:1")
        specialized = reg("171", "171:1", "제20조 (장학금의 반환)\n자퇴 시 국가고시합격자 장학금 전액을 반환한다.")
        index_regulation(specialized | {"title": "국가고시합격자 장학금 지급에 관한 시행세칙"}, repo, embeddings)
        self.addCleanup(repo.delete_revision, "171:1")

        answer_retriever = RegulationRetriever(searcher=HybridRetriever(repo, embeddings))
        cases = (
            ("재수강은 몇 학점까지, 어떤 성적일 때 할 수 있나요?", "112", "제9조"),
            ("What GPA do I need to apply for the exchange student program?", "117", "제3조"),
            ("장학금을 받고 자퇴하면 장학금을 돌려줘야 하나요?", "166", "제20조"),
            ("시험 중 부정행위를 하면 어떻게 처리되나요?", "104", "제24조"),
            ("학사경고를 받으면 학교에서 어떤 상담과 관리를 하나요?", "104", "제44조"),
        )
        for question, regulation_id, article_id in cases:
            with self.subTest(question=question):
                self.assertEqual({(d.metadata["regulation_id"], d.metadata["article_id"])
                                  for d in answer_retriever.invoke(question)}, {(regulation_id, article_id)})
        specialized_docs = answer_retriever.invoke("국가고시합격자 장학금 지급에 관한 시행세칙 제20조 반환 절차는?")
        self.assertEqual({d.metadata["regulation_id"] for d in specialized_docs}, {"171"})
        for question in (
            "국가고시합격자 장학금을 받고 자퇴하면 돌려줘야 하나요?",
            "재수강 학점과 교환학생 지원 평점을 각각 알려 주세요.",
        ):
            with self.subTest(question=question):
                self.assertNotIn("question_topic", {method for d in answer_retriever.invoke(question)
                                                    for method in d.metadata["found_by"]})

if __name__ == "__main__":
    unittest.main()
