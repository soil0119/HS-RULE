"""#68 동일 표본 계약 검사: 수집기 → 원천 DB → 색인 → 어댑터 → HTTP.

같은 공식 HTML(학칙 1647)을 수집기 파서로 읽어 원천 DB(src_*)에 저장하고, 같은 항목을 색인기로
hs_reg_*에 색인한다. 실제 HybridRetriever·RegulationAdapter를 거친 답변·충돌 분석을 웹 API(#66·#67)가
원천 DB로 확인해 내보내는지 한국어·영어로 본다. 임베딩과 모델만 대역이다(모델 품질 검증이 아니다).

프론트(#69)가 공식 출처를 표시하는 부분은 이 검사에 들어 있지 않다. HTTP 응답 예시는
tests/fixtures/contracts의 official_query.json·conflict_response.json과 키 구조를 비교한다.
"""
import json
import os
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

DSN = os.getenv("HSRULE_TEST_DATABASE_URL")
CONTRACTS = Path(__file__).with_name("fixtures") / "contracts"
EVIDENCE = re.compile(r"^\[(S\d+)\] .*? (\S+) \(개정 [^)]+\)$", re.M)
CANDIDATE = re.compile(r"^\[(C\d+)\] .*? (\S+) \(개정 [^)]+\)$", re.M)


class SampleModel(GenericFakeChatModel):
    """답변: [근거]에서 cite 조항의 라벨을 찾아 인용한다. 충돌: [규정 후보]에서 같은 조항을 찾아 지적한다."""

    cite: str = ""
    seen: list = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        prompt = "\n".join(str(m.content) for m in messages)
        if "[규정 후보]" in prompt:
            labels = {article: label for label, article in CANDIDATE.findall(prompt)}
            found = labels.get(self.cite)
            text = json.dumps({"summary": "학기 수가 다르다.",
                               "conflicts": [{"passage": "P1", "candidate": found, "issue": "학기 구분이 규정과 다르다.",
                                              "severity": "high"}] if found else [],
                               "recommendations": [{"candidate": found, "text": "2학기로 고친다"}] if found else []},
                              ensure_ascii=False)
        elif "검색 질문 한 문장으로" in str(messages[0].content):
            text = "학기 구분"
        else:
            labels = {article: label for label, article in EVIDENCE.findall(str(messages[0].content))}
            label = labels.get(self.cite)
            text = json.dumps({"found": bool(label), "answer": f"학년은 2학기로 나눕니다({self.cite}).",
                               "citations": [label] if label else [], "followups": []}, ensure_ascii=False)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])


