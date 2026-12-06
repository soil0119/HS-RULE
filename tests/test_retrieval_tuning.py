"""검색 튜닝 실험(#77): 영어 조 번호, 개정 부칙 연결, 임베딩 지시어, 비교 실험 도구와 판정 규칙.

임베딩은 대역이다. 대역 결과는 실험 도구가 도는지 확인할 뿐 튜닝 판정 근거가 아니다.
"""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hsrule.official_retrieval import HybridRetriever, amendment_dates, query_articles

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
TEXT = (Path(__file__).with_name("fixtures") / "hansung_rules_excerpt.txt").read_text(encoding="utf-8")
REGULATION = {"regulation_id": "20", "revision_id": "20:1623", "title": "한성대학교 학칙",
              "official_url": "https://rule.example/20", "text": TEXT}


class QueryParsingTests(unittest.TestCase):
    def test_english_article_numbers_become_article_ids(self):
        self.assertEqual(query_articles("What does Article 34 say?"), ["제34조"])
        self.assertEqual(query_articles("Art. 3-2 and article 40"), ["제3조의2", "제40조"])
        self.assertEqual(query_articles("제32조와 Article 40"), ["제32조", "제40조"])
        self.assertEqual(query_articles("Article about graduation"), [])  # 숫자가 없으면 조 번호가 아니다

    def test_amendment_notes_are_normalized_to_addendum_dates(self):
        self.assertEqual(amendment_dates("130학점 이상으로 한다. (2016. 2. 3)"), ["2016.2.3"])
        self.assertEqual(amendment_dates("(2015.12.10) ② 삭제 (2017.2.20.)"), ["2015.12.10", "2017.2.20"])
        self.assertEqual(amendment_dates("2016년 3월 1일부터"), [])


class EmbeddingPrefixTests(unittest.TestCase):
    def test_e5_gets_query_and_passage_prefixes_and_minilm_does_not(self):
        from hsrule.embeddings import LocalEmbeddings

        class Model:
            def __init__(self):
                self.seen = []

            def encode(self, texts, **kwargs):
                import numpy

                self.seen.extend(texts)
                return numpy.ones((len(texts), 384))

        for name, query, passage in (("intfloat/multilingual-e5-small", "query: ", "passage: "),
                                     ("paraphrase-multilingual-MiniLM-L12-v2", "", "")):
            with self.subTest(model=name):
                embeddings = LocalEmbeddings(name)
                embeddings.__dict__["_model"] = model = Model()
                embeddings.embed_query("졸업학점")
                embeddings.embed_documents(["제34조 본문"])
                self.assertEqual(model.seen, [query + "졸업학점", passage + "제34조 본문"])


