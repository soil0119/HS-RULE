"""#28 업로드 PDF(규정집)를 RAG 색인에 넣고 실제 페이지로 인용한다.

보관소(web_documents)에 올린 PDF → 색인(hs_reg_*) → RegulationAdapter → 웹 API /query까지 한 번에 확인한다.
임베딩·모델만 대역이다. 텍스트가 없는 스캔 PDF는 OCR이 필요하므로 색인하지 않고 실패로 남긴다.
"""
import io
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from hsrule.official_chunking import chunk_regulation, verify_chunks
from hsrule.pdf_index import document_text, page_range, to_regulation
from tests.fakes import FakeEmbeddings, local_tokenizer

URL = os.getenv("HSRULE_TEST_DATABASE_URL")
PAGES = [
    {"page_number": 1, "text": "학사운영규정\n제 1 조 (목적) 이 규정은 학사 운영에 필요한 사항을 정한다."},
    {"page_number": 2, "text": ""},  # 빈 페이지(그림 등)는 번호만 건너뛴다
    {"page_number": 3, "text": "제 12 조 (수강신청) 학생은 매 학기 정해진 기간에 수강신청을 하여야 한다.\n"
                              "제 13 조 (수강정정) 수강정정은 개강 후 1주 이내에 한다."},
    {"page_number": 4, "text": "제 14 조 (계절학기) 계절학기는 방학 중에 운영하며 최대 6학점까지 수강할 수 있다."},
]
DOCUMENT = {"document_id": "a" * 32, "title": "학사운영규정(2026 규정집)", "visibility": "public",
            "content_hash": "f" * 64, "pages": PAGES}


class PageMappingTests(unittest.TestCase):
    def test_text_offsets_map_back_to_real_page_numbers(self):
        text, starts, numbers = document_text(PAGES)
        self.assertEqual(numbers, [1, 3, 4])  # 빈 2쪽은 건너뛴다
        third = text.index("제 12 조")
        self.assertEqual(page_range(starts, numbers, third, third + 10), (3, 3))
        self.assertEqual(page_range(starts, numbers, 0, len(text)), (1, 4))
        fourth = text.index("제 14 조")
        self.assertEqual(page_range(starts, numbers, fourth - 5, fourth + 5), (3, 4))  # 페이지 경계를 걸친 범위

    def test_chunks_carry_pages_and_pdf_identity(self):
        regulation = to_regulation(DOCUMENT)
        self.assertEqual((regulation["regulation_id"], regulation["revision_id"]),
                         ("pdf-" + "a" * 32, "pdf-" + "a" * 32 + ":" + "f" * 12))
        self.assertEqual(regulation["official_url"], "/documents/" + "a" * 32 + "/file")
        chunks = chunk_regulation(regulation, local_tokenizer(regulation["text"]))
        self.assertEqual(verify_chunks(regulation, chunks, local_tokenizer(regulation["text"])), [])
        pages = {c["article_id"]: (c["page_start"], c["page_end"]) for c in chunks if c["article_id"]}
        self.assertTrue(all(c["page_start"] == c["page_end"] for c in chunks))  # 청크는 한 쪽 안에 있다
        self.assertEqual(pages["제1조"], (1, 1))
        self.assertEqual(pages["제12조"], (3, 3))
        self.assertEqual(pages["제14조"], (4, 4))
        self.assertTrue(all(c["source_kind"] == "pdf" for c in chunks))

    def test_article_spanning_pages_is_cited_per_page(self):
        pages = [{"page_number": 1, "text": "제 5 조 (휴학) ① 휴학은 학기 개시 전에 신청한다."},
                 {"page_number": 2, "text": "② 휴학 기간은 통산 3년을 넘지 못한다.\n제 6 조 (복학) 복학은 학기 개시 전에 한다."}]
        regulation = to_regulation(dict(DOCUMENT, pages=pages))
        chunks = chunk_regulation(regulation, local_tokenizer(regulation["text"]))
        fifth = [(c["page_start"], c["content"][:4]) for c in chunks if c["article_id"] == "제5조"]
        self.assertEqual([page for page, _ in fifth], [1, 2])  # 제5조가 1·2쪽에 걸치면 쪽마다 따로 인용된다
        self.assertEqual(verify_chunks(regulation, chunks, local_tokenizer(regulation["text"])), [])

    def test_scanned_pdf_without_text_is_rejected(self):
        with self.assertRaises(ValueError):
            to_regulation(dict(DOCUMENT, pages=[{"page_number": 1, "text": "  "}]))

    def test_answer_source_follows_the_server_pdf_contract(self):
        from langchain_core.documents import Document

        from hsrule.answering import source_of

        doc = Document(page_content="본문", metadata={
            "label": "S1", "chunk_id": "pdf-x:abc:3", "regulation_id": "pdf-" + "a" * 32, "revision_id": "r",
            "title": "학사운영규정", "article_id": "제12조", "official_url": "/documents/x/file",
            "source_start": 0, "source_end": 2, "source_kind": "pdf", "page_start": 3, "page_end": 3, "cosine": 0.7})
        source = source_of(doc)
        self.assertEqual((source["source_kind"], source["document_id"], source["page_start"], source["page_end"]),
                         ("pdf", "a" * 32, 3, 3))
        self.assertEqual(source["url"], "/documents/" + "a" * 32 + "/file#page=3")
        from hsrule_web.contracts import RagAnswer

        RagAnswer.model_validate({"answer": "답", "found": True, "followups": [], "sources": [source]})  # 서버 계약 통과


