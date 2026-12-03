"""전체 수집 실행·체크포인트·변경 감지·스냅샷 발행 (#17).

작업 폴더(`--state-dir`) 구조:

    runs/<run_id>/run.json        실행 정보(기준일, 목록 대상, 상태). 원자적으로 바꿔 쓴다.
    runs/<run_id>/results.jsonl   규정마다 한 줄씩 붙이는 체크포인트(성공 항목 또는 실패 사유)
    snapshots/<run_id>.json       발행한 스냅샷(검증 후 원자적으로 쓴다)
    latest.json                   마지막으로 발행한 스냅샷의 사본. 색인기 입력(`python -m hsrule.official_indexer`)
    holds.json                    운영자가 확인하고 보류한 실패 목록(선택)

원칙
- 목록을 받지 못하면 실행을 시작하지 않는다.
- 일부 실패는 전체 완료가 아니다. 실패한 규정은 직전 스냅샷의 정상 항목을 그대로 싣고(`carried_over`)
  `complete: false`로 발행해서, 색인기가 그 규정을 누락으로 보고 지우지 않게 한다.
- 청킹·임베딩·색인은 하지 않는다. 발행한 스냅샷이 색인기와의 호출 계약이다(docs/rag-contract.md).
"""
import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from filelock import FileLock, Timeout

from .catalog import CatalogEntry, parse_catalog
from .client import FetchError, OfficialClient
from .collect import build_regulation
from .pages import PageError
from .store import SourceStoreError, validate_item

SCHEMA_VERSION = 1
DEFAULT_RETRIES = 2
BACKOFF_SECONDS = 5.0


class HarvestError(RuntimeError):
    """실행을 계속하거나 발행할 수 없다."""


# --- 파일 ---------------------------------------------------------------------------------------------

