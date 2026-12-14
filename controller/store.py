"""Dauerhafter Speicher des Controllers (data/lifespace.sqlite): Gedächtnis der Skripte und
Historie der Selbstoptimierung. Liegt außerhalb der Sandbox und übersteht Neustarts und
Selbständerungen."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    script TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (script, key)
);
CREATE TABLE IF NOT EXISTS zeitreihe (
    ts REAL NOT NULL,
    name TEXT NOT NULL,
    wert REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS zeitreihe_name_ts ON zeitreihe (name, ts);
CREATE TABLE IF NOT EXISTS dialog (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    topic TEXT NOT NULL,
    von TEXT,
    daten TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS herkunft (
    script TEXT PRIMARY KEY,
    art TEXT NOT NULL,
    von TEXT,
    erstellt REAL NOT NULL,
    ziel TEXT
);
CREATE TABLE IF NOT EXISTS optimierung (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    script TEXT NOT NULL,
    beschreibung TEXT,
    status TEXT NOT NULL,
    grund TEXT,
    messwert_vorher REAL,
    messwert_nachher REAL,
    dateien TEXT,
    sicherung TEXT,
    test_ausgabe TEXT,
    geaendert REAL
);
"""
SHARED = "_geteilt"
MAX_VALUE = 1024 * 1024
_KEY = re.compile(r"^[^\x00-\x1f]{1,200}$")


