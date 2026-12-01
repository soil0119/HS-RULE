"""전체 수집·체크포인트·변경 감지·스냅샷 발행 (#17). 네트워크 없이 목록 fixture와 대역 수집 함수로 검증한다."""
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from hsrule_crawler import harvest as module
from hsrule_crawler.client import FetchError, OfficialClient
from hsrule_crawler.collect import official_url
from hsrule_crawler.harvest import Harvest, HarvestError, classify, load_holds
from hsrule_crawler.pages import PageError

CATALOG = (Path(__file__).parent / "fixtures" / "official" / "tree.html").read_text(encoding="utf-8")
TODAY = date(2026, 11, 30)
SEQS = [18, 54, 20, 197]  # fixture 목록 순서. 197은 폐지


def item_for(entry, history=None, body="본문", fetched_at="2026-11-30T00:00:00+00:00"):
    history = history or entry.latest_history
    rid = str(entry.seq)
    if entry.abolished:
        return {"regulation_id": rid, "revision_id": f"{rid}:{history}", "title": entry.title,
                "official_url": official_url(entry.seq, history), "text": "", "abolished": True,
                "revision": {"history": history, "effective_date": "2020-01-01", "promulgation_date": "2020-01-01",
                             "kind": "폐지"}, "latest_history": entry.latest_history, "fetched_at": fetched_at}
    text = f"{entry.title}\n제 1 조 (목적) {body}"
    return {"regulation_id": rid, "revision_id": f"{rid}:{history}", "title": entry.title,
            "official_url": official_url(entry.seq, history), "text": text, "abolished": False,
            "revision": {"history": history, "effective_date": "2026-01-01", "promulgation_date": "2026-01-01",
                         "kind": "개정"}, "latest_history": entry.latest_history, "upcoming": [],
            "content_hash": hashlib.sha256(text.encode()).hexdigest(),
            "articles": [{"id": "1", "kind": "article", "label": "제1조", "heading": "제 1 조 (목적)", "chapter": "",
                          "start": len(entry.title) + 1, "end": len(text), "deleted": False}],
            "attachments": [], "warnings": [], "fetched_at": fetched_at}


class FakeClient:
    def __init__(self, catalog=CATALOG):
        self.catalog = catalog
        self.catalog_calls = 0

    def catalog_html(self):
        self.catalog_calls += 1
        if isinstance(self.catalog, Exception):
            raise self.catalog
        return self.catalog


