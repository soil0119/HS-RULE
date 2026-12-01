"""공식 규정 원천 DB 저장 (#18).

수집기(`collect.build_regulation`)가 낸 스냅샷 항목 하나를 한 트랜잭션으로 저장한다.

- 원천은 지우지 않는다. 새 개정이 시행되면 이전 개정은 `superseded`로 남고, 폐지되면 규정 상태만 바뀐다.
- 같은 항목을 다시 저장하면 아무것도 바뀌지 않는다(`unchanged`).
- 이미 본문이 있는 개정의 본문이 달라지면 덮어쓰지 않고 거부한다(`content_changed`).
  파서 규칙을 바꿔 다시 해석한 경우처럼 의도한 교체만 `replace_content=True`로 허용한다.
- 저장된 것보다 먼저 수집한 항목은 거부한다(`stale_item`). 늦게 끝난 수집이 새 상태를 되돌리지 않게 한다.
"""
import argparse
import hashlib
import json
import sys
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, RealDictCursor, execute_values

from hsrule.migrations import apply_migrations
from hsrule_crawler.collect import official_url

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
MIGRATION_HISTORY = "src_migrations"
MIGRATION_LOCK = int.from_bytes(hashlib.sha256(b"hsrule_crawler.migrations").digest()[:8], "big", signed=True)
SNAPSHOT_LOCK = int.from_bytes(hashlib.sha256(b"hsrule_crawler.src_snapshots").digest()[:8], "big", signed=True)
READ_TABLES = ("src_regulations", "src_revisions", "src_articles", "src_attachments", "src_snapshots")
REQUIRED = ("regulation_id", "revision_id", "title", "official_url", "text", "abolished", "revision",
            "latest_history", "fetched_at")


