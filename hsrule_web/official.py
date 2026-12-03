"""공식 규정 원천 DB(`src_*`, #18) 읽기 전용 조회 (#19).

쓰기는 수집 작업(`hsrule_crawler.store`)만 한다. 웹 앱 계정에는 `python -m hsrule_crawler.store grant-read ROLE`로
SELECT 권한만 준다. 모든 URL은 서버가 만든다. 공식 원문 링크는 공식 호스트(`hsrule_crawler.collect.official_url`)로만,
조회 API 경로는 검증된 ID로만 구성하고 DB에 저장된 문자열을 링크로 그대로 내보내지 않는다.
"""
import re
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING
from urllib.parse import quote

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn
from psycopg2.extras import RealDictCursor

from hsrule_crawler.collect import official_url
from hsrule_web.errors import APIError

if TYPE_CHECKING:
    from hsrule_web.contracts import OfficialExcerptReference

REGULATION_ID_PATTERN = r"^[1-9][0-9]{0,9}$"
REVISION_ID_PATTERN = r"^[1-9][0-9]{0,9}:[1-9][0-9]{0,9}$"
MAX_HISTORY = 2_147_483_647
LISTED_STATUSES = ("in_force", "abolition_scheduled")
CONNECT_TIMEOUT = 3
SESSION_OPTIONS = "-c lock_timeout=2000 -c statement_timeout=5000"  # ms. 넘으면 QueryCanceled → 503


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


def require_official(source: "OfficialSource | None") -> "OfficialSource":
    if source is None:
        raise APIError(503, "official_not_configured", "공식 규정 저장소가 설정되지 않았습니다.")
    return source


def session_dsn(database_url: str) -> str:
    """연결 문자열에 시간 제한을 더한다. connect(options=…)로 넘기면 URL에 이미 있는 options(search_path 등)를
    덮어쓰므로, 기존 options 뒤에 붙인다. 운영자가 URL에 더 짧은 제한을 넣었으면 뒤에 오는 값이 이긴다."""
    params = parse_dsn(database_url)
    params["options"] = " ".join(filter(None, [SESSION_OPTIONS, params.get("options", "")]))
    params.setdefault("connect_timeout", str(CONNECT_TIMEOUT))
    return make_dsn(**params)


REGULATION_COLUMNS = """
    g.regulation_id, g.code, g.title, g.department, g.path, g.former_names, g.visibility, g.status,
    g.latest_history, g.first_seen_at, g.last_seen_at, g.listed_run_id
"""


class OfficialSource:
    def __init__(self, database_url: str):
        self.database_url = database_url
        self._dsn = session_dsn(database_url)

    @contextmanager
    def _cursor(self, *, isolation_level: str | None = None):
        try:
            # 마이그레이션·복원이 테이블을 잠그거나 쿼리가 느려도 요청이 무한정 기다리지 않게 한다. 기다린 요청이
            # 워커 스레드를 모두 차지하면 서버 전체(/health/live 포함)가 응답하지 않는다(#19 오류 점검에서 재현).
            with closing(psycopg2.connect(self._dsn)) as conn:
                conn.set_session(readonly=True, isolation_level=isolation_level)
                with conn, conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    yield cursor
        except (psycopg2.OperationalError, psycopg2.ProgrammingError, psycopg2.InterfaceError):
            # 연결 실패·끊김, 잠금·시간 초과(QueryCanceled), 테이블 없음(init 전), 권한 없음(grant-read 전)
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

    def cited_revisions(self, ranges: list[tuple[str, int, int]], *, include_excerpts: bool = False) -> dict[str, dict]:
        """개정과 조문 메타데이터, 인용한 범위의 해시를 같은 시점의 데이터로 조회한다."""
        ranges = sorted(set(ranges))
        if not ranges:
            return {}
        revision_ids, starts, ends = zip(*ranges)
        with self._cursor(isolation_level="REPEATABLE READ") as cursor:
            cursor.execute("""
                WITH excerpts(revision_id, start_offset, end_offset) AS (
                    SELECT * FROM unnest(%s::text[], %s::integer[], %s::integer[])
                )
                SELECT r.revision_id, r.regulation_id, r.history, r.status AS revision_status, r.effective_date,
                       char_length(r.text) AS text_length, g.title, g.visibility, g.status,
                       e.start_offset, e.end_offset,
                       encode(sha256(convert_to(span.body, 'UTF8')), 'hex') AS excerpt_sha256,
                       CASE WHEN %s THEN span.body END AS excerpt
                FROM excerpts e
                JOIN src_revisions r ON r.revision_id = e.revision_id
                JOIN src_regulations g ON g.regulation_id = r.regulation_id
                CROSS JOIN LATERAL (
                    SELECT CASE WHEN e.end_offset <= char_length(r.text)
                                THEN substr(r.text, e.start_offset + 1, e.end_offset - e.start_offset) END AS body
                ) span
            """, (list(revision_ids), list(starts), list(ends), include_excerpts))
            found: dict[str, dict] = {}
            for row in cursor.fetchall():
                revision = found.setdefault(row["revision_id"], dict(row, articles=[], excerpt_hashes={}, excerpts={}))
                offsets = row["start_offset"], row["end_offset"]
                revision["excerpt_hashes"][offsets] = row["excerpt_sha256"]
                if include_excerpts:
                    revision["excerpts"][offsets] = row["excerpt"]
            cursor.execute("""
                SELECT revision_id, label, kind, start_offset, end_offset FROM src_articles
                WHERE revision_id = ANY(%s) ORDER BY revision_id, ordinal
            """, (list(found),))
            for row in cursor.fetchall():
                found[row["revision_id"]]["articles"].append(row)
            return found

    def health(self) -> bool:
        try:
            with self._cursor() as cursor:
                cursor.execute("SELECT 1 FROM src_regulations LIMIT 0")
            return True
        except APIError:
            return False

    def index_ready(self) -> bool:
        """원천 DB를 읽을 수 있고 RAG 색인(`hs_reg_*`, 같은 DB)에 현재 개정의 청크가 있는가(#20 준비 상태).

        색인 테이블이 없거나(색인 전), 웹 계정에 읽기 권한이 없거나, 잠겨서 시간 안에 못 읽으면 False다.
        """
        try:
            with self._cursor() as cursor:
                cursor.execute("SELECT 1 FROM src_regulations LIMIT 0")
                cursor.execute("""
                    SELECT EXISTS (SELECT 1 FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                                   WHERE r.is_current) AS ready
                """)
                return bool(cursor.fetchone()["ready"])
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


