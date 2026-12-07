"""공식 규정 목록·원문·개정·조문 조회 API (#19). 격리 PostgreSQL에서 테스트마다 새 스키마를 만든다."""
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from test_official_source_store import abolished_item, fixture_item, make_item, meta
from test_web_api import CONFLICT_SCOPE, PUBLIC, FixtureStore, OfficialFixture, RagFixture
from test_web_auth import PASSWORD, configured_client

DSN = os.getenv("HSRULE_TEST_DATABASE_URL") or os.getenv("HSRULE_WEB_TEST_DSN")
OFFICIAL = "https://rule.hansung.ac.kr/"


def snapshot_of(items, run_id, generated_at, *, complete=True, reasons=(), carried=(), subset=False):
    regulations = list(items) + [dict(item, carried_over=True) for item in carried]
    return {"schema_version": 1, "run_id": run_id, "generated_at": generated_at, "today": generated_at[:10],
            "complete": complete, "incomplete_reasons": list(reasons), "subset": subset,
            "failures": [] if complete else [{"regulation_id": "99", "code": "title_mismatch"}],
            "held": [], "counts": {"published": len(regulations)}, "regulations": regulations}


@unittest.skipUnless(DSN, "set HSRULE_TEST_DATABASE_URL (or HSRULE_WEB_TEST_DSN) to a disposable PostgreSQL")
class OfficialApiTests(unittest.TestCase):
    def setUp(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extensions import make_dsn

        from hsrule_crawler.store import SourceStore

        self.psycopg2, self.sql = psycopg2, sql
        self.schema = "api_test_" + uuid4().hex
        self.admin_sql(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.admin_sql, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.dsn = make_dsn(DSN, options=f"-c search_path={self.schema}")
        self.store = SourceStore(self.dsn)
        self.store.initialize()
        self.pdfs = FixtureStore(self.enterContext(tempfile.TemporaryDirectory()))

    def admin_sql(self, statement, params=None):
        with closing(self.psycopg2.connect(DSN)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement, params)

    def client(self, dsn=None, **kwargs):
        from hsrule_web.official import OfficialSource

        kwargs.setdefault("document_store", self.pdfs)
        return configured_client(official_source=OfficialSource(dsn or self.dsn), **kwargs)

    def admin_headers(self, client):
        token = client.post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["code"], code)

    def seed(self):
        """20: 학칙 1453→1647(현재), 1700 예정. 21: 비공개. 22: 폐지. 23: 두 번째 스냅샷에서 목록에서 사라짐."""
        first = [fixture_item(1453, "2026-11-01T00:00:00+00:00"),
                 make_item(5, rid="21", fetched_at="2026-11-01T00:00:00+00:00", visibility="private",
                           code="3-1-2", path=["제3편 학사"]),
                 abolished_item(9, rid="22", fetched_at="2026-11-01T00:00:00+00:00"),
                 make_item(3, rid="23", fetched_at="2026-11-01T00:00:00+00:00", code="3-1-10", path=["제3편 학사"])]
        for item in first:
            self.store.save_item(item)
        self.store.record_snapshot(snapshot_of(first, "run-1", "2026-11-01T00:10:00+00:00"))
        latest = fixture_item(1647, "2026-11-30T00:00:00+00:00") | {
            "latest_history": 1700, "upcoming": [meta(1700, "2027-03-01")]}
        latest["revision"] = dict(latest["revision"])
        second = [latest, first[1] | {"fetched_at": "2026-11-30T00:00:00+00:00"},
                  first[2] | {"fetched_at": "2026-11-30T00:00:00+00:00"}]
        for item in second:
            self.store.save_item(item)
        return second

    # --- 목록 ----------------------------------------------------------------------------------------

    def test_rules_lists_official_regulations_by_part_and_keeps_uploaded_pdfs(self):
        second = self.seed()
        self.store.record_snapshot(snapshot_of(second, "run-2", "2026-11-30T00:10:00+00:00"))
        body = self.client().get("/rules").json()
        chapters = {c["chapter"]: c["rules"] for c in body["chapters"]}
        self.assertEqual(list(chapters), ["제2편 학칙", "업로드 규정"])  # path[0]이 없으면 '공식 규정'
        rule = chapters["제2편 학칙"][0]
        self.assertEqual(rule | {"effective_date": None}, {
            "kind": "official", "regulation_id": "20", "title": "한성대학교 학칙", "name": "한성대학교 학칙",
            "code": "2-1-1", "dept": "교무팀", "status": "in_force", "revision_id": "20:1647",
            "effective_date": None, "uploaded": False, "api_url": "/official/regulations/20",
            "url": "https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=20&SEQ_HISTORY=1647"})
        self.assertEqual(chapters["업로드 규정"][0]["kind"], "pdf")
        self.assertEqual(chapters["업로드 규정"][0]["id"], PUBLIC)
        # 비공개(21)·폐지(22)·목록에서 사라진 규정(23)은 공개 목록에 없다.
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["official"]["total"], 1)
        self.assertEqual(body["official"]["snapshot"]["run_id"], "run-2")
        self.assertTrue(body["official"]["snapshot"]["complete"])

    def test_rules_still_lists_pdfs_when_official_store_is_unavailable(self):
        from psycopg2.extensions import make_dsn

        empty = "api_empty_" + uuid4().hex
        self.admin_sql(self.sql.SQL("CREATE SCHEMA {}").format(self.sql.Identifier(empty)))
        self.addCleanup(self.admin_sql, self.sql.SQL("DROP SCHEMA {} CASCADE").format(self.sql.Identifier(empty)))
        client = self.client(make_dsn(DSN, options=f"-c search_path={empty}"))  # src_* 없음(init 전)
        body = client.get("/rules").json()
        self.assertEqual(body["official"], {"available": False, "snapshot": None, "total": 0})
        self.assertEqual([c["chapter"] for c in body["chapters"]], ["업로드 규정"])
        self.assert_error(client.get("/official/regulations"), 503, "official_unavailable")

    def test_rules_keeps_official_listing_when_the_pdf_store_fails(self):
        from hsrule_web.errors import APIError

        self.seed()

        class BrokenPdfs:
            def list(self, *, include_private=False):
                raise APIError(503, "documents_unavailable", "down")

        body = self.client(document_store=BrokenPdfs()).get("/rules").json()
        self.assertEqual(body["uploads"], {"available": False, "total": 0})
        self.assertTrue(body["official"]["available"])
        self.assertEqual([c["chapter"] for c in body["chapters"]], ["제2편 학칙", "제3편 학사"])

    def test_locked_tables_fail_fast_instead_of_hanging(self):
        import time

        self.seed()
        holder = self.psycopg2.connect(self.dsn)
        self.addCleanup(holder.close)
        holder.cursor().execute("LOCK TABLE src_regulations IN ACCESS EXCLUSIVE MODE")  # 마이그레이션·복원 중
        client = self.client()
        started = time.monotonic()
        self.assert_error(client.get("/official/regulations/20"), 503, "official_unavailable")
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(client.get("/rules").json()["official"]["available"], False)
        holder.rollback()
        self.assertEqual(client.get("/official/regulations/20").status_code, 200)

    def test_listing_filters_and_freshness(self):
        second = self.seed()
        client = self.client()
        # 스냅샷 반영 전(run-1만 반영): 23은 아직 목록에 있다.
        listed = client.get("/official/regulations").json()
        self.assertEqual([r["regulation_id"] for r in listed["regulations"]], ["20", "23"])
        self.store.record_snapshot(snapshot_of(second, "run-2", "2026-11-30T00:10:00+00:00",
                                               complete=False, reasons=["failures"]))
        listed = client.get("/official/regulations").json()
        self.assertEqual(listed["snapshot"]["complete"], False)
        self.assertEqual(listed["snapshot"]["incomplete_reasons"], ["failures"])
        self.assertEqual([r["regulation_id"] for r in listed["regulations"]], ["20"])
        everything = {r["regulation_id"]: r for r in client.get("/official/regulations?status=all").json()["regulations"]}
        self.assertEqual(sorted(everything, key=int), ["20", "22", "23"])
        self.assertEqual((everything["23"]["listed"], everything["20"]["listed"]), (False, True))
        abolished = client.get("/official/regulations?status=abolished").json()["regulations"]
        self.assertEqual([(r["regulation_id"], r["current"]) for r in abolished], [("22", None)])
        admin = client.get("/official/regulations", headers=self.admin_headers(client)).json()
        self.assertEqual([r["regulation_id"] for r in admin["regulations"]], ["20", "21"])
        self.assertEqual(client.get("/official/regulations?status=bogus").status_code, 422)

    def test_listing_before_any_snapshot_shows_everything_with_unknown_freshness(self):
        self.store.save_item(make_item(10))
        body = self.client().get("/official/regulations").json()
        self.assertIsNone(body["snapshot"])
        self.assertEqual([(r["regulation_id"], r["listed"]) for r in body["regulations"]], [("20", None)])

    # --- 상세·원문·조문 -------------------------------------------------------------------------------

    def test_regulation_detail_lists_revisions_with_server_built_urls(self):
        self.seed()
        detail = self.client().get("/official/regulations/20").json()
        self.assertEqual(detail["current"]["revision_id"], "20:1647")
        self.assertEqual([(r["history"], r["status"], r["has_text"]) for r in detail["revisions"]],
                         [(1700, "upcoming", False), (1647, "current", True), (1453, "superseded", True)])
        self.assertIsNone(detail["revisions"][0]["api_url"])
        for revision in detail["revisions"]:
            self.assertTrue(revision["official_url"].startswith(OFFICIAL))
            self.assertTrue(revision["api_url"] is None or revision["api_url"].startswith("/official/"))

    def test_revision_text_and_articles(self):
        self.seed()
        client = self.client()
        current = client.get("/official/regulations/20/current").json()
        self.assertEqual(current["revision"]["history"], 1647)
        old = client.get("/official/regulations/20/revisions/1453").json()
        self.assertEqual(old["revision"]["status"], "superseded")
        self.assertNotEqual(old["text"], current["text"])
        for article in current["articles"]:
            self.assertTrue(current["text"][article["start"]:article["end"]].startswith(article["heading"]))
        article = current["articles"][0]
        response = client.get(article["api_url"])
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["text"], current["text"][article["start"]:article["end"]])
        self.assertEqual(body["article"]["label"], article["label"])

    def test_label_with_hash_and_parentheses_is_addressable(self):
        item = make_item(10)
        item["articles"][1]["label"] = "제1조#2"  # 같은 조 번호 반복(#17)
        item["articles"][2]["label"] = "부칙(2026.4.21.공포)"
        self.store.save_item(item)
        client = self.client()
        for label in ("제1조#2", "부칙(2026.4.21.공포)"):
            api_url = f"/official/regulations/20/revisions/10/articles/{quote(label, safe='')}"
            listed_url = next(a["api_url"] for a in client.get("/official/regulations/20/current").json()["articles"]
                              if a["label"] == label)
            self.assertEqual(listed_url, api_url)
            self.assertEqual(client.get(api_url).json()["article"]["label"], label)

    def test_missing_and_invalid_identifiers_are_rejected(self):
        self.seed()
        client = self.client()
        self.assert_error(client.get("/official/regulations/999"), 404, "official_regulation_not_found")
        self.assert_error(client.get("/official/regulations/21"), 404, "official_regulation_not_found")  # 비공개
        self.assert_error(client.get("/official/regulations/20/revisions/1"), 404, "official_revision_not_found")
        self.assert_error(client.get("/official/regulations/20/revisions/1700"), 404,
                          "official_revision_text_not_found")  # 시행 예정: 메타만 있다
        self.assert_error(client.get("/official/regulations/22/current"), 404, "official_revision_not_found")
        self.assert_error(client.get("/official/regulations/20/revisions/1647/articles/%EC%A0%9C999%EC%A1%B0"),
                          404, "official_article_not_found")
        for path in ("/official/regulations/020", "/official/regulations/abc", "/official/regulations/20/revisions/0",
                     "/official/regulations/20/revisions/99999999999",
                     "/official/regulations/20/revisions/1647/articles/" + "x" * 65):
            self.assertEqual(client.get(path).status_code, 422, path)
        admin = self.admin_headers(client)
        self.assertEqual(client.get("/official/regulations/21", headers=admin).status_code, 200)

    # --- 스냅샷 반영·권한 -----------------------------------------------------------------------------

    def test_record_snapshot_rules(self):
        from hsrule_crawler.store import SourceStoreError

        second = self.seed()
        snapshot = snapshot_of(second, "run-2", "2026-11-30T00:10:00+00:00")
        self.assertEqual(self.store.record_snapshot(snapshot)["result"], "recorded")
        self.assertEqual(self.store.record_snapshot(snapshot)["result"], "unchanged")
        cases = [
            ("stale_snapshot", snapshot_of(second, "run-old", "2026-11-15T00:00:00+00:00")),
            ("subset_snapshot", snapshot_of(second[:1], "run-sub", "2026-12-01T00:00:00+00:00", subset=True)),
            ("snapshot_not_saved", snapshot_of(second + [make_item(1, rid="77")], "run-3", "2026-12-01T00:00:00+00:00")),
            ("invalid_snapshot", snapshot | {"schema_version": 2, "run_id": "run-4", "generated_at": "2026-12-02T00:00:00+00:00"}),
        ]
        for code, bad in cases:
            with self.subTest(code=code), self.assertRaises(SourceStoreError) as caught:
                self.store.record_snapshot(bad)
            self.assertEqual(caught.exception.code, code)
        # 옮겨 실은 항목(carried_over)도 목록에 실린 것으로 본다.
        carried = snapshot_of(second[1:], "run-5", "2026-12-03T00:00:00+00:00", complete=False,
                              reasons=["failures"], carried=second[:1])
        self.store.record_snapshot(carried)
        self.assertEqual([r["regulation_id"] for r in self.client().get("/official/regulations").json()["regulations"]],
                         ["20"])

    def test_store_cli_records_snapshot_only_when_every_item_saved(self):
        from hsrule_crawler.store import main

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "latest.json"
            ok = snapshot_of([make_item(10)], "run-a", "2026-11-30T00:10:00+00:00")
            path.write_text(json.dumps(ok, ensure_ascii=False))
            self.assertEqual(main(["--database-url", self.dsn, "save", str(path)]), 0)
            changed = make_item(10, text="규정\n제 1 조 (목적) 다른 본문\n제 2 조 (정의) 본문\n부 칙\n시행",
                                fetched_at="2026-12-01T00:00:00+00:00")  # 같은 개정의 본문 변경 → content_changed
            path.write_text(json.dumps(snapshot_of([changed], "run-b", "2026-12-01T00:10:00+00:00"),
                                       ensure_ascii=False))
            self.assertEqual(main(["--database-url", self.dsn, "save", str(path)]), 1)
        snapshot = self.client().get("/official/regulations").json()["snapshot"]
        self.assertEqual(snapshot["run_id"], "run-a")  # 실패한 반영은 기록하지 않는다

    def test_app_role_reads_only(self):
        from psycopg2.extensions import make_dsn

        self.seed()
        role, password = "src_reader_" + uuid4().hex[:8], uuid4().hex
        self.admin_sql(self.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            self.sql.Identifier(role), self.sql.Literal(password)))
        self.addCleanup(self.admin_sql, self.sql.SQL("DROP ROLE {}").format(self.sql.Identifier(role)))
        self.addCleanup(self.admin_sql, self.sql.SQL("DROP OWNED BY {}").format(self.sql.Identifier(role)))
        reader = make_dsn(self.dsn, user=role, password=password)
        self.assert_error(self.client(reader).get("/official/regulations/20"), 503, "official_unavailable")
        self.store.grant_read_role(role)
        self.assertEqual(self.client(reader).get("/official/regulations/20/current").status_code, 200)
        with closing(self.psycopg2.connect(reader)) as conn, conn.cursor() as cur:
            for statement in ("INSERT INTO src_snapshots (run_id, generated_at, today, complete, regulation_count)"
                              " VALUES ('x', now(), now(), true, 0)",
                              "UPDATE src_regulations SET title = 'x'", "DELETE FROM src_articles"):
                with self.subTest(statement=statement[:30]), self.assertRaises(self.psycopg2.errors.InsufficientPrivilege):
                    cur.execute(statement)
                conn.rollback()

    # --- 질의 출처 (#66) ------------------------------------------------------------------------------

    def answering_client(self, hits, citations=("S1",), **kwargs):
        """실제 RegulationAdapter에 대역 모델·검색기를 넣은 앱. 검색 결과는 색인과 같은 청킹 코드로 만든다."""
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage

        from hsrule.adapter import RegulationAdapter
        from test_chains import StubSearcher

        answer = json.dumps({"found": True, "answer": "근거 조항에 따라 가능합니다.", "citations": list(citations),
                             "followups": []}, ensure_ascii=False)
        model = GenericFakeChatModel(messages=iter([AIMessage(answer)]))
        return self.client(rag_backend=RegulationAdapter(model, StubSearcher(hits)), **kwargs)

    def test_query_with_official_html_sources_returns_verified_articles(self):
        second = self.seed()
        hits = official_hits(second[0])
        article = next(h for h in hits if h["article_id"].startswith("제"))
        addendum = next(h for h in hits if h["article_id"].startswith("부칙"))
        client = self.answering_client([article, addendum], citations=("S1", "S2"))
        response = client.post("/query", json={"question": "휴학은 언제 할 수 있나요?"})
        self.assertEqual(response.status_code, 200, response.text)  # 수정 전: 502 rag_invalid_response
        body = response.json()
        current = client.get("/official/regulations/20/current").json()
        labels = {a["label"] for a in current["articles"]}
        for source, hit in zip(body["sources"], [article, addendum]):
            with self.subTest(article=hit["article_id"]):
                self.assertEqual(source["kind"], "official_html")
                self.assertEqual((source["regulation_id"], source["revision_id"], source["history"]),
                                 ("20", "20:1647", 1647))
                self.assertEqual(source["title"], "한성대학교 학칙")
                self.assertEqual(source["url"], "https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=20&SEQ_HISTORY=1647")
                self.assertNotIn("page_start", source)
                self.assertEqual(current["text"][source["start"]:source["end"]], hit["content"])
                self.assertIn(source["article"], labels)
                self.assertTrue(hit["article_id"].startswith(source["article"]))  # 부칙 안의 조는 그 부칙
                self.assertEqual(client.get(source["api_url"]).json()["article"]["label"], source["article"])
                self.assertEqual(source["score"], 0.8)
        folder = Path(__file__).with_name("fixtures") / "contracts"
        expected = json.loads((folder / "official_query.json").read_text(encoding="utf-8"))
        self.assertEqual(key_shape(expected), key_shape(body))
        # 리포트에는 가짜 페이지 없이 조문·시행일·공식 원문 주소를 적는다.
        export = {"content": body["answer"], "question": "휴학", "sources": body["sources"]}
        pdf = client.post("/export/pdf", json=export)
        self.assertEqual((pdf.status_code, pdf.content[:4]), (200, b"%PDF"), pdf.text[:200])
        docx = client.post("/export/docx", json=export)
        self.assertEqual(docx.status_code, 200, docx.text)
        text = docx_text(docx.content)
        self.assertIn(f"한성대학교 학칙 {body['sources'][0]['article']} (공식 규정, 시행 ", text)
        self.assertIn(body["sources"][0]["url"].replace("&", "&amp;"), text)
        self.assertNotIn("(p. ", text)
        forged = dict(body["sources"][0], url="https://evil.example/")
        self.assertEqual(client.post("/export/docx", json=export | {"sources": [forged]}).status_code, 422)
        wrong_revision = dict(body["sources"][0], revision_api_url="/official/regulations/20/revisions/1453")
        self.assertEqual(client.post("/export/docx", json=export | {"sources": [wrong_revision]}).status_code, 422)

    def test_query_rejects_official_sources_not_backed_by_the_source_db(self):
        second = self.seed()
        hits = official_hits(second[0])
        current = self.client().get("/official/regulations/20/current").json()
        index = next(i for i, a in enumerate(current["articles"]) if a["kind"] == "article")
        article = next(h for h in hits if h["article_id"] == current["articles"][index]["label"])
        far = current["articles"][index + 3]["label"]
        # 21: 현재 시행 중이지만 비공개(색인의 공개 표시가 낡은 경우). make_item의 부칙은 사이트 ID가 비어 있어 채운다.
        private_item = second[1] | {"articles": [dict(a, id=a["id"] or "addendum") for a in second[1]["articles"]]}
        private = official_hits(private_item)[1]
        cases = {
            "없는 조문": dict(article, article_id="제999조"),
            "다른 조문 라벨": dict(article, article_id=far),
            "조문 밖 구간이라고 주장": dict(article, article_id=""),
            "이전 개정": dict(article, revision_id="20:1453"),
            "시행 예정 개정(본문 없음)": dict(article, revision_id="20:1700"),
            "없는 개정": dict(article, revision_id="20:9999"),
            "다른 규정의 개정": dict(article, regulation_id="23"),
            "폐지 규정": dict(article, regulation_id="22", revision_id="22:9"),
            "본문 밖 범위": dict(article, source_end=len(current["text"]) + 1),
            "빈 범위": dict(article, source_end=article["source_start"]),
            "비공개 규정": private,
        }
        for name, hit in cases.items():
            with self.subTest(name):
                response = self.answering_client([hit]).post("/query", json={"question": "휴학?"})
                self.assert_error(response, 502, "rag_invalid_response")
        # 출처 하나라도 허용되지 않으면 전체 응답을 거부한다.
        response = self.answering_client([article, cases["없는 조문"]], citations=("S1", "S2")).post(
            "/query", json={"question": "휴학?"})
        self.assert_error(response, 502, "rag_invalid_response")
        self.assertEqual(self.answering_client([article]).post("/query", json={"question": "휴학?"}).status_code, 200)

    def test_query_rejects_old_excerpt_after_same_revision_is_replaced(self):
        item = make_item()
        item["articles"][-1]["id"] = "addendum"
        self.store.save_item(item)
        original = next(h for h in official_hits(item) if h["article_id"] == "제2조")
        request = {"question": "제2조의 정의는?"}
        self.assertEqual(self.answering_client([original]).post("/query", json=request).status_code, 200)

        corrected_text = item["text"].replace("본문", "수정")
        corrected = item | {"text": corrected_text, "content_hash": hashlib.sha256(corrected_text.encode()).hexdigest(),
                            "fetched_at": "2026-12-01T00:00:00+00:00"}
        self.store.save_item(corrected, replace_content=True)
        stale = self.answering_client([original]).post("/query", json=request)
        self.assert_error(stale, 502, "rag_invalid_response")

        refreshed = next(h for h in official_hits(corrected) if h["article_id"] == "제2조")
        fresh = self.answering_client([refreshed]).post("/query", json=request)
        self.assertEqual(fresh.status_code, 200, fresh.text)
        self.assertNotIn("revision_api_url", fresh.json()["sources"][0])

    def test_query_links_to_full_revision_for_an_excerpt_with_chapter_context(self):
        item = self.seed()[0]
        hit = next(h for h in official_hits(item) if h["article_id"] == "제1조")
        client = self.answering_client([hit])
        response = client.post("/query", json={"question": "학칙 제1조의 목적은?"})
        self.assertEqual(response.status_code, 200, response.text)
        source = response.json()["sources"][0]
        article = client.get(source["api_url"]).json()
        self.assertEqual(article["article"]["label"], "제1조")
        self.assertLess(source["start"], article["article"]["start"])
        self.assertEqual(source.get("revision_api_url"), "/official/regulations/20/revisions/1647")
        revision = client.get(source["revision_api_url"]).json()
        self.assertEqual(revision["text"][source["start"]:source["end"]], hit["content"])

    def test_query_checks_each_source_kind_against_its_own_store(self):
        from hsrule_web.official import OfficialSource
        from psycopg2.extensions import make_dsn

        second = self.seed()
        hit = official_hits(second[0])[1]
        official = {k: v for k, v in hit.items() if k != "content"}
        official = dict(official, source_kind="official_html", score=None,
                        source_sha256=hashlib.sha256(hit["content"].encode()).hexdigest())
        pdf = {"document_id": PUBLIC, "page_start": 1, "page_end": 1}

        class Backend:
            def __init__(self, sources):
                self.sources = sources

            def answer(self, question, messages, include_private=False, *, language="ko"):
                return {"answer": "답변", "found": True, "followups": [], "sources": self.sources}

        both = self.client(rag_backend=Backend([official, pdf])).post("/query", json={"question": "q"})
        self.assertEqual(both.status_code, 200, both.text)
        self.assertEqual([s["kind"] for s in both.json()["sources"]], ["official_html", "pdf"])
        # 쓰지 않는 저장소가 없거나 고장이어도 답변은 낸다. 필요한 저장소가 없으면 503이다.
        self.assertEqual(configured_client(document_store=self.pdfs, rag_backend=Backend([pdf])).post(
            "/query", json={"question": "q"}).status_code, 200)
        self.assert_error(configured_client(document_store=self.pdfs, rag_backend=Backend([official])).post(
            "/query", json={"question": "q"}), 503, "official_not_configured")
        empty = "api_empty_" + uuid4().hex
        self.admin_sql(self.sql.SQL("CREATE SCHEMA {}").format(self.sql.Identifier(empty)))
        self.addCleanup(self.admin_sql, self.sql.SQL("DROP SCHEMA {} CASCADE").format(self.sql.Identifier(empty)))
        broken = configured_client(document_store=self.pdfs, rag_backend=Backend([official]),
                                   official_source=OfficialSource(make_dsn(DSN, options=f"-c search_path={empty}")))
        self.assert_error(broken.post("/query", json={"question": "q"}), 503, "official_unavailable")

    # --- 충돌 분석 근거·범위 (#67) ---------------------------------------------------------------------

    def conflict_client(self, hits, finding):
        """실제 RegulationAdapter(ConflictAnalyzer)에 대역 모델·검색기를 넣은 앱."""
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage

        from hsrule.adapter import RegulationAdapter
        from test_chains import StubSearcher

        model = GenericFakeChatModel(messages=iter([AIMessage(json.dumps(finding, ensure_ascii=False))]))
        return self.client(rag_backend=RegulationAdapter(model, StubSearcher(hits)))

    def analyze(self, client, text="본 지침은 5학기에 조기졸업을 허용한다.", **data):
        return client.post("/conflict/", headers=self.admin_headers(client), data=data,
                           files={"file": ("지침.txt", text.encode())})

    def test_conflict_keeps_scope_and_verified_evidence(self):
        second = self.seed()
        hit = next(h for h in official_hits(second[0]) if h["article_id"].startswith("제"))
        # 색인에 남은 제목이 원천 DB와 달라도(같은 개정에서 제목만 교정, #55) 응답은 원천 DB 제목만 쓴다.
        client = self.conflict_client([dict(hit, title="낡은 색인 제목")], FINDING)
        response = self.analyze(client)
        self.assertEqual(response.status_code, 200, response.text)  # 수정 전: scope·근거가 응답에서 빠졌다
        self.assertNotIn("낡은 색인 제목", response.text)
        body = response.json()
        conflict, detail = body["conflicts"][0], body["recommendation_details"][0]
        for item in (conflict, detail):
            evidence = item["evidence"]
            self.assertEqual((item["regulation"], item["article"]), ("한성대학교 학칙", hit["article_id"]))
            self.assertEqual((evidence["regulation_id"], evidence["revision_id"], evidence["history"]),
                             ("20", "20:1647", 1647))
            self.assertEqual(evidence["url"],
                             "https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=20&SEQ_HISTORY=1647")
            self.assertEqual(client.get(evidence["api_url"]).json()["article"]["label"], hit["article_id"])
            self.assertEqual(evidence["chunk_id"], hit["id"])
            self.assertTrue(" ".join(hit["content"].split()).startswith(evidence["regulation_excerpt"].rstrip("…")))
            revision = client.get(evidence["revision_api_url"]).json()
            self.assertEqual(revision["text"][evidence["start"]:evidence["end"]], hit["content"])
            self.assertNotIn("source_sha256", evidence)
        self.assertEqual((conflict["severity"], conflict["evidence"]["document_passage"]), ("높음", "P1"))
        self.assertIn("5학기", conflict["evidence"]["document_excerpt"])
        self.assertEqual(body["recommendations"], f"- 7학기로 고친다 (근거: 한성대학교 학칙 {hit['article_id']})")
        self.assertEqual(body["summary"], "문단 1개 중 1개를 검토했고 충돌 가능성 1건을 찾았습니다. "
                                          f"한성대학교 학칙 {hit['article_id']}: 5학기 조기졸업은 규정과 다르다.")
        scope = body["scope"]
        self.assertEqual((scope["passages_total"], scope["passages_analyzed"], scope["complete"]), (1, 1, True))
        self.assertEqual(scope["limits"]["max_batches"], 8)
        folder = Path(__file__).with_name("fixtures") / "contracts"
        expected = json.loads((folder / "conflict_response.json").read_text(encoding="utf-8"))
        self.assertEqual(key_shape(expected), key_shape(body))
        # 영어 요청이면 권고 문자열도 영어 표기다.
        english = self.analyze(self.conflict_client([hit], FINDING), language="en").json()
        self.assertTrue(english["recommendations"].startswith(
            "- Review the requirements in the cited official rule when revising this document. (basis: "))

    def test_conflict_keeps_verified_results_when_a_later_batch_hits_model_quota(self):
        from groq import RateLimitError
        from httpx import Request, Response
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        from langchain_core.messages import AIMessage

        from hsrule.adapter import RegulationAdapter
        from test_chains import StubSearcher

        item = self.seed()[0]
        hit = next(hit for hit in official_hits(item) if hit["article_id"].startswith("제"))
        passages = "본 지침은 5학기에 조기졸업을 허용한다.\n\n이 문단은 아직 검토하지 않았다."
        request = Request("POST", "https://provider.test/chat")
        response = Response(429, request=request, headers={"Retry-After": "600"})

        def recognize_batches(successful_batches):
            pending = successful_batches

            class LimitedModel(GenericFakeChatModel):
                def _generate(self, *args, **kwargs):
                    nonlocal pending
                    if not pending:
                        raise RateLimitError("model quota", response=response, body=None)
                    pending -= 1
                    return super()._generate(*args, **kwargs)

            model = LimitedModel(messages=iter([AIMessage(json.dumps(FINDING))]))
            adapter = RegulationAdapter(model, StubSearcher([hit]))
            adapter._conflicts.batch_chars = 30
            return self.analyze(self.client(rag_backend=adapter), passages)

        initial_failure = recognize_batches(0)
        self.assertEqual(initial_failure.status_code, 503)
        self.assertEqual(initial_failure.json()["code"], "rag_rate_limited")
        self.assertEqual(initial_failure.headers["Retry-After"], "600")

        result = recognize_batches(1)
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        scope = body["scope"]
        self.assertEqual((scope["passages_analyzed"], scope["passages_total"]), (1, 2))
        self.assertEqual((scope["stopped_for_rate_limit"], scope["stopped_for_time"], scope["complete"]),
                         (True, False, False))
        self.assertIn("모델 호출 한도", body["summary"])
        self.assertEqual(body["conflicts"][0]["evidence"]["document_passage"], "P1")
        self.assertEqual(body["conflicts"][0]["evidence"]["article"], hit["article_id"])
        self.assertEqual(body["recommendation_details"][0]["evidence"]["article"], hit["article_id"])

    def test_conflict_reports_unreviewed_passages_as_incomplete(self):
        self.seed()
        # 후보 없는 문단: 모델을 부르지 않고 '판단하지 않음'으로 남긴다. 충돌 0건이어도 complete=false다.
        body = self.analyze(self.conflict_client([], FINDING)).json()
        self.assertEqual((body["conflicts"], body["scope"]["passages_without_candidates"], body["scope"]["complete"]),
                         ([], 1, False))
        self.assertIn("판단하지 않았습니다", body["summary"])

    def test_conflict_marks_discarded_findings_as_incomplete(self):
        item = self.seed()[0]
        hit = next(h for h in official_hits(item) if h["article_id"] == "제1조")
        finding = FINDING | {"conflicts": [dict(FINDING["conflicts"][0], candidate="C2")],
                             "recommendations": []}
        response = self.analyze(self.conflict_client([hit], finding))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["conflicts"], [])
        self.assertEqual(body["scope"]["dropped_findings"], 1)
        self.assertEqual(body["scope"]["excluded_findings"],
                         [{"document_passage": "P1", "reason": "unmatched_regulation"}])
        self.assertFalse(body["scope"]["complete"])
        self.assertIn("지적 1건", body["summary"])

    def test_conflict_rejects_old_evidence_after_same_revision_is_replaced(self):
        item = make_item()
        item["articles"][-1]["id"] = "addendum"
        self.store.save_item(item)
        original = next(h for h in official_hits(item) if h["article_id"] == "제2조")
        first = self.analyze(self.conflict_client([original], FINDING))
        self.assertEqual(first.status_code, 200, first.text)

        corrected_text = item["text"].replace("본문", "수정")
        corrected = item | {"text": corrected_text, "content_hash": hashlib.sha256(corrected_text.encode()).hexdigest(),
                            "fetched_at": "2026-12-01T00:00:00+00:00"}
        self.store.save_item(corrected, replace_content=True)
        stale = self.analyze(self.conflict_client([original], FINDING))
        self.assert_error(stale, 502, "rag_invalid_response")

        refreshed = next(h for h in official_hits(corrected) if h["article_id"] == "제2조")
        fresh = self.analyze(self.conflict_client([refreshed], FINDING))
        self.assertEqual(fresh.status_code, 200, fresh.text)
        evidence = fresh.json()["conflicts"][0]["evidence"]
        self.assertIn("수정", evidence["regulation_excerpt"])

    def test_conflict_rejects_evidence_not_backed_by_the_source_db(self):
        second = self.seed()
        hit = next(h for h in official_hits(second[0]) if h["article_id"].startswith("제"))
        private_item = second[1] | {"articles": [dict(a, id=a["id"] or "addendum") for a in second[1]["articles"]]}
        private = official_hits(private_item)[1]
        for name, bad, status in [
            ("없는 조문", dict(hit, article_id="제999조"), 502),
            ("이전 개정", dict(hit, revision_id="20:1453"), 502),
            ("시행 예정 개정", dict(hit, revision_id="20:1700"), 502),
            ("없는 개정", dict(hit, revision_id="20:9999"), 502),
            ("폐지 규정", dict(hit, regulation_id="22", revision_id="22:9"), 502),
            ("다른 규정의 개정", dict(hit, regulation_id="23"), 502),
            ("비공개 규정(관리자 분석은 허용)", private, 200),
        ]:
            with self.subTest(name):
                response = self.analyze(self.conflict_client([bad], FINDING))
                self.assertEqual(response.status_code, status, response.text)
                if status == 502:
                    self.assertEqual(response.json()["code"], "rag_invalid_response")

    def test_conflict_needs_the_source_db_before_calling_the_model(self):
        rag = RagFixture()
        client = configured_client(document_store=self.pdfs, rag_backend=rag)
        response = self.analyze(client)
        self.assert_error(response, 503, "official_not_configured")
        self.assertIsNone(rag.conflict_input)  # 모델(분석)을 부르지 않았다

    # --- 공유 예시 ---------------------------------------------------------------------------------

    def test_examples_match_api_response_shape(self):
        """tests/fixtures/contracts/official_*.json은 프론트(IVEhades)·RAG(sumiiniee)와 공유하는 응답 예시다.
        API 응답의 키 구조가 바뀌면 실패한다. 예시와 docs/api-contract.md를 함께 고치고 팀에 알린다."""
        second = self.seed()
        self.store.record_snapshot(snapshot_of(second, "run-2", "2026-11-30T00:10:00+00:00"))
        client = self.client()
        current = client.get("/official/regulations/20/current").json()
        responses = {
            "official_rules.json": client.get("/rules").json(),
            "official_regulation.json": client.get("/official/regulations/20").json(),
            "official_revision.json": current,
            "official_article.json": client.get(current["articles"][0]["api_url"]).json(),
        }
        folder = Path(__file__).with_name("fixtures") / "contracts"
        for name, actual in responses.items():
            expected = json.loads((folder / name).read_text(encoding="utf-8"))
            if name == "official_rules.json":  # 예시는 공식 장만 담는다
                actual = actual | {"chapters": [c for c in actual["chapters"] if c["rules"][0]["kind"] == "official"]}
            with self.subTest(name=name):
                self.assertEqual(key_shape(expected), key_shape(actual))


