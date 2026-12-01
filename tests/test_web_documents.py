import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from uuid import uuid4
from unittest.mock import patch

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import connection, make_dsn
from reportlab.pdfgen.canvas import Canvas


def make_pdf(*pages):
    output = io.BytesIO()
    canvas = Canvas(output, invariant=True)
    for text in pages:
        if text:
            canvas.drawString(40, 700, text)
        canvas.showPage()
    canvas.save()
    return output.getvalue()


class PdfTests(unittest.TestCase):
    def test_real_pages_preserve_number_text_and_blank_page_warning(self):
        from hsrule_web.documents import parse_pdf

        pages, warnings = parse_pdf(make_pdf("First source page", "", "Third source page"))
        self.assertEqual([page.page_number for page in pages], [1, 2, 3])
        self.assertIn("First source page", pages[0].text)
        self.assertEqual(pages[1].text, "")
        self.assertIn("Third source page", pages[2].text)
        self.assertEqual(len(warnings), 1)
        self.assertIn("2", warnings[0])

    def test_parser_distinguishes_broken_empty_oversize_and_too_many_pages(self):
        from hsrule_web.documents import parse_pdf
        from hsrule_web.errors import APIError

        for data, status, code in (
            (b"%PDF-1.4\nbroken\n%%EOF", 422, "invalid_pdf"),
            (make_pdf("", ""), 422, "no_pdf_text"),
            (b"0" * (20 * 1024 * 1024 + 1), 413, "file_too_large"),
            (make_pdf("text", *([""] * 1000)), 422, "too_many_pdf_pages"),
        ):
            with self.subTest(code=code), self.assertRaises(APIError) as caught:
                parse_pdf(data)
            self.assertEqual((caught.exception.status_code, caught.exception.code), (status, code))


