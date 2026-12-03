"""#49 수락 조건: 실제 RegulationAdapter 경로에서 첫 질문 → 후속 질문 2회 이상, ko/en 이력.

실제 DB 색인·검색(HybridRetriever + OfficialRepository)을 거친다. 임베딩과 모델만 대역이다.
대역 모델은 프롬프트의 [근거]에서 원하는 조항의 라벨을 찾아 인용하므로, 라벨 순서가 바뀌어도
검색이 그 조항을 실제로 찾아왔는지가 결과를 좌우한다. 실제 모델 답변 품질 검증이 아니다.
"""
import json
import os
import re
import unittest
from pathlib import Path

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from hsrule.adapter import RegulationAdapter, create_regulation_adapter
from hsrule.chains import CONDENSE_SYSTEM
from hsrule.official_indexer import index_regulation
from hsrule.official_repository import OfficialRepository
from tests.fakes import FakeEmbeddings

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
TEXT = (Path(__file__).with_name("fixtures") / "hansung_rules_excerpt.txt").read_text(encoding="utf-8")
REGULATION = {"regulation_id": "20", "revision_id": "20:1623", "title": "한성대학교 학칙",
              "official_url": "https://rule.hansung.ac.kr/lmxsrv/law/lawFullContent.do?SEQ=20&SEQ_HISTORY=1623",
              "text": TEXT}
LABEL = re.compile(r"^\[(S\d+)\] .*? (\S+) \(개정 [^)]+\)$", re.M)


def is_retry(messages):
    """수치 검사 뒤 고쳐 쓰기·형식 오류 재요청인지 본다(answering.REPAIR_INSTRUCTION, 형식 오류 안내)."""
    return str(messages[-1].content).startswith(("검증 결과", "Check result", "형식 오류"))


class ScriptedRagModel(GenericFakeChatModel):
    """차례마다 (재작성 문장 | None, 인용할 조항 목록, 답변 문장)을 받아 동작하는 대역.

    - 시스템 지시가 질문 재작성(CONDENSE_SYSTEM)이면 재작성 문장을 돌려준다.
    - 답변 지시이면 [근거]에서 원하는 조항의 라벨을 찾아 JSON으로 인용한다. 못 찾으면 found=false.
    """

    turns: list = []
    seen: list = []
    current: dict = {}

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        system = str(messages[0].content)
        if system.startswith(CONDENSE_SYSTEM):
            text = self.turns[0]["rewrite"]
        else:
            if is_retry(messages) and self.current:
                turn = self.current  # 수치 검사 뒤 고쳐 쓰기 요청: 같은 차례를 다시 답한다
            else:
                turn = self.current = self.turns.pop(0)
            labels = {article: label for label, article in LABEL.findall(system)}
            cited = [labels[a] for a in turn["cite"] if a in labels]
            text = json.dumps({"found": bool(cited), "answer": turn["answer"] if cited else "근거를 찾지 못했습니다.",
                               "citations": cited, "followups": []}, ensure_ascii=False)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])


def model(*turns):
    fake = ScriptedRagModel(messages=iter([]))
    fake.turns, fake.seen, fake.current = list(turns), [], {}
    return fake


