"""공식 규정 목록·원문·개정·조문 조회 API (#19). 격리 PostgreSQL에서 테스트마다 새 스키마를 만든다."""
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from test_official_source_store import abolished_item, fixture_item, make_item, meta
from test_web_api import PUBLIC, FixtureStore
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
