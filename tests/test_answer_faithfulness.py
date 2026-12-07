"""#78: 프롬프트 버전·되돌리기, 조 번호 근거 검사, 의미 충실도 심사, 언어 일관성, 전후 비교 도구.

모델은 대역이다. 실제 답변 품질은 실제 모델로 run_rag_eval.py를 돌려 compare_eval.py로 비교한다.
"""
import copy
import json
import os
import unittest
from unittest import mock

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from hsrule import prompts
from hsrule.answering import CitedAnswerer
from hsrule.chains import RegulationChain
from hsrule.conditions import articles_in, check_articles, check_grounding
from hsrule.faithfulness import judge_answer, language_matches, summarize
from hsrule.rag_config import RagConfigError, RagSettings
from tests.test_answer_flow import CREDIT_ADDENDUM, CREDIT_MAIN, EARLY, reply
from tests.test_chains import StubSearcher, llm


class PromptVersionTests(unittest.TestCase):
    def test_versions_and_default(self):
        self.assertEqual(prompts.get()["version"], prompts.DEFAULT_VERSION)
        self.assertEqual(prompts.DEFAULT_VERSION, "2026-11-27")  # 실제 비교가 통과하기 전까지 기존 버전
        v1, v2 = prompts.get("2026-11-27"), prompts.get("2026-12-03")
        for language in ("ko", "en"):
            self.assertTrue(v2["answer"][language].startswith(v1["answer"][language]))  # v1 문구는 그대로 둔다
        self.assertIn("다른 규정 이름", v2["answer"]["ko"])
        self.assertIn("proviso", v2["answer"]["en"])
        with self.assertRaises(prompts.PromptVersionError):
            prompts.get("1999-01-01")

    def test_environment_selects_and_validates_the_version(self):
        env = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "k", "GROQ_MODEL": "openai/gpt-oss-120b"}
        self.assertIsNone(RagSettings.from_env(env).prompt_version)
        self.assertEqual(RagSettings.from_env(env | {"RAG_PROMPT_VERSION": "2026-12-03"}).prompt_version, "2026-12-03")
        with self.assertRaises(RagConfigError):
            RagSettings.from_env(env | {"RAG_PROMPT_VERSION": "latest"})

    def test_chain_sends_the_selected_version_and_rollback_restores_the_old_text(self):
        for version, marker, present in (("2026-12-03", "다른 규정 이름", True), ("2026-11-27", "다른 규정 이름", False)):
            with self.subTest(version=version):
                model = llm("제40조에 따라 가능합니다.")
                RegulationChain(model, StubSearcher(), prompt_version=version).invoke("조기졸업?")
                self.assertEqual(marker in str(model.seen[0][0].content), present)

    def test_adapter_reports_the_prompt_version(self):
        from hsrule.adapter import RegulationAdapter

        adapter = RegulationAdapter(llm("x"), StubSearcher(), prompt_version="2026-12-03")
        self.assertEqual(adapter.describe()["prompt_version"], "2026-12-03")
        self.assertEqual(RegulationAdapter(llm("x"), StubSearcher()).describe()["prompt_version"], "2026-11-27")


class ArticleGroundingTests(unittest.TestCase):
    def test_article_mentions_are_normalized(self):
        self.assertEqual(articles_in("제 40 조, 제3조의 2와 Article 34, Article 3-2"), {"제40조", "제3조의2", "제34조"})

    def test_rules(self):
        evidence = ["② 제1항의 규정에도 불구하고 학·석사연계과정생의 조기졸업인정은 학칙 제41조의 요건을 충족해야 한다."]
        cited = ["제40조", "부칙(2016.2.3공포)제2조"]
        self.assertEqual(check_articles("제40조에 따라 가능합니다.", cited, evidence, []), [])
        self.assertEqual(check_articles("부칙 제2조에 따라 140학점입니다.", cited, evidence, []), [])
        self.assertEqual(check_articles("학칙 제41조의 요건도 필요합니다.", cited, evidence, []), [])  # 근거 본문이 가리킴
        self.assertEqual(check_articles("Under Article 40 (제40조) it is allowed.", cited, evidence, []), [])
        self.assertEqual(check_articles("제45조에 따라 가능합니다.", cited, evidence, []), ["제45조"])
        self.assertEqual(check_articles("제45조는 어떤가요?에 답하면", cited, evidence, ["제45조도 알려줘"]), [])

    def test_grounding_reports_wrong_articles_and_old_calls_skip_the_check(self):
        result = check_grounding("제45조에 따라 7학기입니다.", ["7학기만에 이수"], [], cited_labels=["제40조"])
        self.assertEqual((result["verified"], result["unsupported_articles"], result["unsupported"]),
                         (False, ["제45조"], ["제45조"]))
        self.assertTrue(check_grounding("제45조에 따라 7학기입니다.", ["7학기만에 이수"], [])["verified"])

    def test_wrong_article_is_repaired_once(self):
        model = llm(reply("제45조에 따라 7학기에 가능합니다.", ["S1"]), reply("제40조에 따라 7학기에 가능합니다.", ["S1"]))
        result = CitedAnswerer(model, StubSearcher([EARLY])).answer("조기졸업은 몇 학기?")
        self.assertTrue(result["grounding"]["verified"])
        self.assertTrue(result["grounding"]["repaired"])
        self.assertIn("수치·조항 제45조", str(model.seen[-1][-1].content))
        self.assertIn("제40조", result["answer"])

    def test_wrong_article_that_survives_repair_is_flagged_to_the_user(self):
        model = llm(reply("제45조에 따라 7학기에 가능합니다.", ["S1"]), reply("제45조입니다. 7학기입니다.", ["S1"]))
        result = CitedAnswerer(model, StubSearcher([EARLY])).answer("조기졸업은 몇 학기?")
        self.assertFalse(result["grounding"]["verified"])
        self.assertIn("수치·조항(제45조)", result["answer"])


