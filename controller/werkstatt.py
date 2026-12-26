"""Werkstatt: Wegwerf-Sandbox, in der der Geist Code schreibt, ausführt und berichtigt, bevor irgendetwas übernommen wird.

Ein Skript öffnet eine Werkstatt (``werkstatt.oeffnen``), führt darin nacheinander Shell-Befehle aus und holt sich am Ende
die Dateien ab. Die Schleife „Modell → Befehl → Ausgabe → Modell“ steht im SDK (``lifespace.programmierer``).

- Die Befehle laufen in derselben bubblewrap-Sandbox wie jedes Skript, sehen von ``life-space/`` aber nur den eigenen
  Arbeitsordner – ein misslungener Befehl kann weder andere Skripte noch das eigene beschädigen.
- Nach außen ist alles Trockenlauf: Gedächtnis schreiben, Ereignisse, Sprechen, Skripte starten usw. werden nur
  aufgeschrieben und mit der Ausgabe gemeldet. Lesen, LLM, Internet (nur GET) und Pakete sind echt.
- Übernommen wird nichts von hier aus. Das bleibt Sache der Selbstoptimierung (``self.propose_change``) bzw. von
  ``process.spawn`` mit ihren eigenen Prüfungen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from lifespace import protocol

from .events import EventError, dialog_pruefen
from .ipc import RpcError
from .manifest import Manifest, ManifestError, load as manifest_laden
from .sandbox import SandboxError

log = logging.getLogger(__name__)

KENNUNG = "@werkstatt:"
OFFEN_MAX = 4                        # gleichzeitig im ganzen System
OFFEN_JE_SKRIPT = 2
LEBENSDAUER_S = 80 * 60               # muss länger sein als die längste Wartezeit in der Schlange (llm.WARTEN_S)
BEFEHLE_MAX = 120
BEFEHL_S, BEFEHL_MAX_S = 60, 180
ANFANG, ENDE = 4000, 4000            # so viele Zeichen einer Ausgabe bleiben (wie beim Vorbild: Kopf und Ende)
DATEI_MAX, DATEIEN_MAX = 256 * 1024, 40
PROTOKOLL_MAX = 20
WERKSTATT_RANG = 1.5                 # so viel weiter vorn steht ein laufender Programmierauftrag in der Schlange vor dem LLM
LIMITS = {"ram_mb": 1024, "cpu_s": BEFEHL_MAX_S, "dateigroesse_mb": 50}

# In der Werkstatt echt: Lesen, Denken, Nachschlagen, Pakete. Gedächtnis und der Rest: siehe ``_trocken``.
ECHT = frozenset({"ping", "whoami", "llm.chat", "llm.abbrechen", "llm.verbrauch", "packages.install", "packages.list",
                  "memory.search", "events.subscribe", "events.unsubscribe", "process.list", "geist.grenzen",
                  "web.search", "geist.aufgaben", "verbund.status", "verbund.gemeinsam"})
# Wirkt nach außen: nur aufschreiben, mit einer unauffälligen Antwort
TROCKEN = {"events.publish": {"zugestellt": 0}, "lautsprecher.sagen": {"gesprochen": True, "dauer_s": 0.0},
           "lautsprecher.abspielen": {"dauer_s": 0.0}, "lautsprecher.ausgesprochen": {}, "dialog.teil": {},
           "process.start": {"name": ""}, "process.spawn": {"name": "", "manifest": {}, "gestartet": False},
           "leinwand.erstellen": {"id": 0}, "leinwand.senden": {"nr": 0}, "geist.vorgabe_melden": {"neu": False}, "geist.aufgabe_ordnen": {}}


class WerkstattFehler(Exception):
    pass


@dataclass
class Raum:
    id: str
    skript: str
    ordner: Path                     # wird als /life-space eingehängt
    conn: object = None
    seit: float = field(default_factory=time.time)
    befehle: int = 0
    gedaechtnis: dict = field(default_factory=dict)      # (Bereich, Schlüssel) -> (vorhanden, Wert)
    protokoll: list[str] = field(default_factory=list)
    sperre: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def arbeit(self) -> Path:
        return self.ordner / self.skript


def kuerzen(text: str) -> str:
    if len(text) <= ANFANG + ENDE:
        return text
    return (f"{text[:ANFANG]}\n[… {len(text) - ANFANG - ENDE} Zeichen ausgelassen – mit head, tail oder grep gezielt "
            f"nachsehen …]\n{text[-ENDE:]}")


class Werkstatt:
    def __init__(self, sandbox, data_dir: Path, lesen_echt):
        self.sandbox = sandbox
        self.lesen_echt = lesen_echt         # memory.get ohne Trockenlauf
        self.wurzel = data_dir / "proben"
        self.raeume: dict[str, Raum] = {}

    # -- Dateien --------------------------------------------------------------
    def _pfad(self, raum: Raum, rel: str) -> Path:
        """Pfad im Arbeitsordner. Der Controller liest und schreibt mit seinen eigenen Rechten – ein Verweis, den ein Befehl
        in der Werkstatt gelegt hat, darf ihn nirgendwohin führen."""
        from .optimizer import OptimizerError, _safe_rel
        try:
            p = raum.arbeit / _safe_rel(str(rel))
        except OptimizerError as exc:
            raise WerkstattFehler(str(exc)) from exc
        wurzel = os.path.realpath(raum.arbeit)
        eltern = os.path.realpath(p.parent)
        if (eltern != wurzel and not eltern.startswith(wurzel + os.sep)) or raum.arbeit.is_symlink():
            raise WerkstattFehler(f"{rel} liegt außerhalb der Werkstatt")
        return p

    def _schreiben(self, raum: Raum, dateien):
        if not isinstance(dateien, dict) or len(dateien) > DATEIEN_MAX:
            raise WerkstattFehler(f"dateien muss ein Objekt {{pfad: text}} mit höchstens {DATEIEN_MAX} Einträgen sein")
        for rel, inhalt in dateien.items():
            if not isinstance(inhalt, str) or len(inhalt) > DATEI_MAX:
                raise WerkstattFehler(f"{rel}: nur Text bis {DATEI_MAX // 1024} KiB")
            p = self._pfad(raum, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p = self._pfad(raum, rel)                       # nach dem Anlegen noch einmal: jetzt gibt es den Ordner
            if p.is_symlink() or p.exists():
                p.unlink()                                  # gehört evtl. dem Skript-Benutzer: ersetzen statt überschreiben
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o664)
            with os.fdopen(fd, "w") as fh:
                fh.write(inhalt)

    def _finden(self, raum: Raum, muster: str) -> list[str]:
        """Dateien im Arbeitsordner, deren Pfad auf ``muster`` passt (Verweise werden nicht verfolgt)."""
        out = []
        for ordner, unter, namen in os.walk(raum.arbeit, followlinks=False):
            unter[:] = [u for u in unter if u != "__pycache__" and not u.startswith(".")]
            for n in namen:
                rel = (Path(ordner) / n).relative_to(raum.arbeit)
                if rel.match(muster) and len(rel.parts) == len(Path(muster).parts):
                    out.append(str(rel))
        return sorted(out)

    # -- Raum -----------------------------------------------------------------
    def _raum(self, skript: str, kennung) -> Raum:
        raum = self.raeume.get(str(kennung or ""))
        if raum is None or raum.skript != skript:
            raise WerkstattFehler("Diese Werkstatt gibt es nicht (mehr)")
        return raum

    async def oeffnen(self, skript: str, dateien: dict | None = None, conn=None) -> dict:
        if not skript or "@" in skript:
            raise WerkstattFehler("Eine Werkstatt öffnet nur ein laufendes Skript, nicht die Werkstatt selbst")
        await self.aufraeumen()
        if sum(r.skript == skript for r in self.raeume.values()) >= OFFEN_JE_SKRIPT or len(self.raeume) >= OFFEN_MAX:
            raise WerkstattFehler("Alle Werkstätten sind belegt – später noch einmal")
        kennung = uuid.uuid4().hex[:12]
        raum = Raum(kennung, skript, self.wurzel / f"werkstatt-{kennung}", conn)
        self.wurzel.mkdir(parents=True, exist_ok=True)
        raum.arbeit.mkdir(parents=True)
        self.raeume[kennung] = raum
        try:
            self._schreiben(raum, dateien or {})
        except WerkstattFehler:
            await self._entfernen(raum)
            raise
        return {"id": kennung}

    async def ausfuehren(self, skript: str, kennung, befehl: str, zeit_s=None, dateien: dict | None = None) -> dict:
        """Ein Befehl in einer frischen Shell (``cd`` und Variablen gelten nur für ihn); Prozesse enden mit ihm.
        ``dateien`` werden vorher geschrieben – damit stellt der Aufrufer Prüfdateien wieder her."""
        raum = self._raum(skript, kennung)
        befehl = str(befehl or "")
        if not befehl.strip() or len(befehl) > 200_000:
            raise WerkstattFehler("Leerer oder zu langer Befehl")
        try:
            zeit = min(max(float(zeit_s or BEFEHL_S), 1.0), BEFEHL_MAX_S)
        except (TypeError, ValueError) as exc:
            raise WerkstattFehler("zeit_s muss eine Zahl sein") from exc
        async with raum.sperre:
            if raum.befehle >= BEFEHLE_MAX or time.time() - raum.seit > LEBENSDAUER_S:
                raise WerkstattFehler("Diese Werkstatt ist verbraucht")
            raum.befehle += 1
            if dateien:
                self._schreiben(raum, dateien)
            raum.protokoll.clear()
            start = time.monotonic()
            try:
                rc, ausgabe = await self.sandbox.run_probe(
                    skript, raum.ordner, "main.sh", zeit, Manifest(name=skript, einstiegspunkt="main.sh", limits=LIMITS),
                    befehl=befehl, kennung=f"{skript}{KENNUNG}{raum.id}")
            except SandboxError as exc:
                raise WerkstattFehler(str(exc)) from exc
            return {"ausgabe": kuerzen(ausgabe), "exit": rc, "zeit_abgelaufen": rc is None,
                    "dauer_s": round(time.monotonic() - start, 1), "trockenlauf": list(raum.protokoll)}

    async def lesen(self, skript: str, kennung, muster) -> dict:
        raum = self._raum(skript, kennung)
        if not isinstance(muster, list) or not all(isinstance(m, str) and m for m in muster):
            raise WerkstattFehler("muster muss eine Liste von Pfaden sein (* erlaubt)")
        out: dict[str, str] = {}
        async with raum.sperre:
            for m in muster:
                for rel in self._finden(raum, m):
                    if len(out) >= DATEIEN_MAX:
                        break
                    p = self._pfad(raum, rel)
                    try:
                        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except OSError:
                        continue
                    with os.fdopen(fd, "rb") as fh:
                        roh = fh.read(DATEI_MAX + 1) if os.path.isfile(p) else b""
                    if len(roh) > DATEI_MAX:
                        raise WerkstattFehler(f"{rel} ist größer als {DATEI_MAX // 1024} KiB")
                    out[rel] = roh.decode(errors="replace")
        return out

    async def manifest(self, skript: str, kennung) -> dict:
        """skript.yaml mit denselben Regeln prüfen, die beim Start gelten (an einer Kopie, siehe ``_pfad``)."""
        dateien = await self.lesen(skript, kennung, ["skript.yaml", "*.py", "*.sh"])
        with tempfile.TemporaryDirectory(prefix="werkstatt-") as tmp:
            ordner = Path(tmp) / "skript"
            ordner.mkdir()
            for rel, inhalt in dateien.items():
                (ordner / rel).write_text(inhalt)
            try:
                return manifest_laden(ordner).as_dict()
            except ManifestError as exc:
                return {"fehler": str(exc)}

    async def schliessen(self, skript: str, kennung) -> dict:
        await self._entfernen(self._raum(skript, kennung))
        return {"geschlossen": True}

    async def _entfernen(self, raum: Raum):
        self.raeume.pop(raum.id, None)
        async with raum.sperre:                     # ein laufender Befehl endet erst
            if raum.ordner.exists():
                try:                                # was dem Skript-Benutzer gehört, räumt er selbst weg
                    await self.sandbox.run_probe(
                        raum.skript, raum.ordner, "main.sh", 30,
                        Manifest(name=raum.skript, einstiegspunkt="main.sh", limits=LIMITS),
                        befehl="chmod -R u+rwX . 2>/dev/null; find . -mindepth 1 -delete",
                        kennung=f"{raum.skript}{KENNUNG}{raum.id}")
                except (SandboxError, OSError) as exc:
                    log.warning("Werkstatt %s aufräumen: %s", raum.id, exc)
                shutil.rmtree(raum.ordner, ignore_errors=True)

    async def aufraeumen(self):
        """Abgelaufene und verwaiste Werkstätten (Skript beendet, Controller neu gestartet) entfernen."""
        jetzt = time.time()
        for raum in list(self.raeume.values()):
            if jetzt - raum.seit > LEBENSDAUER_S or getattr(raum.conn, "closed", False):
                await self._entfernen(raum)
        for p in self.wurzel.glob("werkstatt-*") if self.wurzel.is_dir() else ():
            try:
                if p.name.split("-", 1)[1] not in self.raeume and jetzt - p.stat().st_mtime > LEBENSDAUER_S:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass

    def rang_zuschlag(self, skript: str | None) -> float:
        """Wer gerade programmiert, hält eine Werkstatt offen und kommt in der Schlange vor dem LLM etwas früher dran. (Bis 0.11.81
        durften die anderen solange nur die halben Limits nutzen: Bei Daueraufträgen standen Ziele des Menschen still.)"""
        jetzt, name = time.time(), str(skript or "").split("@")[0]
        return WERKSTATT_RANG if any(r.skript == name and jetzt - r.seit < LEBENSDAUER_S for r in self.raeume.values()) else 0.0

    def gewartet(self, skript: str, sekunden: float):
        """Warten auf das LLM-Kontingent zählt nicht zur Lebensdauer einer Werkstatt."""
        if sekunden > 0:
            for r in self.raeume.values():
                if r.skript == skript:
                    r.seit = min(time.time(), r.seit + sekunden)

    # -- Trockenlauf ----------------------------------------------------------
    def raum_von(self, skript: str | None) -> Raum | None:
        return self.raeume.get(skript.split(KENNUNG, 1)[1]) if skript and KENNUNG in skript else None

    def huelle(self, methoden: dict) -> dict:
        """Skript-Methoden so verpacken, dass Aufrufe aus einer Werkstatt nach außen nichts bewirken."""
        def verpackt(name, f):
            async def aufruf(ctx, params):
                if not (ctx.script and KENNUNG in ctx.script):
                    return await f(ctx, params)
                return await self._trocken(name, f, ctx, params)
            return aufruf
        return {name: verpackt(name, f) for name, f in methoden.items()}

    async def _trocken(self, name: str, f, ctx, params):
        raum = self.raum_von(ctx.script)
        if raum is None:
            raise RpcError(protocol.CONTROLLER_ERROR, "Diese Werkstatt ist geschlossen")
        if name in ECHT or (name == "web.fetch" and str(params.get("method") or "GET").upper() == "GET"):
            return await f(ctx, params)
        if name.startswith("memory."):
            return await self._gedaechtnis(raum, name, f, ctx, params)
        if name == "events.publish":             # schon beim Ausprobieren merken, was nachher abgelehnt würde
            try:
                dialog_pruefen(ctx.script, params.get("topic"))
            except EventError as exc:
                raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
        if name in TROCKEN:
            if len(raum.protokoll) < PROTOKOLL_MAX:
                raum.protokoll.append(f"{name} {json.dumps(params, ensure_ascii=False, default=str)[:300]}")
            return dict(TROCKEN[name])
        raise RpcError(protocol.CONTROLLER_ERROR, f"{name} gibt es in der Werkstatt nicht (nur Trockenlauf)")

    async def _gedaechtnis(self, raum: Raum, name: str, f, ctx, params):
        """Geschriebenes gilt nur in dieser Werkstatt; gelesen wird darunter das echte Gedächtnis."""
        bereich, key, neu = bool(params.get("geteilt")), str(params.get("key") or ""), raum.gedaechtnis
        if name == "memory.eintraege":
            prefix, letzte = str(params.get("prefix") or ""), params.get("letzte")
            alle = dict(await f(ctx, {**params, "letzte": None}))
            for (b, k), (da, w) in neu.items():
                if b == bereich and k.startswith(prefix):
                    alle[k] = w
                    if not da:
                        alle.pop(k)
            geordnet = sorted(alle.items())
            return geordnet if letzte is None else geordnet[max(0, len(geordnet) - max(0, int(letzte))):]
        if name == "memory.keys":
            prefix = str(params.get("prefix") or "")
            alle = set(await f(ctx, params))
            for (b, k), (da, _) in neu.items():
                if b == bereich and k.startswith(prefix):
                    alle.add(k) if da else alle.discard(k)
            return sorted(alle)

        async def wert(standard=None):
            if (bereich, key) in neu:
                da, w = neu[bereich, key]
                return w if da else standard
            return await self.lesen_echt(ctx, {"key": key, "default": standard, "geteilt": bereich})

        if name == "memory.get":
            return await wert(params.get("default"))
        if len(raum.protokoll) < PROTOKOLL_MAX:
            raum.protokoll.append(f"{name} {json.dumps(params, ensure_ascii=False, default=str)[:300]}")
        if name == "memory.set":
            neu[bereich, key] = (True, params.get("value"))
            return {"ok": True}
        if name == "memory.delete":
            da = await wert(None) is not None
            neu[bereich, key] = (False, None)
            return {"geloescht": da}
        if name == "memory.erhoehen":
            alt = await wert(0)
            try:
                summe = int(alt or 0) + int(params.get("n", 1))
                if params.get("maximum") is not None and summe > int(params["maximum"]):
                    return {"wert": None}
            except (TypeError, ValueError) as exc:
                raise RpcError(protocol.INVALID_PARAMS, "n und maximum müssen ganze Zahlen sein") from exc
            neu[bereich, key] = (True, summe)
            return {"wert": summe}
        raise RpcError(protocol.CONTROLLER_ERROR, f"{name} gibt es in der Werkstatt nicht")
