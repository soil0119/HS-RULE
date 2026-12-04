"""공식 규정 원천 DB (#18). DB 테스트는 격리 PostgreSQL에서 테스트마다 새 스키마를 만든다."""
import hashlib
import json
import os
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from hsrule_crawler.collect import official_url
from hsrule_crawler.parser import parse_content
from hsrule_crawler.store import SourceStoreError, read_items, validate_item

DSN = os.getenv("HSRULE_TEST_DATABASE_URL") or os.getenv("HSRULE_WEB_TEST_DSN")
FIXTURES = Path(__file__).parent / "fixtures" / "official"
APPLIED = ["0001_official_source.sql", "0002_snapshot_listing.sql"]


def make_item(history=10, *, rid="20", text=None, articles=None, fetched_at="2026-11-30T00:00:00+00:00",
              latest=None, upcoming=(), abolition=None, effective="2026-11-01", **extra):
    if text is None:
        text = f"규정\n제 1 조 (목적) 개정 {history}\n제 2 조 (정의) 본문\n부 칙\n이 규정은 시행한다."
    if articles is None:
        first = text.index("제 1 조")
        second = text.index("제 2 조")
        addendum = text.index("부 칙")
        articles = [
            {"id": f"{history}01", "kind": "article", "label": "제1조", "heading": "제 1 조 (목적)",
             "chapter": "", "start": first, "end": second, "deleted": False},
            {"id": f"{history}02", "kind": "article", "label": "제2조", "heading": "제 2 조 (정의)",
             "chapter": "", "start": second, "end": addendum, "deleted": False},
            {"id": "", "kind": "addendum", "label": "부칙#1", "heading": "부 칙",
             "chapter": "", "start": addendum, "end": len(text), "deleted": False},
        ]
    item = {
        "regulation_id": rid, "revision_id": f"{rid}:{history}", "title": "한성대학교 학칙",
        "official_url": official_url(int(rid), history), "text": text, "abolished": False, "visibility": "public",
        "code": "2-1-1", "department": "교무팀", "path": ["제2편 학칙"], "former_names": [],
        "revision": {"history": history, "effective_date": effective, "promulgation_date": effective, "kind": "개정"},
        "latest_history": latest or history, "upcoming": [dict(u) for u in upcoming],
        "scheduled_abolition": abolition, "history_notes": [], "warnings": [],
        "content_hash": hashlib.sha256(text.encode()).hexdigest(), "articles": articles,
        "attachments": [{"name": "(별표 1).hwp", "file_id": "4159"}, {"name": "(별표 2).hwp", "file_id": ""}],
        "fetched_at": fetched_at,
    }
    return item | extra


def meta(history, effective, kind="개정"):
    return {"history": history, "effective_date": effective, "promulgation_date": effective, "kind": kind}


def abolished_item(history, *, rid="20", fetched_at="2026-12-31T00:00:00+00:00"):
    return {"regulation_id": rid, "revision_id": f"{rid}:{history}", "title": "한성대학교 학칙",
            "official_url": official_url(int(rid), history), "text": "", "abolished": True, "visibility": "public",
            "code": "2-1-1", "department": "교무팀", "path": [], "former_names": [],
            "revision": meta(history, "2026-12-01", "폐지"), "latest_history": history, "fetched_at": fetched_at}


def fixture_item(history, fetched_at):
    html = (FIXTURES / f"content_20_{history}.html").read_text(encoding="utf-8")
    parsed = parse_content(html, "한성대학교 학칙")
    return make_item(history, text=parsed["text"], articles=parsed["articles"], fetched_at=fetched_at,
                     attachments=parsed["attachments"], warnings=parsed["warnings"])