class BackendFactoryTests(unittest.TestCase):  # #27: 앱에 넣을 백엔드
    def test_backend_is_built_from_the_environment_without_loading_the_embedding_model(self):
        import sys

        from hsrule.adapter import RegulationAdapter, create_backend_from_env
        from hsrule.rag_config import RagConfigError

        env = {"LLM_PROVIDER": "groq", "GROQ_API_KEY": "test-key", "GROQ_MODEL": "openai/gpt-oss-120b",
               "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/none", "RAG_PROMPT_VERSION": "2026-12-03"}
        backend = create_backend_from_env(env=env)
        self.assertIsInstance(backend, RegulationAdapter)
        self.assertTrue(backend._searcher.repository.require_stored_pdfs)
        self.assertEqual(backend.describe()["prompt_version"], "2026-12-03")
        self.assertNotIn("sentence_transformers", sys.modules)  # 첫 질문 전에는 모델을 내려받지 않는다
        with self.assertRaises(RagConfigError):
            create_backend_from_env(env={key: value for key, value in env.items() if key != "DATABASE_URL"})
        with self.assertRaises(RagConfigError):
            create_backend_from_env(env={"DATABASE_URL": "x"})


class PdfSyncCommandTests(unittest.TestCase):
    def test_watch_retries_after_a_storage_failure(self):
        from hsrule import pdf_index

        completed = {"indexed": [], "unchanged": [], "rescoped": [], "failed": [], "removed": []}
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://unused/local"}, clear=True), \
             patch("hsrule.official_repository.OfficialRepository.initialize"), \
             patch("hsrule.embeddings.LocalEmbeddings"), \
             patch.object(pdf_index, "sync_documents", side_effect=[RuntimeError("private DSN"), completed]) as sync, \
             patch("time.sleep", side_effect=[None, KeyboardInterrupt]) as pause, \
             patch("sys.stdout", new_callable=io.StringIO) as out, \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(pdf_index.main(["pdf_index", "--watch"]), 130)
        self.assertEqual(sync.call_count, 2)
        self.assertEqual([call.args for call in pause.call_args_list], [(60,), (60,)])
        self.assertNotIn("private DSN", err.getvalue())
        self.assertEqual(json.loads(out.getvalue()), completed)


