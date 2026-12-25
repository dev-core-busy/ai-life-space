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


# Reine Lesezugriffe, die gelingen, stehen je Skript und Minute in einer Zeile: Live waren es 1,5 Mio. am Tag, das Protokoll wuchs
# auf 21 Mio. Zeilen (900 MB) – und jede davon war ein eigener Schreibvorgang.
SAMMELN = frozenset({"memory.get", "memory.keys", "memory.eintraege", "memory.search", "geist.grenzen", "geist.aufgaben", "process.list",
                     "events.subscribe"})
SAMMELN_S = 60.0
AUFHEBEN_TAGE = 14                 # nur Aufrufe; Verbrauch und Pakete bleiben
STAPEL = 20_000


class Audit:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._gesammelt: dict[tuple, list] = {}          # (Skript, Methode) → [Anzahl, Millisekunden]
        self._seit = time.monotonic()

    def _exec(self, sql: str, args: tuple):
        with self._lock:
            self._db.execute(sql, args)

    def ipc(self, script, method, status, duration_ms, detail=None):
        if method in SAMMELN and status == "ok":
            with self._lock:
                z = self._gesammelt.setdefault((script, method), [0, 0])
                z[0] += 1
                z[1] += int(duration_ms or 0)
                faellig = time.monotonic() - self._seit > SAMMELN_S
            if faellig:
                self.schreiben()
            return
        self._exec(
            "INSERT INTO ipc_log (ts, script, method, status, duration_ms, detail) VALUES (?,?,?,?,?,?)",
            (time.time(), script, method, status, duration_ms,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None),
        )

    def schreiben(self):
        """Gesammelte Lesezugriffe eintragen."""
        with self._lock:
            zeilen, self._gesammelt, self._seit = self._gesammelt, {}, time.monotonic()
            self._db.execute("BEGIN")
            self._db.executemany("INSERT INTO ipc_log (ts, script, method, status, duration_ms, detail) VALUES (?,?,?,?,?,?)",
                                 [(time.time(), s, m, "ok", ms, json.dumps({"anzahl": n})) for (s, m), (n, ms) in zeilen.items()])
            self._db.execute("COMMIT")

    def aufraeumen(self, tage: float = AUFHEBEN_TAGE) -> int:
        """Einen Stapel alter Aufrufe löschen (kurz, damit nichts wartet). Rückgabe: Zeilen; 0 = nichts Altes mehr da."""
        with self._lock:
            z = self._db.execute("SELECT max(id), max(ts), count(*) FROM (SELECT id, ts FROM ipc_log ORDER BY id LIMIT ?)", (STAPEL,)).fetchone()
            if not z[2]:
                return 0
            if z[1] < time.time() - tage * 86400:
                return self._db.execute("DELETE FROM ipc_log WHERE id <= ?", (z[0],)).rowcount
            return self._db.execute("DELETE FROM ipc_log WHERE id <= ? AND ts < ?", (z[0], time.time() - tage * 86400)).rowcount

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
        if self._gesammelt:
            self.schreiben()
        with self._lock:
            cur = self._db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (limit,))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def close(self):
        if self._gesammelt:
            self.schreiben()
        with self._lock:
            self._db.close()