class SourceStoreError(ValueError):
    """항목을 원천 DB에 저장할 수 없다. code는 거부 사유다."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


def _date(value, field: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise SourceStoreError("invalid_item", f"{field} 날짜 형식 오류: {value!r}") from None


def _timestamp(value) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise SourceStoreError("invalid_item", f"fetched_at 형식 오류: {value!r}") from None
    if parsed.tzinfo is None:
        raise SourceStoreError("invalid_item", "fetched_at에 시간대가 없습니다")
    return parsed


def _revision_meta(item: dict, revision: dict, field: str) -> dict:
    if not isinstance(revision, dict) or not isinstance(revision.get("history"), int) or revision["history"] <= 0:
        raise SourceStoreError("invalid_item", f"{field}.history가 양의 정수가 아닙니다")
    rid = item["regulation_id"]
    return {
        "revision_id": f"{rid}:{revision['history']}",
        "history": revision["history"],
        "kind": str(revision.get("kind") or ""),
        "effective_date": _date(revision.get("effective_date"), f"{field}.effective_date"),
        "promulgation_date": _date(revision.get("promulgation_date"), f"{field}.promulgation_date"),
        "official_url": official_url(int(rid), revision["history"]),
    }


def validate_item(item: dict) -> None:
    """DB 제약보다 먼저, 원인을 알 수 있는 사유 코드로 항목을 거부한다."""
    missing = [key for key in REQUIRED if key not in item]
    if missing:
        raise SourceStoreError("invalid_item", f"필수 필드 없음: {', '.join(missing)}")
    rid = item["regulation_id"]
    if not isinstance(rid, str) or not rid.isdigit() or rid.startswith("0"):
        raise SourceStoreError("invalid_item", f"regulation_id 형식 오류: {rid!r}")
    revision = _revision_meta(item, item["revision"], "revision")
    if item["revision_id"] != revision["revision_id"]:
        raise SourceStoreError("invalid_item", f"revision_id {item['revision_id']!r}와 revision.history가 다릅니다")
    if item["official_url"] != revision["official_url"]:
        raise SourceStoreError("invalid_item", f"official_url이 공식 원문 링크와 다릅니다: {item['official_url']!r}")
    if revision["effective_date"] is None:
        raise SourceStoreError("invalid_item", "revision.effective_date가 없습니다")
    if not isinstance(item["latest_history"], int) or item["latest_history"] < revision["history"]:
        raise SourceStoreError("invalid_item", "latest_history가 선택한 개정보다 작습니다")
    _timestamp(item["fetched_at"])
    if item["abolished"]:
        if item["text"]:
            raise SourceStoreError("invalid_item", "폐지 항목에 본문이 있습니다")
        if revision["history"] != item["latest_history"]:
            raise SourceStoreError("invalid_item", "폐지 항목의 개정이 최신 개정이 아닙니다")
        return
    text = item["text"]
    if not isinstance(text, str) or not text:
        raise SourceStoreError("invalid_item", "시행 중 항목에 본문이 없습니다")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if item.get("content_hash") != digest:
        raise SourceStoreError("invalid_item", "content_hash가 본문의 sha256과 다릅니다")
    labels, previous_end = set(), 0
    for index, article in enumerate(item.get("articles", [])):
        start, end = article.get("start"), article.get("end")
        if not (isinstance(start, int) and isinstance(end, int) and previous_end <= start < end <= len(text)):
            raise SourceStoreError("invalid_item", f"articles[{index}] 범위 오류: {start}..{end}")
        if article.get("kind") not in ("article", "addendum"):
            raise SourceStoreError("invalid_item", f"articles[{index}].kind 오류: {article.get('kind')!r}")
        if not article.get("label"):
            raise SourceStoreError("invalid_item", f"articles[{index}].label이 비었습니다")
        if article["label"] in labels:
            raise SourceStoreError("duplicate_label", f"한 개정 안에 같은 라벨이 둘 있습니다: {article['label']}")
        labels.add(article["label"])
        previous_end = end
    for index, attachment in enumerate(item.get("attachments", [])):
        file_id = attachment.get("file_id") or ""
        if not attachment.get("name") or not isinstance(file_id, str) or (file_id and not file_id.isdigit()):
            raise SourceStoreError("invalid_item", f"attachments[{index}] 형식 오류")
    for index, upcoming in enumerate(item.get("upcoming") or []):
        if _revision_meta(item, upcoming, f"upcoming[{index}]")["history"] == revision["history"]:
            raise SourceStoreError("invalid_item", f"upcoming[{index}]가 시행 중 개정과 같습니다")
    if item.get("scheduled_abolition") is not None:
        _revision_meta(item, item["scheduled_abolition"], "scheduled_abolition")


class SourceStore:
    def __init__(self, database_url: str):
        self.database_url = database_url

    def _connect(self):
        return closing(psycopg2.connect(self.database_url))

    def initialize(self) -> list[str]:
        """원천 DB migration을 적용하고 적용한 파일 이름을 반환한다."""
        with self._connect() as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
            return apply_migrations(cursor, MIGRATIONS_DIR, history_table=MIGRATION_HISTORY)

    def save_item(self, item: dict, *, replace_content: bool = False) -> dict:
        """스냅샷 항목 하나를 저장하고 바뀐 내용을 요약해 반환한다. 실패하면 아무것도 바꾸지 않는다."""
        validate_item(item)
        with self._connect() as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            return _save(cursor, item, replace_content)

    def record_snapshot(self, snapshot: dict) -> dict:
        """발행 스냅샷(#17)을 반영했다고 기록하고, 실린 규정(옮겨 실은 항목 포함)의 목록 포함 표시를 갱신한다.

        항목 저장(save_item)이 모두 성공한 뒤에만 부른다. 일부 수집(subset)은 목록을 대표하지 않으므로 거부한다.
        이미 더 나중에 생성된 스냅샷을 반영했으면 거부한다(늦게 끝난 반영이 목록을 되돌리지 않게).
        """
        for key in ("run_id", "generated_at", "today", "complete", "regulations"):
            if key not in snapshot:
                raise SourceStoreError("invalid_snapshot", f"스냅샷에 {key}가 없습니다")
        if snapshot.get("schema_version") != 1:
            raise SourceStoreError("invalid_snapshot", f"지원하지 않는 schema_version: {snapshot.get('schema_version')!r}")
        if snapshot.get("subset"):
            raise SourceStoreError("subset_snapshot", "일부 수집 스냅샷은 목록으로 반영하지 않습니다")
        generated = _timestamp(snapshot["generated_at"])
        ids = sorted({item["regulation_id"] for item in snapshot["regulations"]}, key=int)
        reasons = snapshot.get("incomplete_reasons", [] if snapshot["complete"] else ["unknown"])
        with self._connect() as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", (SNAPSHOT_LOCK,))  # 반영은 한 번에 하나
            cursor.execute("SELECT run_id, generated_at FROM src_snapshots ORDER BY generated_at DESC LIMIT 1")
            latest = cursor.fetchone()
            if latest is not None and latest["run_id"] == snapshot["run_id"]:
                return {"run_id": snapshot["run_id"], "result": "unchanged"}
            if latest is not None and latest["generated_at"] >= generated:
                raise SourceStoreError("stale_snapshot",
                                       f"더 나중 스냅샷 {latest['run_id']}을 이미 반영했습니다")
            cursor.execute("SELECT regulation_id FROM src_regulations WHERE regulation_id = ANY(%s)", (ids,))
            missing = sorted(set(ids) - {row["regulation_id"] for row in cursor.fetchall()}, key=int)
            if missing:
                raise SourceStoreError("snapshot_not_saved", f"원천 DB에 없는 규정이 있습니다: {missing[:10]}")
            cursor.execute("""
                INSERT INTO src_snapshots (run_id, generated_at, today, complete, incomplete_reasons, counts,
                                           failures, held, regulation_count)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (snapshot["run_id"], generated, _date(snapshot["today"], "today"), bool(snapshot["complete"]),
                  Json([] if snapshot["complete"] else reasons), Json(snapshot.get("counts") or {}),
                  Json(snapshot.get("failures") or []), Json(snapshot.get("held") or []), len(ids)))
            cursor.execute("UPDATE src_regulations SET listed_run_id = %s WHERE regulation_id = ANY(%s)",
                           (snapshot["run_id"], ids))
            listed = cursor.rowcount
        return {"run_id": snapshot["run_id"], "result": "recorded", "listed": listed}

    def grant_read_role(self, role: str) -> None:
        """웹 앱 계정에 원천 테이블 읽기 권한만 준다(#19). 쓰기는 수집 작업(소유자 계정)만 한다."""
        with self._connect() as conn, conn, conn.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cursor.fetchone() is None:
                raise SourceStoreError("invalid_role", f"DB 역할 {role!r}이 없습니다. 먼저 CREATE ROLE로 만드세요.")
            cursor.execute("SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                           "WHERE c.oid = to_regclass('src_regulations')")
            row = cursor.fetchone()
            if row is None:
                raise SourceStoreError("not_initialized", "src_regulations가 없습니다. 먼저 init을 실행하세요.")
            schema, grantee = row[0], sql.Identifier(role)
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), grantee))
            for table in READ_TABLES:
                cursor.execute(sql.SQL("GRANT SELECT ON TABLE {} TO {}").format(
                    sql.Identifier(schema, table), grantee))