@unittest.skipUnless(URL, "set HSRULE_TEST_DATABASE_URL to a disposable PostgreSQL with pgvector")
class UploadToQueryTests(unittest.TestCase):
    """PDF 첨부 → 자동 색인 → 질의 → 실제 페이지 인용."""

    def setUp(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extensions import make_dsn

        from hsrule.official_repository import OfficialRepository
        from hsrule_web.documents import DocumentStore

        self.schema = "pdfrag_" + uuid4().hex
        self.sql(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.sql, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.dsn = make_dsn(URL, options=f"-c search_path={self.schema},public")
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = DocumentStore(self.dsn, Path(self.folder))
        self.store.initialize()
        self.repository = OfficialRepository(self.dsn)
        self.repository.initialize()

    def sql(self, statement):
        import psycopg2

        with closing(psycopg2.connect(URL)) as conn, conn, conn.cursor() as cursor:
            cursor.execute(statement)

    def upload(self, *pages, visibility="public"):
        from tests.test_web_documents import make_pdf

        return self.store.save(make_pdf(*pages), "rules.pdf", title="Academic rules", visibility=visibility)

    def test_upload_is_indexed_and_cited_by_page_through_the_web_api(self):
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage

        from hsrule.adapter import RegulationAdapter
        from hsrule.official_retrieval import HybridRetriever
        from hsrule.pdf_index import sync_documents
        from tests.test_web_auth import configured_client

        document = self.upload("Article 1 Purpose of these rules", "", "Article 12 Course registration period is two weeks")
        embeddings = FakeEmbeddings("Article Purpose rules Course registration period two weeks")
        report = sync_documents(self.store, self.repository, embeddings)
        self.assertEqual(report["indexed"], [document.id])
        self.assertEqual(sync_documents(self.store, self.repository, embeddings)["unchanged"], [document.id])

        hits = HybridRetriever(self.repository, embeddings).search("course registration period")
        pdf = [h for h in hits if h["source_kind"] == "pdf"]
        self.assertTrue(pdf)
        self.assertEqual((pdf[0]["page_start"], pdf[0]["page_end"]), (3, 3))  # 빈 2쪽 뒤 실제 3쪽

        answer = json.dumps({"found": True, "answer": "Registration lasts two weeks.", "citations": ["S1"],
                             "followups": []})
        adapter = RegulationAdapter(GenericFakeChatModel(messages=iter([AIMessage(answer)])),
                                    HybridRetriever(self.repository, embeddings))
        client = configured_client(document_store=self.store, rag_backend=adapter)
        response = client.post("/query", json={"question": "course registration period", "language": "en"})
        self.assertEqual(response.status_code, 200, response.text)
        source = response.json()["sources"][0]
        self.assertEqual((source["document_id"], source["page_start"]), (document.id, 3))
        self.assertEqual(source["url"], f"/documents/{document.id}/file#page=3")  # 서버가 만든 URL

    def test_private_upload_is_not_used_for_public_questions_and_delete_removes_it(self):
        from hsrule.official_retrieval import HybridRetriever
        from hsrule.pdf_index import sync_documents

        document = self.upload("Article 3 Internal staff evaluation criteria", visibility="private")
        embeddings = FakeEmbeddings("Article Internal staff evaluation criteria")
        sync_documents(self.store, self.repository, embeddings)
        retriever = HybridRetriever(self.repository, embeddings)
        self.assertEqual(retriever.search("staff evaluation criteria"), [])
        self.assertTrue(retriever.search("staff evaluation criteria", include_private=True))
        self.store.delete(document.id)
        report = sync_documents(self.store, self.repository, embeddings)
        self.assertEqual(report["removed"], [document.id])
        self.assertEqual(retriever.search("staff evaluation criteria", include_private=True), [])

    def test_live_store_filters_stale_index_before_sync(self):
        from hsrule.official_repository import OfficialRepository
        from hsrule.pdf_index import regulation_id, sync_documents

        doc = self.upload("Article 3 Internal staff evaluation criteria")
        embeddings = FakeEmbeddings("Article Internal staff evaluation criteria")
        sync_documents(self.store, self.repository, embeddings)
        guarded = OfficialRepository(self.dsn, require_stored_pdfs=True)
        regulation = regulation_id(doc.id)
        revision = self.repository.current_revision(regulation)
        chunks = self.repository.chunks_of(revision["revision_id"])
        article = chunks[0]["article_id"]
        embedding = embeddings.embed_query("staff evaluation criteria")

        def candidates(include_private=False):
            filters = {"regulation_ids": [regulation], "include_private": include_private}
            return [
                guarded.vector_candidates(embedding, **filters),
                guarded.keyword_candidates(["criteria"], **filters),
                guarded.article_candidates([article], **filters),
                guarded.article_chunks(regulation, article, include_private=include_private),
            ]

        self.assertTrue(all(candidates()))
        with self.repository.cursor() as cursor:
            cursor.execute("UPDATE web_documents SET content_hash = %s WHERE id = %s", ("0" * 64, doc.id))
        self.assertFalse(any(candidates(include_private=True)))
        with self.repository.cursor() as cursor:
            cursor.execute("UPDATE web_documents SET visibility = 'private', content_hash = %s WHERE id = %s",
                           (doc.content_hash, doc.id))
        self.assertFalse(any(candidates()))
        self.assertTrue(all(candidates(include_private=True)))
        self.assertTrue(self.store.delete(doc.id))
        self.assertFalse(any(candidates(include_private=True)))
        self.assertTrue(self.repository.current_revision(regulation))  # No cleanup has run yet.
        self.assertEqual(sync_documents(self.store, self.repository, embeddings)["removed"], [doc.id])
        self.assertIsNone(self.repository.current_revision(regulation))

    def test_overlapping_sync_skips_while_the_first_worker_holds_its_lock(self):
        from hsrule.pdf_index import sync_documents

        doc = self.upload("Article 3 Internal staff evaluation criteria")
        embeddings = FakeEmbeddings("Article Internal staff evaluation criteria")
        with self.repository.pdf_sync_lock() as acquired:
            self.assertTrue(acquired)
            report = sync_documents(self.store, self.repository, embeddings)
            self.assertTrue(report["busy"])
            self.assertEqual(report["indexed"], [])
        self.assertEqual(sync_documents(self.store, self.repository, embeddings)["indexed"], [doc.id])

    def test_deletion_during_embedding_is_removed_by_the_same_pass(self):
        from hsrule.pdf_index import regulation_id, sync_documents

        doc = self.upload("Article 4 End of the term registration")
        delete = self.store.delete

        class DeletingEmbeddings(FakeEmbeddings):
            def embed_documents(self, texts):
                delete(doc.id)
                return super().embed_documents(texts)

        embeddings = DeletingEmbeddings("Article End of the term registration")
        report = sync_documents(self.store, self.repository, embeddings)
        self.assertEqual(report["indexed"], [doc.id])
        self.assertEqual(report["removed"], [doc.id])
        self.assertIsNone(self.repository.current_revision(regulation_id(doc.id)))

    def test_web_metadata_reports_pending_indexed_and_unavailable(self):
        from psycopg2.extensions import make_dsn

        from hsrule.pdf_index import sync_documents
        from tests.test_web_auth import PASSWORD, configured_client
        from tests.test_web_documents import make_pdf

        client = configured_client(document_store=self.store, rag_backend=object())
        token = client.post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        auth = {"Authorization": "Bearer " + token}
        uploaded = client.post("/upload-regulation", headers=auth, data={"visibility": "public"},
                               files={"file": ("rules.pdf", make_pdf("Article 7 Public enrolment"), "application/pdf")})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        metadata = uploaded.json()["document"]
        self.assertEqual(metadata["index_status"], "pending")
        document_url = f"/documents/{metadata['id']}"
        self.assertEqual(client.get(document_url).json()["index_status"], "pending")

        embeddings = FakeEmbeddings("Article Public enrolment")
        sync_documents(self.store, self.repository, embeddings)
        self.assertEqual(client.get(document_url).json()["index_status"], "indexed")
        self.assertEqual(client.get("/uploaded-rules", headers=auth).json()["rules"][0]["index_status"], "indexed")
        self.assertEqual(client.get("/rules").json()["chapters"][0]["rules"][0]["index_status"], "indexed")

        with self.repository.cursor() as cursor:
            cursor.execute("ALTER TABLE hs_reg_chunks RENAME TO temporarily_unavailable_chunks")
        self.store.database_url = make_dsn(self.dsn, options=f"-c search_path={self.schema}")
        response = client.get("/uploaded-rules", headers=auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["rules"][0]["index_status"], "not_connected")

    def test_conflict_search_keeps_official_candidate_when_pdf_wins_mixed_top_k(self):
        from hsrule.conflict import ConflictAnalyzer
        from hsrule.official_indexer import index_regulation
        from hsrule.official_retrieval import HybridRetriever
        from hsrule.pdf_index import sync_documents
        from tests.test_official_chunking import regulation

        query = "academic waiver"
        official = regulation("제 7 조 (등록) Regulations allow an academic waiver after review.")
        self.upload("academic waiver academic waiver academic waiver")

        class RankedEmbeddings(FakeEmbeddings):
            @staticmethod
            def _vector(text):
                official = "한성대학교" in text
                return [float(not official), float(official)] + [0.0] * 382

        embeddings = RankedEmbeddings(query + official["text"])
        index_regulation(official, self.repository, embeddings)
        sync_documents(self.store, self.repository, embeddings)
        searcher = HybridRetriever(self.repository, embeddings, k=1, candidates=1)
        self.assertEqual([hit["source_kind"] for hit in searcher.search(query)], ["pdf"])

        analyzer = ConflictAnalyzer(object(), searcher, per_passage=1)
        hits = analyzer._search(query, include_private=True)
        self.assertEqual([hit["regulation_id"] for hit in hits], [official["regulation_id"]])

    def test_database_rejects_pdf_chunks_without_pages(self):
        import psycopg2

        with self.assertRaises(psycopg2.errors.CheckViolation), self.repository.cursor() as cursor:
            cursor.execute("ALTER TABLE hs_reg_chunks VALIDATE CONSTRAINT hs_reg_chunks_source_kind")
            cursor.execute("""INSERT INTO hs_reg_revisions (revision_id, regulation_id, title, official_url, text_hash,
                              visibility, is_current, embedding_model, chunk_params, chunk_count)
                              VALUES ('pdf-x:1', 'pdf-x', 't', '/documents/x/file', 'h', 'public', true, 'm', '{}', 1)""")
            cursor.execute("""INSERT INTO hs_reg_chunks (id, revision_id, ordinal, regulation_id, article_id, kind,
                              chapter, source_start, source_end, content, embedding_text, search_text, refs, deleted,
                              visibility, searchable, embedding, source_kind)
                              VALUES ('pdf-x:1:0', 'pdf-x:1', 0, 'pdf-x', '', 'preamble', '', 0, 1, 'a', 'a', 'a',
                              '[]', false, 'public', true, %s::vector, 'pdf')""", (str([0.1] * 384),))


if __name__ == "__main__":
    unittest.main()
