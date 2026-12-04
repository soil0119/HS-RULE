"""#58 실패가 있어도 부분 결과·분모·not_measured 보존, #11 정답 규정·개정·URL 대조, #29 충돌 분석 품질 지표.

실제 평가 실행기(main)를 real 모드로 돌리되 임베딩·모델·설정만 대역으로 바꾼다. 실제 모델 품질 검증이 아니다.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from hsrule.answering import RagError
from hsrule.conflict import ConflictAnalyzer
from scripts import run_rag_eval as ev
from tests.test_conflict import DOC, Searcher
from tests.test_langchain_review_fixes import StatusError

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parent.parent
CORPUS = [{"regulation_id": "20", "revision_id": "20:1623", "official_url": "https://rule.hansung.ac.kr/x?SEQ=20&SEQ_HISTORY=1623"}]


class Answerer:
    def __init__(self, sources):
        self.sources = sources

    def answer_details(self, question, history=None, *, language="ko"):
        return {"answer": "답", "found": True, "sources": self.sources, "followups": []}


def source(**overrides):
    base = {"label": "S1", "chunk_id": "20:1623:3", "regulation_id": "20", "revision_id": "20:1623",
            "article_id": "제34조", "url": CORPUS[0]["official_url"], "source_kind": "official_html"}
    return dict(base, **overrides)


CASE = {"id": "a", "type": "keyword", "language": "ko", "question": "졸업학점", "expected_articles": ["제34조"],
        "expected_regulation_id": "20"}


class ExactMatchTests(unittest.TestCase):  # #11
    def row(self, *sources, case=CASE):
        return ev.evaluate_answers([case], Answerer(list(sources)), CORPUS)["cases"][0]

    def test_regulation_revision_and_url_must_match_exactly(self):
        good = self.row(source())
        self.assertEqual((good["regulation_match"], good["revision_match"], good["url_match"]), (True, True, True))
        self.assertFalse(self.row(source(regulation_id="21"))["regulation_match"])
        self.assertFalse(self.row(source(revision_id="20:1500"))["revision_match"])  # 수정 전: 임의 개정이면 통과
        self.assertFalse(self.row(source(url="https://elsewhere.example/20"))["url_match"])  # 수정 전: http면 통과
        self.assertIsNone(self.row(source(), case=dict(CASE, expected_regulation_id=None))["regulation_match"])

    def test_rates_use_found_answers_only(self):
        summary = ev.evaluate_answers([CASE, dict(CASE, id="b")], Answerer([source(url="https://x/")]), CORPUS)["summary"]
        self.assertEqual((summary["regulation_match_rate"], summary["url_match_rate"]), (1.0, 0.0))

    def test_pdf_and_unknown_regulation_do_not_pass_exact_source_checks(self):
        for wrong in (source(regulation_id="21"), source(regulation_id="pdf:20", source_kind="pdf")):
            with self.subTest(source=wrong):
                row = self.row(wrong)
                self.assertEqual((row["regulation_match"], row["revision_match"], row["url_match"]),
                                 (False, False, False))

    def test_eval_set_names_the_expected_regulation_for_every_answerable_case(self):
        cases = [json.loads(line) for line in (ROOT / "eval/regulation_eval.jsonl").read_text(encoding="utf-8")
                 .splitlines() if line.strip()]
        self.assertTrue(all(case.get("expected_regulation_id") for case in cases if case.get("expected_articles")))


class ConflictQualityTests(unittest.TestCase):  # #29
    def test_quality_metrics_and_denominators(self):
        cases = [{"id": i, "language": lang} for i, lang in (("c1", "ko"), ("c2", "en"), ("ok", "ko"), ("park", "ko"),
                                                              ("bad", "ko"))]
        scope = {"passages_analyzed": 1, "passages_total": 1, "truncated": False}
        results = [
            {"id": "c1", "type": "conflict", "expected": ["제40조"], "flagged": ["제40조"], "summary": "문단 1개 중 1개를 검토했고",
             "scope": scope, "recommendations_with_evidence": True},
            {"id": "c2", "type": "conflict", "expected": ["제40조"], "flagged": [], "summary": "Reviewed 1 of 1 passages",
             "scope": scope, "recommendations_with_evidence": True},
            {"id": "ok", "type": "compliant", "expected": [], "flagged": [], "summary": "충돌 가능성 0건",
             "scope": dict(scope, passages_analyzed=0), "recommendations_with_evidence": True},
            {"id": "park", "type": "unrelated", "expected": [], "flagged": ["제40조"], "summary": "문단 검토",
             "scope": scope, "recommendations_with_evidence": False},
            {"id": "bad", "type": "conflict", "expected": ["제40조"], "error": {"code": "rag_invalid_response"}},
        ]
        quality = ev.conflict_quality(results, cases)
        self.assertEqual((quality["analyzed"], quality["errors"]), (4, 1))
        self.assertEqual(quality["detection_rate"], 0.5)  # 오류 사례는 분모에서 뺀다
        self.assertEqual(quality["false_positive_rate"], 0.5)
        self.assertEqual(quality["summary_language_rate"], 1.0)
        self.assertEqual(quality["complete_scope_rate"], 0.75)
        self.assertEqual(quality["recommendations_with_evidence_rate"], 0.75)
        self.assertEqual(quality["denominators"], {"should_flag": 2, "should_not_flag": 2})

    def test_conflict_set_has_english_and_non_conflict_cases(self):
        cases = [json.loads(line) for line in (ROOT / "eval/conflict_cases.jsonl").read_text(encoding="utf-8")
                 .splitlines() if line.strip()]
        kinds = {(case["type"], case["language"]) for case in cases}
        self.assertTrue({("conflict", "ko"), ("conflict", "en"), ("compliant", "ko"), ("compliant", "en"),
                         ("unrelated", "ko")} <= kinds)
        english = next(case for case in cases if case["id"] == "conflict-early-grad-en")
        self.assertEqual(set(ev.case_targets(english)["expected"]), {"20:제40조", "20:제6조", "104:제30조의2"})

    def test_no_recommendations_do_not_count_as_evidence_matches(self):
        scope = {"passages_analyzed": 2, "passages_total": 2, "passages_without_candidates": 1}
        entry = {"id": "ok", "type": "compliant", "expected": [], "flagged": [], "scope": scope,
                 "recommendations_with_evidence": None, "summary": "충돌 없음"}
        result = ev.conflict_quality([entry], [{"id": "ok", "language": "ko"}])
        self.assertIsNone(result["recommendations_with_evidence_rate"])
        self.assertEqual(result["comparison_coverage"], 0.5)

    def test_rate_limit_is_its_own_reason(self):
        class Limited(GenericFakeChatModel):
            def _generate(self, *args, **kwargs):
                raise StatusError(429)

        analyzer = ConflictAnalyzer(Limited(messages=iter([])), Searcher(), sleep=lambda s: None)
        with self.assertRaises(RagError) as caught:
            analyzer.analyze(DOC, "a.txt")
        self.assertEqual((caught.exception.code, caught.exception.reason), ("rag_backend_error", "rate_limit"))


class Scripted(GenericFakeChatModel):
    """질문에 따라 타임아웃·잘못된 JSON·정상 답변을 낸다. 충돌 분석은 문서에 따라 정상·잘못된 JSON."""

    def _generate(self, messages, *args, **kwargs):
        prompt = "\n".join(str(m.content) for m in messages)
        if "[규정 후보]" in prompt:
            text = "{broken" if "깨진 응답" in prompt else json.dumps(
                {"summary": "s", "conflicts": [], "recommendations": []})
        elif "느린 질문" in prompt:
            raise TimeoutError("느림")
        elif "깨진 질문" in prompt:
            text = "답변입니다(JSON 아님)"
        else:
            label = "S1" if "[S1]" in prompt else None
            text = json.dumps({"found": bool(label), "answer": "130학점 이상입니다(제34조).",
                               "citations": [label] if label else [], "followups": []}, ensure_ascii=False)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class RealModePartialResultTests(unittest.TestCase):  # #58
    def run_main(self, directory, cases, conflicts, extra=()):
        from hsrule.rag_config import RagSettings
        from tests.fakes import FakeEmbeddings

        eval_path, conflict_path = Path(directory) / "eval.jsonl", Path(directory) / "conflicts.jsonl"
        eval_path.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in cases), encoding="utf-8")
        conflict_path.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in conflicts), encoding="utf-8")
        corpus = (ROOT / "tests/fixtures/hansung_rules_excerpt.txt").read_text(encoding="utf-8")
        argv = ["run_rag_eval.py", "--mode", "real", "--out", directory, "--eval", str(eval_path),
                "--conflict-eval", str(conflict_path), "--env-file", "/nonexistent", *extra]
        with mock.patch.dict(os.environ, {"DATABASE_URL": URL}), mock.patch.object(sys, "argv", argv), \
                mock.patch("hsrule.embeddings.LocalEmbeddings", lambda: FakeEmbeddings(corpus)), \
                mock.patch("hsrule.rag_config.RagSettings.from_env",
                           classmethod(lambda cls, env=None: RagSettings("groq", "k", "fake-model"))), \
                mock.patch("hsrule.rag_config.create_llm", lambda settings: Scripted(messages=iter([]))), \
                mock.patch("sys.stdout", new=__import__("io").StringIO()):
            ev.main()
        return json.loads(next(Path(directory).glob("*-real.json")).read_text(encoding="utf-8"))

    CASES = [dict(CASE, id="ok", question="졸업에 필요한 학점은?"),
             dict(CASE, id="slow", question="느린 질문: 졸업학점"),
             dict(CASE, id="broken", question="깨진 질문: 졸업학점"),
             {"id": "none", "type": "no_evidence", "language": "ko", "question": "학생식당 메뉴", "expected_found": False}]
    CONFLICTS = [{"id": "c-ok", "type": "conflict", "language": "ko", "filename": "a.txt",
                  "document": "본 지침은 5학기에 조기졸업을 허용한다.", "expected_articles": ["제40조"]},
                 {"id": "c-broken", "type": "conflict", "language": "ko", "filename": "b.txt",
                  "document": "깨진 응답: 본 지침은 5학기에 조기졸업을 허용한다.", "expected_articles": ["제40조"]}]

    def test_timeouts_and_invalid_json_keep_partial_results_and_denominators(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_main(directory, self.CASES, self.CONFLICTS)
        rows = {row["id"]: row for row in result["answers"]["cases"]}
        self.assertEqual(rows["slow"]["error"], {"code": "rag_backend_error", "reason": "timeout"})
        self.assertEqual(rows["broken"]["error"], {"code": "rag_invalid_response", "reason": "json"})
        self.assertIsNone(rows["ok"]["error"])
        summary = result["answers"]["summary"]
        self.assertEqual((summary["cases"], summary["completed"], summary["errors"]), (4, 2, 2))
        self.assertEqual(summary["denominators"], {"answerable": 3, "answerable_completed": 1,
                                                   "unanswerable": 1, "unanswerable_completed": 1})
        self.assertAlmostEqual(summary["citation_match_rate"], 1 / 3)  # 오류는 실패로 센다(분모 3)
        self.assertEqual(sorted(summary["error_reasons"]), ["rag_backend_error/timeout", "rag_invalid_response/json"])
        conflicts = result["conflicts"]
        self.assertEqual((conflicts["cases"], conflicts["analyzed"], conflicts["errors"]), (2, 1, 1))
        self.assertEqual(conflicts["per_case"][1]["error"]["reason"], "json")
        self.assertEqual(conflicts["quality"]["errors"], 1)
        self.assertNotIn("conflict_quality", result["not_measured"])
        self.assertNotIn("answer_quality", result["not_measured"])
        self.assertTrue(result["regressions"]["all_passed"])
        self.assertEqual(result["versions"]["embedding_version"]["model"], "fake-char-bigram-384")

    def test_conflict_stage_crash_is_recorded_as_not_measured(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(ev, "conflict_evaluation", side_effect=RuntimeError("예상 밖")):
            result = self.run_main(directory, self.CASES[:1], self.CONFLICTS)
        self.assertIn("RuntimeError", result["not_measured"]["conflict_quality"])  # 수정 전: 사유 없이 비어 있었다
        self.assertEqual(result["errors"], [{"stage": "conflicts", "error": "RuntimeError"}])
        self.assertEqual(result["answers"]["summary"]["completed"], 1)  # 답변 결과는 보존된다


if __name__ == "__main__":
    unittest.main()
