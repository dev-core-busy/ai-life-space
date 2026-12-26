"""Dauerhafter Speicher des Controllers (data/lifespace.sqlite): Gedächtnis der Skripte und
Historie der Selbstoptimierung. Liegt außerhalb der Sandbox und übersteht Neustarts und
Selbständerungen."""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
import sys
import threading
import time
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS einbettung (
    script TEXT NOT NULL,
    key TEXT NOT NULL,
    modell TEXT NOT NULL,
    pruefsumme TEXT NOT NULL,          -- des eingebetteten Textes: Zugriffe ändern „updated“, nicht den Inhalt
    vektor BLOB NOT NULL,              -- float32, L2-normiert
    PRIMARY KEY (script, key)
);
CREATE TABLE IF NOT EXISTS memory (
    script TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (script, key)
);
CREATE INDEX IF NOT EXISTS ep_text ON memory (script, CASE WHEN json_valid(value) THEN json_extract(value, '$.text') END)
    WHERE key >= 'ep:' AND key < 'ep;';      -- gleichlautende Erinnerungen finden (ep_set), ohne alle zu lesen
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
CREATE TABLE IF NOT EXISTS lebenszyklus (      -- selbst entwickelte Skripte: Beobachtung und Prüfung (lebenszyklus.py)
    script TEXT PRIMARY KEY,
    beobachtet REAL NOT NULL,                     -- Beginn der Beobachtung
    wirkung REAL,                                 -- zuletzt etwas bewirkt
    status TEXT NOT NULL DEFAULT '',              -- '' | pruefung | bewaehrung | archiviert
    befund TEXT NOT NULL DEFAULT '',
    vorgelegt REAL,
    geaendert REAL,                               -- letzte Verbesserung
    verbesserungen INTEGER NOT NULL DEFAULT 0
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
CREATE TABLE IF NOT EXISTS leinwand (
    id TEXT PRIMARY KEY,
    ts REAL NOT NULL,
    von TEXT,
    titel TEXT NOT NULL,
    schnittstelle TEXT NOT NULL,
    html TEXT NOT NULL,
    zustand TEXT,
    zustand_seq INTEGER NOT NULL DEFAULT 0,
    fehler TEXT,
    ersetzt TEXT
);
CREATE TABLE IF NOT EXISTS leinwand_nachricht (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    leinwand TEXT NOT NULL,
    ts REAL NOT NULL,
    nachricht TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS leinwand_nachricht_lw ON leinwand_nachricht (leinwand, seq);
CREATE TABLE IF NOT EXISTS verbund (
    nr INTEGER PRIMARY KEY,
    id TEXT NOT NULL,
    ts REAL NOT NULL,
    richtung TEXT NOT NULL,
    partner TEXT NOT NULL,
    art TEXT NOT NULL,
    daten TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS verbund_id ON verbund (id);
CREATE TABLE IF NOT EXISTS verbund_feed (      -- Änderungsliste des eigenen Wissens für die Partner (abgleich.py)
    nr INTEGER PRIMARY KEY AUTOINCREMENT,         -- jede Änderung bekommt eine neue, höhere Nummer
    key TEXT NOT NULL UNIQUE,
    summe TEXT NOT NULL,                          -- Prüfsumme des Inhalts ohne Zähler (Zugriffe ändern nur „updated“)
    updated REAL NOT NULL,
    geaendert REAL NOT NULL,
    weg INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS verbund_zeiger (    -- je Partner: bis wohin sein Wissen schon hier ist
    partner TEXT PRIMARY KEY,                     -- klein geschrieben; '' = Kennung der eigenen Änderungsliste
    name TEXT NOT NULL,
    feed TEXT NOT NULL,
    nr INTEGER NOT NULL DEFAULT 0,
    abgeglichen REAL,                             -- zuletzt vollständig auf dem Stand des Partners
    gesamt TEXT NOT NULL DEFAULT '{}'             -- Anzahl je Wissensart beim Partner
);
CREATE TABLE IF NOT EXISTS erziehung (
    nr INTEGER PRIMARY KEY,
    sitzung TEXT NOT NULL,
    ts REAL NOT NULL,
    rolle TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS erziehung_sitzung ON erziehung (sitzung);
CREATE TABLE IF NOT EXISTS schule_pruefung (
    nr INTEGER PRIMARY KEY,
    auftrag TEXT NOT NULL,
    pruefung TEXT NOT NULL,
    ts REAL NOT NULL,
    art TEXT NOT NULL,
    daten TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS schule_pruefung_auftrag ON schule_pruefung (auftrag);
CREATE TABLE IF NOT EXISTS messung (
    nr INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    art TEXT NOT NULL,
    wert REAL NOT NULL,
    daten TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messung_art_ts ON messung (art, ts);
"""
SHARED = "_geteilt"
SPIEGEL = "_verbund:"          # + Partnername (klein): Kopie seines Wissens. Kein Skript kann so heißen, keines schreibt dort
BIOMETRISCH = ("gesicht:", "stimme:")      # gelöscht heißt gelöscht, auch in der Kopie eines Partners
_EIGEN = f"substr(script, 1, {len(SPIEGEL)}) != '{SPIEGEL}'"      # Lernstände enthalten nur das eigene Gedächtnis
MAX_VALUE = 1024 * 1024
_KEY = re.compile(r"^[^\x00-\x1f]{1,200}$")


_ENDUNGEN = ("en", "er", "es", "em", "e", "n", "s")


def _stamm(wort: str) -> str:
    """Grobe Stammform (deutsch/englisch): „Namen“, „Namens“ → „name“, „griechischen“ → „griechisch“."""
    for _ in range(2):
        for e in _ENDUNGEN:
            if wort.endswith(e) and len(wort) - len(e) >= 4:
                wort = wort[:-len(e)]
                break
        else:
            break
    return wort


def suchwoerter(text: str) -> list[str]:
    """Wörter (ab 2 Zeichen, klein, auf den Stamm gebracht) für die Gedächtnissuche."""
    return [_stamm(w) for w in re.findall(r"\w+", str(text or "").lower()) if len(w) > 1]


def einbett_text(wert, maximal: int = 2000) -> str:
    """Was von einem Gedächtniseintrag eingebettet wird: sein Text, sonst alle Texte darin."""
    if isinstance(wert, dict) and isinstance(wert.get("text"), str):
        return wert["text"].strip()[:maximal]
    return " ".join(_texte(wert)).strip()[:maximal]


def _texte(wert) -> list[str]:
    """Alle Texte eines gespeicherten Werts (verschachtelt) – ohne JSON-Syntax und Escapes."""
    if isinstance(wert, str):
        return [wert]
    if isinstance(wert, dict):
        return [t for k, v in wert.items() for t in (str(k), *_texte(v))]
    if isinstance(wert, (list, tuple)):
        return [t for v in wert for t in _texte(v)]
    return [] if wert is None or isinstance(wert, bool) else [str(wert)]


class StoreError(Exception):
    pass


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        spalten = {r[1] for r in self._db.execute("PRAGMA table_info(leinwand)")}
        if "ersetzt" not in spalten:                                    # Datenbanken vor 0.11.12
            self._db.execute("ALTER TABLE leinwand ADD COLUMN ersetzt TEXT")
        self._lock = threading.RLock()     # reentrant: mem_incr liest und schreibt unter einer Sperre
        self._such_cache: dict[tuple[str, str], tuple] = {}   # (ns, key) → (updated, Wortzähler, Länge)
        self._emb: dict[str, dict] = {}       # ns → {"modell", "summen": {key: summe}, "vektoren": {key: np}, "matrix"}
        self._emb_gesehen: dict[tuple[str, str], float] = {}  # (ns, key) → updated beim letzten Abgleich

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

    # Erinnerungen (ep:…): gleichlautende nur einmal. Live bestand mehr als ein Drittel des Gedächtnisses aus vier
    # Meldungen, die Skripte hundertfach gleich ablegten – sie verdrängen beim Erinnern alles andere.
    @staticmethod
    def _ep_gleich(e) -> tuple | None:
        """Woran zwei Erinnerungen als dieselbe gelten; None = nicht vergleichbar."""
        if not isinstance(e, dict) or not isinstance(e.get("text"), str) or not e["text"].strip():
            return None
        return e["text"], str(e.get("typ") or ""), str(e.get("quelle") or ""), str(e.get("person") or "")

    @staticmethod
    def _ep_vereint(neu: dict, alte: list[dict]) -> dict:
        """Die neueste Fassung, mit allem, was an den älteren noch zählt: wie oft, seit wann, Bewertung, Zugriffe."""
        def zahl(x):
            return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None
        zeiten = [z for e in [neu, *alte] for z in (zahl(e.get("zuerst")), zahl(e.get("erstellt"))) if z]
        zugriffe = sorted(z for e in [neu, *alte] for z in (e["zugriffe"] if isinstance(e.get("zugriffe"), list) else []) if zahl(z))
        out = {**neu, "wiederholt": sum(int(zahl(e.get("wiederholt")) or 0) for e in [neu, *alte]) + len(alte),
               "zugriffe": zugriffe[-10:]}
        if zeiten:
            out["zuerst"] = min(zeiten)
        if out.get("wichtigkeit") is None:          # schon einmal bewertet: nicht noch einmal das LLM fragen
            out["wichtigkeit"] = next((e["wichtigkeit"] for e in alte if zahl(e.get("wichtigkeit")) is not None), None)
        return out

    def ep_set(self, ns: str, key: str, value) -> None:
        """Erinnerung speichern. Gibt es dieselbe schon, tritt die neue an ihre Stelle (``wiederholt`` zählt mit)."""
        gleich = self._ep_gleich(value)
        with self._lock:
            alte = []
            if gleich and not self._q("SELECT 1 FROM memory WHERE script=? AND key=?", (ns, self._key(key))):
                for k, raw in self._q("SELECT key, value FROM memory INDEXED BY ep_text WHERE script=? AND key>='ep:' AND key<'ep;' AND "
                                      "CASE WHEN json_valid(value) THEN json_extract(value, '$.text') END = ?", (ns, gleich[0])):
                    if self._ep_gleich(e := json.loads(raw)) == gleich:
                        alte.append((k, e))
            self.mem_set(ns, key, self._ep_vereint(value, [e for _, e in reversed(alte)]) if alte else value)
            for k, _ in alte:
                self.mem_delete(ns, k)

    def ep_zusammenlegen(self, ns: str) -> int:
        """Schon vorhandene Wiederholungen: Die neueste bleibt, die älteren kommen ins Archiv. Rückgabe: Anzahl."""
        with self._lock:
            gruppen: dict[tuple, list] = {}
            for k, raw in self._q("SELECT key, value FROM memory WHERE script=? AND key>='ep:' AND key<'ep;' ORDER BY key", (ns,)):
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if gleich := self._ep_gleich(e):
                    gruppen.setdefault(gleich, []).append((k, e))
            doppelt = [g for g in gruppen.values() if len(g) > 1]
            if not doppelt:
                return 0
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for *alte, (key, neu) in doppelt:
                    self.mem_set(ns, key, self._ep_vereint(neu, [e for _, e in reversed(alte)]))
                    for k, e in alte:
                        self.mem_set(ns, f"archiv:{k}", e)
                        self.mem_delete(ns, k)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return sum(len(g) - 1 for g in doppelt)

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
        if not prefix:
            return [r[0] for r in self._q("SELECT key FROM memory WHERE script=? ORDER BY key", (ns,))]
        return [r[0] for r in self._q("SELECT key FROM memory WHERE script=? AND key >= ? AND key < ? ORDER BY key",
                                      (ns, prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)))]

    def mem_eintraege(self, ns: str, prefix: str, letzte: int | None = None) -> list[tuple[str, object]]:
        """Alle Einträge mit diesem Präfix (nach Schlüssel geordnet) auf einmal; ``letzte``: nur die letzten so vielen."""
        if not prefix:
            raise StoreError("prefix fehlt")
        rows = self._q("SELECT key, value FROM memory WHERE script=? AND key >= ? AND key < ? ORDER BY key DESC LIMIT ?",
                       (ns, prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1), -1 if letzte is None else max(0, int(letzte))))
        return [(k, json.loads(v)) for k, v in reversed(rows)]

    def mem_stand(self, praefixe: tuple[str, ...]) -> tuple:
        """Anzahl und letzte Änderung der Einträge mit diesen Präfixen, eigene und die der Partner."""
        wo = " OR ".join("key >= ? AND key < ?" for _ in praefixe)
        return tuple(self._q(f"SELECT COUNT(*), MAX(updated) FROM memory WHERE (script = '{SHARED}' OR NOT ({_EIGEN})) AND ({wo})",
                             tuple(x for p in praefixe for x in (p, p[:-1] + chr(ord(p[-1]) + 1))))[0])

    def mem_search(self, ns: str | list[str], query: str, limit: int = 10, praefix: str = "") -> list[dict]:
        """Stichwortsuche über Schlüssel und Werte mit BM25: seltene Wörter zählen viel, Füllwörter fast nichts,
        lange Einträge haben keinen Vorteil. Wörter werden grob auf ihren Stamm gebracht (``suchwoerter``).
        ``praefix`` beschränkt die Suche auf Schlüssel mit diesem Anfang (z. B. ``ep:`` = nur Erinnerungen) –
        sonst verdrängen große Sammeleinträge die passenden Erinnerungen aus den ersten Treffern.

        Früher wurde jedes Suchwort als Teilzeichenkette gezählt („er“ steckt in fast jedem Wort): eine Erinnerung,
        die genau die Frage beantwortete, stand auf Rang 487 und wurde nie abgerufen.

        Mehrere Bereiche (Liste) werden gemeinsam bewertet, jeder Treffer nennt dann seinen ``ns``."""
        mehrere, bereiche = not isinstance(ns, str), [ns] if isinstance(ns, str) else list(ns)
        woerter = set(suchwoerter(query))
        if not woerter:
            return []
        with self._lock:
            zeilen = [(b, k, u) for b in bereiche for k, u in self._db.execute("SELECT key, updated FROM memory WHERE script=?", (b,))]
            docs = []
            for ns, key, updated in zeilen:
                if praefix and not key.startswith(praefix):
                    continue
                eintrag = self._such_cache.get((ns, key))
                if eintrag is None or eintrag[0] != updated:
                    (wert,) = self._db.execute("SELECT value FROM memory WHERE script=? AND key=?", (ns, key)).fetchone()
                    stamm = suchwoerter(" ".join([key, *_texte(json.loads(wert))]))
                    zaehler: dict[str, int] = {}
                    for w in map(sys.intern, stamm):          # dasselbe Wort liegt nur einmal im Arbeitsspeicher
                        zaehler[w] = zaehler.get(w, 0) + 1
                    eintrag = (updated, zaehler, max(1, len(stamm)))
                    self._such_cache[(ns, key)] = eintrag
                docs.append(((ns, key), eintrag))
            lebend = {(b, k) for b, k, _ in zeilen}
            for alt in [k for k in self._such_cache if k[0] in bereiche and k not in lebend]:
                self._such_cache.pop(alt, None)
        n = len(docs)
        if not n:
            return []
        df = {w: sum(1 for _, (_, z, _) in docs if w in z) for w in woerter}
        idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items() if d}
        if not idf:
            return []
        laenge_mittel = sum(e[2] for _, e in docs) / n
        k1, b = 1.2, 0.75
        bewertet = []
        for ort, (updated, z, laenge) in docs:
            s = 0.0
            for w, gewicht in idf.items():
                tf = z.get(w)
                if tf:
                    s += gewicht * tf * (k1 + 1) / (tf + k1 * (1 - b + b * laenge / laenge_mittel))
            if s > 0:
                bewertet.append((s, updated, ort))
        bewertet.sort(key=lambda x: (-x[0], -x[1]))
        out = []
        for s, _, (ns, key) in bewertet[:max(1, int(limit))]:
            row = self._q("SELECT value FROM memory WHERE script=? AND key=?", (ns, key))
            if row:
                out.append({"key": key, "value": json.loads(row[0][0]), "treffer": round(s, 4), **({"ns": ns} if mehrere else {})})
        return out

    # ------------------------------------------------------------------ Einbettungen (semantische Suche)
    def _emb_stand(self, ns: str, modell: str) -> dict:
        stand = self._emb.get(ns)
        if stand is None or stand["modell"] != modell:
            summen, vektoren = {}, {}
            for key, summe, blob in self._q("SELECT key, pruefsumme, vektor FROM einbettung WHERE script=? AND modell=?",
                                            (ns, modell)):
                summen[key] = summe
                vektoren[key] = np.frombuffer(blob, dtype=np.float32)
            stand = self._emb[ns] = {"modell": modell, "summen": summen, "vektoren": vektoren, "matrix": None}
            self._emb_gesehen = {k: v for k, v in self._emb_gesehen.items() if k[0] != ns}
        return stand

    def emb_offen(self, ns: str, praefixe: tuple[str, ...], modell: str, limit: int = 64) -> list[tuple[str, str, str]]:
        """Einträge, deren Text noch keinen (aktuellen) Vektor hat: ``[(key, text, pruefsumme)]``. Vektoren
        gelöschter Einträge werden dabei entfernt."""
        with self._lock:
            stand = self._emb_stand(ns, modell)
            zeilen = [(k, u) for k, u in self._db.execute("SELECT key, updated FROM memory WHERE script=?", (ns,))
                      if k.startswith(praefixe)]
            lebend = {k for k, _ in zeilen}
            weg = [k for k in stand["summen"] if k not in lebend]
            if weg:
                self._db.executemany("DELETE FROM einbettung WHERE script=? AND key=?", [(ns, k) for k in weg])
                for k in weg:
                    stand["summen"].pop(k, None)
                    stand["vektoren"].pop(k, None)
                stand["matrix"] = None
            offen = []
            for key, updated in zeilen:
                if self._emb_gesehen.get((ns, key)) == updated:
                    continue
                (wert,) = self._db.execute("SELECT value FROM memory WHERE script=? AND key=?", (ns, key)).fetchone()
                text = einbett_text(json.loads(wert))
                summe = hashlib.sha1(text.encode()).hexdigest()
                if not text or stand["summen"].get(key) == summe:
                    self._emb_gesehen[(ns, key)] = updated
                    continue
                offen.append((key, text, summe))
                if len(offen) >= limit:
                    break
            return offen

    def emb_setzen(self, ns: str, modell: str, eintraege: list[tuple[str, str, "np.ndarray"]]):
        """``[(key, pruefsumme, vektor)]`` speichern."""
        with self._lock:
            stand = self._emb_stand(ns, modell)
            zeilen = []
            for key, summe, vektor in eintraege:
                v = np.asarray(vektor, dtype=np.float32)
                zeilen.append((ns, key, modell, summe, v.tobytes()))
                stand["summen"][key] = summe
                stand["vektoren"][key] = v
                u = self._db.execute("SELECT updated FROM memory WHERE script=? AND key=?", (ns, key)).fetchone()
                if u:
                    self._emb_gesehen[(ns, key)] = u[0]
            self._db.executemany("INSERT OR REPLACE INTO einbettung (script, key, modell, pruefsumme, vektor) "
                                 "VALUES (?,?,?,?,?)", zeilen)
            stand["matrix"] = None

    def emb_anzahl(self, ns: str, modell: str) -> int:
        with self._lock:
            return len(self._emb_stand(ns, modell)["vektoren"])

    def emb_suche(self, ns: str, praefix: str, modell: str, frage: "np.ndarray", limit: int = 30) -> list[tuple[str, float]]:
        """Ähnlichste Einträge (Kosinus) zum Anfragevektor: ``[(key, aehnlichkeit)]``."""
        with self._lock:
            stand = self._emb_stand(ns, modell)
            if stand["matrix"] is None:
                keys = list(stand["vektoren"])
                stand["matrix"] = (keys, np.stack([stand["vektoren"][k] for k in keys]) if keys
                                   else np.zeros((0, len(frage)), dtype=np.float32))
            keys, matrix = stand["matrix"]
        if not keys:
            return []
        werte = matrix @ np.asarray(frage, dtype=np.float32)
        reihenfolge = np.argsort(-werte)
        out = []
        for i in reihenfolge:
            if keys[i].startswith(praefix or ""):
                out.append((keys[i], float(werte[i])))
                if len(out) >= limit:
                    break
        return out

    def mem_kennung(self) -> dict:
        """Kurzer Fingerabdruck des eigenen Gedächtnisses (Anzahl, letzte Änderung) zum Erkennen von Änderungen."""
        n, zuletzt = self._q(f"SELECT COUNT(*), MAX(updated) FROM memory WHERE {_EIGEN}")[0]
        return {"eintraege": n, "zuletzt": zuletzt}

    def mem_exportieren(self, ziel: Path) -> dict:
        """Kopiert das eigene Gedächtnis (ohne die Kopien der Partner) in eine eigene SQLite-Datei (Lernstand)."""
        ziel.unlink(missing_ok=True)
        with self._lock:                   # ein konsistenter Stand: Lesen und Kennung unter einer Sperre
            zeilen = self._db.execute(f"SELECT script, key, value, updated FROM memory WHERE {_EIGEN}").fetchall()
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
        """Ersetzt das eigene Gedächtnis atomar durch einen Lernstand; liefert die Anzahl Einträge."""
        db = sqlite3.connect(f"file:{quelle}?mode=ro", uri=True)
        try:
            zeilen = db.execute(f"SELECT script, key, value, updated FROM memory WHERE {_EIGEN}").fetchall()
        finally:
            db.close()
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.execute(f"DELETE FROM memory WHERE {_EIGEN}")
                self._db.executemany("INSERT INTO memory (script, key, value, updated) VALUES (?,?,?,?)", zeilen)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return len(zeilen)

    # -- Verbund: Änderungsliste des eigenen Wissens und Kopien der Partner (abgleich.py) ------------
    def feed_kennung(self) -> str:
        """Kennung der eigenen Änderungsliste: Nach einem Verlust der Datenbank beginnt die Zählung neu, und die Partner merken es."""
        with self._lock:
            zeile = self._q("SELECT feed FROM verbund_zeiger WHERE partner=''")
            if not zeile:
                self._q("INSERT INTO verbund_zeiger (partner, name, feed) VALUES ('', '', ?)", (secrets.token_hex(8),))
                zeile = self._q("SELECT feed FROM verbund_zeiger WHERE partner=''")
            return zeile[0][0]

    def feed_erfassen(self, praefixe: tuple[str, ...], summe, zusatz: dict[str, object]) -> int:
        """Bringt die Änderungsliste auf den Stand des geteilten Gedächtnisses (Schlüssel mit ``praefixe``) und von ``zusatz``
        (Wissen außerhalb des Gedächtnisses, Schlüssel → Wert). ``summe(wert)`` = Prüfsumme des Inhalts. Rückgabe: Änderungen."""
        def eintragen(key, s, updated, weg=0):
            self._db.execute("DELETE FROM verbund_feed WHERE key=?", (key,))
            self._db.execute("INSERT INTO verbund_feed (key, summe, updated, geaendert, weg) VALUES (?,?,?,?,?)",
                             (key, s, updated, updated if not weg else time.time(), weg))
        n = 0
        with self._lock:
            liste = {k: (s, u, w) for k, s, u, w in self._db.execute("SELECT key, summe, updated, weg FROM verbund_feed")}
            da = {k: u for p in praefixe for k, u in self._db.execute(
                "SELECT key, updated FROM memory WHERE script=? AND key>=? AND key<?", (SHARED, p, p[:-1] + chr(ord(p[-1]) + 1)))}
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for key, updated in sorted(da.items(), key=lambda x: x[1]):
                    alt = liste.get(key)
                    if alt and not alt[2] and alt[1] == updated:
                        continue
                    (roh,) = self._db.execute("SELECT value FROM memory WHERE script=? AND key=?", (SHARED, key)).fetchone()
                    s = summe(json.loads(roh))
                    if alt and not alt[2] and alt[0] == s:
                        self._db.execute("UPDATE verbund_feed SET updated=? WHERE key=?", (updated, key))
                        continue
                    eintragen(key, s, updated)
                    n += 1
                for key, wert in zusatz.items():
                    s, alt = summe(wert), liste.get(key)
                    if not alt or alt[2] or alt[0] != s:
                        eintragen(key, s, time.time())
                        n += 1
                for key, (_, _, weg) in liste.items():
                    if not weg and key not in da and key not in zusatz:
                        eintragen(key, "", time.time(), 1)
                        n += 1
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return n

    def feed_ab(self, nr: int, limit: int = 500) -> list[tuple[int, str, float, bool]]:
        """Änderungen nach ``nr``, älteste zuerst: (nr, key, geaendert, weg)."""
        return [(n, k, g, bool(w)) for n, k, g, w in self._q(
            "SELECT nr, key, geaendert, weg FROM verbund_feed WHERE nr > ? ORDER BY nr LIMIT ?", (nr, limit))]

    def feed_anzahl(self) -> dict[str, int]:
        """Vorhandene Einträge je Präfix (``ep`` …)."""
        return dict(self._q("SELECT substr(key, 1, instr(key, ':') - 1), COUNT(*) FROM verbund_feed WHERE weg=0 GROUP BY 1"))

    def feed_offen(self, nr: int) -> int:
        return self._q("SELECT COUNT(*) FROM verbund_feed WHERE nr > ?", (nr,))[0][0]

    def zeiger(self, partner: str) -> dict | None:
        z = self._q("SELECT name, feed, nr, abgeglichen, gesamt FROM verbund_zeiger WHERE partner=?", (partner.lower(),)) if partner else []
        return {"name": z[0][0], "feed": z[0][1], "nr": z[0][2], "abgeglichen": z[0][3], "gesamt": json.loads(z[0][4])} if z else None

    def zeiger_alle(self) -> list[dict]:
        return [self.zeiger(p) for (p,) in self._q("SELECT partner FROM verbund_zeiger WHERE partner != '' ORDER BY partner")]

    def spiegel_schreiben(self, partner: str, eintraege: list[tuple[str, object]], zeiger: dict):
        """Änderungen eines Partners (Wert None = dort nicht mehr vorhanden → hier ins Archiv) zusammen mit dem neuen Stand –
        beides oder nichts, damit nach einem Abbruch nichts fehlt."""
        ns = SPIEGEL + partner.lower()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for key, wert in eintraege:
                    if wert is None:
                        alt = self.mem_get(ns, key)
                        if alt is not None and not key.startswith(BIOMETRISCH):
                            self.mem_set(ns, f"archiv:{key}"[:200], alt)
                        self.mem_delete(ns, key)
                    else:
                        self.mem_set(ns, key, wert)
                self._db.execute("INSERT OR REPLACE INTO verbund_zeiger (partner, name, feed, nr, abgeglichen, gesamt) VALUES (?,?,?,?,?,?)",
                                 (partner.lower(), partner, zeiger["feed"], zeiger["nr"], zeiger["abgeglichen"],
                                  json.dumps(zeiger["gesamt"])))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def spiegel_aufraeumen(self, max_alter_s: float = 30 * 86400) -> int:
        """Beim Partner Weggefallenes bleibt hier noch eine Weile im Archiv (Lernstände werden ebenso lange aufbewahrt)."""
        wo = f"NOT ({_EIGEN}) AND key >= 'archiv:' AND key < 'archiv;' AND updated < ?"
        with self._lock:
            n = self._q(f"SELECT COUNT(*) FROM memory WHERE {wo}", (time.time() - max_alter_s,))[0][0]
            self._q(f"DELETE FROM memory WHERE {wo}", (time.time() - max_alter_s,))
        return n

    def spiegel_anzahl(self, partner: str) -> dict[str, int]:
        return dict(self._q("SELECT substr(key, 1, instr(key, ':') - 1), COUNT(*) FROM memory WHERE script=? GROUP BY 1",
                            (SPIEGEL + partner.lower(),)))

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
        daten = self._leinwaende_pruefen(self._bilder_ablegen(event.get("data"), bilder))
        with self._lock:
            self._db.execute("INSERT INTO dialog (ts, topic, von, daten) VALUES (?,?,?,?)",
                             (event.get("ts") or time.time(), event["topic"], event.get("von"),
                              json.dumps(daten, ensure_ascii=False, default=str)))
            self._db.execute("DELETE FROM dialog WHERE id <= (SELECT MAX(id) FROM dialog) - ?", (self.DIALOG_MAX,))

    def dialog_gesagt(self, von: str, text: str, seit: float) -> bool:
        """Hat dieser Absender seit ``seit`` schon wörtlich dasselbe in den Dialog geschrieben (Leerraum und Groß-/Kleinschreibung egal)?"""
        def norm(t) -> str:
            return " ".join(str(t or "").split()).lower()
        return any(norm(d.get("text")) == norm(text) for (roh,) in self._q(
            "SELECT daten FROM dialog WHERE topic = 'dialog.antwort' AND von = ? AND ts >= ?", (von, seit))
            if isinstance(d := json.loads(roh), dict))

    def dialog(self, limit: int = DIALOG_MAX) -> list[dict]:
        rows = self._q("SELECT id, ts, topic, von, daten FROM dialog ORDER BY id DESC LIMIT ?",
                       (max(1, min(int(limit), self.DIALOG_MAX)),))
        return [{"id": i, "ts": ts, "topic": t, "von": v, "data": json.loads(d)} for i, ts, t, v, d in reversed(rows)]

    def dialog_loeschen(self, eid, nur_frage: bool = False, bilder: Path | None = None) -> bool:
        """Eintrag aus dem angezeigten Verlauf entfernen. ``nur_frage``: bei einer Antwort auf Gesprochenes nur die
        mitgespeicherte Frage (``auf``) streichen. Bilder, auf die kein anderer Eintrag mehr verweist, fallen weg."""
        if not isinstance(eid, int) or isinstance(eid, bool):
            raise StoreError("Ungültige Eintrags-ID")
        with self._lock:
            row = self._db.execute("SELECT daten FROM dialog WHERE id = ?", (eid,)).fetchone()
            if row is None:
                return False
            daten = json.loads(row[0])
            if nur_frage:
                if isinstance(daten, dict):
                    daten = {k: v for k, v in daten.items() if k not in ("auf", "auf_ts")}
                self._db.execute("UPDATE dialog SET daten = ? WHERE id = ?",
                                 (json.dumps(daten, ensure_ascii=False, default=str), eid))
                return True
            self._db.execute("DELETE FROM dialog WHERE id = ?", (eid,))
            dateien = [b["datei"] for b in (daten.get("bilder") if isinstance(daten, dict) else None) or []
                       if isinstance(b, dict) and isinstance(b.get("datei"), str)]
            for name in dateien:
                if bilder is None or not re.fullmatch(r"[0-9a-f]{20}\.(jpg|png|gif|webp)", name):
                    continue
                if not self._db.execute("SELECT 1 FROM dialog WHERE instr(daten, ?) > 0 LIMIT 1", (name,)).fetchone():
                    (bilder / name).unlink(missing_ok=True)
        return True

    def dialog_ansagen_entfernen(self) -> int:
        """Lautsprecher-Ansagen von Skripten standen bis 0.11.76 im Dialog – sie sind kein Gespräch (Benutzer, 22.12.).
        Beim Start entfernen; Ansagen haben keine Bilder."""
        with self._lock:
            return self._db.execute("DELETE FROM dialog WHERE topic = 'dialog.antwort' AND json_valid(daten) "
                                    "AND json_extract(daten, '$.ansage') = 1").rowcount

    @staticmethod
    def dialog_ordnen(eintraege: list[dict]) -> list[dict]:
        """Für die Anzeige: Jede Antwort steht unter ihrer Frage, die Paare nach dem Zeitpunkt der Frage – auch wenn die
        Antwort erst nach der nächsten Frage kam. Was sonst zwischen Frage und Antwort kam (eine Ansage, eine Meldung),
        steht auch dazwischen. ``frage_ts`` = wann Gesprochenes gesagt wurde."""
        offen: dict[str, list[float]] = {}       # getippte, noch unbeantwortete Fragen: Text → Zeitpunkte
        out, frei, paare = [], [], []             # frei: ohne Frage; paare: (Zeitpunkt der Frage, der Antwort)
        for nr, e in enumerate(eintraege):
            d = e["data"] if isinstance(e.get("data"), dict) else {}
            text = str(d.get("auf") or "").strip()
            if e["topic"] == "dialog.eingabe":
                offen.setdefault(str(d.get("text") or "").strip(), []).append(e["ts"])
                out.append(((e["ts"], 0, 0, nr), e))
                continue
            if d.get("kanal") == "sprache" and text:
                ts = d.get("auf_ts")
                frage = min(float(ts), e["ts"]) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else e["ts"]
                paare.append((frage, e["ts"]))
                out.append(((frage, 1, e["ts"], nr), {**e, "frage_ts": frage}))
            elif (wartend := offen.get(text) if text else None):
                paare.append((frage := wartend.pop(0), e["ts"]))
                out.append(((frage, 1, e["ts"], nr), e))
            else:
                frei.append((nr, e))
        for nr, e in frei:
            mitten = [frage for frage, antwort in paare if frage < e["ts"] < antwort]
            out.append(((max(mitten, default=e["ts"]), 1, e["ts"], nr), e))
        return [e for _, e in sorted(out, key=lambda x: x[0])]

    # -- Verbund: Nachrichten und Wissensabfragen zwischen Installationen (controller/verbund.py) --------------
    VERBUND_MAX = 2000

    def verbund_add(self, eintrag: dict):
        daten = {k: v for k, v in eintrag.items() if k not in ("id", "ts", "richtung", "partner", "art")}
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO verbund (id, ts, richtung, partner, art, daten) VALUES (?,?,?,?,?,?)",
                             (eintrag["id"], eintrag.get("ts") or time.time(), eintrag["richtung"], eintrag["partner"],
                              eintrag.get("art") or "nachricht", json.dumps(daten, ensure_ascii=False, default=str)))
            self._db.execute("DELETE FROM verbund WHERE nr <= (SELECT MAX(nr) FROM verbund) - ?", (self.VERBUND_MAX,))

    @staticmethod
    def _verbund_zeile(z) -> dict:
        nr, vid, ts, richtung, partner, art, daten = z
        return {**json.loads(daten), "nr": nr, "id": vid, "ts": ts, "richtung": richtung, "partner": partner, "art": art}

    def verbund_nachricht(self, vid: str) -> dict | None:
        rows = self._q("SELECT nr, id, ts, richtung, partner, art, daten FROM verbund WHERE id = ?", (str(vid),))
        return self._verbund_zeile(rows[0]) if rows else None

    def verbund_wartend(self, partner: str) -> list[dict]:
        """Nachrichten an diesen Partner, die ihn noch nicht erreicht haben – älteste zuerst."""
        return [self._verbund_zeile(z) for z in self._q(
            "SELECT nr, id, ts, richtung, partner, art, daten FROM verbund WHERE art='nachricht' AND richtung='aus' "
            "AND lower(partner) = lower(?) AND json_extract(daten, '$.zustellung') = 'wartet' ORDER BY nr", (partner,))]

    def verbund_zustellung(self, vid: str, stand: str):
        """Leer = zugestellt, sonst warum nicht."""
        with self._lock:
            self._db.execute("UPDATE verbund SET daten = json_set(daten, '$.zustellung', ?) WHERE id = ?", (stand, vid))

    def verbund_letzte(self, partner: str) -> float | None:
        """Zeitpunkt der jüngsten Nachricht mit diesem Partner, gleich in welcher Richtung."""
        return self._q("SELECT MAX(ts) FROM verbund WHERE art='nachricht' AND lower(partner) = lower(?)", (partner,))[0][0]

    def verbund_unbeantwortet(self, seit: float) -> list[dict]:
        """Empfangene, nicht beendete Nachrichten seit ``seit``, auf die keine Antwort hinausging."""
        return [self._verbund_zeile(z) for z in self._q(
            "SELECT nr, id, ts, richtung, partner, art, daten FROM verbund WHERE art='nachricht' AND richtung='ein' AND ts >= ? "
            "AND NOT coalesce(json_extract(daten, '$.ende'), 0) AND id NOT IN (SELECT coalesce(json_extract(daten, '$.antwort_auf'), '') "
            "FROM verbund WHERE richtung='aus' AND art='nachricht') ORDER BY nr", (seit,))]

    def verbund_verlauf(self, partner: str = "", limit: int = 200, faden: str = "") -> list[dict]:
        sql, args = "SELECT nr, id, ts, richtung, partner, art, daten FROM verbund WHERE 1=1", []
        if partner:
            sql += " AND lower(partner) = lower(?)"
            args.append(partner)
        if faden:
            sql += " AND json_extract(daten, '$.faden') = ?"
            args.append(faden)
        rows = self._q(sql + " ORDER BY nr DESC LIMIT ?", (*args, max(1, min(int(limit), self.VERBUND_MAX))))
        return [self._verbund_zeile(z) for z in reversed(rows)]

    # -- Erziehung: Sitzungen des KI-Erziehers mit dem Geist (controller/erziehung.py) – nie im Dialog -------------
    ERZIEHUNG_MAX = 5000

    def erziehung_add(self, sitzung: str, rolle: str, text: str):
        with self._lock:
            self._db.execute("INSERT INTO erziehung (sitzung, ts, rolle, text) VALUES (?,?,?,?)",
                             (sitzung, time.time(), rolle, str(text)[:8000]))
            self._db.execute("DELETE FROM erziehung WHERE nr <= (SELECT MAX(nr) FROM erziehung) - ?", (self.ERZIEHUNG_MAX,))

    def erziehung_nachrichten(self, sitzung: str) -> list[dict]:
        rows = self._q("SELECT ts, rolle, text FROM erziehung WHERE sitzung = ? ORDER BY nr", (str(sitzung),))
        return [{"ts": ts, "rolle": rolle, "text": text} for ts, rolle, text in rows]

    # -- Schule: Prüfungsfragen mit Musterlösung (controller/schule.py) – nur der Controller, nie im Gedächtnis ---------
    SCHULE_MAX = 20000

    def schule_pruefung_add(self, auftrag: str, pruefung: str, frage: dict, art: str):
        with self._lock:
            self._db.execute("INSERT INTO schule_pruefung (auftrag, pruefung, ts, art, daten) VALUES (?,?,?,?,?)",
                             (auftrag, pruefung, time.time(), art, json.dumps(frage, ensure_ascii=False, default=str)))
            self._db.execute("DELETE FROM schule_pruefung WHERE nr <= (SELECT MAX(nr) FROM schule_pruefung) - ?",
                             (self.SCHULE_MAX,))

    def schule_pruefungen(self, auftrag: str) -> list[dict]:
        rows = self._q("SELECT pruefung, ts, art, daten FROM schule_pruefung WHERE auftrag = ? ORDER BY nr", (str(auftrag),))
        return [{**json.loads(d), "pruefung": p, "ts": ts, "durchgang": art} for p, ts, art, d in rows]

    # -- Leinwände: vom Geist gezeichnete, interaktive Darstellungen im Chat (controller/leinwand.py) -------
    LEINWAND_MAX = 100                    # je Skript; älteste fallen mitsamt Nachrichten weg
    LEINWAND_NACHRICHTEN_MAX = 2000       # je Leinwand
    LEINWAND_HTML_MAX = 400_000
    LEINWAND_ZUSTAND_MAX = 256 * 1024
    LEINWAND_NACHRICHT_MAX = 64 * 1024
    LEINWAND_ID = re.compile(r"^[0-9a-f]{16}$")

    def _lw_id(self, lid) -> str:
        if not isinstance(lid, str) or not self.LEINWAND_ID.match(lid):
            raise StoreError("Ungültige Leinwand-ID")
        return lid

    def leinwand_anlegen(self, von: str | None, titel: str, schnittstelle: str, html: str,
                         ersetzt: str | None = None, zustand_uebernehmen: bool = False) -> str:
        """``ersetzt``: ID der Leinwand, deren neue Fassung (Reparatur, Änderung) dies ist – die Oberfläche zeigt
        die alte dann nicht mehr an. Nur eine Leinwand desselben Absenders lässt sich ersetzen. ``zustand_uebernehmen``: deren
        gespeicherten Zustand in die neue Fassung kopieren (die laufende Partie geht weiter)."""
        import secrets
        if not isinstance(html, str) or not html.strip():
            raise StoreError("html fehlt")
        if len(html) > self.LEINWAND_HTML_MAX:
            raise StoreError(f"html zu groß (max. {self.LEINWAND_HTML_MAX} Zeichen)")
        lid = secrets.token_hex(8)
        with self._lock:
            if ersetzt:
                alt = self._db.execute("SELECT von FROM leinwand WHERE id=?", (self._lw_id(ersetzt),)).fetchone()
                if not alt:
                    raise StoreError(f"Unbekannte Leinwand: {ersetzt}")
                if alt[0] != von:
                    raise StoreError("Nur eigene Leinwände lassen sich ersetzen")
            self._db.execute("INSERT INTO leinwand (id, ts, von, titel, schnittstelle, html, ersetzt) "
                             "VALUES (?,?,?,?,?,?,?)",
                             (lid, time.time(), von, str(titel or "Leinwand").strip()[:120] or "Leinwand",
                              str(schnittstelle or "").strip()[:4000], html, ersetzt or None))
            if ersetzt and zustand_uebernehmen:
                self._db.execute("UPDATE leinwand SET zustand=(SELECT a.zustand FROM leinwand a WHERE a.id=?) WHERE id=?",
                                 (ersetzt, lid))
            # Je Skript: Live verdrängten die Probe-Leinwände zweier Skripte (292 von 300) die Spiele aus dem Dialog
            alte = [r[0] for r in self._db.execute("SELECT id FROM leinwand WHERE von IS ? ORDER BY ts DESC, rowid DESC "
                                                   "LIMIT -1 OFFSET ?", (von, self.LEINWAND_MAX))]
            for a in alte:
                self._db.execute("DELETE FROM leinwand WHERE id=?", (a,))
                self._db.execute("DELETE FROM leinwand_nachricht WHERE leinwand=?", (a,))
        return lid

    def leinwand(self, lid: str, mit_html: bool = False) -> dict | None:
        rows = self._q("SELECT id, ts, von, titel, schnittstelle, html, zustand, zustand_seq, fehler, ersetzt, "
                       "(SELECT n.id FROM leinwand n WHERE n.ersetzt = leinwand.id ORDER BY n.ts DESC, n.rowid DESC "
                       "LIMIT 1) FROM leinwand WHERE id=?", (self._lw_id(lid),))
        if not rows:
            return None
        i, ts, von, titel, schnitt, html, zustand, seq, fehler, ersetzt, nachfolger = rows[0]
        out = {"id": i, "ts": ts, "von": von, "titel": titel, "schnittstelle": schnitt,
               "zustand": json.loads(zustand) if zustand else None, "zustand_seq": seq, "fehler": fehler,
               "ersetzt": ersetzt, "ersetzt_durch": nachfolger}
        if mit_html:
            out["html"] = html
        return out

    def leinwand_nachricht(self, lid: str, nachricht) -> int:
        """Nachricht an die Leinwand (z. B. Spielzug des Geistes); ``seq`` steigt über alle Leinwände."""
        raw = json.dumps(nachricht, ensure_ascii=False)
        if len(raw) > self.LEINWAND_NACHRICHT_MAX:
            raise StoreError("Nachricht zu groß (max. 64 KiB)")
        with self._lock:
            if not self._db.execute("SELECT 1 FROM leinwand WHERE id=?", (self._lw_id(lid),)).fetchone():
                raise StoreError(f"Unbekannte Leinwand: {lid}")
            seq = self._db.execute("INSERT INTO leinwand_nachricht (leinwand, ts, nachricht) VALUES (?,?,?)",
                                   (lid, time.time(), raw)).lastrowid
            self._db.execute("DELETE FROM leinwand_nachricht WHERE leinwand=? AND seq <= ?",
                             (lid, seq - self.LEINWAND_NACHRICHTEN_MAX))
        return seq

    def leinwand_nachrichten(self, lid: str, nach: int = 0, limit: int = 500) -> list[dict]:
        rows = self._q("SELECT seq, ts, nachricht FROM leinwand_nachricht WHERE leinwand=? AND seq > ? "
                       "ORDER BY seq LIMIT ?", (self._lw_id(lid), int(nach), max(1, min(int(limit), 2000))))
        return [{"seq": s, "ts": t, "nachricht": json.loads(n)} for s, t, n in rows]

    def leinwand_zustand(self, lid: str, zustand, seq: int = 0) -> bool:
        """Zustand, den die Leinwand selbst speichert (übersteht Neuladen); ``seq`` = zuletzt verarbeitete Nachricht."""
        raw = json.dumps(zustand, ensure_ascii=False)
        if len(raw) > self.LEINWAND_ZUSTAND_MAX:
            raise StoreError("Zustand zu groß (max. 256 KiB)")
        with self._lock:
            return self._db.execute("UPDATE leinwand SET zustand=?, zustand_seq=? WHERE id=?",
                                    (raw, max(0, int(seq)), self._lw_id(lid))).rowcount > 0

    def leinwand_fehler(self, lid: str, text: str) -> bool:
        with self._lock:
            return self._db.execute("UPDATE leinwand SET fehler=? WHERE id=?",
                                    (str(text or "")[:2000] or None, self._lw_id(lid))).rowcount > 0

    def _leinwaende_pruefen(self, daten):
        """Im Verlauf nur gültige Verweise ``leinwaende: [{id, titel}]`` bzw. ``leinwand: {id, titel}``."""
        if not isinstance(daten, dict):
            return daten

        def verweis(v):
            lid = v.get("id") if isinstance(v, dict) else v
            if not isinstance(lid, str) or not self.LEINWAND_ID.match(lid):
                return None
            rows = self._q("SELECT titel FROM leinwand WHERE id=?", (lid,))
            return {"id": lid, "titel": rows[0][0]} if rows else None
        if "leinwaende" in daten:
            liste = daten["leinwaende"] if isinstance(daten["leinwaende"], list) else []
            daten = {**daten, "leinwaende": [v for v in map(verweis, liste[:4]) if v]}
        if "leinwand" in daten:
            daten = {**daten, "leinwand": verweis(daten["leinwand"])}
        return daten

    def reihen(self, seit: float) -> dict[str, list]:
        out: dict[str, list] = {}
        for ts, name, wert in self._q("SELECT ts, name, wert FROM zeitreihe WHERE ts >= ? ORDER BY ts", (seit,)):
            out.setdefault(name, []).append([round(ts), wert])
        return out

    # -- Messung zum Gespräch (controller/messung.py) --------------------------
    MESSUNG_MAX, MESSUNG_TAGE = 5000, 90          # je Art; ein laufender Fernseher liefert sonst endlos Einträge

    def messung_add(self, art: str, wert: float, daten: dict):
        jetzt = time.time()
        with self._lock:
            self._db.execute("INSERT INTO messung (ts, art, wert, daten) VALUES (?,?,?,?)",
                             (jetzt, art, float(wert), json.dumps(daten, ensure_ascii=False)))
            self._db.execute("DELETE FROM messung WHERE art=? AND (ts < ? OR nr <= (SELECT nr FROM messung WHERE art=? "
                             "ORDER BY nr DESC LIMIT 1 OFFSET ?))", (art, jetzt - self.MESSUNG_TAGE * 86400, art, self.MESSUNG_MAX))

    def messungen(self, art: str, seit: float = 0.0) -> list[dict]:
        return [{"nr": nr, "ts": ts, "wert": wert, "daten": json.loads(d)} for nr, ts, wert, d in
                self._q("SELECT nr, ts, wert, daten FROM messung WHERE art=? AND ts >= ? ORDER BY nr", (art, seit))]

    def messung_aendern(self, nr, art: str, neu: dict) -> bool:
        zeile = self._q("SELECT daten FROM messung WHERE nr=? AND art=?", (nr, art)) if isinstance(nr, int) else []
        if not zeile:
            return False
        self._q("UPDATE messung SET daten=? WHERE nr=?", (json.dumps({**json.loads(zeile[0][0]), **neu}, ensure_ascii=False), nr))
        return True

    # -- Herkunft der Skripte (nicht von Skripten fälschbar) ------------------
    def herkunft_setzen(self, script: str, art: str, von: str | None, ziel: str = ""):
        self._q("INSERT INTO herkunft (script, art, von, erstellt, ziel) VALUES (?,?,?,?,?) "
                "ON CONFLICT(script) DO NOTHING", (script, art, von, time.time(), ziel[:300]))

    def herkunft(self) -> dict[str, dict]:
        return {s: {"art": a, "von": v, "erstellt": e, "ziel": z}
                for s, a, v, e, z in self._q("SELECT script, art, von, erstellt, ziel FROM herkunft")}

    # -- Lebenszyklus selbst entwickelter Skripte -----------------------------
    LZ_FELDER = ("beobachtet", "wirkung", "status", "befund", "vorgelegt", "geaendert", "verbesserungen")

    def lz_alle(self) -> dict[str, dict]:
        zeilen = self._q(f"SELECT script, {', '.join(self.LZ_FELDER)} FROM lebenszyklus")
        return {z[0]: dict(zip(self.LZ_FELDER, z[1:])) for z in zeilen}

    def lz_setzen(self, script: str, **felder) -> dict:
        felder = {k: v for k, v in felder.items() if k in self.LZ_FELDER}
        with self._lock:
            self._db.execute("INSERT INTO lebenszyklus (script, beobachtet) VALUES (?, ?) ON CONFLICT(script) DO NOTHING",
                             (script, felder.get("beobachtet") or time.time()))
            if felder:
                self._db.execute(f"UPDATE lebenszyklus SET {', '.join(f'{k} = ?' for k in felder)} WHERE script = ?",
                                 (*felder.values(), script))
            zeile = self._db.execute(f"SELECT {', '.join(self.LZ_FELDER)} FROM lebenszyklus WHERE script = ?",
                                     (script,)).fetchone()
        return dict(zip(self.LZ_FELDER, zeile))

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
