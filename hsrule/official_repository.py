"""공식 규정 색인 저장소 (#24). 개정 단위로 원자적으로 저장·교체·삭제한다."""
import math
import sys
import unicodedata
from contextlib import closing, contextmanager

import psycopg2
from psycopg2.extras import Json, RealDictCursor, execute_values

from hsrule.migrations import apply_migrations

EMBEDDING_DIM = 384
REVISION_COLUMNS = ("revision_id, regulation_id, title, official_url, text_hash, visibility, is_current, "
                    "embedding_model, embedding_version, chunk_params, chunk_count, indexed_at")


def normalize_search_text(text: str) -> str:
    """키워드 검색용 정규화. NFKC로 상첨자·전각 문자를 보통 문자로 바꾸고 소문자로 만든다."""
    return unicodedata.normalize("NFKC", text).casefold()


def vector_literal(values) -> str:
    if len(values) != EMBEDDING_DIM or not all(math.isfinite(v) for v in values) or not any(values):
        raise ValueError(f"{EMBEDDING_DIM}차원의 유한한 영벡터가 아닌 임베딩이 필요합니다.")
    return str([float(value) for value in values])


class IndexConsistencyError(ValueError):
    """색인에 이미 다른 임베딩 모델·차원·청킹 설정의 벡터가 있다."""