class JudgeModel(GenericFakeChatModel):
    seen: list = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, *args, **kwargs)


def judge_model(*texts):
    model = JudgeModel(messages=iter(AIMessage(t) for t in texts))
    model.seen = []
    return model


class FaithfulnessTests(unittest.TestCase):
    EVIDENCE = [{"label": "S1", "article_id": "제40조", "content": "① 7학기만에 … 평점평균이 4.0이상 … 다만 …"}]

    def test_claims_are_counted_and_exceptions_kept(self):
        verdict = {"claims": [{"claim": "7학기", "support": "supported"}, {"claim": "평점 3.0", "support": "unsupported"},
                              {"claim": "신청 기간", "support": "PARTIAL"}],
                   "omitted_exceptions": ["학석사연계과정생 기준"]}
        model = judge_model("```json\n" + json.dumps(verdict, ensure_ascii=False) + "\n```")
        result = judge_answer(model, "조기졸업?", "7학기, 평점 3.0", self.EVIDENCE)
        self.assertEqual((result["claims"], result["supported"], result["partial"], result["unsupported"]), (3, 1, 1, 1))
        self.assertAlmostEqual(result["support_rate"], 1 / 3)
        self.assertEqual(result["omitted_exceptions"], ["학석사연계과정생 기준"])
        prompt = str(model.seen[0][-1].content)
        self.assertIn("[S1] 제40조", prompt)
        self.assertIn("[Answer]\n7학기, 평점 3.0", prompt)

    def test_judge_failures_are_recorded_not_raised(self):
        self.assertEqual(judge_answer(judge_model("판정할 수 없습니다"), "q", "a", self.EVIDENCE)["error"],
                         "judge_invalid_json")

        class Broken(GenericFakeChatModel):
            def _generate(self, *args, **kwargs):
                raise RuntimeError("secret body")

        result = judge_answer(Broken(messages=iter([])), "q", "a", self.EVIDENCE)
        self.assertEqual(result, {"error": "judge_failed", "detail": "RuntimeError"})  # 예외 본문을 남기지 않는다

    def test_summary(self):
        rows = [{"claims": 2, "supported": 2, "partial": 0, "unsupported": 0, "omitted_exceptions": []},
                {"claims": 2, "supported": 1, "partial": 0, "unsupported": 1, "omitted_exceptions": ["단서"]},
                {"error": "judge_failed"}]
        result = summarize(rows)
        self.assertEqual((result["judged"], result["errors"], result["claims"]), (2, 1, 4))
        self.assertAlmostEqual(result["claim_support_rate"], 0.75)
        self.assertEqual((result["cases_with_unsupported"], result["cases_with_omitted_exceptions"]), (0.5, 0.5))

    def test_language_match(self):
        self.assertTrue(language_matches("Early graduation requires 7 semesters (제40조 조기졸업).", "en"))
        self.assertFalse(language_matches("조기졸업은 7학기에 가능합니다(Article 40).", "en"))
        self.assertTrue(language_matches("조기졸업은 7학기에 가능합니다(Article 40).", "ko"))
        self.assertFalse(language_matches("", "ko"))