class ValidateItemTests(unittest.TestCase):
    def assertRejected(self, item, code="invalid_item"):
        with self.assertRaises(SourceStoreError) as caught:
            validate_item(item)
        self.assertEqual(caught.exception.code, code)

    def test_valid_items_pass(self):
        validate_item(make_item())
        validate_item(abolished_item(12))
        validate_item(fixture_item(1647, "2026-11-30T00:00:00+00:00"))

    def test_rejects_inconsistent_identity_and_hash(self):
        self.assertRejected(make_item(revision_id="20:11"))
        self.assertRejected(make_item(official_url="https://example.com/lawFullView.do?SEQ=20&SEQ_HISTORY=10"))
        self.assertRejected(make_item(content_hash="0" * 64))
        self.assertRejected(make_item(regulation_id="020", revision_id="020:10"))
        self.assertRejected(make_item(latest_history=9))
        self.assertRejected(make_item(fetched_at="2026-11-30T00:00:00"))

    def test_rejects_bad_article_ranges_and_duplicate_labels(self):
        item = make_item()
        item["articles"][1]["start"] = item["articles"][0]["start"]  # 겹침
        self.assertRejected(item)
        item = make_item()
        item["articles"][-1]["end"] = len(item["text"]) + 1
        self.assertRejected(item)
        item = make_item()
        item["articles"][1]["label"] = "제1조"
        self.assertRejected(item, "duplicate_label")

    def test_rejects_abolished_with_text_and_bad_attachment(self):
        self.assertRejected(abolished_item(12) | {"text": "본문"})
        self.assertRejected(abolished_item(12) | {"latest_history": 13})
        self.assertRejected(make_item(attachments=[{"name": "a.hwp", "file_id": "../x"}]))
        self.assertRejected(make_item(upcoming=[meta(10, "2027-01-01")]))

    def test_read_items_accepts_snapshot_array_and_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [make_item(), make_item(11)]
            (root / "snap.json").write_text(json.dumps({"schema_version": 1, "regulations": items}))
            (root / "list.json").write_text(json.dumps(items))
            (root / "lines.jsonl").write_text("\n".join(json.dumps(i) for i in items) + "\n")
            for name in ("snap.json", "list.json", "lines.jsonl"):
                self.assertEqual([i["revision_id"] for i in read_items(root / name)], ["20:10", "20:11"])


class StoreCliTests(unittest.TestCase):
    def test_save_skips_failures_and_carried_over_items(self):
        from hsrule_crawler import store as module

        saved = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snap.json"
            path.write_text(json.dumps({"regulations": [make_item(10), make_item(11, rid="21") | {"carried_over": True},
                                                        {"seq": 22, "error": "title_mismatch"}]}))
            with patch.object(module.SourceStore, "save_item",
                              lambda self, item, **kw: saved.append(item["revision_id"]) or {"result": "changed"}):
                self.assertEqual(module.main(["--database-url", "postgresql://unused", "save", str(path)]), 0)
        self.assertEqual(saved, ["20:10"])