class JudgeTests(unittest.TestCase):
    def metrics(self, r1=0.5, r5=0.8, mrr=0.6, false=0.0, p95=0.05, deleted=()):
        return {"metrics": {"recall": {"@1": r1, "@3": r5, "@5": r5}, "mrr": mrr, "false_match_rate": false,
                            "latency": {"p95": p95}, "deleted_regressions": list(deleted)}}

    def test_rules(self):
        from scripts.tune_retrieval import judge

        base = self.metrics()
        self.assertEqual(judge(base, self.metrics(mrr=0.7))["verdict"], "improved")
        self.assertEqual(judge(base, self.metrics(mrr=0.605))["verdict"], "no_change")
        self.assertEqual(judge(base, self.metrics(mrr=0.9, r5=0.7))["verdict"], "regressed")  # R@5 하락은 개선을 덮는다
        self.assertEqual(judge(base, self.metrics(mrr=0.9, false=0.5))["verdict"], "regressed")
        self.assertEqual(judge(base, self.metrics(mrr=0.9, deleted=["deleted-17"]))["verdict"], "regressed")
        self.assertEqual(judge(base, self.metrics(mrr=0.9, p95=0.6))["verdict"], "regressed")
        self.assertEqual(judge(base, self.metrics(mrr=0.9, p95=0.07))["verdict"], "improved")  # 상한 0.5초 안

    def test_follow_up_cases_use_only_the_recorded_search_query(self):
        from scripts.tune_retrieval import search_query

        self.assertEqual(search_query({"question": "졸업학점"}), "졸업학점")
        self.assertIsNone(search_query({"question": "그럼요?", "history": [{"role": "user", "content": "x"}]}))
        self.assertEqual(search_query({"question": "그럼요?", "history": [{}], "search_query": "재작성"}), "재작성")

    def test_measure_uses_the_retrievers_configured_result_limit(self):
        from scripts.tune_retrieval import measure

        retriever = mock.Mock()
        retriever.search.return_value = [
            {"regulation_id": "20", "article_id": "제9조"},
        ]
        case = {"id": "exact", "type": "exact_article", "question": "제9조",
                "expected_regulation_id": "20", "expected_articles": ["제9조"]}
        self.assertEqual(measure(retriever, [case])["recall"]["@5"], 1)
        retriever.search.assert_called_once_with("제9조")

    def test_query_expansion_records_only_cases_whose_query_changes(self):
        from scripts.tune_retrieval import QUERY_EXPANSIONS, measure

        retriever = mock.Mock()
        retriever.search.return_value = []
        cases = [{"id": "early", "question": "Can I graduate early?"},
                 {"id": "credit", "question": "How many graduation credits do I need?"}]
        result = measure(retriever, cases, query_expansion=QUERY_EXPANSIONS["expand_early_graduation"])
        self.assertEqual([call.args[0] for call in retriever.search.call_args_list],
                         ["Can I graduate early? 조기졸업", "How many graduation credits do I need?"])
        self.assertEqual(result["expanded_cases"], ["early"])

    def test_deleted_article_case_distinguishes_the_regulation(self):
        from scripts.run_rag_eval import case_targets, hit_key

        cases = Path(__file__).parent.parent / "eval/regulation_eval.jsonl"
        case = next(case for case in map(json.loads, cases.read_text(encoding="utf-8").splitlines())
                    if case["id"] == "deleted-17")
        targets = case_targets(case)
        self.assertIn(hit_key(targets, "20", "제17조"), targets["absent"])
        self.assertNotIn(hit_key(targets, "186", "제17조"), targets["absent"])

    def test_real_tuning_rejects_chunk_sizes_beyond_the_embedding_limit_before_rebuilding(self):
        from types import SimpleNamespace

        from scripts import tune_retrieval

        embeddings = SimpleNamespace(tokenizer=SimpleNamespace(model_max_length=128))
        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://unused"}), \
                mock.patch.object(tune_retrieval, "make_embeddings", return_value=embeddings), \
                mock.patch.object(tune_retrieval, "build_index") as build, \
                mock.patch("sys.stderr", new=io.StringIO()) as errors:
            status = tune_retrieval.main(["--chunking", "128:16,192:24", "--env-file", "/nonexistent"])
        self.assertEqual(status, 2)
        self.assertIn("128 토큰", errors.getvalue())
        build.assert_not_called()

    def test_eval_set_follow_ups_have_reference_search_queries(self):
        cases = [json.loads(line) for line in (Path(__file__).parent.parent / "eval/regulation_eval.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(all(case.get("search_query") for case in cases if case.get("history")))


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class TuningDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hsrule.official_indexer import index_regulation
        from hsrule.official_repository import OfficialRepository
        from tests.fakes import FakeEmbeddings

        cls.repo = OfficialRepository(URL)
        cls.repo.initialize()
        cls.repo.rebuild()
        cls.embeddings = FakeEmbeddings(TEXT)
        index_regulation(REGULATION, cls.repo, cls.embeddings)

    def search(self, query, **options):
        return [hit["article_id"] for hit in HybridRetriever(self.repo, self.embeddings, **options).search(query)]

    def test_english_article_query_finds_the_article(self):
        self.assertEqual(self.search("What does Article 34 say?")[0], "제34조")

    def test_amending_addendum_is_linked_only_when_enabled(self):
        question = "학칙 제34조에서 졸업학점을 어떻게 정하나요?"
        self.assertNotIn("부칙(2016.2.3공포)제1조", self.search(question))
        linked = self.search(question, expand_addenda=True)
        self.assertIn("부칙(2016.2.3공포)제1조", linked)  # 제34조의 '(2016. 2. 3)' 주석 → 같은 날 공포된 부칙
        self.assertNotIn("부칙(2025.4.11.공포)제1조", linked)  # 날짜가 다른 부칙은 잇지 않는다

    def test_credit_effective_date_prefers_the_relevant_addendum(self):
        result = self.search("졸업학점 130학점 규정은 언제부터 시행됐나요?", k=2)
        self.assertEqual(result[:2], ["제34조", "부칙(2016.2.3공포)제1조"])

    def test_admission_year_followup_keeps_the_transition_with_the_named_article(self):
        result = self.search("한성대학교 학칙 제34조의 2014학번 졸업학점 기준은?", k=2)
        self.assertEqual(result[:2], ["제34조", "부칙(2016.2.3공포)제2조"])

    def test_addendum_dates_compare_as_numbers(self):
        rows = self.repo.addendum_candidates("20", "20:1623", "2016.2.3")
        self.assertTrue(rows and all(r["article_id"].startswith("부칙(2016.2.3공포)") for r in rows))
        self.assertEqual(self.repo.addendum_candidates("20", "20:1623", "2016.2.30"), [])
        self.assertEqual(self.repo.addendum_candidates("20", "20:1623", "2016.12.3"), [])

    def test_tuning_tool_writes_a_judged_table(self):
        from scripts import tune_retrieval

        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"DATABASE_URL": URL}), \
                mock.patch("sys.stdout", new=io.StringIO()):
            code = tune_retrieval.main(["--embeddings", "standin", "--split", "all", "--out", directory,
                                        "--only", "baseline,addenda_on,min_cosine_0.35", "--env-file", "/nonexistent"])
            self.assertEqual(code, 0)
            result = json.loads(next(Path(directory).glob("*.json")).read_text(encoding="utf-8"))
            table = next(Path(directory).glob("*.md")).read_text(encoding="utf-8")
        names = [e["name"] for e in result["experiments"]]
        self.assertEqual(names, ["baseline", "min_cosine_0.35", "addenda_on"])
        self.assertEqual(result["experiments"][0]["judgement"]["verdict"], "baseline")
        self.assertIn(result["experiments"][2]["judgement"]["verdict"], ("improved", "no_change", "regressed"))
        addenda = result["experiments"][2]["metrics"]["by_type"]["addendum"]
        base = result["experiments"][0]["metrics"]["by_type"]["addendum"]
        self.assertGreaterEqual(addenda["recall"]["@5"], base["recall"]["@5"])
        self.assertIn("| addenda_on |", table)
        self.assertIn("대역 임베딩", result["claim"])
        self.assertTrue(all(e["metrics"]["deleted_regressions"] == [] for e in result["experiments"]))

    def test_chunking_variant_rebuilds_the_index(self):
        from scripts import tune_retrieval

        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"DATABASE_URL": URL}), \
                mock.patch("sys.stdout", new=io.StringIO()):
            tune_retrieval.main(["--embeddings", "standin", "--split", "tune", "--out", directory, "--only",
                                 "baseline", "--chunking", "128:16,64:8", "--env-file", "/nonexistent"])
            result = json.loads(next(Path(directory).glob("*.json")).read_text(encoding="utf-8"))
        first, second = result["experiments"]
        self.assertEqual((first["chunking"]["max_tokens"], second["chunking"]["max_tokens"]), (128, 64))
        self.assertGreater(second["index"]["searchable_chunks"], first["index"]["searchable_chunks"])
        # 실험 뒤 색인을 원래 상태로 되돌려 다른 테스트가 쓸 수 있게 한다.
        from hsrule.official_indexer import index_regulation

        self.repo.rebuild()
        index_regulation(REGULATION, self.repo, self.embeddings)


if __name__ == "__main__":
    unittest.main()