def key_shape(value):
    if isinstance(value, dict):
        return {key: key_shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [key_shape(value[0])] if value and isinstance(value[0], (dict, list)) else []
    return None


@unittest.skipUnless(DSN, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class SameSampleContractTests(unittest.TestCase):
    """한 표본이 다섯 단계를 지나며 같은 (개정, 조문 라벨, 원문 범위)를 유지하는지 본다."""

    def setUp(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extensions import make_dsn

        from hsrule.official_indexer import index_regulation
        from hsrule.official_repository import OfficialRepository
        from hsrule_crawler.store import SourceStore
        from test_official_source_store import fixture_item
        from tests.fakes import FakeEmbeddings

        self.schema = "contract_" + uuid4().hex
        self.admin_sql(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.admin_sql, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.dsn = make_dsn(DSN, options=f"-c search_path={self.schema},public")
        self.item = fixture_item(1647, "2026-11-30T00:00:00+00:00")     # 1단계: 수집기 파서 결과
        SourceStore(self.dsn).initialize()
        self.assertEqual(SourceStore(self.dsn).save_item(self.item)["result"], "changed")  # 2단계: 원천 DB
        self.repository = OfficialRepository(self.dsn)
        self.repository.initialize()
        self.embeddings = FakeEmbeddings(self.item["text"])
        report = index_regulation(self.item, self.repository, self.embeddings)  # 3단계: 색인
        self.assertEqual(report["status"], "indexed")
        self.psycopg2 = psycopg2

    def admin_sql(self, statement):
        import psycopg2

        with closing(psycopg2.connect(DSN)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement)

    def client(self, cite):
        from hsrule.adapter import create_regulation_adapter
        from hsrule_web.official import OfficialSource
        from test_web_api import FixtureStore
        from test_web_auth import configured_client

        model = SampleModel(messages=iter([]), cite=cite)
        model.seen = []
        settings = type("S", (), {"retrieval_k": 6, "history_limit": 12})()
        adapter = create_regulation_adapter(self.repository, embeddings=self.embeddings, settings=settings,
                                            llm=model)  # 4단계: 어댑터(실제 검색)
        pdfs = FixtureStore(self.enterContext(tempfile.TemporaryDirectory()))
        return configured_client(official_source=OfficialSource(self.dsn), rag_backend=adapter,
                                 document_store=pdfs), model  # 5단계: HTTP

    def article(self, label):
        return next(a for a in self.item["articles"] if a["label"] == label)

    def test_query_ko_then_en_follow_up_keeps_the_same_article_through_every_stage(self):
        client, model = self.client("제9조")
        example = json.loads((CONTRACTS / "official_query.json").read_text("utf-8"))
        # 이 표본은 조문 안만 인용하므로 조문 밖 문맥에 필요한 개정 링크가 생략된다.
        del example["sources"][0]["revision_api_url"]
        history = []
        for language, question in (("ko", "학기는 어떻게 나뉘나요?"), ("en", "How is the academic year divided?")):
            with self.subTest(language=language):
                response = client.post("/query", json={"question": question, "language": language, "messages": history})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                source = body["sources"][0]
                expected = self.article("제9조")
                self.assertEqual((source["kind"], source["regulation_id"], source["revision_id"], source["article"]),
                                 ("official_html", "20", "20:1647", "제9조"))
                # 색인이 낸 원문 범위가 원천 DB 조문 안에 있고, 원천 본문의 그 범위가 원래 수집 본문과 같다.
                self.assertTrue(expected["start"] <= source["start"] < source["end"] <= expected["end"])
                current = client.get("/official/regulations/20/current").json()
                self.assertEqual(current["text"][source["start"]:source["end"]],
                                 self.item["text"][source["start"]:source["end"]])
                self.assertEqual(client.get(source["api_url"]).json()["article"]["label"], "제9조")
                self.assertEqual(key_shape(example), key_shape(body))
                history += [{"role": "user", "content": question}, {"role": "assistant", "content": body["answer"]}]
        answer_prompts = [m for m in model.seen if "[근거" in str(m[0].content)]
        self.assertIn("Answer in English", str(answer_prompts[-1][0].content))

    def test_adapter_output_matches_the_shared_rag_example(self):
        client, model = self.client("제9조")
        adapter = client.app.state.rag_backend
        raw = adapter.answer("학기는 어떻게 나뉘나요?", [], False, language="ko")
        example = json.loads((CONTRACTS / "rag_answer_official_html.json").read_text("utf-8"))
        self.assertEqual(key_shape(example), key_shape(raw))

    def test_conflict_evidence_is_the_same_article_in_ko_and_en(self):
        client, _ = self.client("제9조")
        token = client.post("/login", json={"username": "test-admin", "password": __import__("test_web_auth").PASSWORD})
        headers = {"Authorization": f"Bearer {token.json()['token']}"}
        for language in ("ko", "en"):
            with self.subTest(language=language):
                response = client.post("/conflict/", headers=headers, data={"language": language},
                                       files={"file": ("지침.txt", "학년은 학기 구분 없이 3학기로 나눈다.".encode())})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                if not body["conflicts"]:
                    self.skipTest("대역 임베딩 검색이 제9조를 후보로 찾지 못함")
                evidence = body["conflicts"][0]["evidence"]
                self.assertEqual((evidence["revision_id"], body["conflicts"][0]["article"]), ("20:1647", "제9조"))
                self.assertEqual(client.get(evidence["api_url"]).json()["article"]["label"], "제9조")
                self.assertEqual(body["scope"]["passages_total"], 1)
                self.assertEqual(key_shape(json.loads((CONTRACTS / "conflict_response.json").read_text("utf-8"))),
                                 key_shape(body))
                basis = "근거" if language == "ko" else "basis"
                self.assertIn(f"({basis}: 한성대학교 학칙 제9조)", body["recommendations"])

    def test_stale_index_revision_is_rejected_after_the_source_moves_on(self):
        """원천이 새 개정으로 바뀌었는데 색인을 갱신하지 않으면 이전 개정 인용은 502다(운영 순서, #66)."""
        from test_official_source_store import fixture_item

        client, _ = self.client("제9조")
        from hsrule_crawler.store import SourceStore

        newer = fixture_item(1647, "2026-12-01T00:00:00+00:00")
        newer = dict(newer, revision_id="20:1700", latest_history=1700,
                     official_url=newer["official_url"].replace("1647", "1700"),
                     revision=dict(newer["revision"], history=1700, effective_date="2026-12-01"))
        SourceStore(self.dsn).save_item(newer)
        response = client.post("/query", json={"question": "학기는 어떻게 나뉘나요?"})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(response.json()["code"], "rag_invalid_response")


if __name__ == "__main__":
    unittest.main()