class Script:
    """SEQ별로 차례대로 낼 결과(항목을 만드는 함수 또는 예외). 다 쓰면 마지막 것을 반복한다."""

    def __init__(self, **plans):
        self.plans = {int(key[1:]): list(value) for key, value in plans.items()}
        self.calls: list[int] = []

    def __call__(self, client, entry, today, now=None):
        self.calls.append(entry.seq)
        plan = self.plans.get(entry.seq, [None])
        outcome = plan.pop(0) if len(plan) > 1 else plan[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome(entry) if callable(outcome) else item_for(entry)


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class HarvestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.moment = datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc)

    def now(self):
        self.moment += timedelta(seconds=1)
        return self.moment

    def harvest(self, client=None, **kwargs):
        return Harvest(self.root, client or FakeClient(), sleep=self.clock.sleep, clock=self.clock,
                       now=self.now, **kwargs)

    def run_all(self, script, harvest=None, **kwargs):
        harvest = harvest or self.harvest()
        with patch.object(module, "build_regulation", script):
            run_dir = harvest.open_run() or harvest.start(TODAY, kwargs.pop("only", None))
            progress = harvest.collect(run_dir, **kwargs)
            if not progress["finished"]:
                return run_dir, None
            return run_dir, harvest.publish(run_dir)[1]

    def latest(self):
        return json.loads((self.root / "latest.json").read_text(encoding="utf-8"))

    def cli(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return module.main(["--state-dir", str(self.root), *args])

    # --- 완전한 실행 -----------------------------------------------------------------------------------

    def test_full_run_publishes_a_complete_valid_snapshot(self):
        run_dir, snapshot = self.run_all(Script())
        self.assertTrue(snapshot["complete"])
        self.assertEqual((snapshot["schema_version"], snapshot["failures"]), (1, []))
        self.assertEqual([r["regulation_id"] for r in snapshot["regulations"]], ["18", "54", "20", "197"])
        self.assertEqual(snapshot["counts"] | {}, {"catalog_total": 4, "catalog_skipped": 0, "targets": 4,
                                                   "published": 4, "succeeded": 4, "failed": 0, "held": 0,
                                                   "carried_over": 0, "new": 3, "abolished": 1})
        self.assertEqual(self.latest(), snapshot)
        self.assertEqual(json.loads((self.root / "snapshots" / f"{snapshot['run_id']}.json").read_text()), snapshot)
        self.assertEqual(json.loads((run_dir / "run.json").read_text())["status"], "published")
        # 색인기가 그대로 읽을 수 있는 형식이다.
        from hsrule.official_indexer import read_snapshot

        regulations, complete = read_snapshot(self.latest())
        self.assertEqual((len(regulations), complete), (4, True))

    def test_change_detection_against_previous_snapshot(self):
        self.run_all(Script())
        script = Script(s18=[lambda e: item_for(e, body="바뀐 본문")], s54=[lambda e: item_for(e, history=975)])
        _, snapshot = self.run_all(script)
        self.assertEqual({c["regulation_id"]: c["change"] for c in snapshot["changes"]},
                         {"18": "content_changed", "54": "revised"})
        self.assertTrue(snapshot["complete"])

    def test_regulation_missing_from_catalog_is_reported(self):
        self.run_all(Script())
        smaller = CATALOG.replace('"id":54', '"id":5400') if '"id":54' in CATALOG else None
        if smaller is None:
            self.skipTest("fixture 형식이 바뀌었습니다")
        harvest = self.harvest(FakeClient(smaller))
        _, snapshot = self.run_all(Script(), harvest)
        self.assertIn({"regulation_id": "54", "change": "missing_from_catalog"}, snapshot["changes"])
        self.assertNotIn("54", [r["regulation_id"] for r in snapshot["regulations"]])

    # --- 실패·보류 -------------------------------------------------------------------------------------

    def test_failure_carries_previous_item_and_keeps_snapshot_incomplete(self):
        self.run_all(Script())
        previous = {r["regulation_id"]: r for r in self.latest()["regulations"]}
        _, snapshot = self.run_all(Script(s20=[PageError("title_mismatch", "목록 A, 상세 B")]))
        self.assertFalse(snapshot["complete"])
        self.assertEqual(snapshot["failures"], [{"regulation_id": "20", "code": "title_mismatch",
                                                 "message": "목록 A, 상세 B", "attempts": 1,
                                                 "at": snapshot["failures"][0]["at"], "carried_over": True}])
        carried = next(r for r in snapshot["regulations"] if r["regulation_id"] == "20")
        self.assertEqual(carried, previous["20"] | {"carried_over": True})
        self.assertEqual(snapshot["counts"]["carried_over"], 1)
        from hsrule.official_indexer import read_snapshot

        self.assertFalse(read_snapshot(snapshot)[1])  # 색인기는 누락 삭제를 하지 않는다

    def test_first_run_failure_has_nothing_to_carry(self):
        _, snapshot = self.run_all(Script(s20=[PageError("revision_mismatch", "x")]))
        self.assertFalse(snapshot["complete"])
        self.assertEqual(snapshot["failures"][0]["carried_over"], False)
        self.assertNotIn("20", [r["regulation_id"] for r in snapshot["regulations"]])

    def test_held_failure_with_previous_item_keeps_completeness_until_it_expires(self):
        self.run_all(Script())  # 20의 정상 항목이 있는 직전 발행본
        (self.root / "holds.json").write_text(json.dumps([
            {"seq": 20, "code": "title_mismatch", "reason": "사이트 명칭 정정 대기(PM 확인)", "until": "2026-12-31"}]))
        _, snapshot = self.run_all(Script(s20=[PageError("title_mismatch", "x")]))
        self.assertTrue(snapshot["complete"])
        self.assertEqual((snapshot["failures"], snapshot["incomplete_reasons"]), ([], []))
        self.assertEqual((snapshot["held"][0]["code"], snapshot["held"][0]["carried_over"]), ("title_mismatch", True))
        self.assertIn("20", [r["regulation_id"] for r in snapshot["regulations"]])
        self.assertEqual(load_holds(self.root / "holds.json", date(2027, 1, 1)), {})
        # 다른 사유의 실패는 보류에 해당하지 않는다.
        _, snapshot = self.run_all(Script(s20=[PageError("revision_mismatch", "x")]))
        self.assertFalse(snapshot["complete"])

    def test_held_failure_without_previous_item_is_not_complete(self):
        # PR #97 리뷰 재현: 직전 발행본이 없는(첫 운영·작업 폴더 유실) 상태에서 보류한 규정이 빠진 채 complete로 나가면
        # 색인기가 '목록 전체에 없는 규정'으로 보고 기존 색인을 지운다. 실제 색인기 sync_snapshot으로 확인한다.
        (self.root / "holds.json").write_text(json.dumps([
            {"seq": 20, "code": "title_mismatch", "reason": "사이트 명칭 정정 대기"}]))
        _, snapshot = self.run_all(Script(s20=[PageError("title_mismatch", "x")]))
        self.assertFalse(snapshot["complete"])
        self.assertEqual(snapshot["incomplete_reasons"], ["held_without_previous"])
        self.assertEqual((snapshot["failures"], snapshot["held"][0]["carried_over"]), ([], False))
        report, remaining = self.index_with_real_sync(snapshot, already_indexed=["18", "54", "20", "197"])
        self.assertEqual(report["removed"], [])
        self.assertIn("20", remaining)

    def test_complete_snapshot_with_held_item_keeps_it_in_the_index(self):
        self.run_all(Script())
        (self.root / "holds.json").write_text(json.dumps([
            {"seq": 20, "code": "title_mismatch", "reason": "사이트 명칭 정정 대기"}]))
        _, snapshot = self.run_all(Script(s20=[PageError("title_mismatch", "x")]))
        self.assertTrue(snapshot["complete"])
        report, remaining = self.index_with_real_sync(snapshot, already_indexed=["18", "54", "20", "197", "999"])
        self.assertEqual(report["removed"], ["999"])  # 목록에서 실제로 사라진 규정만 지운다
        self.assertEqual(remaining, ["18", "197", "20", "54"])

    def test_complete_snapshot_must_cover_every_catalog_target(self):
        # 마지막 방어선: 어떤 경로로든 목록 규정이 빠진 complete 스냅샷은 발행하지 않는다.
        snapshot = {"regulations": [], "complete": True, "failures": [], "held": [], "finished": True, "subset": False}
        with self.assertRaises(HarvestError) as caught:
            module.check_snapshot(snapshot, {"197"})
        self.assertIn("197", str(caught.exception))
        module.check_snapshot(snapshot | {"complete": False}, {"197"})  # 완전하지 않다고 밝히면 발행할 수 있다

    def index_with_real_sync(self, snapshot, already_indexed):
        """색인기 sync_snapshot의 삭제 판단을 그대로 쓰고, 저장소와 규정별 색인만 메모리 대역으로 바꾼다."""
        from hsrule import official_indexer

        class MemoryIndex:
            def __init__(self, ids):
                self.ids = set(ids)

            def regulation_ids(self):
                return sorted(self.ids)

            def delete_regulation(self, regulation_id):
                self.ids.discard(regulation_id)
                return 1

            def prune_revisions(self, regulation_id, keep):
                return 0

        def index_one(regulation, repository, embeddings, **options):
            repository.ids.add(regulation["regulation_id"])
            return {"status": "abolished" if regulation.get("abolished") else "unchanged",
                    "revision_id": regulation["revision_id"]}

        index = MemoryIndex(already_indexed)
        regulations, complete = official_indexer.read_snapshot(snapshot)
        with patch.object(official_indexer, "index_regulation", index_one):
            report = official_indexer.sync_snapshot(regulations, index, None, complete=complete,
                                                    record_run=False, preflight=False)
        return report, index.regulation_ids()

    def test_holds_file_requires_a_reason(self):
        (self.root / "holds.json").write_text(json.dumps([{"seq": 20, "code": "title_mismatch"}]))
        with self.assertRaises(HarvestError):
            load_holds(self.root / "holds.json", TODAY)

    def test_transient_errors_are_retried_with_backoff_then_reported(self):
        transient = FetchError("lawDetail.do 응답 503", status=503, retryable=True)
        _, snapshot = self.run_all(Script(s18=[transient, transient, None]), self.harvest(retries=2))
        self.assertTrue(snapshot["complete"])
        self.assertEqual(self.clock.sleeps, [5.0, 10.0])
        self.clock.sleeps.clear()
        _, snapshot = self.run_all(Script(s18=[transient]), self.harvest(retries=2))
        self.assertEqual((snapshot["failures"][0]["code"], snapshot["failures"][0]["attempts"]),
                         ("fetch_retryable", 3))

    def test_permanent_errors_are_not_retried(self):
        script = Script(s18=[FetchError("응답 404", status=404, retryable=False)],
                        s54=[PageError("error_page", "")])
        _, snapshot = self.run_all(script)
        self.assertEqual(script.calls.count(18), 1)
        self.assertEqual(script.calls.count(54), 1)
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual({f["regulation_id"]: f["code"] for f in snapshot["failures"]},
                         {"18": "fetch_failed", "54": "error_page"})

    def test_invalid_item_from_collector_is_a_failure_not_published(self):
        bad = lambda e: item_for(e) | {"content_hash": "0" * 64}
        _, snapshot = self.run_all(Script(s18=[bad]))
        self.assertEqual(snapshot["failures"][0]["code"], "invalid_item")
        self.assertNotIn("18", [r["regulation_id"] for r in snapshot["regulations"]])

    def test_catalog_failure_starts_nothing(self):
        harvest = self.harvest(FakeClient(FetchError("lawTree.do 요청 실패", retryable=True)))
        with self.assertRaises(FetchError):
            harvest.start(TODAY)
        self.assertFalse((self.root / "runs").exists())
        with self.assertRaises(PageError):  # 목록 데이터가 없는 응답
            self.harvest(FakeClient("<html></html>")).start(TODAY)
        self.assertFalse((self.root / "runs").exists())

    # --- 시간 제한·재개 --------------------------------------------------------------------------------

    def test_restart_never_resumes_the_replaced_run(self):
        script = Script(s18=[None, lambda e: item_for(e, body="최신 본문")])
        with patch.object(module, "OfficialClient", return_value=FakeClient()), patch.object(module, "build_regulation", script):
            self.assertEqual(self.cli("run", "--no-publish"), 0)
            self.assertEqual(self.cli("run", "--restart"), 0)
            replacement = self.latest()
            self.assertIsNone(self.harvest().open_run())
            self.assertEqual(self.cli("run"), 0)
        self.assertGreater(self.latest()["run_id"], replacement["run_id"])
        self.assertEqual(self.latest()["changes"], [])

    def test_overlapping_restart_does_not_create_a_second_run(self):
        def overlap(entry):
            with patch.object(module, "build_regulation", Script()):
                self.assertEqual(self.cli("run", "--restart"), 2)
            return item_for(entry)

        with patch.object(module, "OfficialClient", return_value=FakeClient()):
            with patch.object(module, "build_regulation", Script(s18=[overlap])):
                self.assertEqual(self.cli("run"), 0)
        self.assertEqual(len(list((self.root / "snapshots").glob("*.json"))), 1)

    def test_resume_recovers_a_multibyte_checkpoint_tail(self):
        harvest = self.harvest()
        run_dir = harvest.start(TODAY)
        with patch.object(module, "build_regulation", Script()):
            harvest.collect(run_dir)
        path = run_dir / "results.jsonl"
        first, second, *_ = path.read_bytes().splitlines(keepends=True)
        first_non_ascii = next(i for i, byte in enumerate(second) if byte >= 128)
        partial = second[:first_non_ascii + 1]
        path.write_bytes(first + partial)
        self.assertEqual(self.cli("status"), 0)
        self.assertEqual(path.read_bytes(), first + partial)
        script = Script()
        _, snapshot = self.run_all(script, harvest)
        self.assertEqual(script.calls, [54, 20, 197])
        self.assertTrue(snapshot["complete"])
        self.assertEqual(set(module.read_results(path)), set(SEQS))

    def test_invalid_utf8_in_a_completed_checkpoint_is_reported(self):
        path = self.root / "results.jsonl"
        path.write_bytes(b'{"seq":18,"title":"\xff"}\n{"seq":20}\n')
        before = path.read_bytes()
        with self.assertRaises(HarvestError):
            module.read_results(path)
        self.assertEqual(path.read_bytes(), before)

    def test_time_limit_stops_and_resume_continues_without_refetching(self):
        def slow(entry):
            self.clock.t += 10
            return item_for(entry)

        script = Script(s18=[slow], s54=[slow], s20=[slow], s197=[slow])
        run_dir, snapshot = self.run_all(script, max_seconds=15)
        self.assertIsNone(snapshot)
        self.assertEqual(script.calls, [18, 54])
        self.assertFalse((self.root / "latest.json").exists())
        with self.assertRaises(HarvestError):  # 끝나지 않은 실행은 기본적으로 발행하지 않는다
            self.harvest().publish(run_dir)
        resumed_dir, snapshot = self.run_all(script)
        self.assertEqual(resumed_dir, run_dir)
        self.assertEqual(script.calls, [18, 54, 20, 197])
        self.assertTrue(snapshot["complete"])

    def test_partial_publish_of_unfinished_run_is_incomplete(self):
        def slow(entry):
            self.clock.t += 10
            return item_for(entry)

        run_dir, _ = self.run_all(Script(s18=[slow], s54=[slow], s20=[slow], s197=[slow]), max_seconds=5)
        _, snapshot = self.harvest().publish(run_dir, allow_unfinished=True)
        self.assertFalse(snapshot["complete"])
        self.assertEqual(sorted(f["code"] for f in snapshot["failures"]), ["not_attempted"] * 3)
        self.assertEqual(len(snapshot["regulations"]), 1)
        self.assertFalse(snapshot["finished"])

    def test_truncated_checkpoint_line_is_refetched(self):
        script = Script()
        harvest = self.harvest()
        with patch.object(module, "build_regulation", script):
            run_dir = harvest.start(TODAY)
            harvest.collect(run_dir)
        lines = (run_dir / "results.jsonl").read_text().splitlines()
        (run_dir / "results.jsonl").write_text("\n".join(lines[:2]) + "\n" + lines[2][:40])  # 강제 종료 흉내
        run = json.loads((run_dir / "run.json").read_text())
        (run_dir / "run.json").write_text(json.dumps(run | {"status": "collecting"}))
        script.calls.clear()
        _, snapshot = self.run_all(script, harvest)
        self.assertEqual(script.calls, [20, 197])
        self.assertTrue(snapshot["complete"])

    def test_resumed_run_retries_earlier_failures(self):
        script = Script(s20=[PageError("revision_mismatch", "x"), None])
        harvest = self.harvest()
        with patch.object(module, "build_regulation", script):
            run_dir = harvest.start(TODAY)
            harvest.collect(run_dir)
            harvest.collect(run_dir)
        self.assertEqual(script.calls, [18, 54, 20, 197, 20])
        self.assertTrue(harvest.publish(run_dir)[1]["complete"])

    # --- 일부 수집·발행 원자성 ------------------------------------------------------------------------

    def test_subset_run_is_never_complete_and_does_not_replace_baseline(self):
        self.run_all(Script())
        baseline = self.latest()
        _, snapshot = self.run_all(Script(), only=[20])
        self.assertFalse(snapshot["complete"])
        self.assertTrue(snapshot["subset"])
        self.assertEqual([r["regulation_id"] for r in snapshot["regulations"]], ["20"])
        self.assertEqual(self.latest(), baseline)

    def test_failed_publish_leaves_previous_snapshot_untouched(self):
        self.run_all(Script())
        before = (self.root / "latest.json").read_bytes()
        harvest = self.harvest()
        with patch.object(module, "build_regulation", Script(s54=[lambda e: item_for(e, body="새 본문")])):
            run_dir = harvest.start(TODAY)
            harvest.collect(run_dir)
        with patch.object(module.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            harvest.publish(run_dir)
        self.assertEqual((self.root / "latest.json").read_bytes(), before)
        self.assertEqual([p.name for p in self.root.rglob(".*.tmp")], [])
        self.assertNotEqual(json.loads((run_dir / "run.json").read_text())["status"], "published")

    def test_publish_retry_preserves_original_change_report(self):
        self.run_all(Script())
        harvest = self.harvest()
        run_dir = harvest.start(TODAY)
        with patch.object(module, "build_regulation", Script(s18=[lambda e: item_for(e, body="최신 본문")])):
            harvest.collect(run_dir)
        archive = self.root / "snapshots" / f"{run_dir.name}.json"
        replace = os.replace

        def fail_marker(source, destination):
            if destination == run_dir / "run.json":
                raise OSError("cannot replace run marker")
            replace(source, destination)

        with patch.object(module.os, "replace", side_effect=fail_marker), self.assertRaises(OSError):
            harvest.publish(run_dir)
        staged = archive.read_bytes()
        self.assertEqual(self.latest()["changes"], [
            {"regulation_id": "18", "change": "content_changed", "revision_id": "18:1660"}])
        self.assertEqual(self.cli("publish"), 0)
        self.assertEqual(archive.read_bytes(), staged)
        self.assertEqual((self.root / "latest.json").read_bytes(), staged)
        self.assertIsNone(harvest.open_run())

    def test_run_finishes_staged_partial_publish_after_date_change(self):
        harvest = self.harvest()
        run_dir = harvest.start(date.today() - timedelta(days=1))
        replace = os.replace

        def fail_latest(source, destination):
            if destination == harvest.latest_path:
                raise OSError("cannot replace latest")
            replace(source, destination)

        with patch.object(module.os, "replace", side_effect=fail_latest), self.assertRaises(OSError):
            harvest.publish(run_dir, allow_unfinished=True)
        self.assertFalse(harvest.latest_path.exists())
        staged = (self.root / "snapshots" / f"{run_dir.name}.json").read_bytes()
        self.assertEqual(self.cli("run"), 1)
        self.assertEqual(harvest.latest_path.read_bytes(), staged)
        self.assertFalse(self.latest()["finished"])
        self.assertIsNone(harvest.open_run())

    def test_recovery_rejects_a_snapshot_from_a_different_run(self):
        _, first = self.run_all(Script())
        harvest = self.harvest()
        run_dir = harvest.start(TODAY)
        (self.root / "snapshots" / f"{run_dir.name}.json").write_text(json.dumps(first))
        with self.assertRaises(HarvestError):
            harvest.publish(run_dir)
        self.assertEqual(harvest.open_run(), run_dir)
        self.assertEqual(self.latest(), first)

    def test_republishing_archived_run_cannot_roll_back_latest(self):
        first_run, first = self.run_all(Script())
        _, second = self.run_all(Script(s18=[lambda e: item_for(e, body="새 본문")]))
        _, archived = self.harvest().publish(first_run)
        self.assertEqual(self.latest(), second)
        self.assertEqual(archived, first)

    def test_duplicate_regulation_ids_are_refused_at_publish(self):
        harvest = self.harvest()
        with patch.object(module, "build_regulation", Script()):
            run_dir = harvest.start(TODAY)
            harvest.collect(run_dir)
        lines = (run_dir / "results.jsonl").read_text().splitlines()
        record2 = json.loads(lines[1])  # 54 자리에 18 항목을 넣어 중복을 만든다
        record2["item"] = json.loads(lines[0])["item"]
        (run_dir / "results.jsonl").write_text("\n".join([lines[0], json.dumps(record2), *lines[2:]]) + "\n")
        with self.assertRaises(HarvestError):
            harvest.publish(run_dir)

    def test_classify(self):
        entry = type("E", (), {"seq": 20, "title": "학칙", "latest_history": 10, "abolished": False})
        current = item_for(entry)
        self.assertEqual(classify(None, current), "new")
        self.assertEqual(classify(current, current), "unchanged")
        self.assertEqual(classify(current, item_for(entry, history=11)), "revised")
        self.assertEqual(classify(current, item_for(entry, body="x")), "content_changed")
        gone = dict(current, abolished=True, text="")
        self.assertEqual(classify(current, gone), "abolished")
        self.assertEqual(classify(gone, gone), "unchanged")
        self.assertEqual(classify(gone, current), "new")


class ClientRetryClassificationTests(unittest.TestCase):
    def client_with(self, behaviour):
        class Adapter(requests.adapters.BaseAdapter):
            def send(self, request, **kwargs):
                if isinstance(behaviour, Exception):
                    raise behaviour
                response = requests.Response()
                response.status_code, response.url, response.request = behaviour, request.url, request
                response._content = b""
                return response

            def close(self):
                pass

        session = requests.Session()
        session.mount("https://", Adapter())
        return OfficialClient(session, min_interval=0)

    def test_retryable_classification(self):
        cases = [(503, True), (429, True), (404, False), (requests.ConnectionError("x"), True),
                 (requests.Timeout("x"), True), (requests.exceptions.SSLError("bad cert"), False)]
        for behaviour, retryable in cases:
            with self.subTest(behaviour=behaviour), self.assertRaises(FetchError) as caught:
                self.client_with(behaviour).detail_html(20)
            self.assertEqual(caught.exception.retryable, retryable)


if __name__ == "__main__":
    unittest.main()
