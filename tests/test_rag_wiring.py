"""#20 실제 RegulationAdapter 연결: 기본 실행 주입, 오류 구분, 준비 상태, 실제 HTTP 경로 회귀.

실제 경로 테스트는 원천 DB(src_*)와 RAG 색인(hs_reg_*)을 같은 격리 스키마에 만들고, 같은 수집 항목을 저장·색인한다.
검색기(HybridRetriever)·저장소(OfficialRepository)·어댑터·웹 API는 실제 코드이고, 임베딩과 모델만 대역이다.
"""
import io
import json
import logging
import os
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from test_official_source_store import fixture_item, make_item
from test_web_auth import PASSWORD, configured_client

DSN = os.getenv("HSRULE_TEST_DATABASE_URL") or os.getenv("HSRULE_WEB_TEST_DSN")
SECRET = "gsk-secret-test-key-5c1e"
RAG_ENV = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": SECRET, "GROQ_MODEL": "openai/gpt-oss-120b",
           "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/none", "PUBLIC_ORIGIN": "http://testserver"}
RAG_KEYS = ("LLM_PROVIDER", "GROQ_API_KEY", "GROQ_MODEL", "GEMINI_API_KEY", "GEMINI_MODEL", "DATABASE_URL",
            "RAG_RETRIEVAL_K", "RAG_PROMPT_VERSION", "PUBLIC_ORIGIN", "HSRULE_RAG_ENV_FILE",
            "HSRULE_PREWARM_EMBEDDINGS")


def env_app(env):
    """기본 실행처럼 settings 없이 create_app()을 부른다. 개발자의 .env·셸 설정이 섞이지 않게 한다."""
    from dotenv import dotenv_values
    from server import create_app

    clean = {key: value for key, value in os.environ.items() if key not in RAG_KEYS}
    with patch.dict(os.environ, {**clean, **env}, clear=True), \
            patch("hsrule_web.settings.dotenv_values",
                  side_effect=lambda *args, **kwargs: dotenv_values(**kwargs) if "stream" in kwargs else {}):
        return create_app()


class EnvWiringTests(unittest.TestCase):
    def test_mounted_provider_settings_connect_the_adapter(self):
        with TemporaryDirectory() as directory:
            private_env = Path(directory) / "provider.env"
            private_env.write_text(f"LLM_PROVIDER=groq\nGROQ_API_KEY={SECRET}\nGROQ_MODEL=openai/gpt-oss-120b\n",
                                   encoding="utf-8")
            app = env_app({"DATABASE_URL": RAG_ENV["DATABASE_URL"], "HSRULE_RAG_ENV_FILE": str(private_env)})
        self.assertIsNotNone(app.state.rag_backend)

    def test_prewarms_embedding_only_when_enabled(self):
        with patch("hsrule.embeddings.LocalEmbeddings.embed_query") as embed:
            self.assertIsNotNone(env_app(RAG_ENV).state.rag_backend)
            embed.assert_not_called()
            self.assertIsNotNone(env_app(dict(RAG_ENV, HSRULE_PREWARM_EMBEDDINGS="1")).state.rag_backend)
        embed.assert_called_once()

    def test_default_entry_injects_the_real_adapter_with_db_time_limits(self):
        from hsrule.adapter import RegulationAdapter

        app = env_app(RAG_ENV)
        backend = app.state.rag_backend
        self.assertIsInstance(backend, RegulationAdapter)
        dsn = backend._searcher.repository.database_url
        for option in ("lock_timeout=2000", "statement_timeout=5000", "connect_timeout=3"):
            self.assertIn(option, dsn)  # 색인 DB가 멈춰도 요청이 무한정 기다리지 않는다
        self.assertNotIn("sentence_transformers", sys.modules)  # 임베딩 모델은 첫 질문 때 불러온다

    def test_missing_configuration_or_packages_start_without_rag(self):
        cases = {
            "no key": {key: value for key, value in RAG_ENV.items() if key != "GROQ_API_KEY"},
            "retired model": dict(RAG_ENV, GROQ_MODEL="meta-llama/llama-4-scout-17b-16e-instruct"),
            "bad k": dict(RAG_ENV, RAG_RETRIEVAL_K="99"),
            "no database": {key: value for key, value in RAG_ENV.items() if key != "DATABASE_URL"},
        }
        for name, env in cases.items():
            with self.subTest(name), self.assertLogs("hsrule.web", logging.WARNING) as logs:
                app = env_app(env)
            self.assertIsNone(app.state.rag_backend)
            self.assertNotIn(SECRET, "\n".join(logs.output))  # 키 값은 로그에 남지 않는다
            response = TestClient(app).post("/query", json={"question": "학기"})
            self.assertEqual((response.status_code, response.json()["code"]), (503, "rag_not_connected"))
        with self.subTest("web-only image"), patch.dict(sys.modules, {"hsrule.adapter": None}), \
                self.assertLogs("hsrule.web", logging.WARNING):
            self.assertIsNone(env_app(RAG_ENV).state.rag_backend)

    def test_factory_entry_builds_the_app_once(self):
        """운영 실행(--factory)은 import 때 앱을 만들지 않는다. server:app은 처음 접근할 때 한 번 만든다."""
        import subprocess

        code = """
import logging, sys
logging.basicConfig(level=logging.WARNING, stream=sys.stdout, format="%(message)s")
import server
assert "app" not in vars(server)
server.create_app()
from server import app
assert vars(server)["app"] is app and server.app is app
"""
        env = {key: value for key, value in os.environ.items() if key not in RAG_KEYS}
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("DATABASE_URL이 없어"), 2)  # create_app() 한 번 + server:app 한 번

    def test_explicit_settings_never_build_an_adapter_from_the_environment(self):
        from hsrule_web.settings import Settings
        from server import create_app

        with patch.dict(os.environ, RAG_ENV):
            self.assertIsNone(create_app(Settings(allowed_hosts=("testserver",))).state.rag_backend)


