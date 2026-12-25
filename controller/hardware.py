"""Hardware-Gateway: Mikrofon, Kamera, Lautsprecher und Spracherkennung (STT).

Nur der Controller öffnet Geräte – jeweils genau einmal – und verteilt die Daten an alle
Abonnenten. Echte Geräte laufen über ffmpeg (ALSA/PulseAudio/V4L2), jedes Gerät hat
zusätzlich eine Simulation (``quelle = "sim"``) für Entwicklung und Tests ohne Hardware.

Ein angemeldeter Browser kann über ``WS /api/geraet`` Kamera, Mikrofon und Lautsprecher stellen
(``BrowserGeraete``): ``quelle = "browser"`` nur der Browser, ``browser_vorrang = true`` der Browser,
solange er verbunden ist, sonst die eingestellte Quelle. Auch dann öffnet nur der Controller das
Gerät (ein Browser zur Zeit) und verteilt an alle Abonnenten.

Auslöser (Ereignisse über den Bus):
  mikrofon.sprache      Äußerung erkannt (Sprachaktivität)        {dauer_ms}
  mikrofon.transkript   Text der Äußerung (über das STT)          {text}
  mikrofon.weckwort     Weckwort im Transkript                    {text, weckwort}
  gespraech.unterbrochen  Ein Mensch redet dazwischen, die Sprachausgabe ist verstummt  {sitzungen}
  kamera.bewegung       Bewegung vor der Kamera                   {staerke}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import math
import os
import re
import shutil
import struct
import time
import unicodedata
import uuid
import wave
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import einwurf as einwuerfe, netz
from .modelle import WHISPER, Modelle
from .sprecher import Sprecher, SprecherFehler, Urteil
from .stimme import nur_stimme
from .tts import TTS, TTSConfig, TTSFehler
from .messung import ANTWORT_MAX_S
from .vision import Vision, VisionConfig
from .worker import Worker, WorkerFehler

log = logging.getLogger(__name__)
MELDEN_S = 3600.0
_gemeldet: dict[tuple[str, str], float] = {}


def _melden(geraet: str, text: str):
    """Dieselbe Störung höchstens stündlich ins Log – „Kein Browser als Kamera verbunden“ stand dort live zu Hunderten."""
    jetzt = time.monotonic()
    if jetzt - _gemeldet.get((geraet, text), -MELDEN_S) >= MELDEN_S:
        _gemeldet[(geraet, text)] = jetzt
        log.error("%s: %s", geraet, text)

RATE = 16000                       # Mikrofon/STT: PCM s16le, mono, 16 kHz
CHUNK_MS = 100
CHUNK_BYTES = RATE * 2 * CHUNK_MS // 1000
IDLE_STOP_S = 30.0                 # Gerät ohne Nutzer so lange offen halten
AUDIO_SOURCES = ("sim", "alsa", "pulse", "browser")
CAMERA_SOURCES = ("sim", "v4l2", "browser")
BROWSER_GERAETE = ("mikrofon", "kamera", "lautsprecher")
VERMISST_S = 60.0                  # riss die Verbindung ab, gilt der Browser so lange als „gleich wieder da“ …
HALTEN_S = 15.0                    # so lange bleibt nach einem Abriss alles offen: Der Browser liefert den Ton der Lücke nach
VERMISST_WARTEN_S = 12.0           # … und eine Antwort wartet so lange auf seinen Lautsprecher
BROWSER_TIMEOUT_S = 5.0            # so lange ohne Daten vom Browser → Gerät meldet einen Fehler
B_TON, B_JPEG, B_GRAU = 1, 2, 3    # Binärrahmen vom Browser: 1 Byte Art + Nutzdaten
STT_PROVIDERS = ("", "fern", "openai", "lokal", "fake")
NACHLAUF_S = 0.8                   # so lange nach einer Wiedergabe hört das Mikrofon nicht hin (Echo)
VORAB_MS = 300                     # so lange Stille: schon einmal erkennen, während das Satzende noch abgewartet wird
VORAB_ANBIETER = ("fern", "openai")  # der lokale Dienst rechnet auf der CPU und lässt sich nicht abbrechen
FORTSETZUNG_S = 1.5                # wer nach einer kurzen Pause weiterspricht, braucht kein neues Weckwort
ECHO_BROWSER_S = 0.3               # Browser unterdrücken ihr Echo selbst: nur diesen Teil des Nachlaufs verwerfen


class HardwareError(Exception):
    pass


# --------------------------------------------------------------------------- Konfiguration
@dataclass
class MikrofonConfig:
    aktiv: bool = False
    quelle: str = "sim"
    geraet: str = "default"
    zuhoeren: bool = False         # dauerhaft lauschen: Sprachaktivität, Transkript, Weckwort
    sprach_schwelle: int = 500     # RMS-Pegel, ab dem Sprache angenommen wird
    stille_ms: int = 800           # so lange Stille beendet eine Äußerung
    min_sprache_ms: int = 300
    max_aeusserung_s: int = 30
    weckwort: str = ""
    weckwort_aehnlichkeit: float = 1.0   # 1.0 = nur gleich klingend; niedriger = großzügiger, mehr Fehlalarme
    gespraech_nachlauf_s: int = 10       # so lange nach einer gesprochenen Antwort geht es ohne Weckwort weiter
    unterbrechen: bool = True      # ins Wort fallen: beim Sprechen mithören und verstummen, wenn jemand dazwischenredet
    browser_vorrang: bool = False  # verbundener Browser ersetzt die Quelle, solange er verbunden ist
    nur_meine_stimme: bool = True  # wirkt, sobald eine Stimme eingesprochen ist
    stimm_schwelle: float = 0.4    # nötige Ähnlichkeit: höher = strenger

    def __post_init__(self):
        try:
            self.stimm_schwelle = round(float(self.stimm_schwelle), 3)
        except (TypeError, ValueError):
            raise ValueError("mikrofon.stimm_schwelle muss eine Zahl sein") from None
        if not 0.1 <= self.stimm_schwelle <= 0.9:
            raise ValueError("mikrofon.stimm_schwelle muss zwischen 0.1 und 0.9 liegen")
        if self.quelle not in AUDIO_SOURCES:
            raise ValueError(f"mikrofon.quelle muss {', '.join(AUDIO_SOURCES)} sein")
        try:
            self.weckwort_aehnlichkeit = round(float(self.weckwort_aehnlichkeit), 3)
        except (TypeError, ValueError):
            raise ValueError("mikrofon.weckwort_aehnlichkeit muss eine Zahl sein") from None
        if not 0.5 <= self.weckwort_aehnlichkeit <= 1.0:
            raise ValueError("mikrofon.weckwort_aehnlichkeit muss zwischen 0.5 und 1.0 liegen")
        if isinstance(self.gespraech_nachlauf_s, bool) or not isinstance(self.gespraech_nachlauf_s, (int, float)) \
                or not 1 <= self.gespraech_nachlauf_s <= 60:
            raise ValueError("mikrofon.gespraech_nachlauf_s muss zwischen 1 und 60 Sekunden liegen")
        self.gespraech_nachlauf_s = int(self.gespraech_nachlauf_s)


@dataclass
class KameraConfig:
    aktiv: bool = False
    quelle: str = "sim"
    geraet: str = "/dev/video0"
    breite: int = 640
    hoehe: int = 480
    fps: int = 10
    qualitaet: int = 5             # ffmpeg -q:v (2 = beste … 31)
    bewegung: bool = False
    bewegung_schwelle: float = 12.0
    bewegung_pause_s: float = 5.0
    browser_vorrang: bool = False

    def __post_init__(self):
        if self.quelle not in CAMERA_SOURCES:
            raise ValueError(f"kamera.quelle muss {', '.join(CAMERA_SOURCES)} sein")


@dataclass
class LautsprecherConfig:
    aktiv: bool = False
    quelle: str = "sim"
    geraet: str = "default"
    lautstaerke: float = 1.0       # 0.0 … 2.0
    max_lautstaerke: float = 1.5
    browser_vorrang: bool = False

    def __post_init__(self):
        if self.quelle not in AUDIO_SOURCES:
            raise ValueError(f"lautsprecher.quelle muss {', '.join(AUDIO_SOURCES)} sein")
        self.lautstaerke = max(0.0, min(float(self.lautstaerke), 2.0))


@dataclass
class STTConfig:
    anbieter: str = ""             # "" (keins) | fern | openai | lokal | fake
    url: str = ""                  # fern: ws(s)://…   openai: https://…/v1
    lokal_modell: str = "small"    # lokal (faster-whisper): tiny | base | small | medium | large-v3
    token: str = ""                # aus secrets.toml [stt]
    sprache: str = "de"
    modell: str = "whisper-1"      # nur openai
    timeout: float = 60.0
    cert_file: str = ""            # Zertifikatsanker (PEM): nur genau dieses Server-Zertifikat wird akzeptiert

    def __post_init__(self):
        if self.anbieter not in STT_PROVIDERS:
            raise ValueError(f"stt.anbieter muss {', '.join(p or '\"\"' for p in STT_PROVIDERS)} sein")
        if self.lokal_modell not in WHISPER:
            raise ValueError(f"stt.lokal_modell muss {', '.join(WHISPER)} sein")


@dataclass
class HardwareConfig:
    mikrofon: MikrofonConfig = field(default_factory=MikrofonConfig)
    kamera: KameraConfig = field(default_factory=KameraConfig)
    lautsprecher: LautsprecherConfig = field(default_factory=LautsprecherConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)


# --------------------------------------------------------------------------- Audio-Helfer
def pcm_to_wav(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if not n:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    return math.sqrt(sum(s * s for s in samples) / n)


def _klang(text: str) -> list[str]:
    """Wörter in vereinfachter Lautschrift – die Spracherkennung schreibt Namen nach Gehör (Kyma → Kima, Küma)."""
    t = unicodedata.normalize("NFKD", text.lower().replace("ß", "ss"))
    t = "".join(c for c in t if not unicodedata.combining(c) or c == "\u0308")
    for muster, ersatz in (("u\u0308|y|ie", "i"), ("a\u0308", "e"), ("o\u0308", "o"), ("\u0308", ""), ("sch", "$"),
                           ("ph", "f"), ("ck|ch|c|q", "k"), ("v", "w"), ("z", "s"), ("dt|th", "t"),
                           ("(?<=[aeiou])h", ""), ("(?<=[kg])h", ""), (r"(.)\1+", r"\1")):
        t = re.sub(muster, ersatz, t)
    return re.findall(r"[a-z0-9$]+", t)


def weckwort_noetig(weckwort: str) -> bool:
    """Ist ein Weckwort eingestellt? Dann ist nur Gesagtes MIT Weckwort an das System gerichtet – alles andere
    (Radio, Fernseher, Gespräche im Raum) wird ignoriert."""
    return any(w.strip() for w in (weckwort or "").split(","))


WECKWORT_AEHNLICHKEIT_MIN = 0.5      # darunter wäre fast jedes kurze Wort ein Treffer


def _abstand(a: str, b: str) -> int:
    """Levenshtein-Abstand (Einfügen, Löschen, Ersetzen je 1)."""
    vorher = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        jetzt = [i]
        for j, cb in enumerate(b, 1):
            jetzt.append(min(vorher[j] + 1, jetzt[j - 1] + 1, vorher[j - 1] + (ca != cb)))
        vorher = jetzt
    return vorher[-1]


def _aehnlichkeit(a: str, b: str) -> float:
    return 1.0 if a == b else 1.0 - _abstand(a, b) / max(len(a), len(b), 1)


def weckwort_treffer(text: str, weckwort: str) -> dict:
    """Wie ähnlich klingt das Gehörte dem Weckwort? Verglichen wird in vereinfachter Lautschrift (``_klang``), je
    Weckwort mit gleich vielen aufeinanderfolgenden Wörtern. 1.0 = gleich klingend (Kyma = Kima) oder wörtlich
    enthalten. Ergebnis: ``{"aehnlichkeit", "gehoert", "weckwort"}`` des besten Treffers."""
    best = {"aehnlichkeit": 0.0, "gehoert": "", "weckwort": ""}
    woerter = [(m.group(0), _klang(m.group(0))) for m in re.finditer(r"\w+", text or "")]
    for wort in (w.strip() for w in (weckwort or "").split(",")):
        k = _klang(wort)
        if not wort or not k:
            continue
        if wort.lower() in (text or "").lower():
            return {"aehnlichkeit": 1.0, "gehoert": wort, "weckwort": wort}
        n = len(wort.split())
        for i in range(max(0, len(woerter) - n) + 1):
            teil = woerter[i:i + n]
            gehoert = " ".join(t for _, kl in teil for t in kl)
            if not gehoert:
                continue
            a = _aehnlichkeit(gehoert, " ".join(k))
            if a > best["aehnlichkeit"]:
                best = {"aehnlichkeit": round(a, 3), "gehoert": " ".join(w for w, _ in teil), "weckwort": wort}
    return best


def weckwort_gefunden(text: str, weckwort: str, mindestens: float = 1.0) -> bool:
    """Kommt das Weckwort vor – wörtlich oder (mindestens so) ähnlich klingend? Mehrere mit Komma trennen."""
    t = weckwort_treffer(text, weckwort)
    return bool(t["weckwort"]) and t["aehnlichkeit"] >= max(WECKWORT_AEHNLICHKEIT_MIN, mindestens) - 1e-9


_ANREDE = re.compile(r"\b(hallo|hi|hey|moin(?: moin)?|servus|na|tschüss|danke|guten (?:morgen|tag|abend))(,? )([A-ZÄÖÜ][\w-]+)", re.IGNORECASE)


def name_richten(text: str, weckwort: str) -> str:
    """Den eigenen Namen kennt die Spracherkennung nicht: „Hallo Kühmer“ statt „Hallo Kyma“. Gleich Klingendes gilt überall,
    Ähnliches nur direkt nach einer Anrede (sonst würde aus „Wetter und Klima“ ein Name)."""
    name = (weckwort or "").split(",")[0].strip()
    if not name or " " in name:
        return text
    gross = name[:1].upper() + name[1:]
    text = _ANREDE.sub(lambda m: m[1] + m[2] + gross if weckwort_gefunden(m[3], name, 0.6) else m[0], text)
    return re.sub(r"[\w-]+", lambda m: gross if weckwort_gefunden(m[0], name, 1.0) else m[0], text)


def ohne_weckwort(text: str, weckwort: str, mindestens: float = 1.0) -> str:
    """Text ohne das Weckwort (wörtlich oder ähnlich klingend) und ohne Satzzeichen davor: „Kyma, ja“ → „ja“."""
    woerter = [w.strip() for w in (weckwort or "").split(",") if w.strip()]
    weg = lambda w: any(weckwort_gefunden(w, ww, mindestens) for ww in woerter)      # noqa: E731
    rest = re.sub(r"[\w'-]+", lambda m: "" if weg(m.group(0)) else m.group(0), text or "")
    return re.sub(r"^[\W_]+", "", rest).strip()


async def to_pcm(audio: bytes) -> bytes:
    """Beliebige Audiodaten (WAV, MP3, OGG …) → PCM s16le 16 kHz mono."""
    if audio[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(audio)) as w:
                if w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == RATE:
                    return w.readframes(w.getnframes())
        except wave.Error:
            pass
    if not shutil.which("ffmpeg"):
        raise HardwareError("ffmpeg fehlt – nur WAV 16 kHz mono wird ohne Umwandlung verstanden")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-vn", "-f", "s16le", "-ac", "1",
        "-ar", str(RATE), "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate(audio)
    if proc.returncode != 0:
        raise HardwareError(f"Audio nicht lesbar: {err.decode(errors='replace')[:200]}")
    return out


class _Fanout:
    """Verteilt Daten an beliebig viele Abonnenten (je eine Queue; Langsame verlieren Altes)."""

    def __init__(self, size: int = 50):
        self.subs: set[asyncio.Queue] = set()
        self.size = size

    def add(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(self.size)
        self.subs.add(q)
        return q

    def remove(self, q: asyncio.Queue):
        self.subs.discard(q)

    def push(self, item):
        for q in list(self.subs):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(item)


def _einreihen(q: asyncio.Queue, item):
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    q.put_nowait(item)


# --------------------------------------------------------------------------- Browser als Gerät
def effektive_quelle(cfg, name: str, browser: "BrowserGeraete | None") -> str:
    """Quelle, die ein Gerät jetzt benutzt: der Browser (falls gewollt und verbunden) oder die eingestellte."""
    if browser and (browser.im_gespraech(name) or browser.wird_getestet(name) or browser.bietet(name) and (cfg.quelle == "browser" or cfg.browser_vorrang)):
        return "browser"
    if cfg.quelle == "browser":
        raise HardwareError(f"Kein Browser als {name.capitalize()} verbunden")
    return cfg.quelle


def _eingeschaltet(cfg, name: str, browser) -> bool:
    """In den Einstellungen aktiviert – oder vom Menschen über den Gesprächsknopf im Dialog eingeschaltet."""
    return bool(cfg.aktiv or (browser and (browser.im_gespraech(name) or browser.wird_getestet(name))))


def _lautsprecher_an(cfg, browser) -> bool:
    """Auch dann, wenn der Browser mit dem eingeschalteten Lautsprecher nur eben die Verbindung verloren hat."""
    return _eingeschaltet(cfg, "lautsprecher", browser) or bool(
        browser and browser.vermisst("lautsprecher") and browser._vermisst[1])


def _aktive_quelle(cfg, name: str, browser) -> str | None:
    try:
        return effektive_quelle(cfg, name, browser)
    except HardwareError:
        return None


class BrowserGeraete:
    """Ein angemeldeter Browser als Kamera, Mikrofon und/oder Lautsprecher (``WS /api/geraet``).

    Genau ein Browser zur Zeit; ein neuer löst den alten ab. Der Browser sendet nur, solange ein Gerät
    gebraucht wird (Nachricht ``bedarf``). ``verbindung`` braucht ``send_json``, ``send_bytes``, ``close``.
    """

    def __init__(self, on_wechsel=None):
        self.on_wechsel = on_wechsel           # async () – Geräte neu öffnen, wenn sich die Quelle ändert
        self.verbindung = None
        self.geraete: set[str] = set()
        self._vermisst: tuple[frozenset, bool, float] | None = None      # (Geräte, im Gespräch, seit) nach einem Abriss
        self._da = asyncio.Event()
        self.gespraech = False                 # Gesprächsknopf im Dialog gedrückt
        self.tests = 0                         # Einsprechen oder Mikrofontest aus der Oberfläche läuft
        self.name = ""
        self.seit = 0.0
        self.kamera: KameraConfig | None = None
        self.bedarf: dict[str, bool] = {g: False for g in ("mikrofon", "kamera")}
        self.audio: asyncio.Queue[bytes] = asyncio.Queue(400)
        self.leitung = ""                      # Kennung, unter der derselbe Browser nach einem Abriss wiederkommt
        self._ton_nr = 0                       # so viele Tonstücke kamen auf dieser Leitung an
        self._halt: asyncio.Task | None = None # läuft, solange auf die Rückkehr gewartet wird
        self._stopp_offen = False
        self.gespraech_seit = 0.0
        self.messen = lambda art, wert, daten=None: None
        self.bilder: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(10)
        self._wiedergaben: dict[int, asyncio.Future] = {}
        self._nr = 0

    @property
    def haelt(self) -> bool:
        """Abgerissen, aber gleich wieder da: Gespräch, Aufnahme und angefangener Satz bleiben stehen."""
        return self._halt is not None

    def bietet(self, name: str) -> bool:
        return (self.verbindung is not None or self.haelt) and name in self.geraete

    def _gespraech(self, an: bool, grund: str = ""):
        if an and not self.gespraech:
            self.gespraech_seit = time.time()
        elif self.gespraech and not an:
            self.messen("gespraech", time.time() - self.gespraech_seit, {"grund": grund})
        self.gespraech = an

    def status(self) -> dict:
        return {"verbunden": self.verbindung is not None, "name": self.name, "seit": self.seit or None,
                "geraete": sorted(self.geraete), "gespraech": self.gespraech,
                "sendet": sorted(g for g, an in self.bedarf.items() if an)}

    def _kamera_konfig(self) -> dict:
        k = self.kamera or KameraConfig()
        return {"breite": k.breite, "hoehe": k.hoehe, "fps": max(1, min(k.fps, 15)),
                "jpeg_qualitaet": round(max(0.3, 1 - (k.qualitaet - 2) / 40), 2)}

    async def _senden(self, nachricht: dict | bytes):
        v = self.verbindung
        if v is None:
            raise HardwareError("Kein Browser verbunden")
        try:
            if isinstance(nachricht, bytes):
                await v.send_bytes(nachricht)
            else:
                await v.send_json(nachricht)
        except Exception as exc:  # noqa: BLE001
            raise HardwareError(f"Browser nicht erreichbar: {exc}") from exc

    def wird_getestet(self, name: str) -> bool:
        return self.tests > 0 and name == "mikrofon" and self.bietet(name)

    def im_gespraech(self, name: str = "mikrofon") -> bool:
        """Der Mensch führt in diesem Browser gerade ein Gespräch (Mikrofonknopf im Dialog): Mikrofon und Lautsprecher
        dieses Browsers gelten, alles Gesagte ist an das System gerichtet."""
        return self.gespraech and name in ("mikrofon", "lautsprecher") and self.bietet(name)

    def _halt_beenden(self):
        if self._halt and self._halt is not asyncio.current_task():
            self._halt.cancel()
        self._halt = None

    async def _wiederkommen(self, verbindung, wiedergabe):
        """Derselbe Browser nach einem Abriss: nichts neu öffnen, nur das Fehlende nachholen."""
        alt, riss = self.verbindung, self._vermisst
        luecke = time.monotonic() - riss[2] if riss else 0.0
        self._halt_beenden()
        self.verbindung, self._vermisst = verbindung, None
        if alt is not None:                      # der Browser merkte den Abriss vor uns
            try:
                await alt.close(4409)
            except Exception:  # noqa: BLE001
                pass
        log.info("Browser als Gerät wieder da nach %.1f s – es geht weiter", luecke)
        self.messen("luecke", luecke)
        await self._senden({"typ": "bereit", "geraete": sorted(self.geraete), "bedarf": self.bedarf,
                            "kamera": self._kamera_konfig(), "ton": self._ton_nr})
        w = wiedergabe if isinstance(wiedergabe, dict) else {}
        fertig = w.get("fertig") if isinstance(w.get("fertig"), list) else []
        for nr, fut in list(self._wiedergaben.items()):
            if not fut.done() and nr != w.get("spielt"):
                fut.set_result(nr in fertig)     # unbekannt: kam nie an → noch einmal senden
        if self._stopp_offen:
            self._stopp_offen = False
            await self._senden({"typ": "stopp"})
        self._da.set()

    async def verbinden(self, verbindung, geraete, name: str = "", gespraech: bool = False, leitung: str = "",
                        wiedergabe=None):
        neu = {g for g in (geraete or []) if g in BROWSER_GERAETE}
        if leitung and leitung == self.leitung and neu == self.geraete and (self.verbindung is not None or self.haelt):
            await self._wiederkommen(verbindung, wiedergabe)
            await self.gespraech_setzen(verbindung, gespraech)
            return
        alt = self.verbindung
        if self.haelt:
            self._halt_beenden()
            self._abbrechen("Ein anderer Browser hat übernommen")
        self._gespraech(False, "abgelöst")
        self.verbindung, self.leitung, self._ton_nr, self._stopp_offen = verbindung, str(leitung or "")[:64], 0, False
        self._gespraech(gespraech)
        self._vermisst = None
        self._da.set()
        self.geraete = neu
        self.name, self.seit = str(name or "")[:80], time.time()
        for q in (self.audio, self.bilder):
            while not q.empty():
                q.get_nowait()
        if alt is not None:
            self._abbrechen("Ein anderer Browser hat übernommen")
            try:
                await alt.close(4409)
            except Exception:  # noqa: BLE001
                pass
        log.info("Browser als Gerät verbunden: %s (%s)", self.name or "?", ", ".join(sorted(self.geraete)) or "-")
        await self._senden({"typ": "bereit", "geraete": sorted(self.geraete), "bedarf": self.bedarf,
                            "kamera": self._kamera_konfig()})
        await self._wechsel()

    def vermisst(self, name: str) -> bool:
        """Die Verbindung ist gerade abgerissen (Seite lädt neu, Netz oder Controller stockte) – er hat das Gerät nicht
        ausgeschaltet. Live: Genau in so einer Lücke blieb eine Antwort stumm, ohne jeden Hinweis."""
        v = self._vermisst
        return bool(v and self.verbindung is None and name in v[0] and time.monotonic() - v[2] < VERMISST_S)

    async def abwarten(self, name: str):
        """Wartet kurz auf die Rückkehr des abgerissenen Browsers."""
        if self.vermisst(name):
            try:
                await asyncio.wait_for(self._da.wait(), VERMISST_WARTEN_S)
            except asyncio.TimeoutError:
                self._vermisst = None            # kommt nicht wieder: die nächste Antwort wartet nicht noch einmal

    async def trennen(self, verbindung, absicht: bool = False):
        """``absicht``: in der Oberfläche ausgeschaltet – sonst ist die Verbindung abgerissen."""
        if verbindung is not self.verbindung:
            return
        self._vermisst = None if absicht else (frozenset(self.geraete), self.gespraech, time.monotonic())
        self._da.clear()
        self.verbindung = None
        if self.leitung and not absicht:
            log.info("Browser als Gerät abgerissen – bis zu %.0f s wird auf ihn gewartet", HALTEN_S)
            self._halt = asyncio.create_task(self._halten())
            return
        await self._aufgeben("beendet" if absicht else "abgerissen")

    async def _halten(self):
        await asyncio.sleep(HALTEN_S)
        self._halt = None
        await self._aufgeben("abgerissen")

    async def _aufgeben(self, grund: str):
        self._gespraech(False, grund)
        self.geraete, self.leitung = set(), ""
        self._abbrechen("Browser wurde getrennt")
        log.info("Browser als Gerät getrennt")
        await self._wechsel()

    async def schliessen(self):
        self._halt_beenden()

    async def _wechsel(self):
        if self.on_wechsel:
            try:
                await self.on_wechsel()
            except Exception:  # noqa: BLE001
                log.exception("Wechsel der Gerätequelle")

    def _abbrechen(self, grund: str):
        for fut in self._wiedergaben.values():
            if not fut.done():
                fut.set_exception(HardwareError(grund))
                fut.exception()                  # wartet gerade niemand darauf, ist das kein Fehler
        self._wiedergaben.clear()

    def empfangen(self, verbindung, daten: bytes):
        """Binärrahmen vom Browser: Ton (PCM s16le 16 kHz mono), JPEG oder Graubild für die Bewegung."""
        if verbindung is not self.verbindung or len(daten) < 2:
            return
        art, nutz = daten[0], bytes(daten[1:])
        if art == B_TON and "mikrofon" in self.geraete:
            self._ton_nr += 1
            _einreihen(self.audio, nutz[: len(nutz) // 2 * 2])
        elif art == B_JPEG and "kamera" in self.geraete:
            _einreihen(self.bilder, ("jpeg", nutz))
        elif art == B_GRAU and "kamera" in self.geraete:
            _einreihen(self.bilder, ("grau", nutz))

    async def gespraech_setzen(self, verbindung, an: bool):
        if verbindung is self.verbindung and an != self.gespraech:
            self._gespraech(an, "beendet")
            await self._wechsel()

    def nachricht(self, verbindung, m: dict):
        if verbindung is not self.verbindung or m.get("typ") != "fertig":
            return
        try:
            fut = self._wiedergaben.pop(int(m.get("id")), None)
        except (TypeError, ValueError):
            return
        if fut and not fut.done():
            if m.get("fehler"):
                fut.set_exception(HardwareError(f"Browser: {str(m['fehler'])[:200]}"))
            else:
                fut.set_result(True)

    async def setze_bedarf(self, name: str, an: bool):
        if self.bedarf.get(name) == an:
            return
        self.bedarf[name] = an
        if an and name == "mikrofon":
            while not self.audio.empty():        # Reste der letzten Aufnahme
                self.audio.get_nowait()
        if self.verbindung is not None:
            try:
                await self._senden({"typ": "bedarf", name: an})
            except HardwareError as exc:
                log.warning("%s", exc)

    async def konfig_senden(self, kamera: KameraConfig):
        self.kamera = kamera
        if self.verbindung is not None:
            try:
                await self._senden({"typ": "konfig", "kamera": self._kamera_konfig()})
            except HardwareError as exc:
                log.warning("%s", exc)

    async def abspielen(self, pcm: bytes, lautstaerke: float, sprache: bool = False):
        if not self.bietet("lautsprecher"):
            raise HardwareError("Kein Browser als Lautsprecher verbunden")
        for _ in range(5):                       # nach einem Abriss mitten im Senden noch einmal
            await self.abwarten("lautsprecher")
            self._nr += 1
            nr, leitung = self._nr, self.leitung
            fut = asyncio.get_running_loop().create_future()
            self._wiedergaben[nr] = fut
            try:
                await self._senden({"typ": "wiedergabe", "id": nr, "lautstaerke": round(lautstaerke, 3), "rate": RATE,
                                    "sprache": sprache})
                await self._senden(pcm)
                if await asyncio.wait_for(fut, len(pcm) / (RATE * 2) + 10 + (HALTEN_S if leitung else 0)):
                    return
            except asyncio.TimeoutError as exc:
                raise HardwareError("Browser meldet das Ende der Wiedergabe nicht") from exc
            except HardwareError:
                if leitung:
                    await asyncio.sleep(0.2)     # der Abriss selbst wird erst gleich bemerkt
                if not (leitung and self.haelt):
                    raise
            finally:
                self._wiedergaben.pop(nr, None)
        raise HardwareError("Verbindung zum Browser reißt immer wieder ab")

    async def stoppen(self) -> bool:
        if self.haelt:
            self._stopp_offen = True             # er spielt weiter, was er schon hat
            for fut in self._wiedergaben.values():
                if not fut.done():
                    fut.set_result(True)
            return True
        if not self._wiedergaben or self.verbindung is None:
            return False
        try:
            await self._senden({"typ": "stopp"})
        except HardwareError:
            return False
        return True


# --------------------------------------------------------------------------- Mikrofon
class _WerSpricht:
    """Läuft der Fernseher weiter, wird es nach dem eigenen Satz nie still. Deshalb beim Zuhören alle ``JE`` Ton nachsehen,
    ob noch die eigene Stimme zu hören ist: Hat sie aufgehört, ist der Satz zu Ende; war sie noch gar nicht da, sammelt
    sich nichts Fremdes an."""
    JE = int(0.8 * RATE) * 2
    LETZTES = int(1.2 * RATE) * 2
    VERGESSEN = 4 * RATE * 2

    def __init__(self):
        self.ich = self.ausgeredet = False
        self.fremd = self._gesehen = 0
        self._lauf: asyncio.Task | None = None

    @property
    def begonnen(self) -> bool:
        return bool(self._lauf)

    @property
    def nur_fremde(self) -> bool:
        return self.fremd > 0 and not self.ich

    def weiter(self, speech: bytearray, ist_meine) -> bytearray:
        if self._lauf and self._lauf.done():
            urteil, self._lauf = self._lauf.result(), None
            if urteil is not None:
                self.ich, self.fremd = self.ich or urteil, 0 if urteil else self.fremd + 1
                self.ausgeredet = self.ich and self.fremd >= 2
        if not self._lauf and len(speech) >= self.LETZTES and len(speech) - self._gesehen >= self.JE:
            self._gesehen = len(speech)
            self._lauf = asyncio.create_task(ist_meine(bytes(speech[-self.LETZTES:])))
        if self.nur_fremde and len(speech) > self.VERGESSEN:
            speech = speech[-self.LETZTES:]
            self._gesehen = len(speech)
        return speech


class Mikrofon:
    def __init__(self, cfg: MikrofonConfig, on_utterance=None):
        self.cfg = cfg
        self.fan = _Fanout(200)
        self.on_utterance = on_utterance       # async (pcm) – vom Hub (VAD → STT → Ereignisse)
        self.im_satz = False                   # gerade wird gesprochen, die Äußerung ist noch nicht zu Ende
        self.stumm = lambda: False             # Lautsprecher spricht gerade → nicht hinhören (Echo)
        self.nachhall = lambda: False          # … davon nur der Nachlauf nach dem letzten Ton
        self.einwurf_moeglich = lambda: False  # das System spricht und darf unterbrochen werden
        self.mithoeren = einwuerfe.Mithoeren()
        self.on_einwurf = None                 # async () – ein Mensch redet dazwischen
        self.on_vorab = None                   # (pcm | None) – vorab erkennen bzw. verwerfen (es wird weitergesprochen)
        self.ist_meine = None                  # async (pcm) -> bool | None – spricht gerade die eingesprochene Stimme?
        self.test_lauscher = 0                 # Weckwort-Test aus der Oberfläche: hört zu, auch ohne „zuhoeren“
        self.browser: BrowserGeraete | None = None
        self.quelle_laufend: str | None = None
        self._wechsel = False
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._users = 0
        self._last_use = 0.0
        self.pegel = 0.0
        self.fehler = ""

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    @property
    def hoert_zu(self) -> bool:
        return bool(self.cfg.zuhoeren or self.test_lauscher or (self.browser and self.browser.im_gespraech())) \
            and self.on_utterance is not None

    def status(self) -> dict:
        return {"aktiv": self.cfg.aktiv, "quelle": self.cfg.quelle, "offen": self.running,
                "quelle_aktiv": self.quelle_laufend if self.running else _aktive_quelle(self.cfg, "mikrofon", self.browser),
                "browser_vorrang": self.cfg.browser_vorrang, "zuhoeren": self.cfg.zuhoeren, "weckwort": self.cfg.weckwort,
                "unterbrechen": self.cfg.unterbrechen, "pegel": round(self.pegel), "fehler": self.fehler}

    def ensure(self):
        if not _eingeschaltet(self.cfg, "mikrofon", self.browser):
            raise HardwareError("Mikrofon ist nicht aktiviert")
        self._last_use = time.monotonic()
        if not self.running:
            self._task = asyncio.create_task(self._run())

    async def _chunks(self, quelle: str):
        if quelle == "browser":
            buf = bytearray()
            while True:
                try:
                    buf += await asyncio.wait_for(self.browser.audio.get(), BROWSER_TIMEOUT_S)
                except asyncio.TimeoutError as exc:
                    if self.browser.haelt:
                        continue
                    raise HardwareError("Browser liefert keinen Ton (Mikrofon gesperrt oder Seite wartet auf "
                                        "einen Klick?)") from exc
                while len(buf) >= CHUNK_BYTES:
                    yield bytes(buf[:CHUNK_BYTES])
                    del buf[:CHUNK_BYTES]
        elif quelle == "sim":
            # 1 s Ton (440 Hz), 1,5 s Stille – genug für Sprachaktivität und Aufnahmen
            t = 0
            while True:
                phase = (t // CHUNK_MS) % 25
                if phase < 10:
                    samples = [int(8000 * math.sin(2 * math.pi * 440 * (i + t * RATE // 1000) / RATE))
                               for i in range(CHUNK_BYTES // 2)]
                    chunk = struct.pack(f"<{len(samples)}h", *samples)
                else:
                    chunk = bytes(CHUNK_BYTES)
                t += CHUNK_MS
                await asyncio.sleep(CHUNK_MS / 1000)
                yield chunk
        else:
            if not shutil.which("ffmpeg"):
                raise HardwareError("ffmpeg fehlt")
            self._proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-loglevel", "error", "-f", quelle, "-i", self.cfg.geraet,
                "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            while True:
                try:
                    chunk = await self._proc.stdout.readexactly(CHUNK_BYTES)
                except asyncio.IncompleteReadError:
                    err = (await self._proc.stderr.read()).decode(errors="replace")
                    raise HardwareError(f"Mikrofon beendet: {err.strip()[:200]}")
                yield chunk

    def _aus_nachlauf(self, stuecke: list[bytes]) -> tuple[bytearray, int, int]:
        """Wer sofort antwortet, spricht in den Nachlauf hinein. Diesen Anfang nachreichen statt verwerfen:
        zurück vom Ende, solange gesprochen wird (Pausen bis 200 ms). Beim Browser (eigene Echo-Unterdrückung)
        das erste Gesprochene ab ``ECHO_BROWSER_S`` – so geht auch ein kurzes „Ja“ nicht verloren."""
        laut = [rms(s) >= self.cfg.sprach_schwelle for s in stuecke]
        start = len(stuecke)
        if self.quelle_laufend == "browser":
            start = next((i for i in range(int(ECHO_BROWSER_S * 1000) // CHUNK_MS, start) if laut[i]), start)
            while 0 < start < len(stuecke) and laut[start - 1]:
                start -= 1
        else:
            for i in range(len(stuecke) - 1, -1, -1):
                if laut[i]:
                    start = i
                elif start - i > 200 // CHUNK_MS:
                    break
        if start == len(stuecke):
            return bytearray(), 0, 0
        stille = next((n for n, an in enumerate(reversed(laut)) if an), 0)
        return bytearray(b"".join(stuecke[start:])), stille * CHUNK_MS, sum(laut[start:]) * CHUNK_MS

    async def _run(self):
        self.fehler = ""
        speech, silence_ms, speech_ms = bytearray(), 0, 0
        nachlauf: list[bytes] = []
        einwurf = vorab = False
        wer = _WerSpricht()
        self.mithoeren.leeren()
        self.quelle_laufend = None
        try:
            self.quelle_laufend = effektive_quelle(self.cfg, "mikrofon", self.browser)
            if self.quelle_laufend == "browser":
                await self.browser.setze_bedarf("mikrofon", True)
            async for chunk in self._chunks(self.quelle_laufend):
                self.pegel = rms(chunk)
                self.fan.push(chunk)
                if self.hoert_zu:
                    loud, mit = self.pegel >= self.cfg.sprach_schwelle, self.mithoeren
                    if not einwurf and (self.einwurf_moeglich() or mit.wartet or mit.angenommen):
                        mit.stueck(chunk, loud)
                    elif mit.laut_ms or mit.echos:
                        mit.leeren()
                        mit.echos = 0
                    if mit.angenommen:             # der Anfang seiner Äußerung ist schon gesammelt
                        speech, silence_ms, speech_ms = mit.abholen()
                        einwurf, vorab = True, False
                        nachlauf.clear()
                        if self.on_einwurf:
                            _im_hintergrund(self.on_einwurf())
                    elif self.stumm() and not einwurf:
                        speech, silence_ms, speech_ms, vorab = bytearray(), 0, 0, False
                        if self.nachhall():
                            nachlauf.append(chunk)
                        else:
                            nachlauf.clear()
                    else:
                        if nachlauf:
                            speech, silence_ms, speech_ms = self._aus_nachlauf(nachlauf)
                            nachlauf.clear()
                        if loud or speech:
                            speech += chunk
                            speech_ms += CHUNK_MS if loud else 0
                            silence_ms = 0 if loud else silence_ms + CHUNK_MS
                        if vorab and loud:         # doch noch nicht fertig gesprochen
                            vorab = False
                            self.on_vorab(None)
                    genug = speech_ms >= self.cfg.min_sprache_ms
                    if self.ist_meine and speech and loud:
                        speech = wer.weiter(speech, self.ist_meine)
                    if speech and (silence_ms >= self.cfg.stille_ms or wer.ausgeredet
                                   or len(speech) >= self.cfg.max_aeusserung_s * RATE * 2):
                        if einwurf or genug:
                            _im_hintergrund(self.on_utterance(bytes(speech), *((True,) if einwurf else ())))
                        speech, silence_ms, speech_ms = bytearray(), 0, 0
                        einwurf = vorab = False
                        wer = _WerSpricht()
                        mit.leeren()
                    elif self.on_vorab and not vorab and genug and silence_ms >= VORAB_MS \
                            and self.cfg.stille_ms > VORAB_MS:
                        vorab = True
                        self.on_vorab(bytes(speech))
                if not speech and wer.begonnen:
                    wer = _WerSpricht()
                self.im_satz = bool(speech) and speech_ms >= self.cfg.min_sprache_ms and not wer.nur_fremde
                idle = time.monotonic() - self._last_use > IDLE_STOP_S
                if not self.fan.subs and not self.hoert_zu and idle:
                    break
        except HardwareError as exc:
            self.fehler = str(exc)
            _melden("Mikrofon", str(exc))
        finally:
            self.im_satz = False
            if self.quelle_laufend == "browser":
                await self.browser.setze_bedarf("mikrofon", False)
            await self._kill()

    async def _kill(self):
        if self._proc and self._proc.returncode is None:
            self._proc.kill()
            await self._proc.wait()
        self._proc = None

    async def record(self, seconds: float) -> bytes:
        seconds = max(0.1, min(float(seconds), 300))
        self.ensure()
        q = self.fan.add()
        need = int(seconds * RATE * 2)
        buf = bytearray()
        frist = time.monotonic() + 5
        try:
            while len(buf) < need:
                if not self.running and not self._wechsel:
                    raise HardwareError(self.fehler or "Mikrofon wurde beendet")
                try:
                    buf += await asyncio.wait_for(q.get(), 0.25)
                except asyncio.TimeoutError as exc:
                    if time.monotonic() > frist:
                        raise HardwareError(self.fehler or "Mikrofon liefert keine Daten") from exc
                    continue
                self._last_use = time.monotonic()
                frist = self._last_use + 5
        finally:
            self.fan.remove(q)
        return bytes(buf[:need])

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._kill()

    async def neu_oeffnen(self):
        """Quelle gewechselt: schließen und gleich wieder öffnen – Abonnenten (Aufnahmen) bleiben."""
        self._wechsel = True
        try:
            await self.stop()
        finally:
            self._wechsel = False
        self._task = asyncio.create_task(self._run())


# --------------------------------------------------------------------------- Kamera
def motion_score(a: bytes, b: bytes) -> float:
    """Mittlere absolute Helligkeitsdifferenz zweier Graustufenbilder (0–255)."""
    n = min(len(a), len(b))
    return sum(abs(x - y) for x, y in zip(a[:n], b[:n])) / n if n else 0.0


MOTION_W, MOTION_H = 64, 48
AENDERUNG_BLOCK = 8                # Kantenlänge der Bildfelder für ``bild_aenderung``
AENDERUNG_SCHWELLE = 5.0           # ab dieser Abweichung eines Feldes gilt das Bild als verändert
GRAU_FRISCH_S = 2.0                # ältere Graustufenbilder sagen nichts mehr über das aktuelle Bild


def bild_aenderung(a: bytes, b: bytes) -> float:
    """Stärkste mittlere Abweichung eines Bildfeldes (8×8 von 64×48 Graustufen).

    Anders als ``motion_score`` (Mittel über das ganze Bild) fällt so auch jemand auf, der nur einen kleinen
    Teil des Bildes einnimmt; das Rauschen der Kamera mittelt sich im Feld weg."""
    if len(a) != MOTION_W * MOTION_H or len(b) != len(a):
        return 255.0
    n, summen = AENDERUNG_BLOCK, [0] * ((MOTION_W // AENDERUNG_BLOCK) * (MOTION_H // AENDERUNG_BLOCK))
    for i, (x, y) in enumerate(zip(a, b)):
        summen[i // MOTION_W // n * (MOTION_W // n) + i % MOTION_W // n] += abs(x - y)
    return max(summen) / (n * n)


class Kamera:
    def __init__(self, cfg: KameraConfig, on_motion=None):
        self.cfg = cfg
        self.fan = _Fanout(5)
        self.on_motion = on_motion             # async (staerke)
        self.browser: BrowserGeraete | None = None
        self.quelle_laufend: str | None = None
        self.last_frame: bytes | None = None
        self.last_ts = 0.0
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._last_use = 0.0
        self._prev_gray: bytes | None = None
        self._gray_ts = 0.0
        self._last_motion = 0.0
        self.fehler = ""
        self.frames = 0

    @property
    def running(self) -> bool:
        return bool(self._task and not self._task.done())

    def status(self) -> dict:
        return {"aktiv": self.cfg.aktiv, "quelle": self.cfg.quelle, "offen": self.running,
                "quelle_aktiv": self.quelle_laufend if self.running else _aktive_quelle(self.cfg, "kamera", self.browser),
                "browser_vorrang": self.cfg.browser_vorrang, "bilder": self.frames, "letztes_bild": self.last_ts or None, "bewegung": self.cfg.bewegung,
                "fehler": self.fehler}

    def ensure(self):
        if not self.cfg.aktiv:
            raise HardwareError("Kamera ist nicht aktiviert")
        self._last_use = time.monotonic()
        if not self.running:
            self._task = asyncio.create_task(self._run())

    def _cmd(self, gray_fd: int) -> list[str]:
        c = self.cfg
        if c.quelle == "sim":
            src = ["-re", "-f", "lavfi", "-i", f"testsrc2=size={c.breite}x{c.hoehe}:rate={c.fps}"]
        else:
            src = ["-f", "v4l2", "-framerate", str(c.fps), "-video_size", f"{c.breite}x{c.hoehe}", "-i", c.geraet]
        return ["ffmpeg", "-nostdin", "-loglevel", "error", *src,
                "-filter_complex", f"[0:v]split=2[a][b];[b]scale={MOTION_W}:{MOTION_H},format=gray[g]",
                "-map", "[a]", "-f", "mjpeg", "-q:v", str(c.qualitaet), "pipe:1",
                "-map", "[g]", "-f", "rawvideo", f"pipe:{gray_fd}"]

    async def _run(self):
        self.fehler = ""
        self.quelle_laufend = None
        try:
            self.quelle_laufend = effektive_quelle(self.cfg, "kamera", self.browser)
            if self.quelle_laufend == "browser":
                await self.browser.setze_bedarf("kamera", True)
                await self._run_browser()
            else:
                await self._run_ffmpeg()
        except HardwareError as exc:
            self.fehler = str(exc)
            _melden("Kamera", str(exc))
        finally:
            if self.quelle_laufend == "browser":
                await self.browser.setze_bedarf("kamera", False)

    def _idle(self) -> bool:
        return not self.fan.subs and not self.cfg.bewegung and time.monotonic() - self._last_use > IDLE_STOP_S

    def _bild(self, frame: bytes):
        self.last_frame, self.last_ts = frame, time.time()
        self.frames += 1
        self.fan.push(frame)

    async def _run_browser(self):
        while True:
            try:
                art, daten = await asyncio.wait_for(self.browser.bilder.get(), BROWSER_TIMEOUT_S)
            except asyncio.TimeoutError as exc:
                raise HardwareError("Browser liefert keine Bilder (Kamera gesperrt oder Seite im Hintergrund?)") from exc
            if art == "jpeg" and daten[:2] == b"\xff\xd8":
                self._bild(daten)
            elif art == "grau" and len(daten) == MOTION_W * MOTION_H:
                self._grau(daten)
            if self._idle():
                break

    async def _run_ffmpeg(self):
        if not shutil.which("ffmpeg"):
            raise HardwareError("ffmpeg fehlt")
        r, w = os.pipe()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._cmd(w), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, pass_fds=(w,))
            os.close(w)
            w = -1
            gray_reader = asyncio.StreamReader()
            loop = asyncio.get_running_loop()
            await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(gray_reader), os.fdopen(r, "rb", 0))
            r = -1
            gray_task = asyncio.create_task(self._read_gray(gray_reader))
            buf = bytearray()
            try:
                while True:
                    chunk = await self._proc.stdout.read(65536)
                    if not chunk:
                        err = (await self._proc.stderr.read()).decode(errors="replace")
                        raise HardwareError(f"Kamera beendet: {err.strip()[:200]}")
                    buf += chunk
                    while True:
                        start = buf.find(b"\xff\xd8")
                        end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                        if start < 0 or end < 0:
                            break
                        frame = bytes(buf[start:end + 2])
                        del buf[:end + 2]
                        self._bild(frame)
                    if self._idle():
                        break
            finally:
                gray_task.cancel()
        finally:
            for fd in (r, w):
                if fd >= 0:
                    os.close(fd)
            if self._proc and self._proc.returncode is None:
                self._proc.kill()
                await self._proc.wait()
            self._proc = None

    async def _read_gray(self, reader: asyncio.StreamReader):
        size = MOTION_W * MOTION_H
        while True:
            try:
                gray = await reader.readexactly(size)
            except (asyncio.IncompleteReadError, asyncio.CancelledError):
                return
            self._grau(gray)

    def _grau(self, gray: bytes):
        if self.cfg.bewegung and self._prev_gray is not None and self.on_motion:
            score = motion_score(self._prev_gray, gray)
            now = time.monotonic()
            if score >= self.cfg.bewegung_schwelle and now - self._last_motion >= self.cfg.bewegung_pause_s:
                self._last_motion = now
                _im_hintergrund(self.on_motion(round(score, 1)))
        self._prev_gray, self._gray_ts = gray, time.monotonic()

    def graubild(self) -> bytes | None:
        """Aktuelles Graustufenbild (64×48) oder None, wenn keines vorliegt, das zum aktuellen Bild passt."""
        return self._prev_gray if time.monotonic() - self._gray_ts < GRAU_FRISCH_S else None

    async def snapshot(self, timeout: float = 10.0) -> bytes:
        self.ensure()
        if self.last_frame and time.time() - self.last_ts < 1.0:
            return self.last_frame
        q = self.fan.add()
        try:
            return await asyncio.wait_for(q.get(), timeout)
        except asyncio.TimeoutError as exc:
            raise HardwareError(self.fehler or "Kamera liefert kein Bild") from exc
        finally:
            self.fan.remove(q)

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def neu_oeffnen(self):
        await self.stop()
        self._prev_gray = None
        self._task = asyncio.create_task(self._run())


# --------------------------------------------------------------------------- Lautsprecher
# Hintergrund-Aufgaben festhalten: asyncio hält nur schwache Referenzen, ohne diese Menge
# könnte ein Transkript- oder Bewegungs-Ereignis mitten in der Ausführung verschwinden.
_hintergrund: set[asyncio.Task] = set()


def _im_hintergrund(coro) -> asyncio.Task:
    t = asyncio.create_task(coro)
    _hintergrund.add(t)
    t.add_done_callback(_hintergrund.discard)
    return t


@dataclass(order=True)
class _Playback:
    prio: int
    seq: int
    pcm: bytes = field(compare=False)
    volume: float = field(compare=False)
    script: str = field(compare=False)
    done: asyncio.Future = field(compare=False)
    sprache: bool = field(default=False, compare=False)   # gesprochener Text (nicht Testton, Musik …)
    sitzung: str = field(default="", compare=False)       # Antwort, zu der dieser Satz gehört


class Lautsprecher:
    def __init__(self, cfg: LautsprecherConfig, sim_dir: Path):
        self.cfg = cfg
        self.sim_dir = sim_dir
        self.browser: BrowserGeraete | None = None
        self.queue: asyncio.PriorityQueue[_Playback] = asyncio.PriorityQueue()
        self._seq = 0
        self._worker: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self.current: dict | None = None
        self.played: list[dict] = []           # Protokoll der letzten Wiedergaben
        self.gehoert: dict[str, float] = {}    # Antwort (Sitzung) → so viele Sekunden davon waren zu hören
        self.ende = 0.0                        # monotonic: Ende der letzten Wiedergabe
        self.sprache_ende = 0.0                # … der letzten gesprochenen (Gespräch läuft danach ohne Weckwort weiter)

    def spricht(self) -> bool:
        """Wiedergabe läuft, wartet oder ist gerade erst zu Ende (Nachhall)."""
        return self.spielt() or time.monotonic() - self.ende < NACHLAUF_S

    def spielt(self) -> bool:
        return bool(self.current) or not self.queue.empty()

    def redet(self) -> bool:
        """Es ist gesprochener Text zu hören (oder eben noch)."""
        return bool(self.current and self.current.get("sprache")) or time.monotonic() - self.sprache_ende < NACHLAUF_S

    def nachhall(self) -> bool:
        """Alles gespielt, aber noch in der Echo-Frist danach."""
        return not self.spielt() and time.monotonic() - self.ende < NACHLAUF_S

    def status(self) -> dict:
        return {"aktiv": self.cfg.aktiv, "quelle": self.cfg.quelle, "lautstaerke": self.cfg.lautstaerke,
                "quelle_aktiv": _aktive_quelle(self.cfg, "lautsprecher", self.browser),
                "browser_vorrang": self.cfg.browser_vorrang,
                "spielt": self.current, "warteschlange": self.queue.qsize()}

    async def play(self, audio: bytes, script: str, prioritaet: int = 5, lautstaerke: float = 1.0,
                   warten: bool = True, sprache: bool = False, sitzung: str = "") -> dict:
        if not _lautsprecher_an(self.cfg, self.browser):
            raise HardwareError("Lautsprecher ist nicht aktiviert")
        pcm = await to_pcm(audio)
        if not pcm:
            raise HardwareError("Keine Audiodaten")
        vol = max(0.0, min(self.cfg.lautstaerke * float(lautstaerke), self.cfg.max_lautstaerke))
        self._seq += 1
        item = _Playback(int(prioritaet), self._seq, pcm, vol, script, asyncio.get_running_loop().create_future(),
                         sprache, sitzung)
        await self.queue.put(item)
        if not self._worker or self._worker.done():
            self._worker = asyncio.create_task(self._work())
            await asyncio.sleep(0)       # Wiedergabe beginnt sofort mit dem ersten Stück
        info ={"dauer_s": round(len(pcm) / (RATE * 2), 2), "position": self.queue.qsize()}
        if warten:
            await item.done
            info["gespielt"] = True
        return info

    async def _work(self):
        while not self.queue.empty():
            item = await self.queue.get()
            self.current = {"skript": item.script, "prioritaet": item.prio,
                            "dauer_s": round(len(item.pcm) / (RATE * 2), 2), "seit": time.time(),
                            "sprache": item.sprache, "sitzung": item.sitzung}
            try:
                try:
                    await self._output(item.pcm, item.volume, item.sprache)
                except HardwareError:            # mitten im Satz abgerissen: nach der Rückkehr diesen Satz noch einmal
                    if self.current.get("abgebrochen") or not (self.browser and self.browser.vermisst("lautsprecher")):
                        raise
                    await self._output(item.pcm, item.volume, item.sprache)
                self.played.append({"skript": item.script, "prioritaet": item.prio, "ts": time.time(),
                                    "dauer_s": self.current["dauer_s"]})
                self.played = self.played[-50:]
                if not item.done.done():
                    item.done.set_result(True)
            except Exception as exc:  # noqa: BLE001
                _melden("Lautsprecher", str(exc))
                if not item.done.done():
                    item.done.set_exception(HardwareError(f"Wiedergabe fehlgeschlagen: {exc}"))
                    item.done.exception()        # wartet niemand darauf, reicht die Meldung im Protokoll
            finally:
                if item.sitzung:
                    s = self.current["dauer_s"]
                    if self.current.get("abgebrochen"):
                        s = min(s, time.time() - self.current["seit"])
                    self.gehoert[item.sitzung] = self.gehoert.pop(item.sitzung, 0.0) + s
                    for alt in list(self.gehoert)[:-50]:
                        del self.gehoert[alt]
                self.current = None
                self.ende = time.monotonic()
                if item.sprache:
                    self.sprache_ende = self.ende

    async def _output(self, pcm: bytes, volume: float, sprache: bool = False):
        if self.browser and (self.cfg.quelle == "browser" or not self.cfg.aktiv):
            await self.browser.abwarten("lautsprecher")
        if not _eingeschaltet(self.cfg, "lautsprecher", self.browser):
            raise HardwareError("Lautsprecher wurde ausgeschaltet")      # nie auf den des Rechners ausweichen
        quelle = effektive_quelle(self.cfg, "lautsprecher", self.browser)
        if quelle == "browser":
            await self.browser.abspielen(pcm, volume, sprache)
            return
        if quelle == "sim":
            self.sim_dir.mkdir(parents=True, exist_ok=True)
            scaled = struct.pack(f"<{len(pcm) // 2}h", *(max(-32768, min(32767, int(s * volume)))
                                                          for s in struct.unpack(f"<{len(pcm) // 2}h", pcm)))
            (self.sim_dir / "letzte_wiedergabe.wav").write_bytes(pcm_to_wav(scaled))
            await asyncio.sleep(min(len(pcm) / (RATE * 2), 0.5))   # verkürzte Simulation
            return
        if not shutil.which("ffmpeg"):
            raise HardwareError("ffmpeg fehlt")
        self._proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1",
            "-i", "pipe:0", "-af", f"volume={volume:.2f}", "-f", quelle, self.cfg.geraet,
            stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, err = await self._proc.communicate(pcm)
        rc = self._proc.returncode
        self._proc = None
        if rc not in (0, -9):
            raise HardwareError(err.decode(errors="replace")[:200])

    async def stop_current(self) -> bool:
        if self._proc and self._proc.returncode is None:
            self._proc.kill()
            return True
        if self.browser and self.current:
            return await self.browser.stoppen()
        return False

    async def verstummen(self, sitzung: str | None = None) -> set[str]:
        """Gesprochenes sofort beenden – alles oder nur die Sätze einer Antwort. Musik und Töne laufen weiter.
        Liefert die betroffenen Antworten."""
        betroffen, bleibt = set(), []
        while not self.queue.empty():
            item = self.queue.get_nowait()
            if item.sprache and sitzung in (None, item.sitzung):
                betroffen.add(item.sitzung)
                if not item.done.done():
                    item.done.set_result(False)
            else:
                bleibt.append(item)
        for item in bleibt:
            self.queue.put_nowait(item)
        if self.current and self.current.get("sprache") and sitzung in (None, self.current.get("sitzung")):
            betroffen.add(self.current["sitzung"])
            self.current["abgebrochen"] = True
            await self.stop_current()
        return betroffen

    async def stop(self):
        await self.stop_current()
        if self._worker:
            self._worker.cancel()
        # Wartende Aufrufer (play mit warten=True) nicht ewig hängen lassen
        while not self.queue.empty():
            item = self.queue.get_nowait()
            if not item.done.done():
                item.done.set_exception(HardwareError("Lautsprecher gestoppt"))
                item.done.exception()


# --------------------------------------------------------------------------- STT
class STT:
    def __init__(self, cfg: STTConfig, modelle: Modelle | None = None):
        self.cfg = cfg
        self.modelle = modelle
        self.letzter_fehler = ""
        self._abgewiesen = False               # Zugang abgelehnt: bleibt, bis sich etwas ändert
        self._fehler_folge, self._fehler_zeit = 0, 0.0
        self._lokal: Worker | None = None

    STOERUNG_AB = 2                            # einzelne Aussetzer sind keine Störung …
    STOERUNG_S = 300                           # … und alte auch nicht mehr

    def gestoert(self, mikrofon_an: bool = True) -> str:
        """Anhaltende Störung für die Anzeige ("" = keine). Vorübergehende Fehler zählen erst mehrfach in Folge
        und nur, solange zugehört wird – ohne Mikrofon käme kein Erfolg mehr, der sie wieder löscht."""
        if self._abgewiesen:
            return self.letzter_fehler
        frisch = time.monotonic() - self._fehler_zeit < self.STOERUNG_S
        return self.letzter_fehler if mikrofon_an and frisch and self._fehler_folge >= self.STOERUNG_AB else ""

    def fehler_loeschen(self):
        self.letzter_fehler, self._abgewiesen, self._fehler_folge = "", False, 0

    def _fehler(self, text: str, abgewiesen: bool = False):
        self.letzter_fehler, self._abgewiesen = text, abgewiesen
        self._fehler_folge, self._fehler_zeit = self._fehler_folge + 1, time.monotonic()

    def status(self) -> dict:
        return {"anbieter": self.cfg.anbieter or "keiner", "url": self.cfg.url, "sprache": self.cfg.sprache,
                "lokal_modell": self.cfg.lokal_modell, "lokal_geladen": bool(self._lokal and self._lokal.laeuft),
                "token_gesetzt": bool(self.cfg.token), "letzter_fehler": self.letzter_fehler}

    async def _lokal_erkennen(self, pcm: bytes, sprache: str | None) -> str:
        """faster-whisper im Hilfsprozess; das Modell lädt beim ersten Gebrauch (feste Revision)."""
        import importlib.util
        if importlib.util.find_spec("faster_whisper") is None:
            raise HardwareError("faster-whisper ist nicht installiert (Image neu bauen oder Aktualisierung abwarten)")
        if self.modelle is None:
            raise HardwareError("Kein Modellverzeichnis")
        args = [str(self.modelle.verzeichnis), self.cfg.lokal_modell, *WHISPER[self.cfg.lokal_modell]]
        if self._lokal and self._lokal.args != args:
            await self._lokal.stop()
            self._lokal = None
        if self._lokal is None:
            # Erster Start lädt das Modell (bis ~1,5 GB) – großzügige Frist
            self._lokal = Worker("controller.stt_worker", args, leerlauf_s=1800, timeout_s=900, name="Spracherkennung")
        try:
            out = await self._lokal.anfrage({"pcm_base64": base64.b64encode(pcm).decode(),
                                             "sprache": sprache or self.cfg.sprache})
        except WorkerFehler as exc:
            raise HardwareError(f"Lokale Spracherkennung: {exc}") from exc
        return str(out.get("text") or "")

    async def stop(self):
        if self._lokal:
            await self._lokal.stop()

    async def transcribe(self, audio: bytes, sprache: str | None = None) -> str:
        if not self.cfg.anbieter:
            raise HardwareError("Kein STT konfiguriert")
        pcm = await to_pcm(audio)
        if pcm and self.cfg.anbieter != "fake":
            pcm = await asyncio.to_thread(nur_stimme, pcm)       # Geräusche gar nicht erst zum Dienst schicken
        if not pcm:
            return ""
        try:
            if self.cfg.anbieter == "fake":
                text = f"Erkannt: {len(pcm) / (RATE * 2):.1f} Sekunden"
            elif self.cfg.anbieter == "openai":
                text = await self._openai(pcm, sprache)
            elif self.cfg.anbieter == "lokal":
                text = await self._lokal_erkennen(pcm, sprache)
            else:
                text = await self._fern(pcm, sprache)
        except HardwareError as exc:
            self._fehler(str(exc), "lehnt den Zugang ab" in str(exc))
            raise
        except Exception as exc:  # noqa: BLE001
            code = getattr(getattr(exc, "response", None), "status_code", None)
            if code in (401, 403):
                self._fehler(self._abgelehnt(code), True)
            elif isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
                self._fehler("Der Dienst hat nicht rechtzeitig geantwortet")
            else:
                hinweis = await netz.filter_hinweis(self.cfg.url) if isinstance(exc, (OSError, httpx.ConnectError)) else ""
                self._fehler(f"{type(exc).__name__}: {exc}"[:300] + hinweis)
            raise HardwareError(f"STT fehlgeschlagen: {self.letzter_fehler}") from exc
        self.fehler_loeschen()
        return text

    @staticmethod
    def _abgelehnt(code: int) -> str:
        return (f"Der Dienst lehnt den Zugang ab (HTTP {code}) – Token prüfen unter "
                "Konfiguration → Hardware → Spracherkennung")

    def _ssl(self):
        """Mit Anker: Vertrauen allein in das hinterlegte Server-Zertifikat (keine fremde CA)."""
        import ssl
        if not self.cfg.cert_file:
            return None
        with open(self.cfg.cert_file) as fh:
            return ssl.create_default_context(cadata=fh.read())

    async def _openai(self, pcm: bytes, sprache: str | None) -> str:
        url = self.cfg.url.rstrip("/") + "/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {}
        async with httpx.AsyncClient(timeout=self.cfg.timeout, verify=self._ssl() or True) as c:
            r = await c.post(url, headers=headers,
                             data={"model": self.cfg.modell, "language": sprache or self.cfg.sprache},
                             files={"file": ("aufnahme.wav", pcm_to_wav(pcm), "audio/wav")})
        if r.status_code in (401, 403):
            raise HardwareError(self._abgelehnt(r.status_code))
        if r.status_code >= 400:
            raise HardwareError(f"STT-Fehler {r.status_code}: {r.text[:200]}")
        return str(r.json().get("text", "")).strip()

    async def _fern(self, pcm: bytes, sprache: str | None) -> str:
        """DP-SwyxAgent STT WebSocket Protocol (wie jarvis ``stt_fern``)."""
        import websockets

        url = self.cfg.url
        if not url.startswith(("ws://", "wss://")):
            raise HardwareError("STT-Adresse muss mit ws:// oder wss:// beginnen")
        headers = {"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token and url.startswith("wss://") else {}
        session = "lifespace-" + uuid.uuid4().hex[:12]
        deadline = time.monotonic() + 20 + len(pcm) / (RATE * 2)
        texts: list[str] = []
        piece = RATE * 2 // 4

        extra = {"ssl": self._ssl()} if url.startswith("wss://") and self.cfg.cert_file else {}
        async with websockets.connect(url, open_timeout=5, max_size=2 ** 22, ping_interval=None,
                                      additional_headers=headers, **extra) as ws:
            async def read(until: float) -> dict:
                m = json.loads(await asyncio.wait_for(ws.recv(), max(0.1, until - time.monotonic())))
                if m.get("type") == "error":
                    raise HardwareError("STT-Dienst meldet: " + str(m.get("message") or "Fehler")[:200])
                return m

            await ws.send(json.dumps({"type": "start", "sessionId": session, "language": sprache or self.cfg.sprache,
                                      "sampleRate": RATE, "channels": 1, "format": "pcm_s16le"}))
            while (await read(deadline)).get("type") != "ready":
                pass
            parts = [pcm[i:i + piece] for i in range(0, len(pcm), piece)]
            for nr, part in enumerate(parts, 1):
                await ws.send(json.dumps({"type": "audio", "sessionId": session, "sequence": nr,
                                          "pcmBase64": base64.b64encode(part).decode(),
                                          "endOfUtterance": nr == len(parts)}))
            while True:
                m = await read(deadline)
                if m.get("type") == "final":
                    texts.append(str(m.get("text") or "").strip())
                    break
            await ws.send(json.dumps({"type": "stop", "sessionId": session}))
            try:
                stop_until = time.monotonic() + 5
                while True:
                    m = await read(stop_until)
                    if m.get("type") == "final":
                        texts.append(str(m.get("text") or "").strip())
                    elif m.get("type") == "stopped":
                        break
            except (asyncio.TimeoutError, HardwareError):
                pass
        return " ".join(t for t in texts if t).strip()


# --------------------------------------------------------------------------- Hub
class HardwareHub:
    def __init__(self, cfg: HardwareConfig, data_dir: Path, publish=None):
        self.cfg = cfg
        self.publish = publish                 # async (topic, data)
        self.modelle = Modelle(data_dir / "modelle")
        self.stt = STT(cfg.stt, self.modelle)
        self.tts = TTS(cfg.tts, self.modelle)
        self.vision = Vision(cfg.vision, self.modelle)
        self.sprecher = Sprecher(self.modelle, data_dir / "stimmprofil.json")
        self._sagen_lock = asyncio.Lock()
        self.mikrofon = Mikrofon(cfg.mikrofon, on_utterance=self._utterance)
        self.kamera = Kamera(cfg.kamera, on_motion=self._motion)
        self.lautsprecher = Lautsprecher(cfg.lautsprecher, data_dir / "lautsprecher")
        self.browser = BrowserGeraete(on_wechsel=self._browser_wechsel)
        self.browser.kamera = cfg.kamera
        self._messen = lambda art, wert, daten=None: None
        self._frage_ende = 0.0                         # Ende des letzten an mich gerichteten Satzes, auf den noch kein Ton kam
        for geraet in (self.mikrofon, self.kamera, self.lautsprecher):
            geraet.browser = self.browser
        self.mikrofon.stumm = self.lautsprecher.spricht
        self.mikrofon.nachhall = self.lautsprecher.nachhall
        self.mikrofon.einwurf_moeglich = self._einwurf_moeglich
        self.mikrofon.mithoeren.pruefen = self._einwurf_pruefen
        self.mikrofon.on_einwurf = self.unterbrechen
        self.mikrofon.on_vorab = self._vorab_erkennen
        self._vorab: asyncio.Task | None = None        # Erkennung, die schon vor dem sicheren Satzende läuft
        self._erkennt = 0                              # Äußerungen, deren Text noch fehlt
        self._angesprochen = 0.0                       # monotonic: zuletzt an das System Gerichtetes verstanden
        self._satzende = 0.0                           # … Ende der Aufnahme, die es enthielt
        self._gesagt: deque[tuple[float, str]] = deque(maxlen=20)   # was das System selbst sprach (Echo erkennen)
        self._unterbrechungen = 0
        self._beendet: deque[str] = deque(maxlen=100)  # Antworten, die nicht weitergesprochen werden
        self._sitzung = ""                             # Antwort, die zuletzt zu hören war
        self._stimm_hoerer: list[asyncio.Queue] = []  # Stimmtest: bekommt auch das Verworfene, mit Messwert
        self._stimme_nachziehen()
        self._test_hoerer: list[asyncio.Queue] = []   # Weckwort-Test: Gehörtes geht NUR dorthin, nicht an Skripte

    @property
    def messen(self):
        return self._messen

    @messen.setter
    def messen(self, notieren):
        """``notieren(art, wert, daten)`` – eine gestörte Messung darf das Gespräch nie stören."""
        def sicher(art, wert, daten=None):
            try:
                notieren(art, wert, daten)
            except Exception:  # noqa: BLE001
                log.exception("Messung %s", art)
        self._messen = self.browser.messen = sicher

    async def reconfigure(self, cfg: HardwareConfig):
        """Neue Einstellungen übernehmen; geänderte oder abgeschaltete Geräte neu öffnen bzw. schließen."""
        old = self.cfg
        self.cfg = cfg
        if old.stt != cfg.stt:
            self.stt.fehler_loeschen()         # galt nur für die alte Einstellung
        self.stt.cfg = cfg.stt
        self.tts.cfg = cfg.tts
        self.vision.cfg = cfg.vision
        if not cfg.vision.aktiv:
            await self.vision.stop()
        if not cfg.tts.aktiv:
            await self.tts.stop()
        self.lautsprecher.cfg = cfg.lautsprecher
        if old.mikrofon != cfg.mikrofon:
            await self.mikrofon.stop()
        self.mikrofon.cfg = cfg.mikrofon
        self._stimme_nachziehen()
        if old.kamera != cfg.kamera:
            await self.kamera.stop()
        self.kamera.cfg = cfg.kamera
        if old.kamera != cfg.kamera:
            await self.browser.konfig_senden(cfg.kamera)
        await self.start()

    async def start(self):
        """Dauerdienste starten (Lauschen, Bewegungserkennung)."""
        if self.cfg.mikrofon.aktiv and self.cfg.mikrofon.zuhoeren or self.browser.im_gespraech():
            self.mikrofon.ensure()
            if self.nur_meine():
                _im_hintergrund(self.sprecher.vorwaermen())
        if self.cfg.kamera.aktiv and self.cfg.kamera.bewegung:
            self.kamera.ensure()

    async def stop(self):
        await self.browser.schliessen()
        await self.mikrofon.stop()
        await self.kamera.stop()
        await self.lautsprecher.stop()
        await self.tts.stop()
        await self.vision.stop()
        await self.sprecher.stop()
        await self.stt.stop()

    AUSREDEN_S = 8.0                  # höchstens so lange warten (Dauergeräusch darf nicht stumm schalten)

    async def _ausreden_lassen(self):
        """Nicht ins Wort fallen: Während der Ausgabe hört das Mikrofon nicht hin, ein laufender Satz ginge verloren."""
        ende = time.monotonic() + self.AUSREDEN_S
        while self.mikrofon.im_satz and not self.lautsprecher.spielt() and time.monotonic() < ende:
            await asyncio.sleep(0.05)

    async def _nachtrag(self) -> bool:
        """Spricht der Mensch weiter, bevor die Antwort zu hören ist? Dann ausreden lassen und verstehen – war es an das
        System gerichtet, ist die Antwort überholt: Sie kennt nur die halbe Frage."""
        seit = time.monotonic()
        await self._ausreden_lassen()
        ende = time.monotonic() + self.AUSREDEN_S
        while self._erkennt and not self.lautsprecher.spielt() and time.monotonic() < ende:
            await asyncio.sleep(0.05)
        return self._angesprochen > seit

    GESAGT_S = 60.0                   # so lange kann Gesprochenes noch als Echo auftauchen

    def _einwurf_moeglich(self) -> bool:
        return bool(self.cfg.mikrofon.unterbrechen and self.cfg.stt.anbieter and self.lautsprecher.redet())

    # -- nur die eingesprochene Stimme
    def nur_meine(self) -> bool:
        return self.cfg.mikrofon.nur_meine_stimme and self.sprecher.eingerichtet

    def _stimme_nachziehen(self):
        self.mikrofon.ist_meine = self._ist_meine if self.nur_meine() else None

    async def _ist_meine(self, pcm: bytes) -> bool | None:
        try:
            return (await self.sprecher.pruefen(pcm, self.cfg.mikrofon.stimm_schwelle)).ich
        except SprecherFehler:
            return None

    async def stimme_anlernen(self, sekunden: float) -> dict:
        """Einmal vorlesen; solange geht nichts davon an Skripte."""
        async with self.test_lauschen():
            try:
                return await self.sprecher.anlernen(await self.mikrofon.record(sekunden))
            except SprecherFehler as exc:
                raise HardwareError(str(exc)) from exc
            finally:
                self._stimme_nachziehen()

    async def stimme_vom_verbund(self, profile: list[dict]):
        if await self.sprecher.vom_verbund(profile):
            self._stimme_nachziehen()
            if self.nur_meine() and self.mikrofon.running:
                _im_hintergrund(self.sprecher.vorwaermen())

    def stimme_loeschen(self):
        self.sprecher.loeschen()
        self._stimme_nachziehen()

    async def _einwurf_pruefen(self, pcm: bytes) -> str:
        if self.nur_meine():
            meine = await self._ist_meine(pcm[-int(1.6 * RATE) * 2:])
            if not meine:
                return "fremd" if meine is False and len(pcm) >= einwuerfe.FREMD_AB_MS * RATE * 2 // 1000 else "nein"
        try:
            text = await self.stt.transcribe(pcm_to_wav(pcm))
        except HardwareError as exc:
            log.warning("Einwurf nicht erkannt: %s", exc)
            return "nein"
        mic = self.cfg.mikrofon
        return einwuerfe.bewerten(text, self._eigenes(),
                                  lambda t: weckwort_gefunden(t, mic.weckwort, mic.weckwort_aehnlichkeit))

    def _eigenes(self) -> list[str]:
        return [t for ts, t in self._gesagt if time.monotonic() - ts < self.GESAGT_S or self.lautsprecher.redet()]

    async def unterbrechen(self) -> bool:
        """Sprachausgabe sofort beenden (jemand redet dazwischen oder drückt „stoppen“); auch schon eingereihte und
        gerade entstehende Sätze sind hinfällig."""
        redete = self.lautsprecher.spielt() or self._sagen_lock.locked()
        self._unterbrechungen += 1
        betroffen = await self.lautsprecher.verstummen() | {self._sitzung}
        sitzungen = [s for s in betroffen if s and s not in self._beendet]
        self._beendet.extend(sitzungen)
        await self._emit("gespraech.unterbrochen", {"sitzungen": sitzungen})
        return redete

    async def beenden(self, sitzung: str):
        """Eine Antwort nicht weitersprechen (z. B. weil sie überholt ist)."""
        if sitzung and sitzung not in self._beendet:
            self._beendet.append(sitzung)
            await self.lautsprecher.verstummen(sitzung)

    async def ausgesprochen(self, sitzung: str = "") -> dict:
        """Wartet, bis alles gesprochen ist. ``unterbrochen``: die Antwort wurde nicht zu Ende gesprochen;
        ``gehoert_s``: so viel davon war zu hören."""
        sprecher = self.lautsprecher
        while (sprecher.spielt() or self._sagen_lock.locked()) and (
                sitzung not in self._beendet or (sprecher.current or {}).get("sitzung") == sitzung):
            await asyncio.sleep(0.05)
        return {"unterbrochen": bool(sitzung) and sitzung in self._beendet,
                "gehoert_s": round(sprecher.gehoert.get(sitzung, 0.0), 2)}

    async def sagen(self, text: str, script: str, prioritaet: int = 3, warten: bool = True, beginn=None,
                    sitzung: str = "") -> dict:
        """Text sprechen: satzweise erzeugen und in die Warteschlange des Lautsprechers stellen.
        Gleichzeitige Ansagen werden nacheinander gesprochen, nie verschränkt. ``beginn`` (async) wird einmal
        aufgerufen, sobald der erste Satz eingereiht ist – bei einem Fehler davor also nie. ``sitzung``: Kennung einer
        Antwort, die in mehreren Aufrufen Satz für Satz kommt. Fällt jemand ins Wort, steht ``unterbrochen`` im
        Ergebnis (auch bei allen weiteren Sätzen dieser Antwort); ``ueberholt``: Der Mensch sprach weiter, bevor
        davon etwas zu hören war – die Antwort kennt nur die halbe Frage."""
        if not _lautsprecher_an(self.cfg.lautsprecher, self.browser):
            raise HardwareError("Lautsprecher ist nicht aktiviert")
        start, dauer, letzte = time.monotonic(), 0.0, None
        unterbrechungen, ueberholt = self._unterbrechungen, False

        def vorbei() -> bool:
            return unterbrechungen != self._unterbrechungen or bool(sitzung and sitzung in self._beendet)

        def abgebrochen() -> dict:
            return {"gesprochen": letzte is not None, "unterbrochen": True, "ueberholt": ueberholt, "dauer_s": round(dauer, 2)}
        async with self._sagen_lock:
            if vorbei():
                return abgebrochen()
            try:
                # aclosing: bei einem Abbruch die Spracherzeugung sofort freigeben, nicht erst beim Aufräumen
                async with contextlib.aclosing(self.tts.saetze_erzeugen(text)) as saetze:
                    async for wav in saetze:
                        if letzte is None and sitzung and sitzung != self._sitzung:
                            if (ueberholt := await self._nachtrag()):
                                await self.beenden(sitzung)
                        elif letzte is None:
                            await self._ausreden_lassen()
                        if vorbei():
                            return abgebrochen()
                        if letzte is None:
                            self._gesagt.append((time.monotonic(), text))
                            self._sitzung = sitzung
                        info = await self.lautsprecher.play(wav, script, prioritaet, 1.0, False, sprache=True,
                                                            sitzung=sitzung)
                        dauer += info["dauer_s"]
                        if letzte is None and sitzung and self._frage_ende:
                            wartezeit, self._frage_ende = time.monotonic() - self._frage_ende, 0.0
                            if wartezeit < ANTWORT_MAX_S:
                                self._messen("antwortzeit", wartezeit)
                        if letzte is None and beginn:
                            await beginn()
                        letzte = self.lautsprecher.queue.qsize()
            except TTSFehler as exc:
                raise HardwareError(str(exc)) from exc
            if letzte is None:
                return {"gesprochen": False, "dauer_s": 0}
            if warten:                 # bis die Warteschlange leer und die letzte Wiedergabe beendet ist
                while self.lautsprecher.current or not self.lautsprecher.queue.empty():
                    await asyncio.sleep(0.05)
                if vorbei():
                    return abgebrochen()
        return {"gesprochen": True, "dauer_s": round(dauer, 2), "erzeugt_s": round(time.monotonic() - start, 2)}

    async def _browser_wechsel(self):
        """Browser verbunden oder getrennt: laufende Geräte mit geänderter Quelle neu öffnen."""
        for geraet, name in ((self.mikrofon, "mikrofon"), (self.kamera, "kamera")):
            neu = _aktive_quelle(geraet.cfg, name, self.browser)
            if geraet.running and not _eingeschaltet(geraet.cfg, name, self.browser):
                await geraet.stop()              # nur für das Gespräch offen gewesen – nie auf ein anderes Gerät ausweichen
            elif geraet.running and geraet.quelle_laufend != neu:
                await geraet.neu_oeffnen()
        await self.start()

    def kann_sprechen(self) -> bool:
        """Ist der Lautsprecher an und gibt es eine Stimme? Dann spricht der Geist jede Antwort."""
        return bool(self.cfg.tts.aktiv and _lautsprecher_an(self.cfg.lautsprecher, self.browser)
                    and (_aktive_quelle(self.cfg.lautsprecher, "lautsprecher", self.browser)
                         or self.browser.vermisst("lautsprecher")))

    def bereit(self) -> dict[str, bool]:
        """Welche Geräte ein Skript jetzt wirklich benutzen könnte."""
        return {n: bool(_eingeschaltet(c, n, self.browser) and _aktive_quelle(c, n, self.browser))
                for n, c in (("mikrofon", self.cfg.mikrofon), ("kamera", self.cfg.kamera), ("lautsprecher", self.cfg.lautsprecher))}

    def status(self) -> dict:
        hoert = bool(_eingeschaltet(self.cfg.mikrofon, "mikrofon", self.browser) and _aktive_quelle(self.cfg.mikrofon, "mikrofon", self.browser))
        return {"mikrofon": self.mikrofon.status(), "kamera": self.kamera.status(),
                "lautsprecher": self.lautsprecher.status(),
                "stt": {**self.stt.status(), "gestoert": self.stt.gestoert(hoert) or (hoert and self.nur_meine() and self.sprecher.fehler) or ""},
                "stimme": {**self.sprecher.status(), "wirkt": self.nur_meine()},
                "tts": self.tts.status(), "vision": self.vision.status(), "modelle": self.modelle.status(),
                "browser": self.browser.status()}

    async def _emit(self, topic: str, data: dict):
        if self.publish:
            try:
                await self.publish(topic, data)
            except Exception:  # noqa: BLE001
                log.exception("Ereignis %s", topic)

    def im_gespraech(self, beginn: float) -> bool:
        """Beginnt eine Äußerung (monotonic) kurz nach einer gesprochenen Antwort, gehört sie noch zum Gespräch:
        dann ist kein Weckwort nötig (``gespraech_nachlauf_s``)."""
        ende = self.lautsprecher.sprache_ende
        return ende > 0 and -NACHLAUF_S - 1.0 <= beginn - ende <= self.cfg.mikrofon.gespraech_nachlauf_s

    @contextlib.asynccontextmanager
    async def test_lauschen(self, stimme: bool = False):
        """Weckwort-Test: hört zu (auch ohne „dauerhaft zuhören“) und liefert jedes Transkript in die Warteschlange.
        Solange ein Test läuft, bekommen Skripte nichts davon – der Geist antwortet nicht auf den Test."""
        if not self.cfg.stt.anbieter:
            raise HardwareError("Keine Spracherkennung eingerichtet (Konfiguration → Hardware → Spracherkennung)")
        self.browser.tests += 1                # das Mikrofon dieses Browsers genügt, auch wenn es sonst aus ist
        try:
            async with self._lauschen(self._stimm_hoerer if stimme else self._test_hoerer) as q:
                yield q
        finally:
            self.browser.tests -= 1
            if not _eingeschaltet(self.cfg.mikrofon, "mikrofon", self.browser):
                await self.mikrofon.stop()

    @contextlib.asynccontextmanager
    async def _lauschen(self, hoerer: list):
        if not _eingeschaltet(self.cfg.mikrofon, "mikrofon", self.browser):
            raise HardwareError("Mikrofon ist nicht aktiviert")
        try:
            effektive_quelle(self.cfg.mikrofon, "mikrofon", self.browser)
        except HardwareError as exc:
            raise HardwareError(f"{exc} – Mikrofon dieses Browsers oben in der Kopfzeile einschalten") from None
        q: asyncio.Queue = asyncio.Queue()
        hoerer.append(q)
        self.mikrofon.test_lauscher += 1
        try:
            self.mikrofon.ensure()
            yield q
        finally:
            self.mikrofon.test_lauscher -= 1
            hoerer.remove(q)

    def _vorab_erkennen(self, pcm: bytes | None):
        """In der Pause am (vermutlichen) Satzende schon erkennen: Bleibt es still, liegt der Text sofort vor. Spricht der
        Mensch weiter (``None``), war es umsonst."""
        if self._vorab:
            self._vorab.cancel()
            self._vorab = None
        if pcm is not None and self.cfg.stt.anbieter in VORAB_ANBIETER:
            self._vorab = _im_hintergrund(self._text(pcm))

    async def _text(self, pcm: bytes) -> tuple[str | None, Urteil | None]:
        """Text der Aufnahme (None = Erkennung gestört) und, wer sprach. Fremdes bekommt die Spracherkennung nie."""
        urteil = None
        if self.nur_meine() or (self._stimm_hoerer and self.sprecher.eingerichtet):
            try:
                urteil = await self.sprecher.pruefen(pcm, self.cfg.mikrofon.stimm_schwelle)
            except SprecherFehler as exc:        # lieber nichts als alles: Der Fehler steht im Dialog
                log.warning("%s", exc)
                return None, None
            if not urteil.ich:
                return "", urteil
            pcm = urteil.pcm
        try:
            return await self.stt.transcribe(pcm_to_wav(pcm)), urteil
        except HardwareError as exc:
            log.warning("Transkript: %s", exc)
            return None, urteil

    async def _utterance(self, pcm: bytes, einwurf: bool = False):
        vorab, self._vorab = self._vorab, None
        self._erkennt += 1
        try:
            await self._verstehen(pcm, einwurf, vorab)
        finally:
            self._erkennt -= 1

    async def _verstehen(self, pcm: bytes, einwurf: bool, vorab: asyncio.Task | None):
        ende = time.monotonic()
        beginn = ende - len(pcm) / (RATE * 2)
        test, stimmtest = list(self._test_hoerer), list(self._stimm_hoerer)
        if not test and not stimmtest:
            await self._emit("mikrofon.sprache", {"dauer_ms": len(pcm) * 1000 // (RATE * 2)})
        if not self.cfg.stt.anbieter:
            return
        if self.kann_sprechen():
            _im_hintergrund(self.tts.vorwaermen())       # gleich wird vermutlich geantwortet
        text, urteil = await vorab if vorab else (None, None)
        if text is None:                                 # keine Vorab-Erkennung oder sie schlug fehl
            text, urteil = await self._text(pcm)
        if stimmtest:
            if urteil and urteil.dauer_s:
                for q in stimmtest:
                    q.put_nowait({"ich": urteil.ich, "wert": urteil.wert, "dauer_s": urteil.dauer_s, "entfernt_s": urteil.entfernt_s,
                                  "text": name_richten(text or "", self.cfg.mikrofon.weckwort)})
            return
        if urteil and urteil.dauer_s and not test:
            self._messen("stimme", urteil.wert, {"ich": urteil.ich, "dauer_s": urteil.dauer_s})
        if text is None:
            return
        if test:
            for q in test:
                q.put_nowait(text)
            return
        if not text:
            return
        mic = self.cfg.mikrofon
        mit_weckwort = weckwort_gefunden(text, mic.weckwort, mic.weckwort_aehnlichkeit)
        noetig = weckwort_noetig(mic.weckwort)
        fortsetzung = self._satzende > 0 and -0.5 <= beginn - self._satzende <= FORTSETZUNG_S
        modus = self.browser.im_gespraech()              # Gesprächsknopf im Dialog: alles Gesagte ist an mich gerichtet
        folgefrage = not mit_weckwort and (modus or noetig and (einwurf or fortsetzung or self.im_gespraech(beginn)))
        if mit_weckwort or not noetig or modus or (folgefrage and not fortsetzung):
            self._satzende = ende                        # (eine Fortsetzung verlängert sich nicht endlos selbst)
        if mit_weckwort or folgefrage or not noetig:
            self._angesprochen = time.monotonic()
            self._frage_ende = ende - self.cfg.mikrofon.stille_ms / 1000
        zusatz = {"einwurf": True} if einwurf else {}
        if einwurf and einwuerfe.nur_stopp(ohne_weckwort(text, mic.weckwort, mic.weckwort_aehnlichkeit)):
            zusatz["nur_stopp"] = True                   # verstummt ist es schon – darauf ist nichts zu sagen
        await self._emit("mikrofon.transkript", {"text": name_richten(text, mic.weckwort), "angesprochen": mit_weckwort or folgefrage,
                                                 "folgefrage": folgefrage, "weckwort_noetig": noetig, **zusatz})
        if mit_weckwort:
            await self._emit("mikrofon.weckwort", {"text": text, "weckwort": self.cfg.mikrofon.weckwort, **zusatz})

    async def _motion(self, staerke: float):
        await self._emit("kamera.bewegung", {"staerke": staerke})
