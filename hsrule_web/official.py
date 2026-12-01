"""공식 규정 원천 DB(`src_*`, #18) 읽기 전용 조회 (#19).

쓰기는 수집 작업(`hsrule_crawler.store`)만 한다. 웹 앱 계정에는 `python -m hsrule_crawler.store grant-read ROLE`로
SELECT 권한만 준다. 모든 URL은 서버가 만든다. 공식 원문 링크는 공식 호스트(`hsrule_crawler.collect.official_url`)로만,
조회 API 경로는 검증된 ID로만 구성하고 DB에 저장된 문자열을 링크로 그대로 내보내지 않는다.
"""
from contextlib import closing, contextmanager
from urllib.parse import quote

import psycopg2
from psycopg2.extras import RealDictCursor

from hsrule_crawler.collect import official_url
from hsrule_web.errors import APIError

REGULATION_ID_PATTERN = r"^[1-9][0-9]{0,9}$"
MAX_HISTORY = 2_147_483_647
LISTED_STATUSES = ("in_force", "abolition_scheduled")


def regulation_path(regulation_id: str) -> str:
    return f"/official/regulations/{regulation_id}"


def revision_path(regulation_id: str, history: int) -> str:
    return f"{regulation_path(regulation_id)}/revisions/{history}"


def article_path(regulation_id: str, history: int, label: str) -> str:
    # 라벨에는 괄호·'#'(같은 조 번호 구분, #17)가 들어간다. 경로 한 칸으로 인코딩한다.
    return f"{revision_path(regulation_id, history)}/articles/{quote(label, safe='')}"


def not_found(kind: str) -> APIError:
    messages = {
        "regulation": "공식 규정을 찾을 수 없습니다.",
        "revision": "해당 개정을 찾을 수 없습니다.",
        "revision_text": "해당 개정은 본문을 수집하지 않았습니다(시행 예정·폐지 기록 또는 시행 중에 수집하지 못한 개정).",
        "article": "해당 조문을 찾을 수 없습니다.",
    }
    return APIError(404, f"official_{kind}_not_found", messages[kind])


def unavailable() -> APIError:
    return APIError(503, "official_unavailable", "공식 규정 저장소를 사용할 수 없습니다.")


REGULATION_COLUMNS = """
    g.regulation_id, g.code, g.title, g.department, g.path, g.former_names, g.visibility, g.status,
    g.latest_history, g.first_seen_at, g.last_seen_at, g.listed_run_id
"""


class OfficialSource:
    def __init__(self, database_url: str):
        self.database_url = database_url

    @contextmanager
    def _cursor(self):
        try:
            with closing(psycopg2.connect(self.database_url, connect_timeout=3)) as conn:
                conn.set_session(readonly=True)
                with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    yield cursor
        except (psycopg2.OperationalError, psycopg2.ProgrammingError):
            # 연결 실패, 테이블 없음(init 전), 권한 없음(grant-read 전)
            raise unavailable() from None

    # --- 조회 -------------------------------------------------------------------------------------

    def latest_snapshot(self, cursor) -> dict | None:
        cursor.execute("""
            SELECT run_id, generated_at, today, complete, incomplete_reasons, regulation_count, saved_at
            FROM src_snapshots ORDER BY generated_at DESC LIMIT 1
        """)
        return cursor.fetchone()

    def regulations(self, *, include_private: bool, statuses=LISTED_STATUSES,
                    listed_only: bool = True) -> tuple[dict | None, list[dict]]:
        """(마지막 반영 스냅샷, 규정 목록). 스냅샷을 반영한 적이 있으면 기본적으로 그 스냅샷에 실린 규정만 낸다."""
        with self._cursor() as cursor:
            snapshot = self.latest_snapshot(cursor)
            cursor.execute(f"""
                SELECT {REGULATION_COLUMNS}, r.history AS current_history, r.kind AS current_kind,
                       r.effective_date AS current_effective_date, r.promulgation_date AS current_promulgation_date
                FROM src_regulations g
                LEFT JOIN src_revisions r ON r.regulation_id = g.regulation_id AND r.status = 'current'
                WHERE g.status = ANY(%(statuses)s)
                  AND (%(private)s OR g.visibility = 'public')
                  AND (NOT %(listed_only)s OR %(run_id)s::text IS NULL OR g.listed_run_id = %(run_id)s)
                ORDER BY g.code, g.regulation_id::bigint
            """, {"statuses": list(statuses), "private": include_private, "listed_only": listed_only,
                  "run_id": snapshot["run_id"] if snapshot else None})
            return snapshot, cursor.fetchall()

    def regulation(self, regulation_id: str, *, include_private: bool) -> tuple[dict | None, dict, list[dict]]:
        with self._cursor() as cursor:
            snapshot = self.latest_snapshot(cursor)
            regulation = self._regulation_row(cursor, regulation_id, include_private)
            cursor.execute("""
                SELECT revision_id, history, kind, status, effective_date, promulgation_date, fetched_at,
                       text IS NOT NULL AS has_text
                FROM src_revisions WHERE regulation_id = %s ORDER BY history DESC
            """, (regulation_id,))
            return snapshot, regulation, cursor.fetchall()

    def revision(self, regulation_id: str, history: int | None, *, include_private: bool):
        """history가 None이면 현재 시행 개정. (스냅샷, 규정, 개정, 조문, 첨부)."""
        with self._cursor() as cursor:
            snapshot = self.latest_snapshot(cursor)
            regulation = self._regulation_row(cursor, regulation_id, include_private)
            if history is None:
                cursor.execute("SELECT * FROM src_revisions WHERE regulation_id = %s AND status = 'current'",
                               (regulation_id,))
            else:
                cursor.execute("SELECT * FROM src_revisions WHERE regulation_id = %s AND history = %s",
                               (regulation_id, history))
            revision = cursor.fetchone()
            if revision is None:
                raise not_found("revision")
            if revision["text"] is None:
                raise not_found("revision_text")
            cursor.execute("""
                SELECT ordinal, label, site_article_id, kind, heading, chapter, start_offset, end_offset, deleted
                FROM src_articles WHERE revision_id = %s ORDER BY ordinal
            """, (revision["revision_id"],))
            articles = cursor.fetchall()
            cursor.execute("SELECT name, file_id FROM src_attachments WHERE revision_id = %s ORDER BY ordinal",
                           (revision["revision_id"],))
            return snapshot, regulation, revision, articles, cursor.fetchall()

    def health(self) -> bool:
        try:
            with self._cursor() as cursor:
                cursor.execute("SELECT 1 FROM src_regulations LIMIT 0")
            return True
        except APIError:
            return False

    @staticmethod
    def _regulation_row(cursor, regulation_id: str, include_private: bool) -> dict:
        cursor.execute(f"SELECT {REGULATION_COLUMNS} FROM src_regulations g WHERE g.regulation_id = %s",
                       (regulation_id,))
        row = cursor.fetchone()
        if row is None or (row["visibility"] != "public" and not include_private):
            raise not_found("regulation")
        return row