class RaisingBackend:
    def __init__(self, error):
        self.error = error

    def answer(self, *args, **kwargs):
        raise self.error

    def analyze_conflict(self, *args, **kwargs):
        raise self.error


class ErrorMappingTests(unittest.TestCase):
    def test_provider_rate_limit_keeps_the_retry_time_and_request_id(self):
        from hsrule.adapter import RegulationAdapter
        from tests.test_chains import StubSearcher
        from tests.test_langchain_review_fixes import FakeClock, StatusError, scripted
        from test_web_api import OfficialFixture

        provider = StatusError(429, retry_after=405.25)
        provider.args = (f"internal provider detail {SECRET}",)
        client = configured_client(
            rag_backend=RegulationAdapter(scripted(FakeClock(), ("raise", provider, 0)), StubSearcher()),
            official_source=OfficialFixture(),
        )
        with self.assertLogs("hsrule.web", logging.WARNING) as logs:
            response = client.post("/query", json={"question": "조기졸업 요건 확인"})
        self.assertEqual((response.status_code, response.headers["Retry-After"]), (503, "406"))
        self.assertEqual(response.json()["code"], "rag_rate_limited")
        log = "\n".join(logs.output)
        self.assertIn(response.json()["request_id"], log)
        self.assertNotIn(SECRET, response.text + log)

    def test_backend_failures_are_distinguished_without_leaking_details(self):
        from hsrule.answering import RagError
        from test_web_api import OfficialFixture

        cases = [
            (RagError("rag_backend_error", f"timeout {SECRET}", "timeout"), 504, "rag_timeout"),
            (RagError("rag_backend_error", f"limit {SECRET}", "rate_limit"), 503, "rag_rate_limited"),
            (RagError("rag_invalid_response", f"json {SECRET}", "json"), 502, "rag_invalid_response"),
            (RagError("rag_invalid_response", f"scope {SECRET}", "scope"), 502, "rag_invalid_response"),
            (RagError("rag_backend_error", f"provider {SECRET}", "provider"), 502, "rag_backend_error"),
            (RuntimeError(f"driver {SECRET}"), 502, "rag_backend_error"),
            (ValueError(f"bad {SECRET}"), 502, "rag_backend_error"),
        ]
        for error, status, code in cases:
            with self.subTest(code=code, reason=getattr(error, "reason", None)), \
                    self.assertLogs("hsrule.web", logging.WARNING) as logs:
                response = configured_client(rag_backend=RaisingBackend(error),
                                             official_source=OfficialFixture()).post("/query", json={"question": "학기"})
            self.assertEqual((response.status_code, response.json()["code"]), (status, code))
            self.assertNotIn(SECRET, response.text)
            self.assertNotIn(SECRET, "\n".join(logs.output))
            self.assertEqual(response.headers.get("Retry-After"), "30" if code == "rag_rate_limited" else None)

    def test_conflict_analysis_uses_the_same_mapping(self):
        from hsrule.answering import RagError
        from test_web_api import OfficialFixture

        client = configured_client(rag_backend=RaisingBackend(RagError("rag_backend_error", "x", "timeout")),
                                   official_source=OfficialFixture())
        token = client.post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        response = client.post("/conflict/", headers={"Authorization": f"Bearer {token}"},
                               files={"file": ("a.txt", "학기 운영 지침".encode(), "text/plain")})
        self.assertEqual((response.status_code, response.json()["code"]), (504, "rag_timeout"))


