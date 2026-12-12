"""Audit-Log in SQLite (liegt in data/, außerhalb der Sandbox)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ipc_log (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    script TEXT,
    method TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    script TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER
);
CREATE TABLE IF NOT EXISTS package_log (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    script TEXT,
    spec TEXT NOT NULL,
    status TEXT NOT NULL,
    output TEXT
);
"""


class Audit:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def _exec(self, sql: str, args: tuple):
        with self._lock:
            self._db.execute(sql, args)

    def ipc(self, script, method, status, duration_ms, detail=None):
        self._exec(
            "INSERT INTO ipc_log (ts, script, method, status, duration_ms, detail) VALUES (?,?,?,?,?,?)",
            (time.time(), script, method, status, duration_ms,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None),
        )

    def llm_usage(self, script, input_tokens, output_tokens):
        self._exec(
            "INSERT INTO llm_usage (ts, script, input_tokens, output_tokens) VALUES (?,?,?,?)",
            (time.time(), script, input_tokens, output_tokens),
        )

    def package(self, script, spec, status, output):
        self._exec(
            "INSERT INTO package_log (ts, script, spec, status, output) VALUES (?,?,?,?,?)",
            (time.time(), script, spec, status, output),
        )

    def tail(self, table: str = "ipc_log", limit: int = 50) -> list[dict]:
        if table not in ("ipc_log", "llm_usage", "package_log"):
            raise ValueError(f"Unbekannte Tabelle {table}")
        with self._lock:
            cur = self._db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (limit,))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def close(self):
        with self._lock:
            self._db.close()