# --- 질의 출처 검증 (#66) ------------------------------------------------------------------------------

ARTICLE_LIKE = re.compile(r"^(?:제\d+조|부칙)")
ADDENDUM_INNER = re.compile(r"^제\d+조(?:의\d+)?$")  # 부칙 안의 조(색인 라벨 '<부칙 라벨>제2조', #60)


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _cited_article(label: str, articles: list[dict]) -> int | None:
    """색인 라벨이 가리키는 원천 조문의 위치. 조문 밖 구간(머리말·장 제목·별표)이면 None."""
    for index, article in enumerate(articles):
        if label == _compact(article["label"]):
            return index
    for index, article in enumerate(articles):
        own = _compact(article["label"])
        if article["kind"] == "addendum" and label.startswith(own) and ADDENDUM_INNER.match(label[len(own):]):
            return index
    return None


def verify_citation(reference: "OfficialExcerptReference", revision: dict | None, *,
                    article_id: str, include_private: bool) -> dict | None:
    """원천 DB 기준으로 공식 출처 하나를 확인하고 응답 항목을 만든다. 허용되지 않으면 None.

    - 개정이 원천 DB에 있고 그 규정의 현재 시행 개정이며 본문이 있어야 한다(다른·이전·예정 개정 거부).
    - 규정이 폐지되지 않았고, 공개 질의면 공개 규정이어야 한다.
    - 문자 범위가 본문 안이어야 한다. 조문 라벨이 있으면 그 조문의 범위(앞뒤 조문 사이)를 벗어나지 않아야 한다.
      조문 밖 구간(머리말·별표)이라고 하면 어떤 조문과도 겹치지 않아야 하고, 조문처럼 보이는 없는 라벨은 거부한다.
    - 색인이 제공한 발췌와 같은 범위의 원문 해시가 일치해야 한다.
    """
    if revision is None or revision["regulation_id"] != reference.regulation_id:
        return None
    if (revision["revision_status"] != "current" or revision["text_length"] is None
            or revision["status"] not in LISTED_STATUSES
            or (revision["visibility"] != "public" and not include_private)):
        return None
    start, end, length = reference.source_start, reference.source_end, revision["text_length"]
    if not 0 <= start < end <= length:
        return None
    if revision["excerpt_hashes"].get((start, end)) != reference.source_sha256:
        return None
    articles = revision["articles"]
    label = _compact(article_id)
    index = _cited_article(label, articles) if label else None
    if index is None:
        if ARTICLE_LIKE.match(label) or any(a["start_offset"] < end and start < a["end_offset"] for a in articles):
            return None
        article = None
        spans_context = False
    else:
        low = articles[index - 1]["end_offset"] if index > 0 else 0
        high = articles[index + 1]["start_offset"] if index + 1 < len(articles) else length
        if not low <= start < end <= high:
            return None
        article = articles[index]["label"]
        spans_context = start < articles[index]["start_offset"] or end > articles[index]["end_offset"]
    rid, history = reference.regulation_id, revision["history"]
    return {"kind": "official_html", "regulation_id": rid, "revision_id": reference.revision_id, "history": history,
            "title": revision["title"], "article": article, "start": start, "end": end,
            "effective_date": revision["effective_date"], "url": official_url(int(rid), history),
            "api_url": article_path(rid, history, article) if article else revision_path(rid, history),
            "revision_api_url": revision_path(rid, history) if spans_context else None,
            "chunk_id": reference.chunk_id}
