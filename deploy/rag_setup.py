"""Migrate the official source and index after the web role has been created."""
import os
import sys

from hsrule.official_repository import OfficialRepository
from hsrule_crawler.store import SourceStore


def main() -> int:
    try:
        database_url = os.environ["DATABASE_URL"]
        source = SourceStore(database_url)
        index = OfficialRepository(database_url)
        source_applied = source.initialize()
        index_applied = index.initialize()
        source.grant_read_role("hsrule_web")
        with index.cursor() as cursor:
            # Only these index relations are read by retrieval and API readiness.
            cursor.execute("GRANT SELECT ON TABLE hs_reg_revisions, hs_reg_chunks TO hsrule_web")
            cursor.execute("GRANT SELECT (id, status) ON TABLE hs_reg_index_runs TO hsrule_web")
    except Exception:
        print("RAG setup failed; check DB access, migrations and the web app role.", file=sys.stderr)
        return 1
    print(f"RAG source migrations: {source_applied}; index migrations: {index_applied}; SELECT granted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
