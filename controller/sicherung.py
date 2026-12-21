"""Sicherung auf ein anderes Gerät (Ziel 6): jede Nacht zu einem Verbund-Partner, mit geprobter Wiederherstellung.

* **Weg:** die vorhandene, signierte Verbund-Verbindung (``verbund.py``, Methode ``sicherung``). Keine Netzwerkfreigabe, also
  auch kein Einhängen im Container (bräuchte SYS_ADMIN) und keine neue Öffnung im Netzfilter.
* **Inhalt:** Gedächtnis und Dialog, Gesichter und Stimme, Einstellungen samt Zugangsdaten, Skripte, ihre Versionen, Lernstände.
  Nicht: was sich neu laden lässt (Modelle, Pakete, Programmstand, Blocklisten) und die Protokolle. Neues in ``data/`` ist
  von selbst dabei – ausgenommen ist nur, was in ``AUSGELASSEN`` steht.
* **Blöcke:** Dateien werden in Blöcke zu 128 KiB zerlegt und nach ihrer Prüfsumme benannt. Übertragen wird nur, was beim
  Partner fehlt; eine abgerissene Übertragung geht beim nächsten Versuch dort weiter.
* **Lager:** Der Partner legt sie unter ``data/fremdsicherungen/<name>/`` ab (0600, für Skripte unerreichbar, unverschlüsselt:
  der Verbund ist eine Einheit). Jeder Partner kommt nur an seine eigenen Sicherungen.
* **Probe:** regelmäßig wird die letzte Sicherung vollständig zurückgeholt und geprüft, ohne etwas zu ändern.
* **Wiederherstellung:** Zurückholen und prüfen im laufenden Betrieb, ersetzt wird erst beim Neustart (``anwenden``), bevor
  eine Datenbank offen ist. Der bisherige Stand bleibt in ``data/sicherung/vorher-*``; misslingt es, kommt er zurück.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import time
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable, Iterator

from .store import _EIGEN
from .verbund import VerbundFehler

log = logging.getLogger("sicherung")

BLOCK = 128 * 1024
PAKET_BYTES, PAKET_BLOECKE = 8 * 1024 * 1024, 1000     # so viel wird gelesen, bevor der Partner gefragt wird, was fehlt
ANFRAGE_MAX = 180 * 1024           # base64 je Anfrage (verbund.BODY_MAX = 256 KiB)
ANTWORT_MAX = 1024 * 1024          # gepackte Blöcke je Antwort beim Zurückholen
VERZEICHNIS_MAX = 64 * 1024 * 1024
MINDESTENS = 3                     # so viele Sicherungen bleiben immer, auch abgelaufene
UNFERTIG_S = 48 * 3600             # Blöcke einer abgerissenen Übertragung bleiben so lange liegen
PLATTE_FREI = 2 * 1024 ** 3        # so viel lässt das Lager auf dem Datenträger frei
PRUEF_ABSTAND_S = 60
FEHLER_PAUSE_S, PROBE_PAUSE_S = 15 * 60, 6 * 3600
VERSUCHE, VERSUCH_PAUSE_S = 4, 5.0
VERLAUF_MAX = 120
VORHER_TAGE = 30

ID_MUSTER = re.compile(r"^\d{8}-\d{6}$")
SUMME = re.compile(r"^[0-9a-f]{64}$")
UHRZEIT = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
BEREICHE = ("daten", "life-space", "config")
# Oberste Ebene von data/: wiederherstellbar, flüchtig oder nur für diesen Rechner gültig
AUSGELASSEN = {"modelle", "venv", "innensicht-venv", "update", "logs", "blocklisten", "proben", "lautsprecher",
               "fremdsicherungen", "sicherung", "pause.json", "netzlaufwerk.credentials",
               "controller.sqlite"}                    # daraus nur der Verbrauch (VERBRAUCH), der Rest ist Protokoll
VERBRAUCH, VERBRAUCH_TABELLEN = "verbrauch.sqlite", ("llm_usage", "package_log")
ZUGANG = "web-anmeldung.json"                         # gehört zu den Einstellungen
FELDER = ("aktiv", "ziel", "uhrzeit", "behalten_tage", "probe_tage", "annehmen", "annehmen_max_gb")


@dataclass
class SicherungConfig:
    aktiv: bool = False               # diese Installation täglich sichern …
    ziel: str = ""                    # … bei diesem Verbund-Partner
    uhrzeit: str = "03:30"
    behalten_tage: int = 30
    probe_tage: int = 7               # Abstand der Wiederherstellungsprobe
    annehmen: bool = True             # Sicherungen erlaubter Partner hier ablegen
    annehmen_max_gb: int = 10         # alle Partner zusammen

    def __post_init__(self):
        for k in ("aktiv", "annehmen"):
            v = getattr(self, k)
            setattr(self, k, v.strip().lower() in ("1", "true", "ja", "an", "on") if isinstance(v, str) else bool(v))
        self.ziel = str(self.ziel or "").strip()
        m = UHRZEIT.match(str(self.uhrzeit or "").strip())
        if not m:
            raise ValueError(f"Uhrzeit der Sicherung {self.uhrzeit!r} ungültig – erwartet z. B. 03:30")
        self.uhrzeit = f"{int(m[1]):02d}:{m[2]}"
        for k, lo, hi in (("behalten_tage", 1, 365), ("probe_tage", 1, 90), ("annehmen_max_gb", 1, 10000)):
            try:
                v = int(getattr(self, k))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{k} muss eine ganze Zahl sein") from exc
            if not lo <= v <= hi:
                raise ValueError(f"{k} muss zwischen {lo} und {hi} liegen")
            setattr(self, k, v)


def aus_raw(raw: dict) -> SicherungConfig:
    return SicherungConfig(**{k: v for k, v in (raw or {}).items() if k in FELDER})


def _json_lesen(pfad: Path, sonst=None):
    try:
        return json.loads(pfad.read_text())
    except (OSError, ValueError):
        return sonst


def _json_schreiben(pfad: Path, wert):
    tmp = pfad.with_name(pfad.name + ".neu")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(wert, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, pfad)


def _ordner(pfad: Path) -> Path:
    """Legt einen Ordner an – auch fehlende darüber nur für den Controller lesbar (mkdir(parents=True) täte das nicht)."""
    if not pfad.is_dir():
        _ordner(pfad.parent)
        pfad.mkdir(mode=0o700, exist_ok=True)
    return pfad


def _entpacken(gepackt: bytes, summe: str) -> bytes:
    """Entpackt einen Block (nie mehr als ``BLOCK`` Bytes) und vergleicht die Prüfsumme."""
    d = zlib.decompressobj()
    try:
        roh = d.decompress(gepackt, BLOCK + 1)
    except zlib.error as exc:
        raise ValueError(f"Block {summe[:12]} ist beschädigt") from exc
    if len(roh) > BLOCK or not d.eof or hashlib.sha256(roh).hexdigest() != summe:
        raise ValueError(f"Block {summe[:12]} ist beschädigt")
    return roh


def _summen(wert, maximum: int) -> list[str]:
    if not isinstance(wert, list) or len(wert) > maximum or not all(isinstance(s, str) and SUMME.match(s) for s in wert):
        raise VerbundFehler("ungültige Prüfsummen")
    return wert


# --------------------------------------------------------------------------- Lager (Sicherungen der Partner)
class Lager:
    def __init__(self, basis: Path, cfg: Callable[[], SicherungConfig]):
        self.basis, self.cfg = basis, cfg
        self._sperre = asyncio.Lock()
        self._belegt: int | None = None

    def _ort(self, partner: str) -> Path:
        return self.basis / partner.lower()             # der Name ist von verbund.py geprüft (NAME_MUSTER)

    def _block(self, ort: Path, summe: str) -> Path:
        return ort / "bloecke" / summe[:2] / summe

    def belegt(self) -> int:
        if self._belegt is None:
            self._belegt = sum(os.path.getsize(os.path.join(d, f)) for d, _, namen in os.walk(self.basis) for f in namen)
        return self._belegt

    def liste(self, partner: str) -> list[dict]:
        ort = self._ort(partner) / "sicherungen"
        alle = [_json_lesen(p) for p in sorted(ort.glob("*.json"), reverse=True)] if ort.is_dir() else []
        return [s for s in alle if isinstance(s, dict) and s.get("id")]

    def uebersicht(self) -> list[dict]:
        out = []
        for d in sorted(self.basis.iterdir()) if self.basis.is_dir() else []:
            if d.is_dir() and (s := self.liste(d.name)):
                out.append({"partner": s[0].get("name") or d.name, "anzahl": len(s), "letzte": s[0].get("ts"),
                            "bytes": s[0].get("bytes"), "erinnerungen": s[0].get("erinnerungen")})
        return out

    async def bearbeiten(self, partner: str, daten: dict) -> dict:
        aktion = daten.get("aktion")
        wege = {"beginn": self._beginn, "fehlende": self._fehlende, "bloecke": self._ablegen, "abschluss": self._abschluss,
                "liste": self._liste, "holen": self._holen}
        if aktion not in wege:
            raise VerbundFehler(f"unbekannte Aktion {aktion!r}", 404)
        if aktion in ("beginn", "bloecke", "abschluss") and not self.cfg().annehmen:
            raise VerbundFehler("hier ist das Annehmen fremder Sicherungen abgeschaltet (Konfiguration → System → Sicherung)", 403)
        async with self._sperre:
            try:
                return await asyncio.to_thread(wege[aktion], partner, daten)
            except OSError as exc:
                log.exception("Lager")
                raise VerbundFehler(f"Lager nicht benutzbar: {exc.strerror or exc}", 507) from exc

    def _liste(self, partner: str, _daten: dict) -> dict:
        return {"annehmen": self.cfg().annehmen, "belegt": self.belegt(), "max_gb": self.cfg().annehmen_max_gb,
                "sicherungen": [{k: v for k, v in s.items() if k != "verzeichnis"} for s in self.liste(partner)]}

    def _beginn(self, partner: str, daten: dict) -> dict:
        """Abgelaufenes löschen (die letzten ``MINDESTENS`` bleiben), dann Blöcke, die keine Sicherung mehr braucht."""
        tage = daten.get("behalten_tage")
        tage = tage if isinstance(tage, int) and 1 <= tage <= 365 else 30
        ort = self._ort(partner)
        for s in self.liste(partner)[MINDESTENS:]:
            if time.time() - float(s.get("ts") or 0) > tage * 86400:
                (ort / "sicherungen" / f"{s['id']}.json").unlink(missing_ok=True)
        gebraucht = set()
        for s in self.liste(partner):
            gebraucht.update(s["verzeichnis"])
            try:
                gebraucht.update(b for e in self._verzeichnis(ort, s["verzeichnis"])["eintraege"] for b in e.get("b", ()))
            except (ValueError, OSError, KeyError, VerbundFehler):      # unlesbar: im Zweifel nichts wegwerfen
                log.error("Sicherung %s von %s ist nicht lesbar", s["id"], partner)
                return self._liste(partner, {})
        for p in (ort / "bloecke").glob("*/*"):
            if p.name not in gebraucht and (p.name.endswith(".neu") or time.time() - p.stat().st_mtime > UNFERTIG_S):
                p.unlink(missing_ok=True)
        self._belegt = None
        return self._liste(partner, {})

    def _fehlende(self, partner: str, daten: dict) -> dict:
        ort = self._ort(partner)
        return {"fehlen": [s for s in _summen(daten.get("summen"), 2 * PAKET_BLOECKE) if not self._block(ort, s).is_file()]}

    def _ablegen(self, partner: str, daten: dict) -> dict:
        bloecke = daten.get("bloecke")
        if not isinstance(bloecke, dict):
            raise VerbundFehler("Blöcke fehlen")
        _summen(list(bloecke), 5000)
        ort, n = self._ort(partner), 0
        for summe, text in bloecke.items():
            ziel = self._block(ort, summe)
            if ziel.is_file():
                continue
            try:
                gepackt = base64.b64decode(text, validate=True)
                _entpacken(gepackt, summe)
            except (ValueError, TypeError, binascii.Error) as exc:
                raise VerbundFehler(str(exc)) from exc
            if self.belegt() + len(gepackt) > self.cfg().annehmen_max_gb * 1024 ** 3:
                raise VerbundFehler(f"die Grenze von {self.cfg().annehmen_max_gb} GB für fremde Sicherungen ist erreicht", 507)
            _ordner(ziel.parent)
            if shutil.disk_usage(ziel.parent).free < PLATTE_FREI:
                raise VerbundFehler("der Datenträger ist fast voll", 507)
            neu = ziel.with_name(summe + ".neu")
            with os.fdopen(os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh:
                fh.write(gepackt)
                fh.flush()
                os.fsync(fh.fileno())         # sonst gälte nach einem Stromausfall ein leerer Block als vorhanden
            os.replace(neu, ziel)
            self._belegt += len(gepackt)
            n += 1
        return {"abgelegt": n}

    def _lesen(self, ort: Path, summe: str) -> bytes:
        return _entpacken(self._block(ort, summe).read_bytes(), summe)

    def _verzeichnis(self, ort: Path, summen: list[str]) -> dict:
        if len(summen) * BLOCK > VERZEICHNIS_MAX:
            raise VerbundFehler("Verzeichnis zu groß")
        return verzeichnis_lesen(b"".join(self._lesen(ort, s) for s in summen))

    def _abschluss(self, partner: str, daten: dict) -> dict:
        """Erst hier gilt eine Sicherung – wenn wirklich jeder Block da ist."""
        kennung, summen = str(daten.get("id") or ""), _summen(daten.get("verzeichnis"), VERZEICHNIS_MAX // BLOCK)
        if not ID_MUSTER.match(kennung) or not summen:
            raise VerbundFehler("Sicherung unvollständig")
        ort = self._ort(partner)
        try:
            v = self._verzeichnis(ort, summen)
        except (ValueError, OSError) as exc:
            raise VerbundFehler(f"Verzeichnis der Sicherung nicht lesbar: {exc}") from exc
        fehlt = sum(1 for s in {b for e in v["eintraege"] for b in e.get("b", ())} if not self._block(ort, s).is_file())
        if fehlt:
            raise VerbundFehler(f"{fehlt} Blöcke fehlen", 409)
        _ordner(ort / "sicherungen")
        _json_schreiben(ort / "sicherungen" / f"{kennung}.json", {
            **{k: v.get(k) for k in KOPF}, "id": kennung, "verzeichnis": summen, "angekommen": time.time()})
        return {"gespeichert": kennung}

    def _holen(self, partner: str, daten: dict) -> dict:
        ort = self._ort(partner)
        if daten.get("id"):
            s = next((s for s in self.liste(partner) if s["id"] == daten["id"]), None)
            if s is None:
                raise VerbundFehler("diese Sicherung gibt es nicht", 404)
            return {"sicherung": s}
        out, menge = {}, 0
        for summe in _summen(daten.get("summen"), 5000):
            p = self._block(ort, summe)
            if not p.is_file():
                raise VerbundFehler(f"Block {summe[:12]} fehlt", 404)
            gepackt = p.read_bytes()
            try:
                _entpacken(gepackt, summe)
            except ValueError as exc:
                p.unlink()                      # die nächste Sicherung liefert ihn neu
                raise VerbundFehler(f"{exc} – die nächste Sicherung ersetzt ihn", 500) from exc
            if out and menge + len(gepackt) > ANTWORT_MAX:
                break
            out[summe] = base64.b64encode(gepackt).decode()
            menge += len(gepackt)
        return {"bloecke": out}


KOPF = ("id", "ts", "name", "version", "bytes", "dateien", "erinnerungen")


def verzeichnis_lesen(roh: bytes) -> dict:
    """Prüft das Verzeichnis einer Sicherung: nur Pfade unterhalb der drei Bereiche."""
    v = json.loads(roh)
    if not isinstance(v, dict) or not isinstance(v.get("eintraege"), list):
        raise ValueError("Verzeichnis der Sicherung ist unbrauchbar")
    for e in v["eintraege"]:
        teile = e["p"].split("/") if isinstance(e, dict) and isinstance(e.get("p"), str) else []
        if len(teile) < 2 or teile[0] not in BEREICHE or any(t in ("", ".", "..") for t in teile) or "\0" in e["p"]:
            raise ValueError("Verzeichnis der Sicherung enthält einen ungültigen Pfad")
        if not isinstance(e.get("m"), int) or not all(isinstance(b, str) and SUMME.match(b) for b in e.get("b", ())):
            raise ValueError("Verzeichnis der Sicherung ist unbrauchbar")
    return v


# --------------------------------------------------------------------------- Aufnahme
def _schnappschuss(quelle: Path, ziel: Path):
    """Stimmiger Stand einer laufenden Datenbank, als einzelne Datei ohne WAL."""
    von, nach = sqlite3.connect(f"file:{quelle}?mode=ro", uri=True, timeout=30), sqlite3.connect(ziel)
    try:
        von.backup(nach)
        nach.execute("PRAGMA journal_mode=DELETE")
    finally:
        nach.close()
        von.close()


def _verbrauch(quelle: Path, ziel: Path):
    """Aus dem Protokoll nur die kleinen Tabellen (Verbrauch, Pakete) – der Rest sind Millionen Zeilen Aufrufe."""
    von, nach = sqlite3.connect(f"file:{quelle}?mode=ro", uri=True, timeout=30), sqlite3.connect(ziel)
    try:
        for t in VERBRAUCH_TABELLEN:
            sql = von.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
            if not sql:
                continue
            nach.execute(sql[0])
            cur = von.execute(f"SELECT * FROM {t}")
            nach.executemany(f"INSERT INTO {t} VALUES ({','.join('?' * len(cur.description))})", cur)
        nach.commit()
    finally:
        nach.close()
        von.close()


def erinnerungen_zaehlen(datei: Path) -> int:
    db = sqlite3.connect(f"file:{datei}?mode=ro", uri=True)
    try:
        return db.execute(f"SELECT COUNT(*) FROM memory WHERE {_EIGEN}").fetchone()[0]
    finally:
        db.close()


class Aufnahme:
    """Liest den ganzen Stand als Folge von Blöcken. Verweise (Symlinks) werden nie verfolgt: ``life-space/`` ist für Skripte
    beschreibbar, und ein Verweis auf Zugangsdaten käme sonst bei einer Wiederherstellung als lesbare Datei zurück."""

    def __init__(self, cfg, zwischen: Path):
        self.cfg, self.zwischen = cfg, zwischen
        self.eintraege: list[dict] = []
        self.bytes = 0
        self.uebergangen: list[str] = []
        self._strom: Iterator[tuple[str, bytes]] | None = None

    def vorbereiten(self):
        """Datenbanken in einem stimmigen Stand beiseitelegen."""
        shutil.rmtree(self.zwischen, ignore_errors=True)
        _ordner(self.zwischen)
        for p in sorted(self.cfg.data_dir.glob("*.sqlite")):
            if p.name not in AUSGELASSEN and p.is_file() and not p.is_symlink():
                try:
                    _schnappschuss(p, self.zwischen / p.name)
                except sqlite3.DatabaseError:
                    if p.name == "lifespace.sqlite":
                        raise
                    (self.zwischen / p.name).unlink(missing_ok=True)      # keine lesbare Datenbank: als Datei mitnehmen
        if self.cfg.db_path.is_file():
            _verbrauch(self.cfg.db_path, self.zwischen / VERBRAUCH)

    def versionen_ablegen(self):
        """Das Git-Verzeichnis von life-space/ – unter der Sperre des Aufrufers, damit kein Commit dazwischenkommt."""
        if self.cfg.git_dir.is_dir():
            shutil.copytree(self.cfg.git_dir, self.zwischen / self.cfg.git_dir.name, symlinks=True)

    def _benennbar(self, pfad: str) -> bool:
        try:
            pfad.encode()
        except UnicodeEncodeError:
            self.uebergangen.append(ascii(pfad))
            return False
        return True

    def _baum(self, bereich: str, wurzel: Path, waehlen: Callable[[str], bool], flach: bool = False):
        def fehler(exc: OSError):
            self.uebergangen.append(str(exc.filename))
        for ordner, dirs, dateien, fd in os.fwalk(wurzel, onerror=fehler, follow_symlinks=False):
            rel = os.path.relpath(ordner, wurzel)
            oben = rel == "."
            dirs[:] = [] if flach else sorted(d for d in dirs if d != "__pycache__" and (not oben or waehlen(d)))
            if not oben and self._benennbar(rel):
                self.eintraege.append({"p": f"{bereich}/{rel}", "m": stat.S_IMODE(os.fstat(fd).st_mode), "d": 1})
            for name in sorted(dateien):
                if name.endswith(".pyc") or (oben and not waehlen(name)):
                    continue
                pfad = f"{bereich}/{name if oben else rel + '/' + name}"
                if not self._benennbar(pfad):
                    continue
                try:
                    f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except OSError:
                    self.uebergangen.append(pfad)
                    continue
                with os.fdopen(f, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    if not stat.S_ISREG(st.st_mode):
                        self.uebergangen.append(pfad)
                        continue
                    eintrag = {"p": pfad, "m": stat.S_IMODE(st.st_mode), "b": []}
                    while roh := fh.read(BLOCK):
                        summe = hashlib.sha256(roh).hexdigest()
                        eintrag["b"].append(summe)
                        self.bytes += len(roh)
                        yield summe, roh
                    self.eintraege.append(eintrag)

    def _bloecke(self):
        datenbanken = {p.name for p in self.zwischen.iterdir()}

        def daten(name: str) -> bool:
            return not (name in AUSGELASSEN or name in datenbanken or name == self.cfg.git_dir.name
                        or name.startswith("beschaedigt-") or name.endswith(("-wal", "-shm", "-journal", ".tmp", ".neu")))
        yield from self._baum("daten", self.zwischen, lambda n: True)
        yield from self._baum("daten", self.cfg.data_dir, daten)
        yield from self._baum("life-space", self.cfg.life_space_dir, lambda n: True)
        yield from self._baum("config", self.cfg.config_path.parent,
                              lambda n: not n.endswith((".example.toml", ".tmp")), flach=True)

    def paket(self) -> dict[str, bytes]:
        """Die nächsten Blöcke (leer = fertig)."""
        if self._strom is None:
            self._strom = self._bloecke()
        out, menge = {}, 0
        for summe, roh in self._strom:
            out[summe] = roh
            menge += len(roh)
            if menge >= PAKET_BYTES or len(out) >= PAKET_BLOECKE:
                break
        return out


# --------------------------------------------------------------------------- Prüfung einer zurückgeholten Sicherung
def pruefen(ordner: Path, v: dict) -> list[dict]:
    """Ist der zurückgeholte Stand brauchbar? Jeder Schritt: ``{was, ok, text}``."""
    out = [{"was": "Prüfsummen", "ok": True, "text": f"{v.get('dateien')} Dateien vollständig"}]

    def schritt(was: str, fn: Callable[[], str]):
        try:
            out.append({"was": was, "ok": True, "text": fn()})
        except Exception as exc:  # noqa: BLE001 – jeder Fehler heißt: nicht brauchbar
            out.append({"was": was, "ok": False, "text": str(exc)[:300] or type(exc).__name__})

    def datenbanken() -> str:
        namen = sorted(p for p in (ordner / "daten").glob("*.sqlite"))
        for p in namen:
            db = sqlite3.connect(p)
            try:
                if (erg := db.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                    raise ValueError(f"{p.name}: {erg}")
            finally:
                db.close()
        if not (ordner / "daten" / "lifespace.sqlite").is_file():
            raise ValueError("das Gedächtnis fehlt")
        return f"{len(namen)} Datenbanken unbeschädigt"

    def gedaechtnis() -> str:
        n = erinnerungen_zaehlen(ordner / "daten" / "lifespace.sqlite")
        if n != v.get("erinnerungen"):
            raise ValueError(f"{n} statt {v.get('erinnerungen')} Einträge")
        return f"{n} Einträge vollständig"

    def einstellungen() -> str:
        from .config import load
        datei = ordner / "config" / "controller.toml"
        if not datei.is_file():
            return "nicht vorhanden (Vorlage)"
        load(datei, ordner / "config" / "secrets.toml")
        return "lesbar"

    def versionen() -> str:
        git = ordner / "daten" / "life-space.git"
        if not git.is_dir():
            return "nicht vorhanden"
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
        r = subprocess.run(["git", "--git-dir", str(git), "fsck", "--no-progress", "--no-dangling"], env=env, cwd=ordner,
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise ValueError(r.stderr.strip()[:300] or f"git fsck: {r.returncode}")
        return "unbeschädigt"
    schritt("Datenbanken", datenbanken)
    schritt("Gedächtnis", gedaechtnis)
    schritt("Einstellungen", einstellungen)
    schritt("Versionen der Skripte", versionen)
    return out


def _version(text) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(text or ""))[:3])


# --------------------------------------------------------------------------- Sicherung, Probe, Wiederherstellung
class Sicherung:
    def __init__(self, cfg, anfrage: Callable[[str, str, dict], Awaitable[dict]], *, version: str = "",
                 git_sperre: asyncio.Lock | None = None, ist_pausiert: Callable[[], bool] = lambda: False,
                 jetzt: Callable[[], datetime] = datetime.now, neustart: Callable[[], None] = lambda: None):
        self.cfg, self._anfrage, self.version = cfg, anfrage, version
        self.git_sperre = git_sperre or asyncio.Lock()
        self.ist_pausiert, self.jetzt, self.neustart = ist_pausiert, jetzt, neustart
        self.basis = cfg.data_dir / "sicherung"
        self.lager = Lager(cfg.data_dir / "fremdsicherungen", lambda: self.cfg.sicherung)
        self.laeuft: dict | None = None
        self._aufgabe: asyncio.Task | None = None
        self._naechster_versuch = self._naechste_probe = 0.0
        self._stand: dict | None = None

    # -- Stand ------------------------------------------------------------------
    def stand(self) -> dict:
        if self._stand is None:
            st = _json_lesen(self.basis / "stand.json", {})
            self._stand = st if isinstance(st, dict) else {}
        return self._stand

    def _merken(self, **werte):
        _ordner(self.basis)
        self._stand = {**self.stand(), **werte}
        _json_schreiben(self.basis / "stand.json", self._stand)

    def kurz(self) -> dict:
        st = self.stand()
        return {"aktiv": self.cfg.sicherung.aktiv, "ziel": self.cfg.sicherung.ziel, "letzte": (st.get("letzte") or {}).get("ts"),
                "fehler": st.get("fehler") or "", "laeuft": bool(self.laeuft)}

    def status(self) -> dict:
        st = self.stand()
        seit = time.time() - 30 * 86400
        zeiten = [e["ts"] for e in st.get("verlauf") or [] if e.get("ts", 0) >= seit]
        if zeiten and self.cfg.sicherung.aktiv:
            zeiten.append(time.time())
        luecken = [b - a for a, b in zip(zeiten, zeiten[1:])]
        return {**self.kurz(), "laeuft": self.laeuft, "letzte": st.get("letzte"), "fehler_ts": st.get("fehler_ts"),
                "probe": st.get("probe"), "wiederherstellung": st.get("wiederherstellung"),
                "verlauf": list(reversed(st.get("verlauf") or []))[:30], "groesste_luecke_s": max(luecken) if luecken else None,
                "fremde": self.lager.uebersicht(), "annehmen": self.cfg.sicherung.annehmen}

    # -- Verbindung -------------------------------------------------------------
    async def _frage(self, ziel: str, **daten) -> dict:
        """Eine Anfrage an den Partner; kurze Aussetzer der Verbindung überbrückt sie."""
        for versuch in range(VERSUCHE):
            try:
                return await self._anfrage(ziel, "sicherung", daten)
            except VerbundFehler as exc:
                if exc.status == 404 and "unbekannte Methode" in str(exc):
                    raise VerbundFehler(f"{ziel} kann noch keine Sicherungen annehmen – dort fehlt die neue Version", 404) from exc
                if exc.status != 502 or versuch == VERSUCHE - 1:
                    raise
            await asyncio.sleep(VERSUCH_PAUSE_S * 2 ** versuch)
        raise AssertionError

    async def liste(self, ziel: str = "") -> dict:
        ziel = ziel or self.cfg.sicherung.ziel
        if not ziel:
            raise VerbundFehler("Kein Ziel gewählt")
        return {"ziel": ziel, **await self._frage(ziel, aktion="liste")}

    # -- Ablauf -----------------------------------------------------------------
    def starten(self, was: str, **kw) -> dict:
        """``sichern``, ``proben`` oder ``wiederherstellen`` im Hintergrund; der Fortschritt steht im Status."""
        if self.laeuft:
            raise VerbundFehler(f"Es läuft schon: {self.laeuft['was']}", 409)
        if not (kw.get("ziel") or self.cfg.sicherung.ziel):
            raise VerbundFehler("Kein Ziel gewählt (Konfiguration → System → Sicherung)")
        self.laeuft = {"was": was, "text": "beginnt", "seit": time.time(), "anteil": 0.0}
        self._aufgabe = asyncio.create_task(self._ausfuehren(was, kw), name="sicherung-" + was)
        return {"gestartet": was}

    async def _ausfuehren(self, was: str, kw: dict):
        feld = {"sichern": "fehler", "proben": "probe", "wiederherstellen": "wiederherstellung"}[was]
        try:
            await getattr(self, was)(**kw)
        except Exception as exc:  # noqa: BLE001 – steht danach im Status
            if not isinstance(exc, (VerbundFehler, OSError, ValueError, sqlite3.Error)):
                log.exception("Sicherung: %s", was)
            text = str(exc)[:400] or type(exc).__name__
            log.warning("Sicherung, %s: %s", was, text)
            if was == "sichern":
                self._merken(fehler=text, fehler_ts=time.time())
            else:
                self._merken(**{feld: {"ok": False, "ts": time.time(), "fehler": text}})
        finally:
            self.laeuft = None

    def _fortschritt(self, text: str, anteil: float | None = None):
        """``anteil`` 0…1 für den Balken der Oberfläche; None = unbestimmt (noch keine Größe bekannt)."""
        if self.laeuft:
            self.laeuft["text"] = text
            self.laeuft["anteil"] = None if anteil is None else round(max(0.0, min(1.0, anteil)), 3)

    async def _schicken(self, ziel: str, bloecke: dict[str, bytes]) -> int:
        """Überträgt, was dem Partner fehlt. Rückgabe: gepackte Bytes."""
        fehlen = (await self._frage(ziel, aktion="fehlende", summen=list(bloecke))).get("fehlen") or []
        paket, menge, gesamt = {}, 0, 0
        for summe in [s for s in fehlen if s in bloecke]:
            gepackt = await asyncio.to_thread(zlib.compress, bloecke[summe], 6)
            text = base64.b64encode(gepackt).decode()
            if paket and menge + len(text) > ANFRAGE_MAX:
                await self._frage(ziel, aktion="bloecke", bloecke=paket)
                paket, menge = {}, 0
            paket[summe] = text
            menge += len(text) + 80
            gesamt += len(gepackt)
        if paket:
            await self._frage(ziel, aktion="bloecke", bloecke=paket)
        return gesamt

    async def sichern(self) -> dict:
        ziel, beginn = self.cfg.sicherung.ziel, time.time()
        _ordner(self.basis)
        stand = await self._frage(ziel, aktion="beginn", behalten_tage=self.cfg.sicherung.behalten_tage)
        zwischen = self.basis / "aufnahme"
        a = Aufnahme(self.cfg, zwischen)
        # Größe der vorigen Sicherung als Schätzung für den Balken; ohne sie bleibt er unbestimmt
        erwartet = int((self.stand().get("letzte") or {}).get("bytes") or 0)
        try:
            self._fortschritt("Datenbanken festhalten", 0.01)
            await asyncio.to_thread(a.vorbereiten)
            async with self.git_sperre:
                await asyncio.to_thread(a.versionen_ablegen)
            erinnerungen = await asyncio.to_thread(erinnerungen_zaehlen, zwischen / "lifespace.sqlite")
            self._fortschritt("Dateien lesen", 0.05 if erwartet else None)
            uebertragen = 0
            while bloecke := await asyncio.to_thread(a.paket):
                uebertragen += await self._schicken(ziel, bloecke)
                self._fortschritt(f"{a.bytes / 1e6:.0f} MB gelesen, {uebertragen / 1e6:.1f} MB übertragen",
                                  0.05 + 0.9 * min(0.99, a.bytes / erwartet) if erwartet else None)
        finally:
            await asyncio.to_thread(shutil.rmtree, zwischen, True)
        kennung = datetime.fromtimestamp(beginn).strftime("%Y%m%d-%H%M%S")
        v = {"id": kennung, "ts": beginn, "name": self.cfg.name, "version": self.version, "bytes": a.bytes,
             "dateien": sum(1 for e in a.eintraege if not e.get("d")), "erinnerungen": erinnerungen, "eintraege": a.eintraege}
        roh = json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode()
        teile = [roh[i:i + BLOCK] for i in range(0, len(roh), BLOCK)]
        summen = [hashlib.sha256(t).hexdigest() for t in teile]
        self._fortschritt("Verzeichnis übertragen", 0.96)
        uebertragen += await self._schicken(ziel, dict(zip(summen, teile)))
        await self._frage(ziel, aktion="abschluss", id=kennung, verzeichnis=summen)
        erg = {**{k: v[k] for k in KOPF}, "ziel": ziel, "uebertragen": uebertragen, "dauer_s": round(time.time() - beginn, 1),
               "uebergangen": a.uebergangen[:20], "uebergangen_anzahl": len(a.uebergangen),
               "vorhanden": len(stand.get("sicherungen") or []) + 1}
        verlauf = [*(self.stand().get("verlauf") or []), {k: erg[k] for k in ("id", "ts", "ziel", "bytes", "uebertragen", "dauer_s",
                                                                              "erinnerungen")}][-VERLAUF_MAX:]
        self._merken(letzte=erg, verlauf=verlauf, fehler="", fehler_ts=None)
        log.info("Sicherung %s bei %s: %d Dateien, %.1f MB, übertragen %.1f MB", kennung, ziel, erg["dateien"], a.bytes / 1e6,
                 uebertragen / 1e6)
        return erg

    async def _zurueckholen(self, ziel: str, kennung: str, ordner: Path) -> dict:
        """Holt eine Sicherung nach ``ordner`` (daten/, life-space/, config/) und prüft dabei jeden Block."""
        if not kennung:
            alle = (await self._frage(ziel, aktion="liste")).get("sicherungen") or []
            if not alle:
                raise VerbundFehler(f"Bei {ziel} liegt keine Sicherung von {self.cfg.name}", 404)
            kennung = str(alle[0]["id"])
        if not ID_MUSTER.match(kennung):
            raise VerbundFehler("ungültige Kennung")
        kopf = (await self._frage(ziel, aktion="holen", id=kennung)).get("sicherung") or {}
        lager = _ordner(self.basis / "bloecke")
        geholt, zaehler = 0, {"fertig": 0, "gesamt": 0}

        async def holen(summen: list[str]):
            nonlocal geholt
            offen = [s for s in dict.fromkeys(summen) if not (lager / s).is_file()]
            zaehler["gesamt"] += len(offen)
            while offen:
                antwort = (await self._frage(ziel, aktion="holen", summen=offen[:500])).get("bloecke") or {}
                if not any(s in antwort for s in offen[:500]):
                    raise VerbundFehler(f"{ziel} liefert die Blöcke nicht")

                def ablegen():
                    n = 0
                    for s in offen[:500]:
                        if s in antwort:
                            gepackt = base64.b64decode(antwort[s])
                            _entpacken(gepackt, s)
                            (lager / s).write_bytes(gepackt)
                            n += len(gepackt)
                    return n
                geholt += await asyncio.to_thread(ablegen)
                zaehler["fertig"] += sum(1 for s in offen if s in antwort)
                offen = [s for s in offen if s not in antwort]
                # Das Verzeichnis (erste Runde) ist klein – der Balken zählt erst die Blöcke der Dateien
                self._fortschritt(f"{geholt / 1e6:.1f} MB zurückgeholt",
                                  0.8 * zaehler["fertig"] / zaehler["gesamt"] if dateien else 0.02)
        dateien = False
        summen = _summen(kopf.get("verzeichnis"), VERZEICHNIS_MAX // BLOCK)
        await holen(summen)
        v = verzeichnis_lesen(b"".join(_entpacken((lager / s).read_bytes(), s) for s in summen))
        if shutil.disk_usage(self.basis).free < 2 * int(v.get("bytes") or 0) + 500 * 1024 ** 2:
            raise VerbundFehler("Zu wenig freier Platz, um die Sicherung zurückzuholen", 507)
        dateien, zaehler["fertig"], zaehler["gesamt"] = True, 0, 0
        await holen([b for e in v["eintraege"] for b in e.get("b", ())])
        self._fortschritt("wird zusammengesetzt", 0.82)
        await asyncio.to_thread(self._zusammensetzen, v, lager, ordner)
        return v

    @staticmethod
    def _zusammensetzen(v: dict, lager: Path, ordner: Path):
        shutil.rmtree(ordner, ignore_errors=True)
        _ordner(ordner)
        for b in BEREICHE:
            _ordner(ordner / b)
        for e in v["eintraege"]:
            ziel = ordner / e["p"]
            if e.get("d"):
                ziel.mkdir(parents=True, exist_ok=True)
                continue
            ziel.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(ziel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as fh:
                for s in e["b"]:
                    fh.write(_entpacken((lager / s).read_bytes(), s))
            os.chmod(ziel, (e["m"] & 0o777) | 0o600)
        for e in v["eintraege"]:
            if e.get("d"):
                os.chmod(ordner / e["p"], (e["m"] & 0o2777) | 0o700)

    def _aufraeumen(self, *namen: str):
        for n in namen:
            shutil.rmtree(self.basis / n, ignore_errors=True)

    async def proben(self, ziel: str = "", id: str = "") -> dict:
        """Ganze Sicherung zurückholen und prüfen – am laufenden System ändert sich nichts."""
        ziel, beginn = ziel or self.cfg.sicherung.ziel, time.time()
        try:
            v = await self._zurueckholen(ziel, id, self.basis / "probe")
            self._fortschritt("wird geprüft", 0.9)
            schritte = await asyncio.to_thread(pruefen, self.basis / "probe", v)
        finally:
            await asyncio.to_thread(self._aufraeumen, "probe", "bloecke")
        schlecht = [s for s in schritte if not s["ok"]]
        erg = {"ok": not schlecht, "ts": time.time(), "id": v["id"], "ziel": ziel, "dauer_s": round(time.time() - beginn, 1),
               "erinnerungen": v.get("erinnerungen"), "schritte": schritte,
               "fehler": "; ".join(f"{s['was']}: {s['text']}" for s in schlecht)}
        self._merken(probe=erg)
        log.info("Probe der Sicherung %s: %s", v["id"], "bestanden" if erg["ok"] else erg["fehler"])
        return erg

    async def wiederherstellen(self, ziel: str = "", id: str = "", konfiguration: bool = True) -> dict:
        """Zurückholen, prüfen, Neustart. Ersetzt wird erst dort (``anwenden``)."""
        ziel, beginn = ziel or self.cfg.sicherung.ziel, time.time()
        if self.cfg.netzlaufwerk.aktiv and not os.path.ismount(self.cfg.life_space_dir):
            raise VerbundFehler("Das Netzlaufwerk für life-space/ ist nicht eingehängt")
        try:
            v = await self._zurueckholen(ziel, id, self.basis / "neu")
            if _version(v.get("version")) > _version(self.version):
                raise VerbundFehler(f"Die Sicherung stammt von Version {v.get('version')}, hier läuft {self.version} – erst aktualisieren")
            self._fortschritt("wird geprüft", 0.9)
            schlecht = [s for s in await asyncio.to_thread(pruefen, self.basis / "neu", v) if not s["ok"]]
            if schlecht:
                raise VerbundFehler("Sicherung unbrauchbar – " + "; ".join(f"{s['was']}: {s['text']}" for s in schlecht))
        except BaseException:
            await asyncio.to_thread(self._aufraeumen, "neu", "bloecke")
            raise
        await asyncio.to_thread(self._aufraeumen, "bloecke")
        auftrag = {"id": v["id"], "ziel": ziel, "ts": beginn, "konfiguration": bool(konfiguration),
                   "erinnerungen": v.get("erinnerungen"), "sicherung_ts": v.get("ts"), "vorher": time.strftime("vorher-%Y%m%d-%H%M%S")}
        _json_schreiben(self.basis / "auftrag.json", auftrag)
        self._fortschritt("Neustart", 1.0)
        log.warning("Sicherung %s ist geprüft – Neustart zum Wiederherstellen", v["id"])
        self.neustart()
        return auftrag

    # -- Zeitplan ---------------------------------------------------------------
    def faellig(self) -> bool:
        """Seit dem letzten geplanten Zeitpunkt noch nicht gesichert (war der Partner aus, wird nachgeholt)."""
        jetzt = self.jetzt()
        stunde, minute = map(int, self.cfg.sicherung.uhrzeit.split(":"))
        termin = jetzt.replace(hour=stunde, minute=minute, second=0, microsecond=0)
        if termin > jetzt:
            termin -= timedelta(days=1)
        letzte = self.stand().get("letzte") or {}
        return letzte.get("ziel", "").lower() != self.cfg.sicherung.ziel.lower() or float(letzte.get("ts") or 0) < termin.timestamp()

    def probe_faellig(self) -> bool:
        st = self.stand()
        probe = st.get("probe") or {}
        return bool(st.get("letzte")) and (not probe.get("ok") or time.time() - probe.get("ts", 0) > self.cfg.sicherung.probe_tage * 86400)

    def einmal(self) -> str:
        """Startet, was fällig ist; Rückgabe: was."""
        c, jetzt = self.cfg.sicherung, time.time()
        if self.laeuft or self.ist_pausiert() or not c.aktiv or not c.ziel:
            return ""
        if self.faellig() and jetzt >= self._naechster_versuch:
            self._naechster_versuch = jetzt + FEHLER_PAUSE_S
            self.starten("sichern")
            return "sichern"
        if self.probe_faellig() and jetzt >= self._naechste_probe and not self.stand().get("fehler"):
            self._naechste_probe = jetzt + PROBE_PAUSE_S
            self.starten("proben")
            return "proben"
        return ""

    async def schleife(self):
        await asyncio.to_thread(self._alte_entfernen)
        await asyncio.sleep(120)                   # erst soll das System nach einem Start zur Ruhe kommen
        while True:
            try:
                self.einmal()
            except Exception:  # noqa: BLE001 – darf nie enden
                log.exception("Sicherung")
            await asyncio.sleep(PRUEF_ABSTAND_S)

    def _alte_entfernen(self):
        self._aufraeumen("aufnahme", "probe", "bloecke", *([] if (self.basis / "auftrag.json").exists() else ["neu"]))
        for p in self.basis.glob("vorher-*"):
            if time.time() - p.stat().st_mtime > VORHER_TAGE * 86400:
                shutil.rmtree(p, ignore_errors=True)

    async def aclose(self):
        if self._aufgabe and not self._aufgabe.done():
            self._aufgabe.cancel()
            await asyncio.gather(self._aufgabe, return_exceptions=True)


# --------------------------------------------------------------------------- Anwenden beim Start (vor allem anderen)
def _leeren(ordner: Path):
    for p in list(ordner.iterdir()) if ordner.is_dir() else []:
        _entfernen(p)


def _entfernen(p: Path):
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink(missing_ok=True)


def _kopieren(von: Path, nach: Path):
    """Inhalt von ``von`` nach ``nach`` (bleibt bestehen: im Container sind es eigene Einhängepunkte)."""
    nach.mkdir(parents=True, exist_ok=True)
    for p in von.iterdir():
        if p.is_dir() and not p.is_symlink():
            shutil.copytree(p, nach / p.name, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copy2(p, nach / p.name, follow_symlinks=False)


def _betroffen(name: str, konfiguration: bool) -> bool:
    return not (name in AUSGELASSEN or name.startswith("controller.sqlite") or (name == ZUGANG and not konfiguration))


def _ersetzen(cfg, neu: Path, alt: Path, konfiguration: bool):
    """Wiederholbar: ``neu`` bleibt unverändert, bis alles ersetzt ist."""
    for p in list(cfg.data_dir.iterdir()):
        if _betroffen(p.name, konfiguration):
            if os.path.lexists(alt / "daten" / p.name):
                _entfernen(p)                       # ein früherer Anlauf war schon so weit
            else:
                os.rename(p, alt / "daten" / p.name)
    for p in (neu / "daten").iterdir():
        if p.name != VERBRAUCH and _betroffen(p.name, konfiguration):
            (shutil.copytree if p.is_dir() else shutil.copy2)(p, cfg.data_dir / p.name)
    _leeren(cfg.life_space_dir)
    _kopieren(neu / "life-space", cfg.life_space_dir)
    if konfiguration:
        for p in (neu / "config").iterdir():
            tmp = cfg.config_path.parent / f".{p.name}.tmp"           # Name steht in .gitignore
            shutil.copy2(p, tmp)
            os.replace(tmp, cfg.config_path.parent / p.name)
    if (neu / "daten" / VERBRAUCH).is_file():
        _verbrauch_ergaenzen(neu / "daten" / VERBRAUCH, cfg.db_path)
    db = sqlite3.connect(cfg.data_dir / "lifespace.sqlite")
    try:
        # Neue Kennung der Änderungsliste: Die Partner kennen schon Neueres und holen dann alles frisch (store.feed_kennung)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='verbund_zeiger'").fetchone():
            db.execute("DELETE FROM verbund_zeiger WHERE partner=''")
            db.commit()
    finally:
        db.close()


def _verbrauch_ergaenzen(quelle: Path, ziel: Path):
    """Verbrauchszeilen aus der Sicherung, die älter sind als die hier vorhandenen."""
    von, nach = sqlite3.connect(f"file:{quelle}?mode=ro", uri=True), sqlite3.connect(ziel)
    try:
        for t in VERBRAUCH_TABELLEN:
            sql = von.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
            if not sql:
                continue
            if not nach.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
                nach.execute(sql[0])
            spalten = [r[1] for r in von.execute(f"PRAGMA table_info({t})") if r[1] != "id"]
            if not set(spalten) <= {r[1] for r in nach.execute(f"PRAGMA table_info({t})")}:
                continue
            erste = nach.execute(f"SELECT MIN(ts) FROM {t}").fetchone()[0]
            zeilen = von.execute(f"SELECT {','.join(spalten)} FROM {t} WHERE ? IS NULL OR ts < ?", (erste, erste))
            nach.executemany(f"INSERT INTO {t} ({','.join(spalten)}) VALUES ({','.join('?' * len(spalten))})", zeilen)
        nach.commit()
    finally:
        nach.close()
        von.close()


def anwenden(cfg) -> bool:
    """Beim Start, bevor eine Datenbank offen ist: eine geprüfte Sicherung einsetzen. True = Einstellungen neu laden."""
    basis = cfg.data_dir / "sicherung"
    auftrag = _json_lesen(basis / "auftrag.json")
    if not isinstance(auftrag, dict):
        return False
    neu, alt, konfiguration = basis / "neu", basis / Path(str(auftrag.get("vorher"))).name, auftrag.get("konfiguration") is not False
    log.warning("Sicherung %s wird eingesetzt", auftrag.get("id"))
    fehler = ""
    try:
        if cfg.netzlaufwerk.aktiv and not os.path.ismount(cfg.life_space_dir):
            raise OSError("das Netzlaufwerk für life-space/ ist nicht eingehängt")
        if not (neu / "daten" / "lifespace.sqlite").is_file():
            raise OSError("die zurückgeholten Dateien fehlen")
        if not auftrag.get("gesichert"):
            shutil.rmtree(alt, ignore_errors=True)
            for b in BEREICHE:
                _ordner(alt / b)
            if cfg.life_space_dir.is_dir():
                _kopieren(cfg.life_space_dir, alt / "life-space")
            for p in cfg.config_path.parent.iterdir():
                if p.is_file() and not p.is_symlink():
                    shutil.copy2(p, alt / "config" / p.name)
            auftrag["gesichert"] = True
            _json_schreiben(basis / "auftrag.json", auftrag)
        _ersetzen(cfg, neu, alt, konfiguration)
    except Exception as exc:  # noqa: BLE001 – der bisherige Stand muss wieder her, egal woran es lag
        fehler = str(exc)[:300] or type(exc).__name__
        log.exception("Wiederherstellung misslungen – der bisherige Stand kommt zurück")
        if auftrag.get("gesichert"):
            try:
                _zurueck(cfg, alt, konfiguration)
            except Exception as exc2:  # noqa: BLE001
                log.exception("Auch das Zurückholen des bisherigen Stands misslang")
                fehler += f" – bisheriger Stand nicht vollständig zurückgeholt ({exc2}), er liegt in {alt}"
    erg = {"ok": not fehler, "ts": time.time(), "id": auftrag.get("id"), "ziel": auftrag.get("ziel"), "fehler": fehler,
           "dauer_s": round(time.time() - float(auftrag.get("ts") or time.time()), 1), "erinnerungen": auftrag.get("erinnerungen"),
           "sicherung_ts": auftrag.get("sicherung_ts"), "vorher": alt.name}
    stand = _json_lesen(basis / "stand.json", {})
    _json_schreiben(basis / "stand.json", {**(stand if isinstance(stand, dict) else {}), "wiederherstellung": erg})
    (basis / "auftrag.json").unlink(missing_ok=True)
    shutil.rmtree(neu, ignore_errors=True)
    return True


def _zurueck(cfg, alt: Path, konfiguration: bool):
    for p in list((alt / "daten").iterdir()):
        ziel = cfg.data_dir / p.name
        if os.path.lexists(ziel):
            _entfernen(ziel)
        os.rename(p, ziel)
    try:
        _leeren(cfg.life_space_dir)
    except OSError:
        log.exception("life-space/ ließ sich nicht leeren – der bisherige Stand wird darübergelegt")
    _kopieren(alt / "life-space", cfg.life_space_dir)
    if konfiguration:
        for p in (alt / "config").iterdir():
            shutil.copy2(p, cfg.config_path.parent / p.name)
