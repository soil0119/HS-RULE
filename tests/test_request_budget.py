"""#50 공유 요청 예산, #51 검색까지 같은 요청 마감. 모델·시계는 대역이다."""
import json
import os
import unittest

from hsrule.answering import CitedAnswerer, RagError
from hsrule.chains import (MAX_REQUEST_TOKENS, OUTPUT_RESERVE_TOKENS, RegulationChain, RegulationRetriever,
                           accepts)
from hsrule.conflict import ConflictAnalyzer
from tests.test_answer_flow import reply
from tests.test_chains import StubSearcher, hit, llm
from tests.test_conflict import FOUND, Searcher
from tests.test_langchain_review_fixes import FakeClock, ticking

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
LONG_HISTORY = [{"role": "user" if i % 2 == 0 else "assistant", "content": "가" * 4000} for i in range(12)]


def prompt_chars(messages) -> int:
    return sum(len(str(m.content)) for m in messages)


class RequestBudgetTests(unittest.TestCase):  # #50
    def test_budget_counts_system_question_and_output(self):
        chain = RegulationChain(llm("x"), StubSearcher(), token_counter=len)
        budget = chain._new_state("졸업학점은?", None, False, "ko")["budget"]
        self.assertEqual((budget["request"], budget["output_reserve"]), (MAX_REQUEST_TOKENS, OUTPUT_RESERVE_TOKENS))
        self.assertEqual(budget["system"], len(chain.prompts["answer"]["ko"]))
        self.assertEqual(budget["question"], len("졸업학점은?"))
        self.assertLessEqual(budget["system"] + budget["question"] + budget["output_reserve"] + budget["context"],
                             budget["request"])
        self.assertEqual(budget["history"] + budget["evidence"], budget["context"])

    def test_answer_step_format_instruction_is_in_the_budget(self):
        plain = RegulationChain(llm("x"), StubSearcher(), token_counter=len)
        answering = CitedAnswerer(llm("x"), StubSearcher()).chain
        answering.count_tokens = len
        self.assertGreater(answering.request_budget("질문", "ko")["system"], plain.request_budget("질문", "ko")["system"])

    def test_long_question_shrinks_context_instead_of_overflowing(self):
        chain = RegulationChain(llm("x"), StubSearcher(), token_counter=len, max_request_tokens=5000)
        short = chain.request_budget("짧은 질문", "ko")["context"]
        long = chain.request_budget("가" * 2000, "ko")["context"]
        self.assertEqual(short, chain.max_context_tokens)
        self.assertLess(long, short)
        tiny = RegulationChain(llm("x"), StubSearcher(), token_counter=len, max_request_tokens=1000)
        self.assertEqual(tiny.request_budget("가" * 2000, "ko")["context"], 0)  # 남는 몫이 없으면 0, 음수가 아니다

    def test_every_prompt_sent_stays_inside_the_request_budget(self):
        """긴 이력·긴 질문·긴 근거가 한꺼번에 와도 답변 모델에 보내는 입력은 예산에서 출력 몫을 뺀 만큼 이하다."""
        hits = [hit(i, f"제{i}조", "규정 본문 " * 40) for i in range(1, 13)]
        model = llm("재작성 질문", reply("제1조에 따릅니다.", ["S1"]))
        answerer = CitedAnswerer(model, StubSearcher(hits))
        answerer.chain.count_tokens = len
        result = answerer.answer("가" * 2000, LONG_HISTORY)
        self.assertTrue(result["found"])  # 예산 안에서 근거가 남는다
        self.assertGreater(len([m for m in model.seen[-1][0].content.split("[S") if m]), 1)
        limit = MAX_REQUEST_TOKENS - OUTPUT_RESERVE_TOKENS
        for messages in model.seen:  # 재작성·답변 호출 모두
            self.assertLessEqual(prompt_chars(messages), limit)

    def test_groq_output_is_capped_at_the_reserve(self):
        from hsrule.rag_config import RagSettings, create_llm

        model = create_llm(RagSettings("groq", "test-key", "openai/gpt-oss-120b"))
        self.assertEqual(model.max_tokens, OUTPUT_RESERVE_TOKENS)


class RecordingSearcher(StubSearcher):
    def __init__(self, hits=None, clock=None, step=0.0):
        super().__init__(hits)
        self.timeouts, self.clock, self.step = [], clock, step

    def search(self, query, *, include_private=False, k=None, regulation_ids=None, revision_ids=None,
               timeout_ms=None):
        self.timeouts.append(timeout_ms)
        if self.clock is not None:
            self.clock.now += self.step
        return super().search(query, include_private=include_private, k=k, regulation_ids=regulation_ids,
                              revision_ids=revision_ids)


class SearchDeadlineTests(unittest.TestCase):  # #51
    def test_search_is_not_started_when_the_rewrite_used_the_deadline(self):
        clock = FakeClock()
        searcher = RecordingSearcher()
        model = ticking(clock, 119.5, "재작성", reply("답", ["S1"]))
        answerer = CitedAnswerer(model, searcher)
        answerer.chain.clock = clock
        with self.assertRaises(RagError) as caught:
            answerer.answer("후속 질문", [{"role": "user", "content": "이전 질문"}])
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertEqual(searcher.calls, [])  # 수정 전: 마감 0.5초 전에도 검색을 시작했다
        self.assertEqual(model.starts, [0])

    def test_search_gets_the_remaining_time_as_its_db_limit(self):
        clock = FakeClock()
        searcher = RecordingSearcher()
        model = ticking(clock, 100, "재작성", reply("답", ["S1"]))
        answerer = CitedAnswerer(model, searcher)
        answerer.chain.clock = clock
        answerer.chain.sleep = lambda s: None
        answerer.answer("후속 질문", [{"role": "user", "content": "이전 질문"}])
        self.assertEqual(searcher.timeouts, [20_000])  # 120초 중 100초를 쓴 뒤 남은 20초

    def test_old_searchers_without_the_argument_still_work(self):
        self.assertFalse(accepts(StubSearcher().search, "timeout_ms"))
        self.assertTrue(accepts(RecordingSearcher().search, "timeout_ms"))
        docs = RegulationRetriever(searcher=StubSearcher(), k=3, timeout_ms=10).invoke("조기졸업")
        self.assertEqual(docs[0].metadata["article_id"], "제40조")

    def test_conflict_searches_get_the_document_deadline(self):
        clock = FakeClock()

        class Timed(Searcher):
            timeouts = []

            def search(self, *args, timeout_ms=None, **kwargs):
                self.timeouts.append(timeout_ms)
                clock.now += 50
                return super().search(*args, **kwargs)

        searcher = Timed()
        model = ticking(clock, 0, json.dumps(FOUND, ensure_ascii=False))
        doc = "\n\n".join(f"{i}번째 지침은 5학기에 조기졸업을 허용한다." for i in range(3))
        ConflictAnalyzer(model, searcher, max_total_seconds=300, clock=clock).analyze(doc, "지침.txt")
        self.assertEqual(searcher.timeouts, [300_000, 250_000, 200_000])


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class StatementTimeoutTests(unittest.TestCase):
    def test_db_limit_is_the_smaller_of_remaining_time_and_the_search_cap(self):
        from hsrule.official_repository import OfficialRepository

        repo = OfficialRepository(URL)
        for given, expected in ((None, "5s"), (1234, "1234ms"), (60_000, "5s"), (0, "1ms")):
            with self.subTest(given=given), repo._search_cursor(given) as cursor:
                cursor.execute("SHOW statement_timeout")
                self.assertEqual(cursor.fetchone()["statement_timeout"], expected)


if __name__ == "__main__":
    unittest.main()