def recording_model(*outputs):
    """모델이 받은 메시지를 기록하는 대역. 후속 질문에서 이전 대화가 모델까지 가는지 확인한다."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Recording(GenericFakeChatModel):
        seen: list = []

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            self.seen.append("\n".join(str(message.content) for message in messages))
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    return Recording(messages=iter([AIMessage(output) for output in outputs]), seen=[])


def answer_json(answer, citations=("S1",), found=True):
    return json.dumps({"found": found, "answer": answer, "citations": list(citations), "followups": []},
                      ensure_ascii=False)


@unittest.skipUnless(DSN, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class RealPathTests(unittest.TestCase):
    """원천 DB 저장 → 같은 항목 색인 → 실제 검색기·어댑터 → /query·/export·/health."""

    def setUp(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extensions import make_dsn

        from hsrule.official_repository import OfficialRepository
        from hsrule_crawler.store import SourceStore
        from hsrule_web.official import session_dsn
        from tests.fakes import FakeEmbeddings

        self.psycopg2, self.sql = psycopg2, sql
        self.schema = "wiring_" + uuid4().hex
        self.admin_sql(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.admin_sql, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.dsn = make_dsn(DSN, options=f"-c search_path={self.schema},public")
        self.source = SourceStore(self.dsn)
        self.source.initialize()
        self.repository = OfficialRepository(session_dsn(self.dsn))  # 기본 실행과 같은 시간 제한
        self.repository.initialize()
        self.current = fixture_item(1647, "2026-11-30T00:00:00+00:00")
        self.private = make_item(5, rid="21", visibility="private", code="3-1-2", path=["제3편 학사"],
                                 text="기숙사 운영규정\n제 1 조 (목적) 사감 평가는 매년 실시한다.\n"
                                      "제 2 조 (정의) 본문\n부 칙\n이 규정은 시행한다.")
        corpus = self.current["text"] + self.private["text"] + fixture_item(1453, "2026-11-01T00:00:00+00:00")["text"]
        self.embeddings = FakeEmbeddings(corpus + "semester terms")

    def admin_sql(self, statement, params=None):
        with closing(self.psycopg2.connect(DSN)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement, params)

    def save_and_index(self, *items):
        from hsrule.official_indexer import index_regulation

        for item in items:
            self.source.save_item(item)
            index_regulation(item, self.repository, self.embeddings)

    def client(self, *outputs):
        from hsrule.adapter import RegulationAdapter
        from hsrule.official_retrieval import HybridRetriever
        from hsrule_web.official import OfficialSource

        self.model = recording_model(*outputs)
        adapter = RegulationAdapter(self.model, HybridRetriever(self.repository, self.embeddings))
        return configured_client(rag_backend=adapter, official_source=OfficialSource(self.dsn))

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["code"], code)

    def test_first_question_follow_up_and_export_through_the_real_path(self):
        self.save_and_index(self.current)
        client = self.client(answer_json("학년은 2학기로 나눕니다."), "학기 구분 학기",
                             answer_json("Each year has two semesters.", ("S1",)))
        first = client.post("/query", json={"question": "학기는 어떻게 나누나요?"})
        self.assertEqual(first.status_code, 200, first.text)
        source = first.json()["sources"][0]
        self.assertEqual((source["kind"], source["regulation_id"], source["revision_id"], source["article"]),
                         ("official_html", "20", "20:1647", "제9조"))
        self.assertEqual(source["title"], "한성대학교 학칙")  # 제목은 원천 DB에서

        follow = client.post("/query", json={
            "question": "And in English?", "language": "en",
            "messages": [{"role": "user", "content": "학기는 어떻게 나누나요?"},
                         {"role": "assistant", "content": first.json()["answer"]}]})
        self.assertEqual(follow.status_code, 200, follow.text)
        self.assertEqual(follow.json()["answer"], "Each year has two semesters.")
        self.assertEqual(follow.json()["sources"][0]["article"], "제9조")
        self.assertIn("학년은 2학기로 나눕니다.", self.model.seen[1])  # 재작성 호출이 이전 답변을 받았다

        report = {"title": "학기 답변", "question": "학기는 어떻게 나누나요?", "content": first.json()["answer"],
                  "sources": first.json()["sources"]}
        pdf = client.post("/export/pdf", json=report)
        self.assertEqual((pdf.status_code, pdf.headers["content-type"]), (200, "application/pdf"), pdf.text)
        docx = client.post("/export/docx", json=report)
        self.assertEqual(docx.status_code, 200, docx.text)
        from docx import Document

        text = "\n".join(p.text for p in Document(io.BytesIO(docx.content)).paragraphs)
        self.assertIn("한성대학교 학칙 제9조", text)
        self.assertIn(source["url"], text)
        self.assertNotIn("p.", text.split("출처")[-1])  # 조항형 출처에 가짜 페이지를 만들지 않는다

    def test_private_regulation_is_never_used_for_public_questions(self):
        self.save_and_index(self.current, self.private)
        hits = self.client().app.state.rag_backend._searcher.search("사감 평가", include_private=True)
        self.assertTrue(any(hit["regulation_id"] == "21" for hit in hits))  # 색인에는 있다
        client = self.client(answer_json("사감 평가는 매년 실시합니다."))
        response = client.post("/query", json={"question": "사감 평가는 언제 하나요?"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(source["regulation_id"] != "21" for source in response.json()["sources"]))
        self.assertTrue(all("사감" not in seen for seen in self.model.seen))  # 비공개 본문이 모델에 가지 않았다

    def test_stale_index_revision_is_rejected(self):
        old = fixture_item(1453, "2026-11-01T00:00:00+00:00")
        self.save_and_index(old)
        self.source.save_item(self.current)  # 원천 DB만 새 개정으로 바뀌고 색인은 아직 이전 개정
        client = self.client(answer_json("교육이념에 입각한 인격 도야가 목적입니다."))
        response = client.post("/query", json={"question": "학칙 제1조의 목적은 무엇인가요?"})
        self.assert_error(response, 502, "rag_invalid_response")
        self.assertEqual(len(self.model.seen), 1)  # 이전 개정 근거로 답했지만 서버가 거부했다

    def test_question_without_evidence_does_not_call_the_model(self):
        self.save_and_index(self.current)
        client = self.client()
        response = client.post("/query", json={"question": "주차장 요금은 얼마인가요?"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["found"], response.json()["sources"]), (False, []))
        self.assertEqual(self.model.seen, [])

    def test_health_requires_a_readable_non_empty_index(self):
        from hsrule_web.official import OfficialSource
        from test_web_api import RagFixture

        store = type("Store", (), {"health": lambda self: True})()
        client = configured_client(rag_backend=RagFixture(), document_store=store,
                                   official_source=OfficialSource(self.dsn))
        self.assert_error(client.get("/health"), 503, "not_ready")  # 색인이 비었다
        self.save_and_index(self.current)
        self.assertEqual(client.get("/health").status_code, 200)

        with closing(self.psycopg2.connect(self.dsn)) as conn:
            cursor = conn.cursor()
            cursor.execute("LOCK TABLE hs_reg_chunks IN ACCESS EXCLUSIVE MODE")
            started = time.monotonic()
            self.assert_error(client.get("/health"), 503, "not_ready")  # 잠겨도 무한정 기다리지 않는다
            self.assertLess(time.monotonic() - started, 4)
            self.assertEqual(client.get("/health/live").status_code, 200)
            conn.rollback()
        self.assertEqual(client.get("/health").status_code, 200)

        broken = configured_client(rag_backend=RagFixture(), document_store=store,
                                   official_source=OfficialSource("postgresql://u:p@127.0.0.1:1/none"))
        self.assert_error(broken.get("/health"), 503, "not_ready")

    def test_locked_index_fails_the_query_quickly(self):
        self.save_and_index(self.current)
        client = self.client(answer_json("학년은 2학기로 나눕니다."))
        with closing(self.psycopg2.connect(self.dsn)) as conn:
            cursor = conn.cursor()
            cursor.execute("LOCK TABLE hs_reg_chunks IN ACCESS EXCLUSIVE MODE")
            started = time.monotonic()
            response = client.post("/query", json={"question": "학기는 어떻게 나누나요?"})
            elapsed = time.monotonic() - started
            conn.rollback()
        self.assert_error(response, 502, "rag_backend_error")  # 색인 잠금 대기 2초 뒤 검색 단계 실패
        self.assertLess(elapsed, 4)
        self.assertEqual(self.model.seen, [])  # 검색이 실패하면 모델을 부르지 않는다


if __name__ == "__main__":
    unittest.main()