# --- 응답 조립 -----------------------------------------------------------------------------------------

def snapshot_info(snapshot: dict | None) -> dict | None:
    if snapshot is None:
        return None
    return {"run_id": snapshot["run_id"], "generated_at": snapshot["generated_at"], "today": snapshot["today"],
            "complete": snapshot["complete"], "incomplete_reasons": list(snapshot["incomplete_reasons"]),
            "regulation_count": snapshot["regulation_count"], "saved_at": snapshot["saved_at"]}


def listed(regulation: dict, snapshot: dict | None) -> bool | None:
    """마지막 반영 스냅샷에 실렸는지. 반영한 스냅샷이 없으면 알 수 없다(None)."""
    return None if snapshot is None else regulation["listed_run_id"] == snapshot["run_id"]


def revision_meta(regulation_id: str, row: dict) -> dict:
    has_text = row["has_text"] if "has_text" in row else row.get("text") is not None
    return {"revision_id": row["revision_id"], "history": row["history"], "kind": row["kind"],
            "status": row["status"], "effective_date": row["effective_date"],
            "promulgation_date": row["promulgation_date"], "has_text": has_text,
            "official_url": official_url(int(regulation_id), row["history"]),
            "api_url": revision_path(regulation_id, row["history"]) if has_text else None}


def regulation_summary(row: dict, snapshot: dict | None) -> dict:
    rid = row["regulation_id"]
    current = None
    if row.get("current_history") is not None:
        current = revision_meta(rid, {"revision_id": f"{rid}:{row['current_history']}",
                                      "history": row["current_history"], "kind": row["current_kind"],
                                      "status": "current", "effective_date": row["current_effective_date"],
                                      "promulgation_date": row["current_promulgation_date"], "has_text": True})
    return {"regulation_id": rid, "code": row["code"], "title": row["title"], "department": row["department"],
            "path": list(row["path"]), "former_names": list(row["former_names"]), "visibility": row["visibility"],
            "status": row["status"], "latest_history": row["latest_history"], "listed": listed(row, snapshot),
            "last_seen_at": row["last_seen_at"], "current": current,
            "official_url": official_url(int(rid), current["history"] if current else row["latest_history"]),
            "api_url": regulation_path(rid)}


def article_item(regulation_id: str, history: int, row: dict) -> dict:
    return {"label": row["label"], "kind": row["kind"], "heading": row["heading"], "chapter": row["chapter"],
            "site_article_id": row["site_article_id"], "start": row["start_offset"], "end": row["end_offset"],
            "deleted": row["deleted"], "api_url": article_path(regulation_id, history, row["label"])}