def _write_json_atomic(path: Path, data) -> None:
    """같은 폴더의 임시 파일에 쓰고 fsync 뒤 rename한다. 읽는 쪽은 이전 파일이나 새 파일만 본다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    _fsync_directory(path.parent)


def _fsync_directory(directory: Path) -> None:
    """rename이 디스크에 남도록 폴더를 fsync한다. Windows는 폴더를 열 수 없어(PermissionError) 건너뛴다."""
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _append_line(path: Path, record: dict) -> None:
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "ab+") as handle:
        # 강제 종료로 마지막 줄이 줄바꿈 없이 잘렸으면, 새 기록이 그 뒤에 붙어 함께 깨지지 않게 줄을 바꾼다.
        if handle.seek(0, os.SEEK_END) > 0:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                line = "\n" + line
        handle.write(line.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def read_results(path: Path, *, repair_tail: bool = False) -> dict[int, dict]:
    """규정별 마지막 기록. 강제 종료로 잘린 마지막 줄은 무시한다(그 규정은 다시 받는다)."""
    results: dict[int, dict] = {}
    if not path.exists():
        return results
    with path.open("rb+" if repair_tail else "rb") as handle:
        for number, line in enumerate(handle, start=1):
            try:
                record = json.loads(line.decode("utf-8"))
            except UnicodeDecodeError as exc:
                if exc.reason != "unexpected end of data" or line.endswith(b"\n"):
                    raise HarvestError(f"{path}:{number}: UTF-8 체크포인트가 손상됐습니다") from exc
            except json.JSONDecodeError:
                if line.endswith(b"\n"):
                    # 이전 버전은 잘린 마지막 JSON 뒤에 줄바꿈을 붙이고 수집을 재개했다.
                    continue
            else:
                results[record["seq"]] = record
                continue
            # 마지막 미완성 기록만 제거해야 다음 append 뒤에도 정상적으로 읽힌다.
            if repair_tail:
                handle.truncate(handle.tell() - len(line))
            break
    return results


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- 실행 ---------------------------------------------------------------------------------------------

class Harvest:
    def __init__(self, state_dir: Path, client: OfficialClient | None = None, *, retries: int = DEFAULT_RETRIES,
                 backoff: float = BACKOFF_SECONDS, sleep=time.sleep, clock=time.monotonic, now=_now):
        self.state_dir = Path(state_dir)
        self.client = client
        self.retries = retries
        self.backoff = backoff
        self._sleep, self._clock, self._now = sleep, clock, now

    @property
    def latest_path(self) -> Path:
        return self.state_dir / "latest.json"

    def open_run(self) -> Path | None:
        """가장 최근에 시작한 실행만 재개한다. 새 실행이 생기면 이전 체크포인트는 이력이다."""
        newest = max((self.state_dir / "runs").glob("*/run.json"), default=None)
        if newest is None or _load(newest)["status"] == "published":
            return None
        return newest.parent

    def start(self, today: date, only: list[int] | None = None) -> Path:
        """목록을 받아 새 실행을 만든다. 목록을 받지 못하면 예외가 나고 아무것도 만들지 않는다."""
        entries, skipped = parse_catalog(self.client.catalog_html())
        if not entries:
            raise HarvestError("공식 목록에서 규정을 하나도 찾지 못했습니다")
        targets = [entry for entry in entries if not only or entry.seq in only]
        if only and len(targets) != len(set(only)):
            missing = sorted(set(only) - {entry.seq for entry in targets})
            raise HarvestError(f"목록에 없는 SEQ: {missing}")
        started = self._now()
        run_id = started.strftime("%Y%m%dT%H%M%S%fZ")
        run_dir = self.state_dir / "runs" / run_id
        run_dir.mkdir(parents=True)
        _write_json_atomic(run_dir / "run.json", {
            "run_id": run_id, "status": "collecting", "started_at": started.isoformat(timespec="seconds"),
            "today": today.isoformat(), "subset": bool(only), "catalog_total": len(entries),
            "catalog_skipped": skipped, "targets": [asdict(entry) for entry in targets],
        })
        return run_dir

    def collect(self, run_dir: Path, *, max_seconds: float | None = None) -> dict:
        """아직 성공하지 않은 규정을 차례로 받는다. 시간 제한에 걸리면 멈추고 다음 실행에서 이어 받는다."""
        run = _load(run_dir / "run.json")
        today = date.fromisoformat(run["today"])
        results_path = run_dir / "results.jsonl"
        results = read_results(results_path, repair_tail=True)
        deadline = None if max_seconds is None else self._clock() + max_seconds
        attempted = 0
        for raw in run["targets"]:
            entry = CatalogEntry(**raw | {"path": tuple(raw["path"]), "former_names": tuple(raw["former_names"])})
            if results.get(entry.seq, {}).get("ok"):
                continue
            if deadline is not None and self._clock() >= deadline:
                return {"finished": False, "attempted": attempted}
            record = self._fetch_one(entry, today)
            _append_line(results_path, record)
            attempted += 1
        run["status"] = "collected"
        run["collected_at"] = self._now().isoformat(timespec="seconds")
        _write_json_atomic(run_dir / "run.json", run)
        return {"finished": True, "attempted": attempted}

    def _fetch_one(self, entry: CatalogEntry, today: date) -> dict:
        attempts = 0
        while True:
            attempts += 1
            try:
                item = build_regulation(self.client, entry, today, now=self._now())
                validate_item(item)
                return {"seq": entry.seq, "ok": True, "attempts": attempts, "item": item}
            except FetchError as exc:
                if exc.retryable and attempts <= self.retries:
                    self._sleep(self.backoff * 2 ** (attempts - 1))
                    continue
                code = "fetch_retryable" if exc.retryable else "fetch_failed"
                return self._failure(entry, code, str(exc), attempts)
            except PageError as exc:  # 페이지 검증 실패는 다시 받아도 같다. 재시도하지 않는다.
                return self._failure(entry, exc.reason, exc.detail, attempts)
            except SourceStoreError as exc:
                return self._failure(entry, exc.code, str(exc), attempts)

    def _failure(self, entry: CatalogEntry, code: str, message: str, attempts: int) -> dict:
        return {"seq": entry.seq, "ok": False, "code": code, "message": message, "attempts": attempts,
                "at": self._now().isoformat(timespec="seconds")}

    # --- 스냅샷 -------------------------------------------------------------------------------------------

    def build_snapshot(self, run_dir: Path, *, allow_unfinished: bool = False) -> dict:
        run = _load(run_dir / "run.json")
        if run["status"] == "collecting" and not allow_unfinished:
            raise HarvestError("수집이 끝나지 않았습니다. 이어서 실행하거나 --allow-partial로 부분 발행하세요")
        previous = _load(self.latest_path)
        previous_items = {item["regulation_id"]: item for item in (previous or {}).get("regulations", [])}
        holds = load_holds(self.state_dir / "holds.json", date.fromisoformat(run["today"]))
        results = read_results(run_dir / "results.jsonl")

        regulations, failures, held, changes = [], [], [], []
        carried = 0
        for raw in run["targets"]:
            seq, rid = raw["seq"], str(raw["seq"])
            record = results.get(seq)
            if record is not None and record["ok"]:
                item = record["item"]
                regulations.append(item)
                change = classify(previous_items.get(rid), item)
                if change != "unchanged":
                    changes.append({"regulation_id": rid, "change": change, "revision_id": item["revision_id"]})
                continue
            failure = ({"regulation_id": rid, "code": "not_attempted", "message": "시간 제한으로 받지 못함"}
                       if record is None else
                       {"regulation_id": rid, "code": record["code"], "message": record["message"],
                        "attempts": record["attempts"], "at": record["at"]})
            prior = previous_items.get(rid)
            failure["carried_over"] = prior is not None
            if prior is not None:
                regulations.append(prior | {"carried_over": True})
                carried += 1
            hold = holds.get((seq, failure["code"]))
            if hold is not None:
                held.append(failure | {"hold_reason": hold["reason"], "hold_until": hold.get("until")})
            else:
                failures.append(failure)

        target_ids = {str(raw["seq"]) for raw in run["targets"]}
        missing = [] if run["subset"] else sorted(set(previous_items) - target_ids, key=int)
        changes.extend({"regulation_id": rid, "change": "missing_from_catalog"} for rid in missing)
        finished = run["status"] != "collecting"
        # 보류는 직전 발행본의 정상 항목을 옮겨 실을 수 있을 때만 완전성을 지킨다. 옮겨 실을 항목이 없는데
        # complete로 내면 그 규정이 '목록 전체'에서 빠진 것이 되어 색인기가 기존 색인을 지운다(PR #97 리뷰).
        reasons = [reason for reason, applies in (
            ("unfinished", not finished), ("subset", run["subset"]), ("failures", bool(failures)),
            ("catalog_skipped", bool(run["catalog_skipped"])),
            ("held_without_previous", any(not hold["carried_over"] for hold in held))) if applies]
        complete = not reasons
        counts = {"catalog_total": run["catalog_total"], "catalog_skipped": len(run["catalog_skipped"]),
                  "targets": len(run["targets"]), "published": len(regulations),
                  "succeeded": sum(1 for r in results.values() if r["ok"]),
                  "failed": len(failures), "held": len(held), "carried_over": carried}
        for change in changes:
            counts[change["change"]] = counts.get(change["change"], 0) + 1
        snapshot = {
            "schema_version": SCHEMA_VERSION, "complete": complete, "failures": failures,
            "generated_at": self._now().isoformat(timespec="seconds"), "run_id": run["run_id"],
            "today": run["today"], "started_at": run["started_at"], "subset": run["subset"],
            "finished": finished, "incomplete_reasons": reasons, "counts": counts, "held": held, "catalog_skipped": run["catalog_skipped"],
            "changes": changes, "regulations": regulations,
        }
        check_snapshot(snapshot, target_ids)
        return snapshot

    def snapshot_path(self, run_dir: Path) -> Path:
        return self.state_dir / "snapshots" / f"{run_dir.name}.json"

    def publish(self, run_dir: Path, *, allow_unfinished: bool = False) -> tuple[Path, dict]:
        run = _load(run_dir / "run.json")
        path = self.snapshot_path(run_dir)
        snapshot = _load(path)
        if snapshot is not None and (snapshot.get("run_id"), snapshot.get("subset")) != (run["run_id"], run["subset"]):
            raise HarvestError(f"발행본과 수집 실행이 일치하지 않습니다: {path}")
        if run["status"] == "published":
            if snapshot is None:
                raise HarvestError(f"발행한 실행의 스냅샷이 없습니다: {path}")
            return path, snapshot
        if self.open_run() != run_dir:
            raise HarvestError("새 실행으로 대체된 수집 기록은 발행할 수 없습니다")
        if snapshot is None:
            snapshot = self.build_snapshot(run_dir, allow_unfinished=allow_unfinished)
            _write_json_atomic(path, snapshot)
        else:
            # 재시도에서는 저장된 발행본을 검증하고 그대로 사용한다.
            check_snapshot(snapshot, {str(target["seq"]) for target in run["targets"]})
        if not snapshot["subset"]:  # 일부 수집은 기준선(latest.json)을 바꾸지 않는다
            _write_json_atomic(self.latest_path, snapshot)
        run["status"], run["published_at"] = "published", snapshot["generated_at"]
        _write_json_atomic(run_dir / "run.json", run)
        return path, snapshot


def classify(previous: dict | None, item: dict) -> str:
    """직전 발행 항목과 비교한 변경 종류."""
    if previous is None:
        return "abolished" if item["abolished"] else "new"
    if item["abolished"]:
        return "unchanged" if previous.get("abolished") else "abolished"
    if previous.get("abolished"):
        return "new"  # 폐지됐던 규정이 다시 시행 중으로 나온 경우
    if previous["revision_id"] != item["revision_id"]:
        return "revised"
    if previous.get("content_hash") != item.get("content_hash"):
        return "content_changed"
    return "unchanged"


def load_holds(path: Path, today: date) -> dict[tuple[int, str], dict]:
    """운영자가 확인한 실패 보류 목록. [{"seq": 253, "code": "title_mismatch", "reason": "...", "until": "2027-01-31"}]
    보류한 실패는 failures 대신 held에 남고 완전성을 깨지 않는다. 기한이 지난 보류는 무시한다."""
    data = _load(path) or []
    holds = {}
    for index, hold in enumerate(data):
        if not isinstance(hold.get("seq"), int) or not hold.get("code") or not hold.get("reason"):
            raise HarvestError(f"holds.json[{index}]에는 seq(정수)·code·reason이 필요합니다")
        if hold.get("until") and date.fromisoformat(hold["until"]) < today:
            continue
        holds[(hold["seq"], hold["code"])] = hold
    return holds


def check_snapshot(snapshot: dict, target_ids: set[str]) -> None:
    """발행 전 스키마 검사. 하나라도 어긋나면 발행하지 않는다."""
    ids = [item["regulation_id"] for item in snapshot["regulations"]]
    if len(ids) != len(set(ids)):
        raise HarvestError("스냅샷에 같은 regulation_id가 둘 이상 있습니다")
    for item in snapshot["regulations"]:
        try:
            validate_item(item)
        except SourceStoreError as exc:
            raise HarvestError(f"{item.get('regulation_id')}: {exc}") from None
    if snapshot["complete"] and (snapshot["failures"] or not snapshot["finished"] or snapshot["subset"]):
        raise HarvestError("실패가 있거나 끝나지 않은 실행을 complete로 발행할 수 없습니다")
    published = {item["regulation_id"] for item in snapshot["regulations"]}
    if snapshot["complete"] and target_ids - published:
        # 색인기는 complete 스냅샷에 없는 규정을 지운다. 목록의 규정이 하나라도 빠졌으면 complete가 아니다.
        raise HarvestError(f"complete 스냅샷에 목록 규정이 빠졌습니다: {sorted(target_ids - published, key=int)}")
    failed = {failure["regulation_id"] for failure in snapshot["failures"] + snapshot["held"]}
    if failed & {item["regulation_id"] for item in snapshot["regulations"] if not item.get("carried_over")}:
        raise HarvestError("실패한 규정에 새 항목이 들어 있습니다")


def summarize(snapshot: dict, path: Path | None = None) -> dict:
    return {"published": str(path) if path else None, "run_id": snapshot["run_id"],
            "complete": snapshot["complete"], "incomplete_reasons": snapshot.get("incomplete_reasons", []),
            "finished": snapshot["finished"], "counts": snapshot["counts"],
            "failures": [{k: f[k] for k in ("regulation_id", "code", "message", "carried_over")}
                         for f in snapshot["failures"]],
            "held": [{k: f[k] for k in ("regulation_id", "code", "hold_reason")} for f in snapshot["held"]],
            "changes": [c for c in snapshot["changes"] if c["change"] != "unchanged"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hsrule_crawler.harvest",
                                     description="공식 규정 전체 수집과 스냅샷 발행(색인은 하지 않음)")
    parser.add_argument("--state-dir", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="새로 시작하거나, 발행하지 않은 실행을 이어서 받고 끝나면 발행")
    run.add_argument("--max-seconds", type=float, help="이번 실행의 수집 시간 제한(초)")
    run.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="일시적 실패 재시도 횟수")
    run.add_argument("--min-interval", type=float, default=1.0, help="요청 사이 최소 간격(초)")
    run.add_argument("--only", type=int, nargs="+", metavar="SEQ", help="일부만 수집(complete가 되지 않음)")
    run.add_argument("--restart", action="store_true", help="이어 받을 실행이 있어도 버리고 새로 시작")
    run.add_argument("--no-publish", action="store_true", help="수집만 하고 발행하지 않음")
    publish = sub.add_parser("publish", help="마지막 실행을 발행")
    publish.add_argument("--allow-partial", action="store_true", help="끝나지 않은 실행도 complete=false로 발행")
    sub.add_parser("status", help="이어 받을 실행과 마지막 발행 요약")
    args = parser.parse_args(argv)

    if args.command == "status":
        harvest = Harvest(args.state_dir)
        open_dir = harvest.open_run()
        latest = _load(harvest.latest_path)
        out = {"open_run": None, "latest": summarize(latest) if latest else None}
        if open_dir is not None:
            run_info = _load(open_dir / "run.json")
            done = sum(1 for r in read_results(open_dir / "results.jsonl").values() if r["ok"])
            out["open_run"] = {"run_id": run_info["run_id"], "status": run_info["status"],
                               "today": run_info["today"], "targets": len(run_info["targets"]), "succeeded": done}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    args.state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(args.state_dir / ".harvest.lock", timeout=0):
            return _write_command(args)
    except Timeout:
        print("같은 작업 폴더에서 수집 또는 발행 중입니다.", file=sys.stderr)
        return 2


def _write_command(args: argparse.Namespace) -> int:
    if args.command == "publish":
        harvest = Harvest(args.state_dir)
        run_dir = harvest.open_run()
        if run_dir is None:
            print("발행할 실행이 없습니다.", file=sys.stderr)
            return 2
        return _publish_result(harvest, run_dir, allow_partial=args.allow_partial)

    harvest = Harvest(args.state_dir, OfficialClient(min_interval=args.min_interval), retries=args.retries)
    today = date.today()
    run_dir = None if args.restart else harvest.open_run()
    staged = False
    if run_dir is not None:
        info = _load(run_dir / "run.json")
        staged = harvest.snapshot_path(run_dir).is_file()
        if not staged and info["today"] != today.isoformat():
            # 기준일이 바뀌면 시행 개정 판단이 달라진다. 섞지 않고 새로 시작해야 한다.
            print(f"이어 받을 실행 {info['run_id']}의 기준일({info['today']})이 오늘과 다릅니다. --restart로 새로 시작하세요.",
                  file=sys.stderr)
            return 2
        if args.only and sorted(args.only) != sorted(t["seq"] for t in info["targets"]):
            print("이어 받을 실행과 --only 대상이 다릅니다. --restart로 새로 시작하세요.", file=sys.stderr)
            return 2
    if run_dir is None:
        run_dir = harvest.start(today, args.only)
    if not staged:
        progress = harvest.collect(run_dir, max_seconds=args.max_seconds)
        if not progress["finished"]:
            print(json.dumps({"run_dir": str(run_dir), "finished": False, "attempted": progress["attempted"],
                              "message": "시간 제한으로 멈췄습니다. 같은 명령으로 이어 받습니다."}, ensure_ascii=False))
            return 2
    if args.no_publish:
        finished = _load(harvest.snapshot_path(run_dir))["finished"] if staged else True
        print(json.dumps({"run_dir": str(run_dir), "finished": finished, "published": None}, ensure_ascii=False))
        return 0
    return _publish_result(harvest, run_dir)


def _publish_result(harvest: Harvest, run_dir: Path, *, allow_partial: bool = False) -> int:
    path, snapshot = harvest.publish(run_dir, allow_unfinished=allow_partial)
    print(json.dumps(summarize(snapshot, path), ensure_ascii=False, indent=1))
    return 0 if snapshot["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
