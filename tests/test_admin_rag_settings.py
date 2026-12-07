"""Admin RAG configuration through the real app factory and a disposable PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from fastapi.testclient import TestClient
from psycopg2.extensions import make_dsn, parse_dsn

from hsrule_web.documents import DocumentStore
from server import create_app

DSN = os.getenv("HSRULE_WEB_TEST_DSN") or os.getenv("HSRULE_TEST_DATABASE_URL")
SETTINGS_PATH = "/admin/rag-settings"
REQUEST = {"revision": 0, "retrieval_k": 8, "min_cosine": 0.42, "temperature": 0.3}
ADMIN = "operator-test"
PASSWORD = "test-only-admin-password"
PROVIDER_KEY = "test-only-provider-key"


@unittest.skipUnless(DSN, "set HSRULE_WEB_TEST_DSN to a disposable PostgreSQL")
class AdminRagSettingsTests(unittest.TestCase):
    def setUp(self):
        schema = "rag_settings_" + uuid4().hex
        self.admin_sql(f"CREATE SCHEMA {schema}")
        self.addCleanup(self.admin_sql, f"DROP SCHEMA {schema} CASCADE")
        self.dsn = make_dsn(DSN, options=f"-c search_path={schema}")
        self.upload_dir = Path(self.enterContext(TemporaryDirectory()))

    def admin_sql(self, statement):
        with closing(psycopg2.connect(DSN)) as conn, conn, conn.cursor() as cursor:
            cursor.execute(statement)

    def build_client(self, *, migrate=True, provider="groq"):
        if migrate:
            DocumentStore(self.dsn, self.upload_dir).initialize()
        env = {
            "DATABASE_URL": self.dsn, "UPLOAD_DIR": str(self.upload_dir), "PUBLIC_ORIGIN": "http://testserver",
            "ADMIN_ID": ADMIN, "ADMIN_PW": PASSWORD, "SECRET_KEY": "test-signing-key-" + "a" * 32,
            "LLM_PROVIDER": provider, "GROQ_API_KEY": PROVIDER_KEY, "GROQ_MODEL": "openai/gpt-oss-120b",
            "GEMINI_API_KEY": PROVIDER_KEY, "GEMINI_MODEL": "gemini-3.5-flash",
        }
        # Neither booting nor testing the configured behavior needs a provider request.
        with patch.dict(os.environ, env, clear=True), patch("hsrule_web.settings.dotenv_values", return_value={}):
            client = TestClient(create_app())
        login = client.post("/login", json={"username": ADMIN, "password": PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        return client, {"Authorization": "Bearer " + login.json()["token"]}

    def test_requires_admin_and_rejects_invalid_values(self):
        client, auth = self.build_client()
        for method in (client.get, client.put):
            self.assertEqual(method(SETTINGS_PATH).status_code, 401)
            self.assertEqual(method(SETTINGS_PATH, headers={"Authorization": "Bearer invalid"}).status_code, 401)
        for invalid in ({"revision": -1}, {"revision": "0"}, {"retrieval_k": True},
                        {"retrieval_k": 13}, {"min_cosine": 1.01}, {"temperature": -0.1},
                        {"api_key": "not-an-allowed-field"}):
            with self.subTest(invalid=invalid):
                rejected = client.put(SETTINGS_PATH, headers=auth, json=REQUEST | invalid)
                self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(client.get(SETTINGS_PATH, headers=auth).json()["revision"], 0)

    def test_save_reports_pending_until_a_new_app_loads_the_revision(self):
        client, auth = self.build_client()
        initial = client.get(SETTINGS_PATH, headers=auth)
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertEqual(initial.json(), {
            "revision": 0, "effective_revision": 0, "effective": {
                "retrieval_k": 6, "min_cosine": 0.25, "temperature": 0.0},
            "saved": None, "pending": False, "capabilities": {"temperature": True},
            "updated_at": None, "updated_by": None,
        })
        response = client.put(SETTINGS_PATH, headers=auth, json=REQUEST)
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        self.assertEqual(saved["revision"], 1)
        self.assertTrue(saved["pending"])
        self.assertEqual(saved["effective"], initial.json()["effective"])
        self.assertEqual(saved["saved"], {key: value for key, value in REQUEST.items() if key != "revision"})
        self.assertTrue(saved["updated_at"])
        self.assertEqual(saved["updated_by"], "admin")
        for secret in (PROVIDER_KEY, PASSWORD, ADMIN):
            self.assertNotIn(secret, response.text)

        restarted, auth = self.build_client(migrate=False)
        result = restarted.get(SETTINGS_PATH, headers=auth).json()
        self.assertEqual(result["effective_revision"], 1)
        self.assertEqual(result["effective"], saved["saved"])
        self.assertFalse(result["pending"])
        backend = restarted.app.state.rag_backend
        self.assertEqual(backend._searcher.k, 8)
        self.assertEqual(backend._searcher.min_cosine, 0.42)
        self.assertEqual(backend._answerer.chain.llm.temperature, 0.3)

    def test_apply_updates_the_running_adapter_and_preserves_the_prepared_embeddings(self):
        client, auth = self.build_client()
        before = client.app.state.rag_backend
        path = SETTINGS_PATH + "?apply_now=true"
        response = client.put(path, headers=auth, json=REQUEST)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["pending"])
        self.assertEqual(response.json()["effective_revision"], 1)
        self.assertEqual(response.json()["effective"], response.json()["saved"])
        after = client.app.state.rag_backend
        self.assertIsNot(before, after)
        self.assertIs(before._searcher.embeddings, after._searcher.embeddings)
        self.assertEqual((after._searcher.k, after._searcher.min_cosine), (8, 0.42))
        self.assertEqual(after._answerer.chain.llm.temperature, 0.3)
        self.assertEqual(client.put(path, headers=auth, json=REQUEST).status_code, 409)
        self.assertIs(client.app.state.rag_backend, after)
        empty_answer = {"answer": "근거 없음", "sources": [], "found": False, "followups": []}
        with patch.object(after, "answer", return_value=empty_answer) as answer:
            result = client.post("/query", json={"question": "학칙 확인"})
        self.assertEqual(result.json()["answer"], "근거 없음")
        answer.assert_called_once()

    def test_failed_apply_keeps_the_current_adapter_and_does_not_save(self):
        client, auth = self.build_client()
        before = client.app.state.rag_backend
        with patch.object(before, "with_tuning", side_effect=ValueError("private provider detail")):
            response = client.put(SETTINGS_PATH + "?apply_now=true", headers=auth, json=REQUEST)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private provider detail", response.text)
        self.assertIs(client.app.state.rag_backend, before)
        self.assertEqual(client.get(SETTINGS_PATH, headers=auth).json()["revision"], 0)

    def test_concurrent_saves_do_not_overwrite_the_first_revision(self):
        client, auth = self.build_client()
        def save(k):
            return client.put(SETTINGS_PATH, headers=auth, json=REQUEST | {"retrieval_k": k})
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(save, (3, 9)))
        self.assertEqual(sorted(response.status_code for response in results), [200, 409])
        saved = next(response.json() for response in results if response.status_code == 200)
        stale = next(response.json() for response in results if response.status_code == 409)
        self.assertEqual(stale["code"], "rag_settings_conflict")
        self.assertEqual(client.get(SETTINGS_PATH, headers=auth).json(), saved)

    def test_history_is_admin_only_and_pages_saved_versions_newest_first(self):
        client, auth = self.build_client()
        history = SETTINGS_PATH + "/history"
        self.assertEqual(client.get(history).status_code, 401)
        self.assertEqual(client.get(history, headers=auth).json(), {"items": [], "next_before": None})
        for revision in range(12):
            response = client.put(SETTINGS_PATH, headers=auth, json=REQUEST | {
                "revision": revision, "retrieval_k": revision + 1,
            })
            self.assertEqual(response.status_code, 200, response.text)
        first = client.get(history, headers=auth).json()
        self.assertEqual([item["revision"] for item in first["items"]], list(range(12, 2, -1)))
        self.assertEqual(first["next_before"], 3)
        second = client.get(history, headers=auth, params={"before": first["next_before"]}).json()
        self.assertEqual([item["revision"] for item in second["items"]], [2, 1])
        self.assertIsNone(second["next_before"])
        self.assertEqual(client.get(history, headers=auth, params={"before": 0}).status_code, 422)
        self.assertEqual(second["items"][1]["retrieval_k"], 1)

    def test_unapplied_migration_leaves_backend_startable(self):
        client, auth = self.build_client(migrate=False)
        self.assertIsNotNone(client.app.state.rag_backend)
        self.assertEqual(client.get("/health/live").status_code, 200)
        for response in (client.get(SETTINGS_PATH, headers=auth),
                         client.put(SETTINGS_PATH, headers=auth, json=REQUEST)):
            self.assertEqual((response.status_code, response.json()["code"]), (503, "rag_settings_unavailable"))

    def test_temperature_is_unavailable_for_provider_default(self):
        client, auth = self.build_client(provider="gemini")
        config = client.get(SETTINGS_PATH, headers=auth).json()
        self.assertFalse(config["capabilities"]["temperature"])
        self.assertIsNone(config["effective"]["temperature"])
        invalid = client.put(SETTINGS_PATH, headers=auth, json=REQUEST)
        self.assertEqual((invalid.status_code, invalid.json()["code"]), (422, "invalid_input"))
        valid = client.put(SETTINGS_PATH, headers=auth, json=REQUEST | {"temperature": None})
        self.assertEqual(valid.status_code, 200, valid.text)

    def test_put_preflight_and_body_limit(self):
        client, auth = self.build_client()
        preflight = client.options(SETTINGS_PATH, headers={
            "Origin": "http://localhost:8080", "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "authorization,content-type",
        })
        self.assertEqual(preflight.status_code, 200, preflight.text)
        headers = auth | {"Content-Type": "application/json"}
        body = b" " * 8192
        self.assertEqual(client.put(SETTINGS_PATH, headers=headers, content=body).status_code, 413)
        chunks = (body[index:index + 1024] for index in range(0, len(body), 1024))
        self.assertEqual(client.put(SETTINGS_PATH, headers=headers, content=chunks).status_code, 413)

    def test_retrieval_evaluation_records_effective_settings_and_snapshot(self):
        from hsrule.official_indexer import sync_snapshot
        from hsrule.official_repository import OfficialRepository
        from hsrule_crawler.store import SourceStore
        from tests.fakes import FakeEmbeddings
        from test_official_source_store import fixture_item

        client, auth = self.build_client()
        path = "/admin/rag-evaluations"
        self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.post(path).status_code, 401)
        self.assertIsNone(client.get(path, headers=auth).json())
        source = SourceStore(self.dsn)
        source.initialize()
        item = fixture_item(1647, "2026-12-03T00:00:00+00:00")
        source.save_item(item)
        self.admin_sql("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        self.admin_sql("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        index_dsn = make_dsn(self.dsn, options=parse_dsn(self.dsn)["options"] + ",public")
        repository = OfficialRepository(index_dsn)
        repository.initialize()
        with closing(psycopg2.connect(self.dsn)) as conn, conn, conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO src_snapshots (run_id, generated_at, today, complete, regulation_count)
                VALUES ('eval-fixture', now(), current_date, true, 285)
            """)
            cursor.execute("UPDATE src_regulations SET listed_run_id = 'eval-fixture'")
        client.put(SETTINGS_PATH, headers=auth, json=REQUEST).raise_for_status()

        def search(question):
            return [("20", "제9조")] if "제9조" in question else []

        client.app.state.rag_backend = SimpleNamespace(search_official_for_evaluation=search)
        missing_index = client.post(path, headers=auth)
        self.assertEqual((missing_index.status_code, missing_index.json()["code"]), (503, "rag_index_not_ready"))
        sync_snapshot([item], repository, FakeEmbeddings(item["text"]), preflight=False)

        def changing_index(question):
            repository.start_run("test", [item["revision_id"]])
            return search(question)

        client.app.state.rag_backend.search_official_for_evaluation = changing_index
        changed = client.post(path, headers=auth)
        self.assertEqual((changed.status_code, changed.json()["code"]), (409, "rag_evaluation_snapshot_changed"))
        self.assertIsNone(client.get(path, headers=auth).json())
        client.app.state.rag_backend.search_official_for_evaluation = search
        sync_snapshot([item], repository, FakeEmbeddings(item["text"]), preflight=False)
        created = client.post(path, headers=auth)
        self.assertEqual(created.status_code, 201, created.text)
        result = created.json()
        self.assertEqual(result["settings_revision"], 0)  # 새 저장 버전은 재시작 전이다.
        self.assertEqual(result["snapshot_id"], "eval-fixture")
        self.assertEqual(result["index_run_id"], repository.last_run()["id"])
        self.assertEqual(result["profile"], "official-retrieval-smoke-v1")
        self.assertEqual([row["rank"] for row in result["cases"]], [1, None, None])
        self.assertEqual(client.get(path, headers=auth).json(), result)
        self.assertEqual(client.post(path, headers=auth).status_code, 429)