@unittest.skipUnless(DSN,"set HSRULE_TEST_DATABASE_URL (or HSRULE_WEB_TEST_DSN) to a disposable PostgreSQL")
class SourceStoreTests(unittest.TestCase):
    def setUp(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extensions import make_dsn

        self.psycopg2, self.sql = psycopg2, sql
        self.schema = "src_test_" + uuid4().hex
        self.admin(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.admin, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.dsn = make_dsn(DSN, options=f"-c search_path={self.schema}")
        self.store = self.make_store()
        self.assertEqual(self.store.initialize(), APPLIED)

    def make_store(self):
        from hsrule_crawler.store import SourceStore

        return SourceStore(self.dsn)

    def admin(self, statement, params=None):
        with closing(self.psycopg2.connect(DSN)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement, params)

    def query(self, statement, params=None):
        with closing(self.psycopg2.connect(self.dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute(statement, params)
            return cur.fetchall() if cur.description else None

    def dump(self):
        return {table: self.query(f"SELECT * FROM {table} ORDER BY 1, 2")
                for table in ("src_regulations", "src_revisions", "src_articles", "src_attachments")}

    def statuses(self, rid="20"):
        return dict(self.query("SELECT revision_id, status FROM src_revisions WHERE regulation_id = %s", (rid,)))

    def assertStoreError(self, code, item, **kwargs):
        with self.assertRaises(SourceStoreError) as caught:
            self.store.save_item(item, **kwargs)
        self.assertEqual(caught.exception.code, code)

    # --- migration ---------------------------------------------------------------------------------

    def test_migration_is_idempotent_and_separate_from_other_histories(self):
        from hsrule.migrations import migration_files, check_non_destructive
        from hsrule_crawler.store import MIGRATIONS_DIR

        check_non_destructive(migration_files(MIGRATIONS_DIR))
        self.assertEqual(self.store.initialize(), [])
        self.assertEqual(self.query("SELECT name FROM src_migrations ORDER BY name"), [(name,) for name in APPLIED])
        self.assertEqual(self.query("SELECT to_regclass('hs_reg_migrations'), to_regclass('web_migrations')"),
                         [(None, None)])

    def test_migration_on_existing_database_leaves_other_tables_untouched(self):
        from hsrule.migrations import apply_migrations
        from hsrule_web.documents import MIGRATIONS_DIR as WEB_MIGRATIONS

        schema = "src_existing_" + uuid4().hex
        self.admin(self.sql.SQL("CREATE SCHEMA {}").format(self.sql.Identifier(schema)))
        self.addCleanup(self.admin, self.sql.SQL("DROP SCHEMA {} CASCADE").format(self.sql.Identifier(schema)))
        from psycopg2.extensions import make_dsn
        from psycopg2.extras import RealDictCursor

        dsn = make_dsn(DSN, options=f"-c search_path={schema}")
        with closing(self.psycopg2.connect(dsn)) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            apply_migrations(cur, WEB_MIGRATIONS, history_table="web_migrations")
            cur.execute("INSERT INTO web_documents VALUES (%s, 't', 'f.pdf', 'public', 'h', 1, '{}')", ("a" * 32,))
        from hsrule_crawler.store import SourceStore

        self.assertEqual(SourceStore(dsn).initialize(), APPLIED)
        with closing(self.psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM web_documents")
            self.assertEqual(cur.fetchall(), [("a" * 32,)])
            cur.execute("SELECT name FROM web_migrations ORDER BY name")
            self.assertEqual(cur.fetchall(), [("0001_web_documents.sql",), ("0002_rag_settings.sql",), ("0003_rag_evaluations.sql",)])

    def test_concurrent_initialize_applies_once(self):
        schema = "src_race_" + uuid4().hex
        self.admin(self.sql.SQL("CREATE SCHEMA {}").format(self.sql.Identifier(schema)))
        self.addCleanup(self.admin, self.sql.SQL("DROP SCHEMA {} CASCADE").format(self.sql.Identifier(schema)))
        from psycopg2.extensions import make_dsn
        from hsrule_crawler.store import SourceStore

        dsn = make_dsn(DSN, options=f"-c search_path={schema}")
        results, errors = [], []

        def run():
            try:
                results.append(SourceStore(dsn).initialize())
            except Exception as exc:  # pragma: no cover - 실패 시 내용 확인용
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(map(len, results)), [0, 0, 0, len(APPLIED)])  # 한 프로세스만 적용

    # --- 저장 ----------------------------------------------------------------------------------------

    def test_save_is_idempotent(self):
        item = fixture_item(1453, "2026-11-30T00:00:00+00:00")
        first = self.store.save_item(item)
        self.assertEqual(first["result"], "changed")
        before = self.dump()
        again = self.store.save_item(json.loads(json.dumps(item)))
        self.assertEqual(again, {"regulation_id": "20", "revision_id": "20:1453", "status": "in_force",
                                 "result": "unchanged", "changes": []})
        self.assertEqual(self.dump(), before)
        text, = self.query("SELECT text FROM src_revisions WHERE revision_id = '20:1453'")[0]
        for label, start, end, heading in self.query(
                "SELECT label, start_offset, end_offset, heading FROM src_articles WHERE revision_id = '20:1453'"):
            self.assertTrue(text[start:end].startswith(heading), label)

    def test_new_revision_supersedes_previous_and_keeps_its_text(self):
        self.store.save_item(fixture_item(1453, "2026-11-01T00:00:00+00:00"))
        result = self.store.save_item(fixture_item(1647, "2026-11-30T00:00:00+00:00"))
        self.assertIn("superseded:20:1453", result["changes"])
        self.assertEqual(self.statuses(), {"20:1453": "superseded", "20:1647": "current"})
        self.assertEqual(self.query("SELECT count(*) FROM src_revisions WHERE text IS NOT NULL"), [(2,)])
        # 사이트 조문 ID는 개정마다 다르고, 라벨로 같은 조문을 잇는다.
        rows = self.query("""
            SELECT a.label, a.site_article_id, b.site_article_id FROM src_articles a
            JOIN src_articles b ON a.label = b.label AND b.revision_id = '20:1647'
            WHERE a.revision_id = '20:1453' AND a.kind = 'article'
        """)
        self.assertTrue(rows)
        self.assertTrue(all(old != new for _, old, new in rows))

    def test_upcoming_revision_is_recorded_then_filled_when_in_force(self):
        self.store.save_item(make_item(10, latest=11, upcoming=[meta(11, "2026-12-15")]))
        self.assertEqual(self.statuses(), {"20:10": "current", "20:11": "upcoming"})
        self.assertEqual(self.query("SELECT text FROM src_revisions WHERE revision_id = '20:11'"), [(None,)])
        before = self.dump()
        again = self.store.save_item(make_item(10, latest=11, upcoming=[meta(11, "2026-12-15")]))
        self.assertEqual((again["result"], self.dump()), ("unchanged", before))
        result = self.store.save_item(make_item(11, effective="2026-12-15", fetched_at="2026-12-16T00:00:00+00:00"))
        self.assertIn("filled:20:11:current", result["changes"])
        self.assertEqual(self.statuses(), {"20:10": "superseded", "20:11": "current"})
        self.assertEqual(self.query("SELECT count(*) FROM src_articles WHERE revision_id = '20:11'"), [(3,)])

    def test_upcoming_that_passed_unfetched_becomes_superseded(self):
        self.store.save_item(make_item(10, latest=11, upcoming=[meta(11, "2026-12-15")]))
        self.store.save_item(make_item(12, fetched_at="2027-01-10T00:00:00+00:00", effective="2027-01-01"))
        self.assertEqual(self.statuses(), {"20:10": "superseded", "20:11": "superseded", "20:12": "current"})

    def test_scheduled_then_effective_abolition(self):
        abolition = meta(12, "2026-12-01", "폐지")
        item = make_item(10, latest=12, upcoming=[abolition], abolition=abolition)
        self.assertEqual(self.store.save_item(item)["status"], "abolition_scheduled")
        self.assertEqual(self.statuses(), {"20:10": "current", "20:12": "abolition"})
        before = self.dump()
        self.assertEqual(self.store.save_item(item)["result"], "unchanged")  # 예정·폐지 메타도 다시 쓰지 않는다
        self.assertEqual(self.dump(), before)
        result = self.store.save_item(abolished_item(12))
        self.assertEqual(result["status"], "abolished")
        self.assertIn("status:abolition_scheduled->abolished", result["changes"])
        self.assertEqual(self.statuses(), {"20:10": "superseded", "20:12": "abolition"})
        # 폐지돼도 이전 본문과 조문은 지우지 않는다.
        self.assertEqual(self.query("SELECT count(*) FROM src_articles WHERE revision_id = '20:10'"), [(3,)])
        self.assertEqual(self.store.save_item(abolished_item(12))["result"], "unchanged")

    def test_abolished_first_seen_has_no_current(self):
        self.store.save_item(abolished_item(12))
        self.assertEqual(self.statuses(), {"20:12": "abolition"})
        self.assertEqual(self.query("SELECT status FROM src_regulations"), [("abolished",)])

    def test_rejects_stale_items_without_changes(self):
        self.store.save_item(make_item(11, fetched_at="2026-12-01T00:00:00+00:00"))
        before = self.dump()
        self.assertStoreError("stale_item", make_item(12, fetched_at="2026-11-30T00:00:00+00:00"))
        self.assertStoreError("stale_item", make_item(10, fetched_at="2026-12-02T00:00:00+00:00"))
        self.store.save_item(make_item(11, latest=12, fetched_at="2026-12-03T00:00:00+00:00",
                                       upcoming=[meta(12, "2027-01-01")]))
        before = self.dump()
        # 최신 개정 번호는 같지만 시행 개정이 뒤로 간 항목(예: 날짜가 틀린 수집기)은 거부한다.
        self.store.save_item(make_item(11, latest=12, fetched_at="2026-12-04T00:00:00+00:00",
                                       upcoming=[meta(12, "2027-01-01")]))
        self.assertStoreError("stale_item", make_item(10, latest=12, fetched_at="2026-12-05T00:00:00+00:00"))
        self.assertEqual(self.dump()["src_revisions"], before["src_revisions"])

    def test_changed_content_is_rejected_unless_replacement_requested(self):
        self.store.save_item(make_item(10))
        before = self.dump()
        changed = make_item(10, text="규정\n제 1 조 (목적) 다시 해석\n제 2 조 (정의) 본문\n부 칙\n시행",
                            fetched_at="2026-12-01T00:00:00+00:00")
        self.assertStoreError("content_changed", changed)
        self.assertEqual(self.dump(), before)  # last_seen_at도 바뀌지 않는다
        result = self.store.save_item(changed, replace_content=True)
        self.assertIn("content_replaced:20:10", result["changes"])
        self.assertEqual(self.query("SELECT text LIKE '%%다시 해석%%' FROM src_revisions"), [(True,)])
        self.assertEqual(self.query("SELECT count(*) FROM src_articles"), [(3,)])

    def test_failure_midway_rolls_back_everything(self):
        import hsrule_crawler.store as module

        calls = {"n": 0}
        original = module.execute_values

        def failing(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:  # 조문은 넣었고 첨부에서 실패
                raise RuntimeError("boom")
            return original(*args, **kwargs)

        with patch.object(module, "execute_values", failing), self.assertRaises(RuntimeError):
            self.store.save_item(make_item(10))
        self.assertEqual(self.dump(), {"src_regulations": [], "src_revisions": [], "src_articles": [],
                                       "src_attachments": []})

    def test_constraints_reject_invalid_rows(self):
        self.store.save_item(make_item(10))
        IntegrityError = self.psycopg2.IntegrityError
        bad = [
            # 규정마다 현재 개정은 하나
            "INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, official_url,"
            " status, text, content_hash, fetched_at, first_seen_at) VALUES ('20:11', '20', 11, '', '2026-01-01',"
            " 'https://rule.hansung.ac.kr/x', 'current', 't', repeat('a', 64), now(), now())",
            # 개정 ID와 차수 불일치
            "INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, official_url,"
            " status, first_seen_at) VALUES ('20:99', '20', 98, '', '2026-01-01', 'https://rule.hansung.ac.kr/x',"
            " 'upcoming', now())",
            # 예정 개정에 본문
            "INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, official_url,"
            " status, text, content_hash, fetched_at, first_seen_at) VALUES ('20:12', '20', 12, '', '2026-01-01',"
            " 'https://rule.hansung.ac.kr/x', 'upcoming', 't', repeat('a', 64), now(), now())",
            # 외부 원문 URL
            "INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, official_url,"
            " status, first_seen_at) VALUES ('20:13', '20', 13, '', '2026-01-01', 'https://evil.example/x',"
            " 'upcoming', now())",
            # 같은 개정 안 같은 라벨
            "INSERT INTO src_articles VALUES ('20:10', 9, '제1조', '', 'article', 'h', '', 0, 1, false)",
            # 잘못된 범위
            "INSERT INTO src_articles VALUES ('20:10', 9, '제9조', '', 'article', 'h', '', 5, 5, false)",
            # 원천 규정이 없는 개정
            "INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, official_url,"
            " status, first_seen_at) VALUES ('21:1', '21', 1, '', '2026-01-01', 'https://rule.hansung.ac.kr/x',"
            " 'upcoming', now())",
        ]
        for statement in bad:
            with self.subTest(statement=statement[:60]), self.assertRaises(IntegrityError):
                self.query(statement)
        with self.assertRaises(IntegrityError):  # 원천 규정은 개정이 있으면 지울 수 없다
            self.query("DELETE FROM src_regulations WHERE regulation_id = '20'")

    def test_concurrent_saves_of_same_regulation_are_serialized(self):
        items = [make_item(10 + index, fetched_at=f"2026-12-0{index + 1}T00:00:00+00:00") for index in range(4)]
        errors = []

        def run(item):
            try:
                self.make_store().save_item(item)
            except SourceStoreError as exc:
                errors.append(exc.code)
            except Exception as exc:  # 잠금이 없으면 첫 INSERT 경합으로 IntegrityError가 난다
                errors.append(type(exc).__name__)

        threads = [threading.Thread(target=run, args=(item,)) for item in items]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(set(errors) <= {"stale_item"})
        statuses = self.statuses()
        self.assertEqual(list(statuses.values()).count("current"), 1)
        self.assertEqual(self.query("SELECT count(*) FROM src_regulations"), [(1,)])


if __name__ == "__main__":
    unittest.main()
