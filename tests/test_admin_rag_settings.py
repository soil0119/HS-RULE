"""Admin RAG configuration through the real app factory and a disposable PostgreSQL."""

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from fastapi.testclient import TestClient
from psycopg2.extensions import make_dsn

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
