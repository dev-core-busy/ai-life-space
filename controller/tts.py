"""Sprachausgabe (TTS) mit Piper oder Pocket TTS – lokal, ohne LLM, ohne Netz.

Piper läuft als eigenes Programm (``python -m piper_tts``, eigener Prozess; GPL-Programm, nur über seine
Kommandozeile genutzt) und bleibt zwischen Ansagen geladen: je Eingabezeile schreibt es eine WAV-Datei.
Pocket-Stimmen (``*-pocket``, siehe ``pocket.py``) laufen ebenso als eigener, geladen bleibender Prozess.
Texte werden vorher sprechbar gemacht (kein Markdown, keine Links) und satzweise erzeugt – der erste
Satz klingt schon, während die nächsten entstehen.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import re
import shutil
import struct
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import pocket
from .modelle import STIMMEN, Modelle
from .vorlesen import ausschreiben

log = logging.getLogger(__name__)

MAX_ZEICHEN = 1500
SATZ_TIMEOUT_S = 60
LEERLAUF_S = 900


@dataclass
class TTSConfig:
    aktiv: bool = False
    stimme: str = "de_DE-thorsten-high"
    tempo: float = 1.0             # 0.5 … 2.0 (größer = schneller)

    def __post_init__(self):
        if self.stimme not in STIMMEN:
            raise ValueError(f"tts.stimme muss {', '.join(STIMMEN)} sein")
        self.tempo = max(0.5, min(float(self.tempo), 2.0))


class TTSFehler(Exception):
    pass


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def sprechtext(text: str) -> str:
    """Markdown, Links und Sonderzeichen entfernen – was im Chat steht, aber nicht gesprochen werden soll."""
    t = re.sub(r"```.*?```", " (Code steht im Chat.) ", str(text or ""), flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)                      # Bilder
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                   # Links → Linktext
    t = re.sub(r"https?://\S+", " (Link im Chat) ", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+", "", t, flags=re.M)   # Überschrift, Zitat, Aufzählung
    t = re.sub(r"(\*\*|__|\*|_|~~)(\S.*?\S|\S)\1", r"\2", t)
    t = _EMOJI.sub("", t)
    t = re.sub(r"\s*\n\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    if len(t) > MAX_ZEICHEN:
        t = t[:MAX_ZEICHEN].rsplit(" ", 1)[0] + " … Den Rest findest du im Chat."
    return t


def saetze(text: str, max_laenge: int = 300) -> list[str]:
    """In Sätze teilen; sehr kurze zusammenfassen, sehr lange an Kommas bzw. Leerzeichen trennen."""
    out: list[str] = []
    for s in re.split(r"(?<=[.!?…:;])\s+", text):
        s = s.strip()
        while len(s) > max_laenge:
            schnitt = s.rfind(", ", 0, max_laenge)
            schnitt = schnitt + 1 if schnitt > 40 else (s.rfind(" ", 0, max_laenge) if " " in s[:max_laenge] else max_laenge)
            out.append(s[:schnitt].strip())
            s = s[schnitt:].strip()
        if not s:
            continue
        if out and len(out[-1]) < 25 and len(out[-1]) + len(s) < max_laenge:
            out[-1] += " " + s
        else:
            out.append(s)
    return out


def _noch_offen(pid: int, pfad: Path) -> bool:
    """Hat der Prozess die Datei noch geöffnet? (Piper schreibt einen Satz in mehreren Stücken.)"""
    try:
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                if fd.readlink() == pfad:
                    return True
            except OSError:
                continue
    except OSError:
        return False
    return False


def _wav_fertig(pfad: Path, pid: int | None = None) -> bool:
    """Fertig, wenn Piper die Datei geschlossen hat und die Datenlänge im Kopf zur Dateigröße passt."""
    if pid is not None and _noch_offen(pid, pfad):
        return False
    try:
        roh = pfad.read_bytes()
    except OSError:
        return False
    if len(roh) <= 44 or roh[:4] != b"RIFF":
        return False
    pos = 12
    while pos + 8 <= len(roh):
        kennung, laenge = roh[pos:pos + 4], struct.unpack("<I", roh[pos + 4:pos + 8])[0]
        if kennung == b"data":
            return laenge > 0 and pos + 8 + laenge == len(roh)
        pos += 8 + laenge
    return False


class TTS:
    def __init__(self, cfg: TTSConfig, modelle: Modelle):
        self.cfg = cfg
        self.modelle = modelle
        self._proc: asyncio.subprocess.Process | None = None
        self._laufend: tuple | None = None      # (stimme, tempo) des laufenden Prozesses
        self._port = 0                          # nur Pocket: lokaler Port des Hilfsprozesses
        self._dir: Path | None = None
        self._lock = asyncio.Lock()
        self._zuletzt = 0.0
        self.fehler = ""

    @staticmethod
    def modul() -> str | None:
        """Neuere Fassungen heißen ``piper_tts`` (``piper`` entfällt mit 2.0)."""
        for name in ("piper_tts", "piper"):
            if importlib.util.find_spec(name) is not None:
                return name
        return None

    @classmethod
    def verfuegbar(cls) -> bool:
        return cls.modul() is not None

    def _hindernis(self) -> str:
        """Warum die gewählte Stimme hier nicht läuft ("" = läuft)."""
        if pocket.ist_pocket(self.cfg.stimme):
            return pocket.hindernis()
        return "" if self.verfuegbar() else "piper-tts ist nicht installiert (Image neu bauen oder Aktualisierung abwarten)"

    def status(self) -> dict:
        return {"aktiv": self.cfg.aktiv, "stimme": self.cfg.stimme, "tempo": self.cfg.tempo,
                "installiert": not self._hindernis(), "hindernis": self._hindernis(),
                "geladen": bool(self._proc and self._proc.returncode is None),
                "modell_vorhanden": self.modelle.vorhanden(f"stimme:{self.cfg.stimme}"), "fehler": self.fehler}

    async def _sicherstellen(self):
        if not self.cfg.aktiv:
            raise TTSFehler("Sprachausgabe ist nicht aktiviert")
        if grund := self._hindernis():
            raise TTSFehler(grund)
        mit_pocket = pocket.ist_pocket(self.cfg.stimme)
        # Pocket stellt das Tempo erst am fertigen Satz ein – dafür ist kein Neustart nötig.
        soll = (self.cfg.stimme, None if mit_pocket else self.cfg.tempo)
        if self._proc and self._proc.returncode is None and self._laufend == soll:
            return
        await self.stop()
        try:
            await self.modelle.sicherstellen(f"stimme:{soll[0]}")
        except Exception as exc:  # noqa: BLE001
            raise TTSFehler(f"Stimme nicht verfügbar: {exc}") from exc
        self._dir = Path(tempfile.mkdtemp(prefix="als-tts-"))
        if mit_pocket:
            try:
                self._proc, self._port = await pocket.starten(self.modelle.pfad("pocket"), soll[0], self._dir)
            except pocket.PocketFehler as exc:
                await self._abbruch(str(exc))
                raise TTSFehler(self.fehler) from exc
            self._laufend = soll
            asyncio.create_task(self._leerlauf(self._proc))
            return
        modell = self.modelle.pfad(f"stimmen/{soll[0]}.onnx")
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", self.modul(), "-m", str(modell), "-d", str(self._dir),
            "--length-scale", f"{1 / self.cfg.tempo:.3f}", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self._laufend = soll
        asyncio.create_task(self._leerlauf(self._proc))

    async def _leerlauf(self, proc):
        while proc.returncode is None:
            await asyncio.sleep(60)
            if proc is self._proc and time.monotonic() - self._zuletzt > LEERLAUF_S and not self._lock.locked():
                await self.stop()

    async def vorwaermen(self):
        """Stimme laden, bevor sie gebraucht wird – der erste Satz wartet sonst auf den Start."""
        if not self.cfg.aktiv or self._lock.locked():
            return
        async with self._lock:
            try:
                await self._sicherstellen()
                self._zuletzt = time.monotonic()
            except TTSFehler as exc:
                log.warning("Sprachausgabe vorbereiten: %s", exc)

    async def saetze_erzeugen(self, text: str):
        """Async-Generator: je Satz eine WAV (bytes)."""
        text = sprechtext(text)
        if pocket.ist_pocket(self.cfg.stimme):     # vor dem Teilen: „z. B.“ und „3. Mai“ sind kein Satzende
            text = ausschreiben(text)
        teile = saetze(text)
        if not teile:
            return
        async with self._lock:
            await self._sicherstellen()
            for satz in teile:
                self._zuletzt = time.monotonic()
                if pocket.ist_pocket(self._laufend[0]):
                    try:
                        wav = await pocket.sprechen(self._port, satz, self.cfg.tempo, SATZ_TIMEOUT_S)
                    except pocket.PocketFehler as exc:
                        await self._abbruch(str(exc))
                        raise TTSFehler(self.fehler) from exc
                    self.fehler = ""
                    yield wav
                    continue
                vorher = set(self._dir.iterdir())
                try:
                    self._proc.stdin.write(satz.encode() + b"\n")
                    await self._proc.stdin.drain()
                except (ConnectionError, AttributeError) as exc:
                    await self._abbruch("Piper beendet")
                    raise TTSFehler(self.fehler) from exc
                ende = time.monotonic() + SATZ_TIMEOUT_S
                neu: Path | None = None
                while time.monotonic() < ende:
                    if self._proc.returncode is not None:
                        await self._abbruch(f"Piper beendet (Code {self._proc.returncode})")
                        raise TTSFehler(self.fehler)
                    kandidaten = [p for p in self._dir.iterdir() if p not in vorher]
                    if kandidaten and _wav_fertig(neu := kandidaten[0], self._proc.pid):
                        break
                    await asyncio.sleep(0.03)
                else:
                    await self._abbruch("Piper antwortet nicht")
                    raise TTSFehler(self.fehler)
                wav = neu.read_bytes()
                neu.unlink(missing_ok=True)
                self.fehler = ""
                yield wav

    async def _abbruch(self, grund: str):
        self.fehler = grund
        await self.stop()

    async def stop(self):
        proc, self._proc = self._proc, None
        if proc and proc.returncode is None:
            if proc.stdin:
                proc.stdin.close()              # Piper endet mit der Eingabe
            else:
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        if self._dir:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None