class EvaluateAnswersTests(unittest.TestCase):
    def test_judge_runs_only_for_found_answers_and_language_is_checked(self):
        from scripts.run_rag_eval import evaluate_answers

        class Answerer:
            def answer_details(self, question, history=None, *, language="ko"):
                if "주차" in question:
                    return {"answer": "근거를 찾지 못했습니다.", "found": False, "sources": [], "followups": []}
                return {"answer": "Seven semesters (제40조)." if language == "en" else "7학기입니다(제40조).",
                        "found": True, "followups": [],
                        "sources": [{"label": "S1", "article_id": "제40조", "chunk_id": "20:1:3", "revision_id": "20:1",
                                     "url": "https://rule.example/20"}]}

        verdict = json.dumps({"claims": [{"claim": "7학기", "support": "supported"}], "omitted_exceptions": []})
        judge = judge_model(verdict, verdict)
        cases = [{"id": "a", "type": "keyword", "language": "ko", "question": "조기졸업?", "expected_articles": ["제40조"]},
                 {"id": "b", "type": "english", "language": "en", "question": "Early graduation?",
                  "expected_articles": ["제40조"]},
                 {"id": "c", "type": "no_evidence", "language": "ko", "question": "주차 요금?", "expected_found": False}]
        fetched = []
        result = evaluate_answers(cases, Answerer(), [{"revision_id": "20:1"}], judge=judge,
                                  fetch_chunks=lambda ids: fetched.append(ids) or {"20:1:3": "7학기만에 …"})
        rows = {row["id"]: row for row in result["cases"]}
        self.assertEqual(len(judge.seen), 2)  # 근거 없음 사례는 심사하지 않는다
        self.assertEqual(fetched, [["20:1:3"], ["20:1:3"]])
        self.assertIsNone(rows["c"]["faithfulness"])
        self.assertEqual(rows["a"]["faithfulness"]["support_rate"], 1.0)
        self.assertEqual([rows[i]["language_ok"] for i in "abc"], [True, True, True])
        summary = result["summary"]
        self.assertEqual(summary["language_consistency_rate"], 1.0)
        self.assertEqual((summary["faithfulness"]["judged"], summary["faithfulness"]["claim_support_rate"]), (2, 1.0))


def fake_result(prompt="2026-11-27", **summary):
    base = {"citation_match_rate": 0.8, "correct_refusal_rate": 1.0, "unsupported_answer_rate": 0.0,
            "grounding": {"verified_rate": 1.0}, "faithfulness": {"claim_support_rate": 0.9,
                                                                  "cases_with_omitted_exceptions": 0.1},
            "clarification": {"asked_when_needed": 1.0, "unnecessary_rate": 0.0}, "language_consistency_rate": 1.0,
            "latency_seconds": {"p95": 2.0}, "usage": {"calls_per_case": 1.1}, "errors": 0}
    for key, value in summary.items():
        base[key] = value
    return {"run_at": "t", "versions": {"prompt_version": prompt, "git_commit": "abc", "corpus_sha256": "c",
                                        "eval_set_sha256": "e", "eval_split": "tune", "embedding_model": "m",
                                        "llm_provider": "groq", "llm_model": "x", "eval_cases": 2},
            "regressions": {"all_passed": True},
            "answers": {"summary": base, "cases": [
                {"id": "wrong-name", "type": "wrong_regulation_name", "found": False, "citation_match": False,
                 "cited": [], "error": None}]}}


class CompareTests(unittest.TestCase):
    def test_rejects_semantic_language_and_error_regressions_even_with_better_citations(self):
        from scripts.compare_eval import compare

        candidate = fake_result("2026-12-03", citation_match_rate=0.9, language_consistency_rate=0.8, errors=1,
                                faithfulness={"claim_support_rate": 0.8, "cases_with_omitted_exceptions": 0.2})
        report = compare(fake_result(), candidate)
        self.assertIn("**판정: fail**", report)
        for metric in ("주장 지지율(심사)", "예외 누락 사례 비율(심사)", "언어 일관성", "오류 사례 수"):
            self.assertIn(f"{metric} 악화", report)

    def test_rejects_comparison_when_same_cases_did_not_receive_meaningful_judgment(self):
        from scripts.compare_eval import compare

        before, after = fake_result(), fake_result("2026-12-03")
        before["answers"]["cases"][0]["faithfulness"] = {"claims": 2}
        after["answers"]["cases"][0]["faithfulness"] = {"error": "judge_failed"}
        self.assertIn("같은 문항의 의미 심사 결과가 필요", compare(before, after))

    def test_pass_fail_and_case_changes(self):
        from scripts.compare_eval import compare

        before = fake_result()
        after = fake_result("2026-12-03", citation_match_rate=0.9)
        after["answers"]["cases"][0].update(found=True, citation_match=True, cited=["제40조"])
        report = compare(before, after)
        self.assertIn("| 인용 일치율 | 0.800 | 0.900 | +0.100 |", report)
        self.assertIn("**판정: pass**", report)
        self.assertIn("`wrong-name`(wrong_regulation_name): 근거 False→True, 인용 일치 False→True", report)
        worse = fake_result("2026-12-03", correct_refusal_rate=0.5, usage={"calls_per_case": 2.0})
        report = compare(before, worse)
        self.assertIn("**판정: fail**", report)
        self.assertIn("올바른 거절률 악화", report)
        self.assertIn("질문당 호출 수 2.0 > 1.5", report)

    def test_different_conditions_are_not_judged(self):
        from scripts.compare_eval import compare

        other = fake_result("2026-12-03")
        other["versions"]["llm_model"] = "another"
        report = compare(fake_result(), other)
        self.assertIn("경고: 비교 조건이 다릅니다(llm_model)", report)
        self.assertNotIn("판정:", report)


if __name__ == "__main__":
    unittest.main()