def is_answer_call(messages):
    return not str(messages[0].content).startswith(CONDENSE_SYSTEM) and not is_retry(messages)


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class AdapterFollowUpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = OfficialRepository(URL)
        cls.repo.initialize()
        cls.repo.rebuild()
        cls.embeddings = FakeEmbeddings(TEXT)
        index_regulation(REGULATION, cls.repo, cls.embeddings)

    def adapter(self, fake):
        settings = type("S", (), {"retrieval_k": 6, "history_limit": 12})()
        return create_regulation_adapter(self.repo, embeddings=self.embeddings, settings=settings, llm=fake)

    def assert_contract(self, result):
        self.assertEqual(set(result), {"answer", "sources", "found", "followups"})
        for source in result["sources"]:
            self.assertEqual(source["source_kind"], "official_html")
            self.assertEqual((source["regulation_id"], source["revision_id"]), ("20", "20:1623"))
            # 서버(#66)는 개정·조문 라벨·문자 범위로 원천을 확인한다. 범위가 원문 안에 있어야 한다.
            self.assertTrue(0 <= source["source_start"] < source["source_end"] <= len(TEXT))

    def ask(self, adapter, history, question, language):
        result = adapter.answer(question, list(history), False, language=language)
        self.assert_contract(result)
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": result["answer"]}]
        return result

    def test_korean_first_question_then_two_follow_ups_then_english(self):
        fake = model(
            {"rewrite": None, "cite": ["제34조"], "answer": "졸업에 필요한 학점은 130학점 이상입니다(제34조)."},
            {"rewrite": "2015학년도 이전 입학생의 졸업에 필요한 학점 경과조치",
             "cite": ["부칙(2016.2.3공포)제2조"], "answer": "2015학년도 이전 입학생은 140학점 이상입니다(부칙 제2조)."},
            {"rewrite": "조기졸업 요건 평점평균", "cite": ["제40조"],
             "answer": "조기졸업은 7학기 이수와 평점평균 4.0 이상이 필요합니다(제40조)."},
            {"rewrite": "학석사연계과정생 조기졸업 인정 요건", "cite": ["제40조"],
             "answer": "For students in the combined bachelor's-master's program, Article 40 (제40조) "
                       "requires 6 or more graduate credits."},
        )
        adapter, history = self.adapter(fake), []
        first = self.ask(adapter, history, "졸업에 필요한 학점은 몇 학점인가요?", "ko")
        second = self.ask(adapter, history, "그럼 2015학년도에 입학했으면요?", "ko")
        third = self.ask(adapter, history, "조기졸업은요?", "ko")
        fourth = self.ask(adapter, history, "What about students in the combined bachelor's-master's program?", "en")

        self.assertEqual([r["found"] for r in (first, second, third, fourth)], [True] * 4)
        self.assertEqual(first["sources"][0]["article_id"], "제34조")
        self.assertEqual(second["sources"][0]["article_id"], "부칙(2016.2.3공포)제2조")
        self.assertEqual(third["sources"][0]["article_id"], "제40조")
        self.assertEqual(fourth["sources"][0]["article_id"], "제40조")

        condense = [m for m in fake.seen if str(m[0].content).startswith(CONDENSE_SYSTEM)]
        answers = [m for m in fake.seen if is_answer_call(m)]
        self.assertEqual((len(condense), len(answers)), (3, 4))  # 첫 질문은 재작성하지 않는다
        # 후속 질문마다 그때까지의 이력이 재작성과 답변에 함께 들어간다.
        for index, prompt in enumerate(condense, 1):
            turns = [str(m.content) for m in prompt[1:-1]]
            self.assertEqual(len(turns), 2 * index)
            self.assertEqual(turns[0], "졸업에 필요한 학점은 몇 학점인가요?")
        self.assertIn("2015학년도", str(condense[0][-1].content))
        # 영어 후속 질문: 한국어 이력을 받아 한국어 검색 질문으로 바꾸고, 답변 지시는 영어다.
        self.assertIn("조기졸업은요?", [str(m.content) for m in condense[2][1:-1]])
        self.assertIn("Answer in English", str(answers[3][0].content))
        self.assertIn("한국어로 답한다", str(answers[2][0].content))

    def test_english_first_question_then_korean_follow_ups(self):
        fake = model(
            {"rewrite": None, "cite": ["제40조"],
             "answer": "Early graduation requires 7 semesters and a GPA of 4.0 or higher (제40조)."},
            {"rewrite": "학석사연계과정생 조기졸업 인정 요건", "cite": ["제40조"],
             "answer": "학석사연계과정생은 대학원 과목 6학점 이상 등이 필요합니다(제40조)."},
            {"rewrite": "졸업에 필요한 학점", "cite": ["제34조"], "answer": "졸업학점은 130학점 이상입니다(제34조)."},
        )
        adapter, history = self.adapter(fake), []
        first = self.ask(adapter, history, "What are the requirements for early graduation (Article 40)?", "en")
        second = self.ask(adapter, history, "학석사연계과정생도 같은가요?", "ko")
        third = self.ask(adapter, history, "졸업학점은 몇 학점이에요?", "ko")
        self.assertEqual([r["sources"][0]["article_id"] for r in (first, second, third)], ["제40조", "제40조", "제34조"])
        condense = [m for m in fake.seen if str(m[0].content).startswith(CONDENSE_SYSTEM)]
        self.assertEqual(len(condense), 2)
        self.assertIn("Article 40", str(condense[0][1].content))  # 영어 이력이 다음 재작성에 그대로 전달된다

    def test_article_number_in_english_follow_up_reaches_search_even_if_rewrite_drops_it(self):
        fake = model(
            {"rewrite": None, "cite": ["제34조"], "answer": "130학점 이상입니다(제34조)."},
            {"rewrite": "해당 조항의 내용", "cite": ["제40조"], "answer": "Article 40 (제40조) requires a GPA of 4.0."},
        )
        adapter, history = self.adapter(fake), []
        self.ask(adapter, history, "졸업학점은?", "ko")
        result = self.ask(adapter, history, "And what does Article 40 say?", "en")
        self.assertTrue(result["found"])
        self.assertEqual(result["sources"][0]["article_id"], "제40조")

    def test_follow_up_without_matching_evidence_is_refused(self):
        fake = model({"rewrite": None, "cite": ["제34조"], "answer": "130학점 이상입니다(제34조)."},
                     {"rewrite": "기숙사 식당 메뉴 가격", "cite": [], "answer": "-"},
                     {"rewrite": "졸업에 필요한 학점", "cite": ["제34조"], "answer": "130학점 이상입니다(제34조)."})
        adapter, history = self.adapter(fake), []
        self.ask(adapter, history, "졸업학점은?", "ko")
        refused = self.ask(adapter, history, "기숙사 식당 메뉴 가격은?", "ko")
        self.assertEqual((refused["found"], refused["sources"]), (False, []))
        # 검색 후보가 없으면 답변 모델을 부르지 않고 거절한다(재작성 호출만 있었다).
        self.assertEqual(sum(1 for m in fake.seen if is_answer_call(m)), 1)
        fake.turns.pop(0)
        again = self.ask(adapter, history, "다시 졸업학점 얘기로 돌아가면요?", "ko")  # 거절 뒤에도 대화가 이어진다
        self.assertEqual(again["sources"][0]["article_id"], "제34조")


if __name__ == "__main__":
    unittest.main()