def _save(cursor, item: dict, replace_content: bool) -> dict:
    rid = item["regulation_id"]
    seen = _timestamp(item["fetched_at"])
    revision = _revision_meta(item, item["revision"], "revision")
    if item["abolished"]:
        status = "abolished"
    else:
        status = "abolition_scheduled" if item.get("scheduled_abolition") else "in_force"
    changes: list[str] = []

    # 처음 저장하는 규정은 잠글 행이 없으므로 규정 ID로 트랜잭션 잠금을 건다. 같은 규정의 동시 저장은 차례로 처리된다.
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_regulation_lock(rid),))
    cursor.execute("SELECT * FROM src_regulations WHERE regulation_id = %s FOR UPDATE", (rid,))
    stored = cursor.fetchone()
    if stored is not None and seen < stored["last_seen_at"]:
        raise SourceStoreError("stale_item", f"저장된 수집({stored['last_seen_at'].isoformat()})보다 이전 항목입니다")
    if stored is not None and item["latest_history"] < stored["latest_history"]:
        raise SourceStoreError("stale_item", f"최신 개정 {item['latest_history']}이 저장된 {stored['latest_history']}보다 이전입니다")
    values = (item.get("code") or "", item["title"], item.get("department") or "", list(item.get("path") or []),
              list(item.get("former_names") or []), item.get("visibility") or "public", status, item["latest_history"])
    if stored is None:
        cursor.execute("""
            INSERT INTO src_regulations (regulation_id, code, title, department, path, former_names, visibility,
                                         status, latest_history, first_seen_at, last_seen_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (rid, *values, seen, seen))
        changes.append("regulation_inserted")
    else:
        cursor.execute("""
            UPDATE src_regulations SET code = %s, title = %s, department = %s, path = %s, former_names = %s,
                   visibility = %s, status = %s, latest_history = %s, last_seen_at = %s, updated_at = now()
            WHERE regulation_id = %s
              AND (code, title, department, path, former_names, visibility, status, latest_history)
                  IS DISTINCT FROM (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (*values, seen, rid, *values))
        if cursor.rowcount:
            changes.append("regulation_updated")
        if stored["status"] != status:
            changes.append(f"status:{stored['status']}->{status}")
        cursor.execute("UPDATE src_regulations SET last_seen_at = %s WHERE regulation_id = %s AND last_seen_at < %s",
                       (seen, rid, seen))

    if item["abolished"]:
        _demote_current(cursor, rid, None, changes)
        _upsert_meta(cursor, rid, revision, "abolition", seen, changes)
    else:
        current_history = revision["history"]
        cursor.execute("SELECT history FROM src_revisions WHERE regulation_id = %s AND status = 'current'", (rid,))
        row = cursor.fetchone()
        if row is not None and row["history"] > current_history:
            raise SourceStoreError("stale_item", f"저장된 시행 개정 {row['history']}이 항목의 {current_history}보다 뒤입니다")
        _demote_current(cursor, rid, current_history, changes)
        _store_current(cursor, item, revision, seen, replace_content, changes)
        abolition = item.get("scheduled_abolition")
        abolition_history = abolition["history"] if abolition else None
        for upcoming in item.get("upcoming") or []:
            # 폐지 예정 규정은 폐지 기록이 upcoming에도 들어 있다. 폐지 기록으로 저장한다.
            if upcoming["history"] != abolition_history:
                _upsert_meta(cursor, rid, _revision_meta(item, upcoming, "upcoming"), "upcoming", seen, changes)
        if abolition:
            _upsert_meta(cursor, rid, _revision_meta(item, abolition, "scheduled_abolition"), "abolition", seen, changes)
        # 시행 전으로 기록했지만 본문을 받지 못한 채 지난 개정은 이전 개정으로 둔다.
        cursor.execute("""
            UPDATE src_revisions SET status = 'superseded', updated_at = now()
            WHERE regulation_id = %s AND status = 'upcoming' AND history < %s RETURNING revision_id
        """, (rid, current_history))
        changes.extend(f"passed:{row['revision_id']}" for row in cursor.fetchall())
    return {"regulation_id": rid, "revision_id": item["revision_id"], "status": status,
            "result": "changed" if changes else "unchanged", "changes": changes}


def _regulation_lock(rid: str) -> int:
    return int.from_bytes(hashlib.sha256(f"src_regulation:{rid}".encode()).digest()[:8], "big", signed=True)


def _demote_current(cursor, rid: str, keep_history: int | None, changes: list[str]) -> None:
    cursor.execute("""
        UPDATE src_revisions SET status = 'superseded', updated_at = now()
        WHERE regulation_id = %s AND status = 'current' AND history IS DISTINCT FROM %s RETURNING revision_id
    """, (rid, keep_history))
    changes.extend(f"superseded:{row['revision_id']}" for row in cursor.fetchall())


def _upsert_meta(cursor, rid: str, meta: dict, status: str, seen: datetime, changes: list[str]) -> None:
    """본문 없는 개정 기록(예정·폐지)을 넣거나 갱신한다. 본문이 있는 개정은 바꾸지 않는다."""
    if meta["effective_date"] is None:
        raise SourceStoreError("invalid_item", f"{meta['revision_id']}에 시행일이 없습니다")
    cursor.execute("""
        INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, promulgation_date,
                                   official_url, status, first_seen_at)
        VALUES (%(revision_id)s, %(rid)s, %(history)s, %(kind)s, %(effective_date)s, %(promulgation_date)s,
                %(official_url)s, %(status)s, %(seen)s)
        ON CONFLICT (revision_id) DO UPDATE SET kind = EXCLUDED.kind, effective_date = EXCLUDED.effective_date,
            promulgation_date = EXCLUDED.promulgation_date, status = EXCLUDED.status, updated_at = now()
        WHERE src_revisions.text IS NULL
          AND (src_revisions.kind, src_revisions.effective_date, src_revisions.promulgation_date, src_revisions.status)
              IS DISTINCT FROM (EXCLUDED.kind, EXCLUDED.effective_date, EXCLUDED.promulgation_date, EXCLUDED.status)
        RETURNING (xmax = 0) AS inserted
    """, meta | {"rid": rid, "status": status, "seen": seen})
    row = cursor.fetchone()
    if row is not None:
        changes.append(f"{'inserted' if row['inserted'] else 'updated'}:{meta['revision_id']}:{status}")


def _store_current(cursor, item: dict, meta: dict, seen: datetime, replace_content: bool,
                   changes: list[str]) -> None:
    revision_id = meta["revision_id"]
    cursor.execute("SELECT status, content_hash FROM src_revisions WHERE revision_id = %s FOR UPDATE", (revision_id,))
    row = cursor.fetchone()
    fields = meta | {"rid": item["regulation_id"], "text": item["text"], "content_hash": item["content_hash"],
                     "history_notes": Json(item.get("history_notes") or []),
                     "warnings": Json(item.get("warnings") or []), "seen": seen}
    if row is None:
        cursor.execute("""
            INSERT INTO src_revisions (revision_id, regulation_id, history, kind, effective_date, promulgation_date,
                                       official_url, status, text, content_hash, history_notes, warnings,
                                       fetched_at, first_seen_at)
            VALUES (%(revision_id)s, %(rid)s, %(history)s, %(kind)s, %(effective_date)s, %(promulgation_date)s,
                    %(official_url)s, 'current', %(text)s, %(content_hash)s, %(history_notes)s, %(warnings)s,
                    %(seen)s, %(seen)s)
        """, fields)
        changes.append(f"inserted:{revision_id}:current")
    elif row["content_hash"] is None or (row["content_hash"] != item["content_hash"] and replace_content):
        if row["content_hash"] is not None:
            cursor.execute("DELETE FROM src_articles WHERE revision_id = %s", (revision_id,))
            cursor.execute("DELETE FROM src_attachments WHERE revision_id = %s", (revision_id,))
            changes.append(f"content_replaced:{revision_id}")
        cursor.execute("""
            UPDATE src_revisions SET kind = %(kind)s, effective_date = %(effective_date)s,
                   promulgation_date = %(promulgation_date)s, status = 'current', text = %(text)s,
                   content_hash = %(content_hash)s, history_notes = %(history_notes)s, warnings = %(warnings)s,
                   fetched_at = %(seen)s, updated_at = now()
            WHERE revision_id = %(revision_id)s
        """, fields)
        changes.append(f"filled:{revision_id}:current")
    elif row["content_hash"] != item["content_hash"]:
        raise SourceStoreError("content_changed", f"{revision_id}의 저장된 본문과 해시가 다릅니다")
    else:
        if row["status"] != "current":
            cursor.execute("UPDATE src_revisions SET status = 'current', updated_at = now() WHERE revision_id = %s",
                           (revision_id,))
            changes.append(f"restored:{revision_id}:current")
        return
    execute_values(cursor, """
        INSERT INTO src_articles (revision_id, ordinal, label, site_article_id, kind, heading, chapter,
                                  start_offset, end_offset, deleted) VALUES %s
    """, [(revision_id, index, a["label"], a.get("id") or "", a["kind"], a.get("heading") or "",
           a.get("chapter") or "", a["start"], a["end"], bool(a.get("deleted")))
          for index, a in enumerate(item.get("articles") or [])])
    execute_values(cursor, "INSERT INTO src_attachments (revision_id, ordinal, name, file_id) VALUES %s",
                   [(revision_id, index, a["name"], a.get("file_id") or "")
                    for index, a in enumerate(item.get("attachments") or [])])


def read_snapshot_file(path: Path) -> dict | None:
    """발행 스냅샷 파일(#17)이면 그 내용을, 항목 목록(JSON 배열·JSONL)이면 None을 돌려준다."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and "regulations" in data and "run_id" in data else None


def read_items(path: Path) -> list[dict]:
    """스냅샷(`{"regulations": [...]}`), JSON 배열, JSONL을 모두 받는다."""
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(data, dict):
        return data["regulations"] if "regulations" in data else [data]
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hsrule_crawler.store", description="공식 규정 원천 DB")
    parser.add_argument("--database-url", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="migration 적용")
    save = sub.add_parser("save", help="수집 항목 저장(항목마다 한 트랜잭션)")
    save.add_argument("items", type=Path)
    save.add_argument("--replace-content", action="store_true", help="같은 개정의 본문이 바뀌었으면 교체한다")
    grant = sub.add_parser("grant-read", help="웹 앱 계정에 원천 테이블 SELECT 권한 부여")
    grant.add_argument("role")
    args = parser.parse_args(argv)
    store = SourceStore(args.database_url)
    if args.command == "init":
        print(json.dumps({"applied": store.initialize()}, ensure_ascii=False))
        return 0
    if args.command == "grant-read":
        store.grant_read_role(args.role)
        print(json.dumps({"granted": args.role, "tables": list(READ_TABLES)}, ensure_ascii=False))
        return 0
    snapshot = read_snapshot_file(args.items)
    failed = 0
    for item in read_items(args.items):
        if "error" in item or item.get("carried_over"):
            continue  # 수집 실패 항목과, 실패해서 직전 스냅샷에서 옮겨 실은 항목(#17)은 저장하지 않는다.
        try:
            result = store.save_item(item, replace_content=args.replace_content)
        except SourceStoreError as exc:
            failed += 1
            result = {"regulation_id": item.get("regulation_id"), "error": exc.code, "message": str(exc)}
        print(json.dumps(result, ensure_ascii=False))
    if snapshot is not None and not snapshot.get("subset"):
        if failed:
            # 항목 일부를 저장하지 못했으면 이 스냅샷을 목록으로 반영하지 않는다. 조회 API는 직전 반영을 계속 보여 준다.
            print(json.dumps({"run_id": snapshot.get("run_id"), "result": "not_recorded",
                              "message": "저장 실패 항목이 있어 스냅샷을 반영하지 않았습니다"}, ensure_ascii=False))
        else:
            try:
                print(json.dumps(store.record_snapshot(snapshot), ensure_ascii=False))
            except SourceStoreError as exc:
                print(json.dumps({"run_id": snapshot.get("run_id"), "error": exc.code, "message": str(exc)},
                                 ensure_ascii=False))
                return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