@unittest.skipUnless(os.getenv("HSRULE_WEB_TEST_DSN"), "isolated PostgreSQL DSN not provided")
class PostgresDocumentTests(unittest.TestCase):
    def setUp(self):
        from hsrule_web.documents import DocumentStore

        dsn = os.environ["HSRULE_WEB_TEST_DSN"]
        schema = "web_test_" + uuid4().hex
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def drop_schema():
            with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(drop_schema)
        self.dsn = make_dsn(dsn, options=f"-c search_path={schema}")
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.upload_dir = Path(self.temp) / "uploads"
        self.store = DocumentStore(self.dsn, self.upload_dir)
        self.assertFalse(self.store.health())
        self.store.initialize()
        self.store.initialize()
        self.assertTrue(self.store.health())

    def execute(self, statement):
        with closing(psycopg2.connect(self.dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement)

    def test_visibility_original_path_and_real_page_persistence(self):
        private = self.store.save(make_pdf("Hidden"), "../../outside.pdf")
        data = make_pdf("Visible", "", "Visible end")
        public = self.store.save(data, r"C:\\folder\\public.pdf", title="Public title", visibility="public")

        self.assertEqual(private.filename, "outside.pdf")
        self.assertFalse((Path(self.temp) / "outside.pdf").exists())
        self.assertRegex(private.id, r"^[0-9a-f]{32}$")
        self.assertEqual(self.store.file_path(public.id).read_bytes(), data)
        self.assertEqual(self.store.get(public.id).metadata.title, "Public title")
        document = self.store.get(public.id, include_pages=True)
        self.assertEqual([page.page_number for page in document.pages], [1, 2, 3])
        self.assertIn("Visible end", document.pages[-1].text)
        self.assertIsNone(self.store.get(private.id))
        self.assertEqual(self.store.get(private.id, include_private=True).metadata.id, private.id)
        self.assertEqual([item.id for item in self.store.list()], [public.id])
        self.assertEqual({item.id for item in self.store.list(include_private=True)}, {public.id, private.id})

        self.assertTrue(self.store.delete(public.id))
        self.assertFalse(self.store.delete(public.id))
        self.assertFalse(self.store.file_path(public.id).exists())
        self.assertIsNone(self.store.get(public.id))

    def test_duplicate_and_page_insert_failure_leave_no_new_files_or_rows(self):
        from hsrule_web.errors import APIError

        data = make_pdf("Unique bytes")
        original = self.store.save(data, "original.pdf")
        with self.assertRaises(APIError) as duplicate:
            self.store.save(data, "renamed.pdf", visibility="public")
        self.assertEqual(duplicate.exception.status_code, 409)
        self.assertEqual([item.id for item in self.store.list(include_private=True)], [original.id])
        self.assertEqual(list(self.upload_dir.iterdir()), [self.store.file_path(original.id)])

        self.execute("ALTER TABLE web_document_pages ADD CONSTRAINT reject_page CHECK (page_number < 2)")
        with self.assertRaises(APIError):
            self.store.save(make_pdf("Valid", "Rejected"), "second.pdf")
        self.assertEqual([item.id for item in self.store.list(include_private=True)], [original.id])
        self.assertEqual(list(self.upload_dir.iterdir()), [self.store.file_path(original.id)])

    def test_failed_file_write_removes_partial_file_and_rolls_back_rows(self):
        from hsrule_web.errors import APIError

        with patch("hsrule_web.documents.os.fsync", side_effect=OSError("private path")):
            with self.assertRaises(APIError) as caught:
                self.store.save(make_pdf("File write failed"), "failed.pdf")
        self.assertEqual(caught.exception.code, "document_storage_error")
        self.assertEqual(self.store.list(include_private=True), [])
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    def test_database_delete_failure_restores_original_file(self):
        from hsrule_web.errors import APIError

        data = make_pdf("Retain original")
        document = self.store.save(data, "original.pdf", visibility="public")
        self.execute("CREATE TABLE prevent_delete (id text REFERENCES web_documents(id) DEFERRABLE INITIALLY DEFERRED)")
        with closing(psycopg2.connect(self.dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("INSERT INTO prevent_delete VALUES (%s)", (document.id,))
        with self.assertRaises(APIError):
            self.store.delete(document.id)
        self.assertEqual(self.store.file_path(document.id).read_bytes(), data)
        self.assertIsNotNone(self.store.get(document.id))
        self.assertEqual(list(self.upload_dir.iterdir()), [self.store.file_path(document.id)])

    def test_filesystem_delete_failure_keeps_original_and_row(self):
        from hsrule_web.errors import APIError

        data = make_pdf("Retain original")
        document = self.store.save(data, "original.pdf", visibility="public")
        with patch("hsrule_web.documents.Path.replace", side_effect=OSError("private path")):
            with self.assertRaises(APIError):
                self.store.delete(document.id)
        self.assertEqual(self.store.file_path(document.id).read_bytes(), data)
        self.assertIsNotNone(self.store.get(document.id))

    def test_routes_use_real_database_and_files(self):
        from test_web_auth import PASSWORD, configured_client

        from hsrule_web.settings import Settings
        from server import create_app
        from fastapi.testclient import TestClient

        client = configured_client(document_store=self.store)
        automatic_store_client = TestClient(create_app(Settings(
            database_url=self.dsn, upload_dir=self.upload_dir, allowed_hosts=("testserver",),
        )))
        # 공식 규정 원천(src_*)이 없는 DB: 업로드 PDF 목록만 내고 공식 저장소를 쓸 수 없다고 알린다(#19).
        self.assertEqual(automatic_store_client.get("/rules").json(), {
            "chapters": [], "total": 0, "official": {"available": False, "snapshot": None, "total": 0},
            "uploads": {"available": True, "total": 0}})
        token = client.post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        data = make_pdf("First original page", "", "Third original page")
        upload = client.post("/upload-regulation", headers=auth,
                             files={"file": ("../../outside.pdf", data)})
        self.assertEqual(upload.status_code, 201, upload.text)
        metadata = upload.json()["document"]
        self.assertEqual((metadata["filename"], metadata["page_count"], metadata["visibility"]),
                         ("outside.pdf", 3, "private"))
        self.assertEqual((metadata["status"], metadata["index_status"]), ("stored", "not_connected"))
        document_id = metadata["id"]
        path = f"/documents/{document_id}/file"
        self.assertEqual(client.get(path).status_code, 404)
        self.assertEqual(client.get(path, headers=auth).content, data)
        self.assertEqual(client.get("/rules").json()["total"], 0)

        public_upload = client.post("/upload-regulation", headers=auth,
                                    files={"file": ("public.pdf", make_pdf("Public page"))},
                                    data={"visibility": "public", "title": "공개 PDF"})
        self.assertEqual(public_upload.status_code, 201, public_upload.text)
        public_id = public_upload.json()["document"]["id"]
        self.assertEqual(automatic_store_client.get("/rules").json()["chapters"][0]["rules"][0]["id"],
                         public_id)
        self.assertEqual(client.get(f"/documents/{public_id}/file").status_code, 200)
        self.assertEqual(client.delete(f"/uploaded-rules/{document_id}", headers=auth).status_code, 200)
        self.assertEqual(client.get(path, headers=auth).status_code, 404)
        self.assertFalse(self.store.file_path(document_id).exists())

    def test_delete_that_cannot_connect_does_not_restore_another_requests_backup(self):
        from hsrule_web.errors import APIError

        document = self.store.save(make_pdf("Prior staged file"), "prior.pdf")
        path = self.store.file_path(document.id)
        pending = path.with_name(f".{path.name}.deleting")
        path.replace(pending)

        with patch("hsrule_web.documents.psycopg2.connect", side_effect=psycopg2.OperationalError):
            with self.assertRaises(APIError):
                self.store.delete(document.id)
        self.assertFalse(path.exists())
        self.assertTrue(pending.exists())

    def test_long_display_name_preserves_the_pdf_extension(self):
        document = self.store.save(make_pdf("Long filename"), "n" * 256 + ".PDF")
        self.assertEqual(len(document.filename), 255)
        self.assertTrue(document.filename.endswith(".PDF"))

    def test_pdf_survives_a_lost_commit_acknowledgement(self):
        from hsrule_web.errors import APIError

        connect = psycopg2.connect

        class AcknowledgementLost(connection):
            def __exit__(self, exc_type, exc, traceback):
                result = super().__exit__(exc_type, exc, traceback)
                if exc_type is None:
                    raise psycopg2.OperationalError("test: COMMIT response lost after server commit")
                return result

        def connect_for_save(dsn, **options):
            if save_connect.call_count == 1:
                return connect(dsn, connection_factory=AcknowledgementLost, **options)
            raise psycopg2.OperationalError("test: database unreachable during recovery")

        data = make_pdf("Committed original")
        with (
            patch("hsrule_web.documents.psycopg2.connect", side_effect=connect_for_save) as save_connect,
            self.assertLogs("hsrule_web.documents", level="WARNING"),
            self.assertRaises(APIError),
        ):
            self.store.save(data, "committed.pdf", visibility="public")
        documents = self.store.list()
        self.assertEqual(len(documents), 1)
        self.assertTrue(self.store.file_path(documents[0].id).is_file())
        self.assertEqual(self.store.file_path(documents[0].id).read_bytes(), data)

    def test_proven_commit_rollback_removes_the_uncommitted_original(self):
        from hsrule_web.errors import APIError

        self.execute("CREATE TABLE allowed_filenames (filename text PRIMARY KEY)")
        self.execute("ALTER TABLE web_documents ADD CONSTRAINT allowed_filename FOREIGN KEY (filename) "
                     "REFERENCES allowed_filenames(filename) DEFERRABLE INITIALLY DEFERRED")
        with self.assertRaises(APIError):
            self.store.save(make_pdf("Rejected at commit"), "not-allowed.pdf", visibility="public")
        self.assertEqual(self.store.list(), [])
        self.assertEqual(list(self.upload_dir.iterdir()), [])

    def test_delete_serializes_a_retry_with_filesystem_recovery_after_commit_failure(self):
        from hsrule_web.documents import DocumentStore
        from hsrule_web.errors import APIError

        document = self.store.save(make_pdf("Concurrent deletion"), "original.pdf", visibility="public")
        path = self.store.file_path(document.id)
        self.execute("CREATE TABLE prevent_delete (id text REFERENCES web_documents(id) DEFERRABLE INITIALLY DEFERRED)")
        with closing(psycopg2.connect(self.dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("INSERT INTO prevent_delete VALUES (%s)", (document.id,))

        recovering = Event()
        resume_recovery = Event()
        retry_started = Event()
        retry_finished = Event()
        replace = Path.replace
        retry_store = DocumentStore(self.dsn, self.upload_dir)

        def delay_restore(source, target):
            if source.name.endswith(".deleting") and target == path:
                recovering.set()
                if not resume_recovery.wait(timeout=8):
                    raise TimeoutError("test did not release file recovery")
            return replace(source, target)

        def retry_delete():
            retry_started.set()
            try:
                return retry_store.delete(document.id)
            finally:
                retry_finished.set()

        with patch.object(Path, "replace", delay_restore), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.store.delete, document.id)
            try:
                self.assertTrue(recovering.wait(timeout=5))
                self.execute("DELETE FROM prevent_delete")
                retry = pool.submit(retry_delete)
                self.assertTrue(retry_started.wait(timeout=5))
                self.assertFalse(retry_finished.wait(timeout=0.5), "retry overtook original recovery")
            finally:
                resume_recovery.set()
            with self.assertRaises(APIError):
                first.result(timeout=5)
            self.assertTrue(retry.result(timeout=5))
        self.assertIsNone(self.store.get(document.id))
        self.assertEqual(list(self.upload_dir.iterdir()), [])