class StoreError(Exception):
    pass


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.RLock()     # reentrant: mem_incr liest und schreibt unter einer Sperre

    def _q(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def close(self):
        with self._lock:
            self._db.close()

    # -- Gedächtnis ---------------------------------------------------------
    @staticmethod
    def _key(key) -> str:
        if not isinstance(key, str) or not _KEY.match(key):
            raise StoreError("Schlüssel muss ein Text mit 1–200 Zeichen sein")
        return key

    def mem_set(self, ns: str, key: str, value) -> None:
        raw = json.dumps(value, ensure_ascii=False)
        if len(raw) > MAX_VALUE:
            raise StoreError("Wert zu groß (max. 1 MiB)")
        self._q("INSERT INTO memory (script, key, value, updated) VALUES (?,?,?,?) "
                "ON CONFLICT(script, key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                (ns, self._key(key), raw, time.time()))

    def mem_incr(self, ns: str, key: str, n: int = 1, maximum: int | None = None) -> int | None:
        """Zähler atomar erhöhen; None, wenn ``maximum`` dadurch überschritten würde (dann unverändert)."""
        with self._lock:
            alt = self.mem_get(ns, key, 0)
            alt = alt if isinstance(alt, int) and not isinstance(alt, bool) else 0
            if maximum is not None and alt + n > maximum:
                return None
            self.mem_set(ns, key, alt + n)
            return alt + n

    def mem_get(self, ns: str, key: str, default=None):
        rows = self._q("SELECT value FROM memory WHERE script=? AND key=?", (ns, self._key(key)))
        return json.loads(rows[0][0]) if rows else default

    def mem_delete(self, ns: str, key: str) -> bool:
        before = self._q("SELECT 1 FROM memory WHERE script=? AND key=?", (ns, self._key(key)))
        self._q("DELETE FROM memory WHERE script=? AND key=?", (ns, key))
        return bool(before)

    def mem_keys(self, ns: str, prefix: str = "") -> list[str]:
        rows = self._q("SELECT key FROM memory WHERE script=? ORDER BY key", (ns,))
        return [r[0] for r in rows if r[0].startswith(prefix or "")]

    def mem_search(self, ns: str, query: str, limit: int = 10) -> list[dict]:
        """Einfache Stichwortsuche über Schlüssel und Werte (Treffer je Wort)."""
        words = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) > 1]
        if not words:
            return []
        scored = []
        for key, value, updated in self._q("SELECT key, value, updated FROM memory WHERE script=?", (ns,)):
            text = f"{key} {value}".lower()
            score = sum(text.count(w) for w in words)
            if score:
                scored.append((score, updated, key, json.loads(value)))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [{"key": k, "value": v, "treffer": s} for s, _, k, v in scored[:limit]]

    def mem_kennung(self) -> dict:
        """Kurzer Fingerabdruck des Gedächtnisses (Anzahl, letzte Änderung) zum Erkennen von Änderungen."""
        n, zuletzt = self._q("SELECT COUNT(*), MAX(updated) FROM memory")[0]
        return {"eintraege": n, "zuletzt": zuletzt}

    def mem_exportieren(self, ziel: Path) -> dict:
        """Kopiert die Tabelle ``memory`` vollständig in eine eigene SQLite-Datei (Lernstand)."""
        ziel.unlink(missing_ok=True)
        with self._lock:                   # ein konsistenter Stand: Lesen und Kennung unter einer Sperre
            zeilen = self._db.execute("SELECT script, key, value, updated FROM memory").fetchall()
            kennung = self.mem_kennung()
        db = sqlite3.connect(ziel)
        try:
            db.execute("CREATE TABLE memory (script TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, "
                       "updated REAL NOT NULL, PRIMARY KEY (script, key))")
            db.executemany("INSERT INTO memory VALUES (?,?,?,?)", zeilen)
            db.commit()
        finally:
            db.close()
        return kennung

    def mem_importieren(self, quelle: Path) -> int:
        """Ersetzt das gesamte Gedächtnis atomar durch einen Lernstand; liefert die Anzahl Einträge."""
        db = sqlite3.connect(f"file:{quelle}?mode=ro", uri=True)
        try:
            zeilen = db.execute("SELECT script, key, value, updated FROM memory").fetchall()
        finally:
            db.close()
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.execute("DELETE FROM memory")
                self._db.executemany("INSERT INTO memory (script, key, value, updated) VALUES (?,?,?,?)", zeilen)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return len(zeilen)

    def mem_overview(self) -> list[dict]:
        rows = self._q("SELECT script, COUNT(*), MAX(updated) FROM memory GROUP BY script ORDER BY script")
        return [{"skript": s, "eintraege": n, "geaendert": u} for s, n, u in rows]

    # -- Zeitreihen (vom Controller gemessen, für das Dashboard) --------------
    def reihe_schreiben(self, werte: dict[str, float], ts: float | None = None):
        ts = ts or time.time()
        with self._lock:
            self._db.executemany("INSERT INTO zeitreihe (ts, name, wert) VALUES (?,?,?)",
                                 [(ts, k, float(v)) for k, v in werte.items() if v is not None])
            self._db.execute("DELETE FROM zeitreihe WHERE ts < ?", (ts - 30 * 86400,))

    # -- Gesprächsverlauf (vom Controller aus dialog.*-Ereignissen, übersteht Neustarts) ---------
    DIALOG_MAX = 1000                     # Nachrichten = 500 Wechsel Mensch/Geist

    BILD_TYPEN = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
    BILDER_MAX = 400

    def _bilder_ablegen(self, daten, ordner: Path | None):
        """Bilder (``bilder: [{base64, typ, quelle}]``) als Dateien ablegen; im Verlauf bleibt nur der Name."""
        if not isinstance(daten, dict) or not isinstance(daten.get("bilder"), list) or ordner is None:
            return daten
        import base64
        import hashlib
        out = []
        for b in daten["bilder"][:4]:
            if not isinstance(b, dict):
                continue
            eintrag = {"quelle": str(b.get("quelle") or "")[:1000], "typ": str(b.get("typ") or "")}
            for k in ("titel", "urheber", "lizenz", "seite"):          # Bildunterschrift (Herkunft, Lizenz)
                if isinstance(b.get(k), str) and b[k].strip():
                    eintrag[k] = b[k].strip()[:300]
            endung = self.BILD_TYPEN.get(eintrag["typ"])
            if endung and isinstance(b.get("base64"), str):
                try:
                    roh = base64.b64decode(b["base64"], validate=True)
                except ValueError:
                    roh = b""
                if roh:
                    ordner.mkdir(parents=True, exist_ok=True)
                    name = f"{hashlib.sha256(roh).hexdigest()[:20]}.{endung}"
                    (ordner / name).write_bytes(roh)
                    eintrag["datei"] = name
            out.append(eintrag)
        if ordner.is_dir():                      # älteste Bilder aufräumen
            dateien = sorted(ordner.iterdir(), key=lambda f: f.stat().st_mtime)
            for f in dateien[:-self.BILDER_MAX] if len(dateien) > self.BILDER_MAX else []:
                f.unlink(missing_ok=True)
        return {**daten, "bilder": out}

    def dialog_add(self, event: dict, bilder: Path | None = None):
        daten = self._bilder_ablegen(event.get("data"), bilder)
        with self._lock:
            self._db.execute("INSERT INTO dialog (ts, topic, von, daten) VALUES (?,?,?,?)",
                             (event.get("ts") or time.time(), event["topic"], event.get("von"),
                              json.dumps(daten, ensure_ascii=False, default=str)))
            self._db.execute("DELETE FROM dialog WHERE id <= (SELECT MAX(id) FROM dialog) - ?", (self.DIALOG_MAX,))

    def dialog(self, limit: int = DIALOG_MAX) -> list[dict]:
        rows = self._q("SELECT ts, topic, von, daten FROM dialog ORDER BY id DESC LIMIT ?",
                       (max(1, min(int(limit), self.DIALOG_MAX)),))
        return [{"ts": ts, "topic": t, "von": v, "data": json.loads(d)} for ts, t, v, d in reversed(rows)]

    @staticmethod
    def dialog_ordnen(eintraege: list[dict]) -> list[dict]:
        """Für die Anzeige: Jede Antwort steht direkt unter ihrer Frage, die Paare nach dem Zeitpunkt der Frage –
        auch wenn die Antwort erst nach der nächsten Frage kam. ``frage_ts`` = wann Gesprochenes gesagt wurde."""
        offen: dict[str, list[float]] = {}       # getippte, noch unbeantwortete Fragen: Text → Zeitpunkte
        out = []
        for nr, e in enumerate(eintraege):
            d = e["data"] if isinstance(e.get("data"), dict) else {}
            text = str(d.get("auf") or "").strip()
            if e["topic"] == "dialog.eingabe":
                offen.setdefault(str(d.get("text") or "").strip(), []).append(e["ts"])
                out.append(((e["ts"], 0, nr), e))
                continue
            if d.get("kanal") == "sprache" and text:
                ts = d.get("auf_ts")
                frage = min(float(ts), e["ts"]) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else e["ts"]
                out.append(((frage, 1, nr), {**e, "frage_ts": frage}))
            else:
                wartend = offen.get(text) if text else None
                out.append(((wartend.pop(0) if wartend else e["ts"], 1, nr), e))
        return [e for _, e in sorted(out, key=lambda x: x[0])]

    def reihen(self, seit: float) -> dict[str, list]:
        out: dict[str, list] = {}
        for ts, name, wert in self._q("SELECT ts, name, wert FROM zeitreihe WHERE ts >= ? ORDER BY ts", (seit,)):
            out.setdefault(name, []).append([round(ts), wert])
        return out

    # -- Herkunft der Skripte (nicht von Skripten fälschbar) ------------------
    def herkunft_setzen(self, script: str, art: str, von: str | None, ziel: str = ""):
        self._q("INSERT INTO herkunft (script, art, von, erstellt, ziel) VALUES (?,?,?,?,?) "
                "ON CONFLICT(script) DO NOTHING", (script, art, von, time.time(), ziel[:300]))

    def herkunft(self) -> dict[str, dict]:
        return {s: {"art": a, "von": v, "erstellt": e, "ziel": z}
                for s, a, v, e, z in self._q("SELECT script, art, von, erstellt, ziel FROM herkunft")}

    # -- Optimierung ----------------------------------------------------------
    def opt_add(self, script: str, beschreibung: str, status: str, **fields) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO optimierung (ts, script, beschreibung, status, grund, messwert_vorher, "
                "messwert_nachher, dateien, sicherung, test_ausgabe, geaendert) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), script, beschreibung, status, fields.get("grund"),
                 fields.get("messwert_vorher"), fields.get("messwert_nachher"),
                 json.dumps(fields.get("dateien") or [], ensure_ascii=False), fields.get("sicherung"),
                 fields.get("test_ausgabe"), time.time()))
            return cur.lastrowid

    def opt_update(self, opt_id: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        self._q(f"UPDATE optimierung SET {cols}, geaendert=? WHERE id=?", (*fields.values(), time.time(), opt_id))

    def opt_get(self, opt_id: int) -> dict | None:
        rows = self.opt_list(opt_id=opt_id)
        return rows[0] if rows else None

    def opt_list(self, script: str | None = None, limit: int = 100, opt_id: int | None = None) -> list[dict]:
        sql, args = "SELECT * FROM optimierung", []
        if opt_id is not None:
            sql += " WHERE id=?"; args.append(opt_id)
        elif script:
            sql += " WHERE script=?"; args.append(script)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            cur = self._db.execute(sql, args)
            cols = [c[0] for c in cur.description]
            out = [dict(zip(cols, r)) for r in cur.fetchall()]
        for o in out:
            o["dateien"] = json.loads(o["dateien"] or "[]")
        return out
