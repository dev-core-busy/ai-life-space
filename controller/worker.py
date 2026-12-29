"""Hilfsprozess für rechenintensive Bibliotheken (Bildanalyse, lokale Spracherkennung).

Läuft getrennt vom Controller (``python -m controller.<modul>``): ein Absturz oder Speicherfehler der
Bibliothek trifft nie den Controller, und ohne Nutzung wird der Prozess beendet (Speicher frei).
Protokoll: je Zeile ein JSON-Objekt, Anfrage → genau eine Antwort ``{"ok": …}`` oder ``{"fehler": …}``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import weakref

from . import ROOT

log = logging.getLogger(__name__)


class WorkerFehler(Exception):
    pass


ALLE: weakref.WeakSet = weakref.WeakSet()      # für die CPU-Anzeige: Welche Hilfsprozesse gibt es?


def laufende() -> dict[int, str]:
    """PID → Name der laufenden Hilfsprozesse (Innensicht, Spracherkennung, Bildanalyse …)."""
    return {w._proc.pid: w.name for w in list(ALLE) if w.laeuft}


class Worker:
    def __init__(self, modul: str, args: list[str], *, leerlauf_s: float = 600, timeout_s: float = 120,
                 name: str = "", python: str | None = None):
        self.modul, self.args = modul, args
        self.python = python                  # eigene Umgebung (z. B. Innensicht mit torch), sonst die des Controllers
        self.leerlauf_s, self.timeout_s = leerlauf_s, timeout_s
        self.name = name or modul
        ALLE.add(self)
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._zuletzt = 0.0
        self._waechter: asyncio.Task | None = None
        self.fehler = ""
        self.ausgabe: list[str] = []          # letzte Zeilen der Fehlerausgabe (für Meldungen)

    @property
    def laeuft(self) -> bool:
        return bool(self._proc and self._proc.returncode is None)

    async def _starten(self):
        self._proc = await asyncio.create_subprocess_exec(
            self.python or sys.executable, "-m", self.modul, *self.args, cwd=str(ROOT), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=1 << 24)
        asyncio.create_task(self._stderr(self._proc))
        if not self._waechter or self._waechter.done():
            self._waechter = asyncio.create_task(self._leerlauf())

    async def _stderr(self, proc):
        while line := await proc.stderr.readline():
            text = line.decode(errors="replace").rstrip()
            if text:
                log.info("%s: %s", self.name, text[:300])
                self.ausgabe = (self.ausgabe + [text[:300]])[-5:]

    async def _leerlauf(self):
        while self.laeuft:
            await asyncio.sleep(min(30, self.leerlauf_s))
            if time.monotonic() - self._zuletzt > self.leerlauf_s and not self._lock.locked():
                await self.stop()

    async def anfrage(self, daten: dict, timeout_s: float | None = None) -> dict:
        """Wird der Aufrufer abgebrochen, läuft die Anfrage trotzdem zu Ende: Sonst bliebe ihre Antwort in der Leitung liegen,
        und jede folgende Anfrage bekäme die Antwort der vorigen (live: Vorab-Erkennung, während weitergesprochen wird)."""
        lauf = asyncio.ensure_future(self._anfrage(daten, timeout_s))
        lauf.add_done_callback(lambda t: t.cancelled() or t.exception())      # ein verwaister Fehler ist keiner
        return await asyncio.shield(lauf)

    async def _anfrage(self, daten: dict, timeout_s: float | None) -> dict:
        async with self._lock:
            self._zuletzt = time.monotonic()
            if not self.laeuft:
                await self._starten()
            proc = self._proc
            try:
                proc.stdin.write(json.dumps(daten).encode() + b"\n")
                await proc.stdin.drain()
                zeile = await asyncio.wait_for(proc.stdout.readline(), timeout_s or self.timeout_s)
            except (asyncio.TimeoutError, ConnectionError) as exc:
                await self.stop()
                self.fehler = f"{self.name} antwortet nicht"
                raise WorkerFehler(self.fehler) from exc
            finally:
                self._zuletzt = time.monotonic()
            if not zeile:
                rc = await proc.wait()
                await asyncio.sleep(0.1)             # Fehlerausgabe zu Ende lesen
                letzte = next((z for z in reversed(self.ausgabe) if "Error" in z or "Fehler" in z), "")
                self.fehler = f"{self.name} beendet (Code {rc})" + (f": {letzte}" if letzte else "")
                raise WorkerFehler(self.fehler)
            antwort = json.loads(zeile)
            if "fehler" in antwort:
                self.fehler = str(antwort["fehler"])[:300]
                raise WorkerFehler(self.fehler)
            self.fehler = ""
            return antwort["ok"]

    def abbrechen(self):
        """Sofort weg, auch mitten in einer Rechnung – der nächste Aufruf startet ihn neu."""
        proc, self._proc = self._proc, None
        if proc and proc.returncode is None:
            proc.kill()

    async def stop(self):
        proc, self._proc = self._proc, None
        if proc and proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


def dienen(verarbeite):
    """Hauptschleife im Hilfsprozess: ``verarbeite(dict) -> dict`` je Zeile."""
    for zeile in sys.stdin:
        try:
            antwort = {"ok": verarbeite(json.loads(zeile))}
        except Exception as exc:  # noqa: BLE001 – Fehler gehen als Antwort zurück, der Prozess läuft weiter
            antwort = {"fehler": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps(antwort) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":      # Echo-Dienst für Tests
    def _echo(daten: dict) -> dict:
        if daten.get("fehler_test"):
            raise RuntimeError("Fehler-Test")
        return daten
    dienen(_echo)
