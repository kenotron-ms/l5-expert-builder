"""Concurrency-safe, durable storage seam for the URL shortener.

This is the recommended solution for Hard Part 1 (slot_1): a single dedicated
writer thread that owns exactly ONE WAL-mode :class:`sqlite3.Connection`. Because
only that one thread ever performs writes, there is genuinely one writer and
never any ``SQLITE_BUSY`` contention between writers -- the job queue IS the
serialization discipline. The atomic ``UPDATE ... SET clicks = clicks + 1`` still
owns the arithmetic, so click counting is exact under concurrency (AC-12).

Reads use short-lived read-only connections; WAL lets readers proceed without
blocking the writer, so ``get_stats`` / ``get_link`` do not serialize behind the
write queue.

This module is deliberately framework-independent (AC-15/AC-16): it imports no
web framework and can be constructed and exercised in isolation. All SQL is
parameterized and each statement lives in exactly one method (AC-24).

Adapted from ``.ai/hard_parts/slot_1/approach_2/counter.py`` (the RECOMMENDED
single-writer approach) with: a real DB path, the full AC-20 schema, wider reads
(url/clicks/created_at), an explicit ISO-8601 UTC ``created_at`` at insert time,
collision surfacing on ``create`` (``sqlite3.IntegrityError``), a
``find_code_by_url`` seam for A-1 dedupe, and a ``ping`` for ``/health``.
"""

from __future__ import annotations

import queue
import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Any

# Full AC-20 schema. Created idempotently on writer startup; an existing DB is
# never dropped or wiped (AC-10, AC-20).
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS links ("
    "code TEXT PRIMARY KEY, "
    "url TEXT NOT NULL, "
    "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "clicks INTEGER NOT NULL DEFAULT 0)"
)

_SQL_CREATE = "INSERT INTO links (code, url, created_at) VALUES (?, ?, ?)"
_SQL_INCR = "UPDATE links SET clicks = clicks + 1 WHERE code = ?"
_SQL_DELETE = "DELETE FROM links WHERE code = ?"
_SQL_GET_LINK = "SELECT url FROM links WHERE code = ?"
_SQL_GET_STATS = "SELECT url, clicks, created_at FROM links WHERE code = ?"
_SQL_FIND_BY_URL = "SELECT code FROM links WHERE url = ? LIMIT 1"
_SQL_PING = "SELECT 1"


@dataclass
class _Job:
    """A single write submitted to the writer thread and awaited by the caller."""

    sql: str
    params: tuple[Any, ...]
    kind: str  # "create" | "incr" | "delete"
    done: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: BaseException | None = None


_STOP = object()


class Storage:
    """Serialized single-writer datastore (one writer thread owns one connection)."""

    def __init__(self, db_path: str) -> None:
        """Start the writer thread and ensure WAL pragmas + schema.

        Blocks until the writer has initialized the connection and schema so the
        instance is ready to use once construction returns.
        """
        self._db = db_path
        self._q: queue.Queue[Any] = queue.Queue()
        self._closed = False
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._writer = threading.Thread(
            target=self._run, name="sqlite-writer", daemon=True
        )
        self._writer.start()
        self._ready.wait(timeout=10)
        if self._start_error is not None:
            raise self._start_error

    def _run(self) -> None:
        try:
            conn = sqlite3.connect(self._db)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute(_SCHEMA)
            conn.commit()
        except BaseException as e:  # noqa: BLE001 - surface startup failure to __init__
            self._start_error = e
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                job = self._q.get()
                if job is _STOP:
                    break
                try:
                    cur = conn.execute(job.sql, job.params)
                    conn.commit()
                    job.result = cur.rowcount
                except BaseException as e:  # noqa: BLE001 - propagate to caller
                    job.error = e
                finally:
                    job.done.set()
        finally:
            conn.close()

    def _submit(self, sql: str, params: tuple[Any, ...], kind: str) -> int:
        if self._closed:
            raise RuntimeError("storage closed")
        job = _Job(sql=sql, params=params, kind=kind)
        self._q.put(job)
        job.done.wait()
        if job.error is not None:
            raise job.error
        return int(job.result)

    def _read_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db, timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def create(self, code: str, url: str, created_at: str) -> None:
        """Insert a link row via the writer thread.

        ``created_at`` MUST be an ISO-8601 UTC string (the caller mints it) so
        that ``get_stats``'s ``created_at`` round-trips through
        :func:`datetime.fromisoformat` (AC-5).

        Raises :class:`sqlite3.IntegrityError` on primary-key (code) collision so
        the codec/service layer can retry with a fresh code (AC-11/AC-25 dedupe).
        """
        self._submit(_SQL_CREATE, (code, url, created_at), "create")

    def get_link(self, code: str) -> str | None:
        """Return the target URL for ``code`` (for redirect), or ``None``."""
        conn = self._read_conn()
        try:
            row = conn.execute(_SQL_GET_LINK, (code,)).fetchone()
            return None if row is None else str(row[0])
        finally:
            conn.close()

    def get_stats(self, code: str) -> dict[str, Any] | None:
        """Return ``{"url","code","clicks","created_at"}`` for ``code`` or ``None``."""
        conn = self._read_conn()
        try:
            row = conn.execute(_SQL_GET_STATS, (code,)).fetchone()
            if row is None:
                return None
            return {
                "url": str(row[0]),
                "code": code,
                "clicks": int(row[1]),
                "created_at": str(row[2]),
            }
        finally:
            conn.close()

    def find_code_by_url(self, url: str) -> str | None:
        """Return an existing code mapped to ``url`` (A-1 dedupe), or ``None``."""
        conn = self._read_conn()
        try:
            row = conn.execute(_SQL_FIND_BY_URL, (url,)).fetchone()
            return None if row is None else str(row[0])
        finally:
            conn.close()

    def incr(self, code: str) -> bool:
        """Atomic +1 via the writer thread. ``True`` iff a row existed (302)."""
        return self._submit(_SQL_INCR, (code,), "incr") == 1

    def delete(self, code: str) -> bool:
        """Delete via the writer thread. ``True`` iff a row was removed (204)."""
        return self._submit(_SQL_DELETE, (code,), "delete") == 1

    def ping(self) -> None:
        """Touch the DB via a short-lived read connection (for ``/health``, AC-7)."""
        conn = self._read_conn()
        try:
            conn.execute(_SQL_PING).fetchone()
        finally:
            conn.close()

    def close(self) -> None:
        """Drain the write queue and close the writer connection (SIGTERM, AC-19)."""
        if self._closed:
            return
        self._closed = True
        self._q.put(_STOP)
        self._writer.join(timeout=5)