class OfficialRepository:
    def __init__(self, database_url: str, *, require_stored_pdfs: bool = False):
        self.database_url = database_url
        self.require_stored_pdfs = require_stored_pdfs

    @contextmanager
    def cursor(self):
        with closing(psycopg2.connect(self.database_url)) as conn, conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                yield cursor

    @contextmanager
    def pdf_sync_lock(self):
        """Serialize PDF reconciliation across processes without holding a write transaction."""
        with closing(psycopg2.connect(self.database_url)) as conn:
            conn.autocommit = True
            with conn.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(hashtext(%s), 0)", ("hsrule_pdf_sync",))
                acquired = cursor.fetchone()[0]
            # The connection releases the lock on close, including after interrupted runs.
            yield acquired

    def initialize(self) -> list[str]:
        """적용되지 않은 migration만 실행한다. 여러 번 실행해도 데이터를 지우지 않는다."""
        with self.cursor() as cursor:
            return apply_migrations(cursor)

    def index_meta(self) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute("SELECT embedding_model, embedding_dim, chunk_params, embedding_version FROM hs_reg_index_meta")
            return cursor.fetchone()

    def _enforce_meta(self, cursor, revision: dict) -> None:
        """색인 전체의 모델·차원·청킹 설정이 섞이지 않게 한다.

        다른 설정으로 색인하려면 이 개정 외에 남은 개정이 없어야 한다(= 사실상 재구축).
        """
        incoming = (revision["embedding_model"], EMBEDDING_DIM, revision["chunk_params"])
        version = revision.get("embedding_version")
        select = ("SELECT embedding_model, embedding_dim, chunk_params, embedding_version "
                  "FROM hs_reg_index_meta FOR UPDATE")
        cursor.execute(select)
        current = cursor.fetchone()
        if current is None:
            # 메타 행이 아직 없으면 FOR UPDATE가 잠글 행이 없다(#54). 색인 전체에 하나뿐인 잠금을 잡고,
            # 기다리는 동안 다른 저장이 메타를 만들었을 수 있으므로 잠금 아래에서 다시 읽는다.
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("hs_reg_index_meta",))
            cursor.execute(select)
            current = cursor.fetchone()
        if current is not None:
            same = (current["embedding_model"], current["embedding_dim"], current["chunk_params"]) == incoming
            # 모델 버전(#24): 기록된 버전이 있으면 같아야 한다. 이전 색인(NULL)은 이번 버전으로 채운다.
            known = current["embedding_version"]
            if same and (known is None or version is None or known == version):
                if known is None and version is not None:
                    cursor.execute("UPDATE hs_reg_index_meta SET embedding_version = %s, updated_at = now()",
                                   (Json(version),))
                return
            cursor.execute("SELECT count(*) AS others FROM hs_reg_revisions WHERE revision_id <> %s",
                           (revision["revision_id"],))
            if cursor.fetchone()["others"] > 0:
                differs = "모델 버전(리비전·토크나이저)" if same else f"{current['embedding_model']}·{current['chunk_params']}"
                raise IndexConsistencyError(
                    f"색인의 {differs}이(가) 이번 설정과 다릅니다. "
                    "다른 모델·버전·청킹 설정으로 색인하려면 전체를 재구축하세요.")
        cursor.execute("""
            INSERT INTO hs_reg_index_meta (id, embedding_model, embedding_dim, chunk_params, embedding_version)
            VALUES (true, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET embedding_model = EXCLUDED.embedding_model,
                embedding_dim = EXCLUDED.embedding_dim, chunk_params = EXCLUDED.chunk_params,
                embedding_version = EXCLUDED.embedding_version, updated_at = now()
        """, (incoming[0], incoming[1], Json(incoming[2]), Json(version) if version is not None else None))

    def health(self) -> dict:
        with self.cursor() as cursor:
            cursor.execute("""
                SELECT (SELECT count(*) FROM hs_reg_revisions WHERE is_current) AS current_revisions,
                       (SELECT count(*) FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                         WHERE r.is_current) AS current_chunks
            """)
            status = dict(cursor.fetchone())
        status["ready"] = status["current_revisions"] > 0 and status["current_chunks"] > 0
        return status

    def get_revision(self, revision_id: str) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute(f"SELECT {REVISION_COLUMNS} FROM hs_reg_revisions WHERE revision_id = %s", (revision_id,))
            return cursor.fetchone()

    def current_revision(self, regulation_id: str) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute(f"SELECT {REVISION_COLUMNS} FROM hs_reg_revisions "
                           "WHERE regulation_id = %s AND is_current", (regulation_id,))
            return cursor.fetchone()

    def list_revisions(self, regulation_id: str | None = None) -> list[dict]:
        with self.cursor() as cursor:
            cursor.execute(f"""
                SELECT {REVISION_COLUMNS} FROM hs_reg_revisions
                WHERE %s::text IS NULL OR regulation_id = %s ORDER BY regulation_id, indexed_at, revision_id
            """, (regulation_id, regulation_id))
            return cursor.fetchall()

    def save_revision(self, revision: dict, chunks: list[dict], vectors: list[list[float]],
                      *, make_current: bool = True) -> dict:
        """한 트랜잭션에서 개정과 청크를 저장한다. 같은 revision_id가 있으면 통째로 교체한다.

        make_current이면 같은 규정의 이전 현재 개정을 내리고 이 개정을 현재로 올린다.
        중간에 실패하면 이전 상태가 그대로 남는다.
        """
        if not chunks or len(chunks) != len(vectors):
            raise ValueError("청크와 임베딩의 개수가 일치해야 하며 비어 있을 수 없습니다.")
        visibility = revision.get("visibility", "public")
        if visibility not in ("public", "private"):
            raise ValueError("visibility는 public 또는 private이어야 합니다.")
        rows = []
        for chunk, vector in zip(chunks, vectors):
            if chunk["revision_id"] != revision["revision_id"] or chunk["regulation_id"] != revision["regulation_id"]:
                raise ValueError("청크의 규정/개정 ID가 일치하지 않습니다.")
            rows.append((chunk["id"], chunk["revision_id"], chunk["ordinal"], chunk["regulation_id"],
                         chunk["article_id"], chunk["kind"], chunk["chapter"], chunk["source_start"],
                         chunk["source_end"], chunk["content"], chunk["embedding_text"],
                         normalize_search_text(chunk["content"]),
                         Json(chunk["references"]), chunk["deleted"], visibility, make_current,
                         vector_literal(vector), chunk.get("source_id", ""), Json(chunk.get("reference_targets", [])),
                         chunk.get("source_kind", "official_html"), chunk.get("page_start"), chunk.get("page_end")))
        with self.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (revision["regulation_id"],))
            self._enforce_meta(cursor, revision)
            cursor.execute("DELETE FROM hs_reg_revisions WHERE revision_id = %s", (revision["revision_id"],))
            if make_current:
                cursor.execute("UPDATE hs_reg_revisions SET is_current = false "
                               "WHERE regulation_id = %s AND is_current RETURNING revision_id",
                               (revision["regulation_id"],))
                demoted = [row["revision_id"] for row in cursor.fetchall()]
                if demoted:  # 내려간 개정의 청크는 검색 대상에서 빠진다.
                    cursor.execute("UPDATE hs_reg_chunks SET searchable = false WHERE revision_id = ANY(%s)",
                                   (demoted,))
            cursor.execute(f"""
                INSERT INTO hs_reg_revisions (revision_id, regulation_id, title, official_url, text_hash,
                    visibility, is_current, embedding_model, embedding_version, chunk_params, chunk_count)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {REVISION_COLUMNS}
            """, (revision["revision_id"], revision["regulation_id"], revision["title"], revision["official_url"],
                  revision["text_hash"], revision.get("visibility", "public"), make_current,
                  revision["embedding_model"],
                  Json(revision["embedding_version"]) if revision.get("embedding_version") else None,
                  Json(revision["chunk_params"]), len(rows)))
            saved = cursor.fetchone()
            execute_values(cursor, """
                INSERT INTO hs_reg_chunks (id, revision_id, ordinal, regulation_id, article_id, kind, chapter,
                    source_start, source_end, content, embedding_text, search_text, refs, deleted, visibility,
                    searchable, embedding, source_article_id, ref_targets, source_kind, page_start, page_end)
                VALUES %s
            """, rows, template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)")
            return saved

    def delete_revision(self, revision_id: str) -> bool:
        with self.cursor() as cursor:
            cursor.execute("DELETE FROM hs_reg_revisions WHERE revision_id = %s", (revision_id,))
            return cursor.rowcount > 0

    def delete_regulation(self, regulation_id: str) -> int:
        """규정 전체(모든 개정)를 색인에서 제거하고 지운 개정 수를 반환한다."""
        with self.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (regulation_id,))
            cursor.execute("DELETE FROM hs_reg_revisions WHERE regulation_id = %s", (regulation_id,))
            return cursor.rowcount

    def prune_revisions(self, regulation_id: str, keep_previous: int = 1) -> int:
        """현재 개정과 가장 최근 이전 개정 keep_previous개만 남기고 오래된 개정을 지운다."""
        with self.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (regulation_id,))
            cursor.execute("""
                DELETE FROM hs_reg_revisions WHERE regulation_id = %s AND NOT is_current AND revision_id NOT IN (
                    SELECT revision_id FROM hs_reg_revisions WHERE regulation_id = %s AND NOT is_current
                    ORDER BY indexed_at DESC, revision_id DESC LIMIT %s)
            """, (regulation_id, regulation_id, max(0, keep_previous)))
            return cursor.rowcount

    def regulation_ids(self) -> list[str]:
        with self.cursor() as cursor:
            cursor.execute("SELECT DISTINCT regulation_id FROM hs_reg_revisions ORDER BY regulation_id")
            return [row["regulation_id"] for row in cursor.fetchall()]

    # ---- 색인 실행 기록 (#25) ----
    def start_run(self, embedding_model: str, revision_ids: list[str]) -> int:
        with self.cursor() as cursor:
            cursor.execute("INSERT INTO hs_reg_index_runs (embedding_model, snapshot_revisions) "
                           "VALUES (%s, %s) RETURNING id", (embedding_model, Json(revision_ids)))
            return cursor.fetchone()["id"]

    def finish_run(self, run_id: int, report: dict, ok: bool, *, completed: bool | None = None) -> None:
        """실행을 마감한다(#56). completed: 끝까지 갔는지. ok: 끝까지 갔고 실패한 규정이 없는지.

        status는 succeeded·partial·aborted 중 하나로 남는다. completed를 주지 않으면(이전 호출) ok로 판단한다.
        """
        completed = ok if completed is None else completed
        ok = bool(ok and completed)
        status = "succeeded" if ok else "partial" if completed else "aborted"
        version = (report.get("preflight") or {}).get("tokenizer_sha256") and {
            key: report["preflight"].get(key) for key in ("model", "revision", "tokenizer_sha256", "dim")}
        with self.cursor() as cursor:
            cursor.execute("UPDATE hs_reg_index_runs SET finished_at = now(), report = %s, ok = %s, status = %s, "
                           "completed = %s, embedding_version = COALESCE(%s, embedding_version) WHERE id = %s",
                           (Json(report), ok, status, completed, Json(version) if version else None, run_id))

    _RUN_COLUMNS = ("id, started_at, finished_at, embedding_model, snapshot_revisions, report, ok, "
                    "COALESCE(status, 'running') AS status, completed, embedding_version")

    def last_run(self) -> dict | None:
        """가장 최근 실행. 중단·부분 실패도 그대로 보인다(성공한 이전 실행으로 바꿔 보여 주지 않는다)."""
        with self.cursor() as cursor:
            cursor.execute(f"SELECT {self._RUN_COLUMNS} FROM hs_reg_index_runs "
                           "ORDER BY started_at DESC, id DESC LIMIT 1")
            return cursor.fetchone()

    def last_successful_run(self) -> dict | None:
        with self.cursor() as cursor:
            cursor.execute(f"SELECT {self._RUN_COLUMNS} FROM hs_reg_index_runs WHERE status = 'succeeded' "
                           "ORDER BY started_at DESC, id DESC LIMIT 1")
            return cursor.fetchone()

    def pending_revisions(self, revision_ids: list[str]) -> list[str]:
        """실행 대상 개정 중 아직 현재 개정으로 색인되지 않은 것(다시 실행할 대상, #56)."""
        wanted = [rid for rid in dict.fromkeys(revision_ids or []) if rid]
        if not wanted:
            return []
        with self.cursor() as cursor:
            cursor.execute("SELECT revision_id FROM hs_reg_revisions WHERE revision_id = ANY(%s) AND is_current",
                           (wanted,))
            done = {row["revision_id"] for row in cursor.fetchall()}
        return [rid for rid in wanted if rid not in done]
    # ---- 검색 (#26) ----
    # 후보는 항상 (1) 현재 개정 또는 지정한 개정, (2) 권한 범위, (3) 삭제 조항 제외 조건을 거친다.
    # 웹 모드에서는 보조 PDF의 보관 상태도 후보 제한 전에 확인한다.
    _CANDIDATE = """
        c.id, c.revision_id, c.regulation_id, r.title, r.official_url, c.article_id, c.kind, c.chapter,
        c.content, c.source_start, c.source_end, c.refs, c.deleted, c.visibility, r.is_current,
        c.source_article_id, c.ref_targets, c.source_kind, c.page_start, c.page_end
    """
    _STORED_PDF = """(c.source_kind <> 'pdf' OR EXISTS (
        SELECT 1 FROM web_documents d WHERE d.id = substring(c.regulation_id FROM 5)
          AND c.revision_id = c.regulation_id || ':' || left(d.content_hash, 12)
          AND (%s OR d.visibility = 'public')
    ))"""
    SEARCH_TIMEOUT_MS = 5_000
    EF_SEARCH = 200

    def _scope(self, include_private, regulation_ids, revision_ids, include_deleted, *, official_only=False):
        clauses, params = [], []
        if revision_ids:
            revision_ids = list(dict.fromkeys(revision_ids))
            clauses.append("c.revision_id = ANY(%s)")
            params.append(revision_ids)
        else:
            clauses.append("c.searchable")
        if regulation_ids:
            clauses.append("c.regulation_id = ANY(%s)")
            params.append(list(regulation_ids))
        if not include_private:
            clauses.append("c.visibility = 'public'")
        if not include_deleted:
            clauses.append("NOT c.deleted")
        if official_only:
            clauses.append("c.source_kind = 'official_html'")
        elif self.require_stored_pdfs:
            clauses.append(self._STORED_PDF)
            params.append(include_private)
        return " AND ".join(clauses), params

    def _guard_revisions(self, revision_ids) -> None:
        """한 규정의 두 개정을 함께 검색하지 않는다. 같은 조항이 개정별로 중복 근거가 된다."""
        if not revision_ids:
            return
        with self.cursor() as cursor:
            cursor.execute("""
                SELECT regulation_id, count(*) AS revisions FROM hs_reg_revisions
                WHERE revision_id = ANY(%s) GROUP BY regulation_id HAVING count(*) > 1
            """, (list(dict.fromkeys(revision_ids)),))
            mixed = [row["regulation_id"] for row in cursor.fetchall()]
        if mixed:
            raise ValueError(f"한 규정의 여러 개정을 함께 검색할 수 없습니다: {', '.join(mixed)}")

    @contextmanager
    def _search_cursor(self, timeout_ms: int | None = None):
        """검색 질의 상한. 요청 마감까지 남은 시간(timeout_ms)이 더 짧으면 그 값을 쓴다(#51)."""
        limit = self.SEARCH_TIMEOUT_MS if timeout_ms is None else max(1, min(int(timeout_ms), self.SEARCH_TIMEOUT_MS))
        with self.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = %s", (limit,))
            yield cursor

    @staticmethod
    def _ordered(rows: list[dict]) -> list[dict]:
        # 벡터 질의는 인덱스가 정렬을 제공해야 하므로 SQL에서 2차 키를 쓰지 않고 여기서 동순위를 정한다.
        return sorted(rows, key=lambda row: (-float(row["score"]), row["id"]))

    def searchable_regulation_titles(self, *, include_private=False, timeout_ms=None) -> list[dict]:
        """현재의 공식 규정 제목만 질의 범위 해석에 사용한다."""
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute("""
                SELECT regulation_id, revision_id, title FROM hs_reg_revisions
                WHERE is_current AND regulation_id NOT LIKE 'pdf-%%'
                  AND (%s OR visibility = 'public')
            """, (include_private,))
            return cursor.fetchall()

    def vector_candidates(self, embedding, *, limit=20, include_private=False, regulation_ids=None,
                          revision_ids=None, include_deleted=False, timeout_ms=None, official_only=False) -> list[dict]:
        """코사인 유사도 상위 후보. score는 1 - 코사인 거리이며 score_kind는 cosine이다."""
        self._guard_revisions(revision_ids)
        where, params = self._scope(include_private, regulation_ids, revision_ids, include_deleted,
                                    official_only=official_only)
        literal = vector_literal(embedding)
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute("SET LOCAL hnsw.ef_search = %s", (self.EF_SEARCH,))
            cursor.execute(f"""
                SELECT {self._CANDIDATE}, 1 - (c.embedding <=> %s::vector) AS score
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                WHERE {where} ORDER BY c.embedding <=> %s::vector LIMIT %s
            """, [literal, *params, literal, max(0, min(limit, 100))])
            rows = [dict(row, score_kind="cosine") for row in cursor.fetchall()]
        return self._ordered(rows)

    def keyword_candidates(self, terms: list[str], *, limit=20, include_private=False, regulation_ids=None,
                           revision_ids=None, include_deleted=False, timeout_ms=None, official_only=False) -> list[dict]:
        """용어 포함 수 기반 후보. score는 유사도가 아니라 어휘 일치 점수이며 score_kind는 lexical이다."""
        terms = [normalize_search_text(t) for t in dict.fromkeys(terms) if t][:12]
        if not terms:
            return []
        self._guard_revisions(revision_ids)
        where, params = self._scope(include_private, regulation_ids, revision_ids, include_deleted,
                                    official_only=official_only)
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute(f"""
                SELECT {self._CANDIDATE}, lexical.matched::float + lexical.hits::float / 1000 AS score
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                CROSS JOIN LATERAL (
                    SELECT sum((strpos(c.search_text, term) > 0)::int
                               + (strpos(lower(c.article_id), term) > 0)::int) AS matched,
                           sum((length(c.search_text) - length(replace(c.search_text, term, '')))
                               / length(term)) AS hits
                    FROM unnest(%s::text[]) AS term
                ) lexical
                WHERE {where} AND lexical.matched > 0
                ORDER BY score DESC, c.id LIMIT %s
            """, [terms, *params, max(0, min(limit, 100))])
            return [dict(row, score_kind="lexical") for row in cursor.fetchall()]

    def article_candidates(self, article_ids: list[str], *, limit=20, include_private=False,
                           regulation_ids=None, revision_ids=None, include_deleted=False,
                           timeout_ms=None, official_only=False) -> list[dict]:
        """조항 ID 완전 일치 후보. 유사도가 아니므로 score는 없고 score_kind는 exact다."""
        if not article_ids:
            return []
        self._guard_revisions(revision_ids)
        where, params = self._scope(include_private, regulation_ids, revision_ids, include_deleted,
                                    official_only=official_only)
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute(f"""
                SELECT {self._CANDIDATE}
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                WHERE {where} AND c.article_id = ANY(%s)
                ORDER BY c.revision_id, c.ordinal LIMIT %s
            """, [*params, list(article_ids), max(0, min(limit, 100))])
            return [dict(row, score=None, score_kind="exact") for row in cursor.fetchall()]

    def following_article_chunks(self, chunk_ids: list[str], *, include_private=False, revision_ids=None,
                                 timeout_ms=None) -> dict[str, dict]:
        """검색된 공식 조문의 바로 다음 청크. 개정, 조 번호와 공개 범위를 유지한다."""
        where, params = self._scope(include_private, None, revision_ids, False, official_only=True)
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute(f"""
                SELECT {self._CANDIDATE}, anchor.id AS anchor_id
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                JOIN hs_reg_chunks anchor ON anchor.revision_id = c.revision_id
                    AND c.ordinal = anchor.ordinal + 1 AND c.article_id = anchor.article_id
                    AND c.visibility = anchor.visibility
                WHERE {where} AND c.kind = 'article' AND anchor.id = ANY(%s)
            """, [*params, chunk_ids])
            return {row["anchor_id"]: row for row in cursor.fetchall()}

    def addendum_candidates(self, regulation_id: str, revision_id: str, date: str, *, limit=4,
                            include_private=False, timeout_ms=None, official_only=False) -> list[dict]:
        """같은 개정에서 공포일이 date(예: 2016.2.3)인 부칙의 청크(#77). 라벨의 점·공백·'공포' 표기 차이는 무시한다."""
        import re

        where, params = self._scope(include_private, [regulation_id], [revision_id], False,
                                    official_only=official_only)
        with self._search_cursor(timeout_ms) as cursor:
            cursor.execute(f"""
                SELECT {self._CANDIDATE}, c.ordinal
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                WHERE {where} AND c.article_id LIKE '부칙(%%'
                ORDER BY c.ordinal LIMIT 500
            """, params)
            rows = cursor.fetchall()
        wanted = tuple(int(part) for part in date.split("."))
        found = []
        for row in rows:
            match = re.match(r"부칙\((\d{4})\.(\d{1,2})\.(\d{1,2})", row["article_id"])
            if match and tuple(int(part) for part in match.groups()) == wanted:
                found.append(dict(row, score=None, score_kind="exact"))
        return found[:max(0, min(limit, 20))]

    def chunks_of(self, revision_id: str) -> list[dict]:
        with self.cursor() as cursor:
            cursor.execute("SELECT id, ordinal, article_id, kind, source_start, source_end, content, "
                           "visibility, searchable, deleted, source_article_id "
                           "FROM hs_reg_chunks WHERE revision_id = %s ORDER BY ordinal", (revision_id,))
            return cursor.fetchall()

    def set_official_url(self, revision_id: str, official_url: str) -> int:
        """본문이 같은 개정의 공식 URL만 교정한다. 청크는 개정 행의 URL을 조인해 쓰므로 검색 결과에 바로 반영된다."""
        with self.cursor() as cursor:
            cursor.execute("UPDATE hs_reg_revisions SET official_url = %s WHERE revision_id = %s",
                           (official_url, revision_id))
            return cursor.rowcount

    def set_visibility(self, regulation_id: str, visibility: str) -> int:
        """규정의 공개 범위를 바꾼다. 청크까지 같은 트랜잭션에서 갱신해 검색에 즉시 반영된다."""
        if visibility not in ("public", "private"):
            raise ValueError("visibility는 public 또는 private이어야 합니다.")
        with self.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (regulation_id,))
            cursor.execute("UPDATE hs_reg_revisions SET visibility = %s WHERE regulation_id = %s",
                           (visibility, regulation_id))
            changed = cursor.rowcount
            cursor.execute("UPDATE hs_reg_chunks SET visibility = %s WHERE regulation_id = %s",
                           (visibility, regulation_id))
            return changed


    def article_chunks(self, regulation_id: str, article_id: str, *, revision_id: str | None = None,
                       include_private: bool = False) -> list[dict]:
        """개정을 넘어 같은 조문을 찾는다(#60). 키는 (regulation_id, 조문 라벨)이다.

        revision_id가 없으면 현재 개정에서, 있으면 그 개정(색인에 남아 있는 이전 개정 포함)에서 찾는다.
        이전 개정을 인용한 기록을 현재 개정의 같은 조문으로 안내할 때 쓴다. 청크 ID·사이트 조문 ID는
        개정마다 바뀌므로 이 조회에 쓰지 않는다. 띄어쓰기 차이는 무시한다.
        """
        label = "".join(article_id.split())
        params = [regulation_id, label, revision_id, revision_id, include_private]
        stored_pdf = ""
        if self.require_stored_pdfs:
            stored_pdf = f"AND {self._STORED_PDF}"
            params.append(include_private)
        with self.cursor() as cursor:
            cursor.execute(f"""
                SELECT {self._CANDIDATE}, c.ordinal
                FROM hs_reg_chunks c JOIN hs_reg_revisions r USING (revision_id)
                WHERE c.regulation_id = %s AND c.article_id = %s
                  AND (CASE WHEN %s::text IS NULL THEN r.is_current ELSE c.revision_id = %s END)
                  AND (%s OR c.visibility = 'public') {stored_pdf}
                ORDER BY c.revision_id, c.ordinal
            """, params)
            return cursor.fetchall()

    def rebuild(self) -> None:
        """색인을 비운다. 모델이나 청킹 설정을 바꿀 때만 명시적으로 호출한다(migration에는 넣지 않는다)."""
        with self.cursor() as cursor:
            cursor.execute("TRUNCATE hs_reg_revisions CASCADE")
            cursor.execute("DELETE FROM hs_reg_index_meta")


if __name__ == "__main__":
    import os

    url = os.environ.get("DATABASE_URL")
    command = sys.argv[1:]
    if not url or command not in (["--init"], ["--rebuild"]):
        sys.exit("사용법: DATABASE_URL=... python -m hsrule.official_repository --init | --rebuild")
    repository = OfficialRepository(url)
    applied = repository.initialize()
    print("적용한 migration:", ", ".join(applied) or "없음 (이미 최신)")
    if command == ["--rebuild"]:
        repository.rebuild()
        print("색인을 비웠습니다. 전체를 다시 색인하세요.")
