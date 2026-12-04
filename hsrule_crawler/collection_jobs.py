"""Durable state shared by the web API and the isolated collection worker."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import time
from uuid import uuid4

HEARTBEAT_TIMEOUT = 30


class WorkerOffline(Exception):
    pass


class CollectionBusy(Exception):
    pass


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CollectionJobs:
    def __init__(self, directory: Path):
        self.path = directory / "collection.sqlite3"

    @contextmanager
    def _connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=3)) as conn, conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS collection_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    heartbeat REAL NOT NULL,
                    latest TEXT
                )
            """)
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _read(conn):
        row = conn.execute("SELECT heartbeat, latest FROM collection_state WHERE id = 1").fetchone()
        if row is None:
            return 0, None
        return row[0], json.loads(row[1]) if row[1] else None

    @staticmethod
    def _write(conn, heartbeat, latest):
        conn.execute("""
            INSERT INTO collection_state VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET heartbeat = excluded.heartbeat, latest = excluded.latest
        """, (heartbeat, json.dumps(latest) if latest else None))

    def status(self):
        with self._connection() as conn:
            heartbeat, latest = self._read(conn)
            return {"worker_online": time() - heartbeat < HEARTBEAT_TIMEOUT, "latest": latest}

    def enqueue(self):
        with self._connection(write=True) as conn:
            heartbeat, latest = self._read(conn)
            if time() - heartbeat >= HEARTBEAT_TIMEOUT:
                raise WorkerOffline
            if latest and latest["status"] in ("queued", "running"):
                raise CollectionBusy
            job = {"id": uuid4().hex, "status": "queued", "requested_at": timestamp()}
            self._write(conn, heartbeat, job)
            return {"worker_online": True, "latest": job}

    def start_worker(self):
        with self._connection(write=True) as conn:
            _, latest = self._read(conn)
            if latest and latest["status"] == "running":
                latest.update(status="failed", error="interrupted", finished_at=timestamp())
            self._write(conn, time(), latest)

    def heartbeat(self, *, online=True):
        with self._connection(write=True) as conn:
            _, latest = self._read(conn)
            self._write(conn, time() if online else 0, latest)

    def claim(self):
        with self._connection(write=True) as conn:
            _, latest = self._read(conn)
            if latest and latest["status"] == "queued":
                latest.update(status="running", started_at=timestamp())
                self._write(conn, time(), latest)
                return latest["id"]
            self._write(conn, time(), latest)
            return None

    def complete(self, job_id, status, **result):
        with self._connection(write=True) as conn:
            _, latest = self._read(conn)
            if latest and latest["id"] == job_id and latest["status"] == "running":
                latest.update(result, status=status, finished_at=timestamp())
                self._write(conn, time(), latest)