FINDING = {"summary": "충돌 1건",
           "conflicts": [{"passage": "P1", "candidate": "C1", "issue": "5학기 조기졸업은 규정과 다르다.", "severity": "high"}],
           "recommendations": [{"candidate": "C1", "text": "7학기로 고친다"}]}


def official_hits(item, visibility="public"):
    """색인기(#23·#60)와 같은 청킹 코드로 만든 검색 결과. 실제 색인이 내는 출처 키·범위와 같다."""
    from hsrule.official_chunking import chunk_regulation
    from test_official_chunking import local_tokenizer

    chunks = chunk_regulation(item, local_tokenizer(item["text"]))
    return [{"content": c["content"], "id": c["id"], "regulation_id": c["regulation_id"],
             "revision_id": c["revision_id"], "title": item["title"], "article_id": c["article_id"],
             "official_url": c["official_url"], "source_start": c["source_start"], "source_end": c["source_end"],
             "visibility": visibility, "cosine": 0.8} for c in chunks if not c["deleted"]]


def docx_text(content: bytes) -> str:
    from zipfile import ZipFile
    import io

    return ZipFile(io.BytesIO(content)).read("word/document.xml").decode("utf-8")


def key_shape(value):
    """값이 아니라 키 구조만 비교한다(목록은 첫 항목)."""
    if isinstance(value, dict):
        return {key: key_shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [key_shape(value[0])] if value and isinstance(value[0], (dict, list)) else []
    return None


class SessionDsnTests(unittest.TestCase):
    def test_timeouts_are_added_without_dropping_existing_options(self):
        from psycopg2.extensions import parse_dsn

        from hsrule_web.official import SESSION_OPTIONS, session_dsn

        params = parse_dsn(session_dsn("postgresql://u:p@db:5432/app?options=-c%20search_path%3Dsrc&sslmode=require"))
        self.assertEqual(params["options"], SESSION_OPTIONS + " -c search_path=src")
        self.assertEqual((params["sslmode"], params["dbname"], params["connect_timeout"]), ("require", "app", "3"))
        self.assertEqual(parse_dsn(session_dsn("dbname=app connect_timeout=1"))["connect_timeout"], "1")


class CodeOrderTests(unittest.TestCase):
    def test_codes_sort_numerically(self):
        from server import code_key

        rows = [{"code": c, "regulation_id": str(i)} for i, c in enumerate(["2-1-10", "2-1-2", "", "10-1", "2-1"], 1)]
        self.assertEqual([r["code"] for r in sorted(rows, key=code_key)], ["2-1", "2-1-2", "2-1-10", "10-1", ""])


if __name__ == "__main__":
    unittest.main()


class CitationRuleTests(unittest.TestCase):
    """verify_citation 규칙(#66). 본문 100자: 제1조 [10,30), 제2조 [30,60), 부칙#1 [70,90), 뒤는 별표."""

    REVISION = {"regulation_id": "20", "history": 7, "revision_status": "current", "effective_date": None,
                "text_length": 100, "title": "학칙", "visibility": "public", "status": "in_force",
                "articles": [{"label": "제1조", "kind": "article", "start_offset": 10, "end_offset": 30},
                             {"label": "제2조", "kind": "article", "start_offset": 30, "end_offset": 60},
                             {"label": "부칙#1", "kind": "addendum", "start_offset": 70, "end_offset": 90}]}

    def check(self, label, start, end, include_private=False, **changes):
        from hsrule_web.contracts import OfficialSourceReference
        from hsrule_web.official import verify_citation

        digest = hashlib.sha256(("가" * (end - start)).encode()).hexdigest()
        reference = OfficialSourceReference(source_kind="official_html", regulation_id="20", revision_id="20:7",
                                            article_id=label, source_start=start, source_end=end, source_sha256=digest)
        revision = self.REVISION | {"excerpt_hashes": {(start, end): digest}} | changes
        item = verify_citation(reference, revision, article_id=reference.article_id, include_private=include_private)
        return None if item is None else item["article"] or ""

    def test_accepted(self):
        for args, article in [(("제1조", 0, 20), "제1조"),  # 앞의 장 제목부터 시작하는 청크
                              (("제 2 조", 30, 60), "제2조"), (("제2조", 60, 70), "제2조"),
                              (("부칙#1", 62, 68), "부칙#1"), (("부칙#1제2조", 75, 90), "부칙#1"),
                              (("", 0, 8), ""), (("별표/서식", 90, 100), "")]:
            with self.subTest(args=args):
                self.assertEqual(self.check(*args), article)
        self.assertEqual(self.check("제1조", 10, 20, include_private=True, visibility="private"), "제1조")

    def test_rejected(self):
        for args, changes in [(("제2조", 10, 20), {}), (("제1조", 25, 40), {}), (("제1조", 10, 20), {"text_length": 15}),
                              (("", 25, 35), {}), (("제9조", 0, 8), {}), (("부칙", 92, 100), {}),
                              (("부칙#1제2조x", 75, 85), {}), (("부칙#10제2조", 75, 85), {}),
                              (("제1조", 10, 20), {"revision_status": "superseded"}),
                              (("제1조", 10, 20), {"text_length": None}),
                              (("제1조", 10, 20), {"visibility": "private"}),
                              (("제1조", 10, 20), {"status": "abolished"}),
                              (("제1조", 10, 20), {"regulation_id": "21"})]:
            with self.subTest(args=args, changes=changes):
                self.assertIsNone(self.check(*args, **changes))


class ConflictContractTests(unittest.TestCase):
    """어댑터 출력 형식 검사(#67). 원천 DB 대역(OfficialFixture)으로 DB 없이 돈다."""

    def post(self, change):
        class Rag(RagFixture):
            def analyze_conflict(inner, *args, **kwargs):
                return change(RagFixture.analyze_conflict(inner, *args, **kwargs))

        client = configured_client(document_store=None, rag_backend=Rag(), official_source=OfficialFixture())
        token = client.post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        return client.post("/conflict/", headers={"Authorization": f"Bearer {token}"},
                           files={"file": ("a.txt", "문서".encode())})

    def test_scope_flags_survive_serialization(self):
        partial = CONFLICT_SCOPE | {"passages_total": 9, "batches_total": 9, "characters_total": 50,
                                    "truncated": True, "stopped_for_time": True, "dropped_findings": 2,
                                    "dropped_recommendations": 1}
        body = self.post(lambda p: p | {"scope": partial, "conflicts": [], "recommendation_details": []}).json()
        self.assertEqual(body["scope"], partial | {"complete": False, "stopped_for_rate_limit": False,
                                                  "excluded_findings": []})
        self.assertEqual((body["conflicts"], body["recommendations"]), ([], ""))
        complete = self.post(lambda p: p).json()["scope"]
        self.assertTrue(complete["complete"])
        # 분량 한도로만 잘린 경우(시간 중단 없음), 분석하지 못한 문단이 남은 경우도 미완료다.
        for change in ({"truncated": True},  # 어댑터가 잘렸다고 하면 문단 수가 맞아도 믿고 미완료로 낸다
                       {"passages_total": 2, "characters_total": 9}):
            with self.subTest(change=change):
                scope = self.post(lambda p: p | {"scope": p["scope"] | change}).json()["scope"]
                self.assertFalse(scope["complete"])

    def test_exclusion_reason_is_returned_with_full_passage_progress(self):
        detail = {"document_passage": "P6", "reason": "procedure_not_excluded", "issue": "unverified model text"}
        scope = CONFLICT_SCOPE | {"passages_total": 6, "passages_analyzed": 6, "dropped_findings": 1,
                                  "excluded_findings": [detail]}
        response = self.post(lambda p: p | {"scope": scope})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["scope"]
        self.assertEqual((result["passages_analyzed"], result["passages_total"], result["complete"]), (6, 6, False))
        self.assertEqual(result["excluded_findings"], [{"document_passage": "P6", "reason": "procedure_not_excluded"}])
        self.assertNotIn(detail["issue"], response.text)

    def test_malformed_adapter_output_is_rejected(self):
        def drop(key):
            return lambda p: {k: v for k, v in p.items() if k != key}

        def conflict(**change):
            return lambda p: p | {"conflicts": [p["conflicts"][0] | change]}

        def scope(**change):
            return lambda p: p | {"scope": p["scope"] | change}

        evidence = RagFixture().analyze_conflict("", "")["conflicts"][0]["evidence"]
        cases = {
            "scope 없음": drop("scope"), "근거 목록 없음": drop("recommendation_details"),
            "지적 근거 없음": conflict(evidence=None),
            "지적 문단 라벨 없음": conflict(evidence={k: v for k, v in evidence.items() if k != "document_passage"}),
            "문단 라벨 형식": conflict(evidence=evidence | {"document_passage": "X1"}),
            "개정·규정 불일치": conflict(evidence=evidence | {"revision_id": "21:7"}),
            "빈 지적": conflict(issue="   "), "과대 지적": conflict(issue="가" * 4001),
            "알 수 없는 심각도": conflict(severity="critical"), "과대 발췌": conflict(evidence=evidence | {"regulation_excerpt": "가" * 401}),
            "발췌 해시 누락": conflict(evidence={k: v for k, v in evidence.items() if k != "source_sha256"}),
            "NUL 발췌": conflict(evidence=evidence | {"document_excerpt": "a\x00"}),
            "분석 문단 > 전체": scope(passages_analyzed=2), "후보 없음 > 분석": scope(passages_without_candidates=2),
            "분석 글자 > 전체": scope(characters_analyzed=6), "시간 중단인데 잘림 아님": scope(stopped_for_time=True),
            "음수": scope(dropped_findings=-1), "불리언 대신 문자열": scope(truncated="false"),
            "제외 건수보다 많은 사유": scope(excluded_findings=[{"document_passage": "P1", "reason": "invalid_severity"}]),
            "분석 범위 밖 문단": scope(dropped_findings=1, excluded_findings=[{"document_passage": "P9", "reason": "invalid_severity"}]),
            "알 수 없는 제외 사유": scope(dropped_findings=1, excluded_findings=[{"document_passage": "P1", "reason": "other"}]),
            "숫자 대신 문자열": scope(passages_total="1"), "한도 없음": scope(limits=None),
            "지적 51개": lambda p: p | {"conflicts": p["conflicts"] * 51},
            "권고 11개": lambda p: p | {"recommendation_details": p["recommendation_details"] * 11},
            "없는 조문 라벨": conflict(article="제99조"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                response = self.post(change)
                self.assertEqual(response.status_code, 502, response.text)
                self.assertEqual(response.json()["code"], "rag_invalid_response")


class ConflictSummaryTests(unittest.TestCase):
    def test_server_summary_matches_the_adapter_wording(self):
        """서버 요약(routers.teacher)은 어댑터 요약(hsrule.conflict)과 같은 문구다. 어댑터 문구가 바뀌면 함께 고친다."""
        from hsrule.conflict import ConflictAnalyzer
        from hsrule_web.contracts import ConflictItem
        from routers.teacher import conflict_summary

        evidence = {"regulation_id": "20", "revision_id": "20:7", "history": 7, "title": "학칙", "article": "제1조",
                    "url": "u", "api_url": "a", "regulation_excerpt": "r", "document_passage": "P1",
                    "document_excerpt": "d", "start": 0, "end": 1}
        items = [ConflictItem(regulation="학칙", article=article, issue=f"문제 {i}", severity="높음", evidence=evidence)
                 for i, article in enumerate(["제1조", "", "제3조", "제4조"])]
        for language in ("ko", "en"):
            for change in ({}, {"truncated": True}, {"truncated": True, "stopped_for_time": True},
                           {"truncated": True, "stopped_for_rate_limit": True}, {"passages_without_candidates": 1}, {"dropped_findings": 1}):
                scope = CONFLICT_SCOPE | change
                for conflicts in ([], items):
                    with self.subTest(language=language, change=change, n=len(conflicts)):
                        adapter = ConflictAnalyzer._summary(scope, [c.model_dump() for c in conflicts], language)
                        # 어댑터는 조문이 비면 '학칙 : '처럼 공백을 남긴다. 서버는 이 공백만 정리한다.
                        self.assertEqual(conflict_summary(scope, conflicts, language), adapter.replace(" :", ":"))
