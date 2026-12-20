"""Lokale Modelle für Bildanalyse, Sprachausgabe und Spracherkennung.

Der Controller lädt sie beim ersten Gebrauch nach ``data/modelle/`` – nur aus festen Quellen und nur
mit passender SHA-256-Prüfsumme (Whisper: feste Revision des Hugging-Face-Repositorys). Skripte laden
nie selbst Modelle; sie nutzen die Dienste des Controllers.

Herkunft und Lizenzen:
  YuNet (Gesichter finden), SFace (Gesichtsmerkmale), YOLOX-S (Personen finden) – OpenCV Zoo,
  MIT bzw. Apache 2.0.  Stimmen „thorsten“ und „kerstin“ – Piper-Stimmen, Datensätze CC0.  faster-whisper – MIT.
  Stimme „caro“ – Pocket TTS von Kyutai: Programm MIT, Modell CC BY 4.0 (Namensnennung: Kyutai),
  Stimmvorlage „caro_davy“ aus Voice-Zero (LibriVox), CC0.
  Stimmvergleich: CAM++ (3D-Speaker, Apache 2.0), gerechnet mit sherpa-onnx (Apache 2.0).
  Einbettungen: multilingual-e5-small (intfloat, MIT), int8-ONNX-Fassung von Xenova, feste Revision.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import platform
from dataclasses import dataclass
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
PIPER = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
E5 = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78"
QWEN05 = "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/resolve/7ae557604adf67be50417f59c2c2f167def9a775"
POCKET = ("https://huggingface.co/kyutai/pocket-tts-without-voice-cloning/resolve/"
          "0fc18535ef60b43603130f82832a2b6dbbe6b04b/languages/german")


def maschine() -> str:
    """Prozessorart in einheitlicher Schreibweise: „x86_64“, „aarch64“ (z. B. Raspberry Pi) …"""
    name = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(name, name)


@dataclass(frozen=True)
class Datei:
    pfad: str          # relativ zu data/modelle
    url: str
    sha256: str
    groesse: int


_POCKET_VERSION = "https://github.com/kyutai-labs/pocket-tts/releases/download/v4.0.1/pocket-tts-3.3.0-{}-unknown-linux-gnu.tar.gz"
# Fertiges Programm je Prozessorart (der Name enthält sie: ein umgezogenes data/ lädt die passende nach)
POCKET_PROGRAMM = {
    "x86_64": Datei("pocket/pocket-tts-3.3.0-x86_64.tar.gz", _POCKET_VERSION.format("x86_64"),
                    "9abff0aa138a804e44052952d8c3bdaae247fb267ca8f4b83fe178897d1a0559", 8_641_335),
    "aarch64": Datei("pocket/pocket-tts-3.3.0-aarch64.tar.gz", _POCKET_VERSION.format("aarch64"),
                     "2b9a727bffd86ea6d73370d675cbd91a7db118f11b7f5a60343c2d5da12b187a", 8_172_287),
}


KATALOG: dict[str, tuple[Datei, ...]] = {
    # Innensicht-Kern (0.11.38): kleines offenes Modell (Apache-2.0), dessen Aktivierungen gelesen werden
    "innensicht": (
        Datei("innensicht/model.safetensors", f"{QWEN05}/model.safetensors",
              "fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe", 988_097_824),
        Datei("innensicht/config.json", f"{QWEN05}/config.json",
              "18e18afcaccafade98daf13a54092927904649e1dd4eba8299ab717d5d94ff45", 659),
        Datei("innensicht/generation_config.json", f"{QWEN05}/generation_config.json",
              "e558847a8b4402616f1273797b015104dc266fe4b520056fca88823ba8f8ebe6", 242),
        Datei("innensicht/tokenizer.json", f"{QWEN05}/tokenizer.json",
              "c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539", 7_031_645),
        Datei("innensicht/tokenizer_config.json", f"{QWEN05}/tokenizer_config.json",
              "5b5d4f65d0acd3b2d56a35b56d374a36cbc1c8fa5cf3b3febbbfabf22f359583", 7_305),
    ),
    # Wer spricht? CAM++ aus 3D-Speaker (Apache-2.0), veröffentlicht vom Projekt sherpa-onnx
    "sprecher": (
        Datei("sprecher/campplus_zh_en_16k.onnx", "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
              "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
              "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b", 28_281_165),
    ),
    "einbettung": (
        Datei("einbettung/model_quantized.onnx", f"{E5}/onnx/model_quantized.onnx",
              "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193", 118_308_185),
        Datei("einbettung/tokenizer.json", f"{E5}/tokenizer.json",
              "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39", 17_082_730),
    ),
    "vision": (
        Datei("vision/face_detection_yunet_2023mar.onnx",
              f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
              "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4", 232_589),
        Datei("vision/face_recognition_sface_2021dec.onnx",
              f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
              "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79", 38_696_353),
        Datei("vision/object_detection_yolox_2022nov.onnx",
              f"{ZOO}/object_detection_yolox/object_detection_yolox_2022nov.onnx",
              "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063", 35_858_002),
    ),
    "stimme:de_DE-thorsten-high": (
        Datei("stimmen/de_DE-thorsten-high.onnx", f"{PIPER}/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx",
              "9df1c43c61149ef9b39e618e2b861fbe41e1fcea9390b2dac62e8761573ea4f1", 113_895_201),
        Datei("stimmen/de_DE-thorsten-high.onnx.json",
              f"{PIPER}/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx.json",
              "6de734444e4c3f9e33b7ebe2746dbc19b71e85f613e79c65acf623200b99a76a", 4_875),
    ),
    "stimme:de_DE-kerstin-medium": (
        Datei("stimmen/de_DE-kerstin-medium.onnx", f"{PIPER}/de/de_DE/kerstin/medium/de_DE-kerstin-medium.onnx",
              "c56d70475fb99248a20e60dafbcd107475e60d7e01deec18ba65201d288d015d", 63_221_984),
        Datei("stimmen/de_DE-kerstin-medium.onnx.json",
              f"{PIPER}/de/de_DE/kerstin/medium/de_DE-kerstin-medium.onnx.json",
              "cf620f4fa16400f7e49d16b08fda3979d50f12d245870c0657e3b2e7ebf05081", 6_390),
    ),
    "stimme:de_DE-caro-pocket": (
        # Andere Prozessoren: pocket.hindernis() meldet es, bevor etwas geladen wird.
        POCKET_PROGRAMM.get(maschine(), POCKET_PROGRAMM["x86_64"]),
        Datei("pocket/german.safetensors", f"{POCKET}/model.safetensors",
              "9fe42605604832349e3f495177bde56b77ae8fee73b2ed4b63236092ccde7621", 219_029_196),
        Datei("pocket/german-tokenizer.json", f"{POCKET}/tokenizer.json",
              "2d77849811e3d1b6ae80e5b11b203f57e1847901104d8a0573b34f46f8dddb53", 245_966),
        Datei("pocket/caro.safetensors", f"{POCKET}/embeddings/caro_davy.safetensors",
              "1f19753a2d06366db2dc261bf9026f582836cde579fea9857a21e9f28c474362", 5_064_504),
    ),
}
STIMMEN = tuple(k.split(":", 1)[1] for k in KATALOG if k.startswith("stimme:"))

# faster-whisper: Modellgröße → (Hugging-Face-Repository, feste Revision)
WHISPER = {
    "tiny": ("Systran/faster-whisper-tiny", "d90ca5fe260221311c53c58e660288d3deb8d356"),
    "base": ("Systran/faster-whisper-base", "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"),
    "small": ("Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120"),
    "medium": ("Systran/faster-whisper-medium", "08e178d48790749d25932bbc082711ddcfdfbc4f"),
    "large-v3": ("Systran/faster-whisper-large-v3", "edaa852ec7e145841d8ffdb056a99866b5f0a478"),
}


class ModellFehler(Exception):
    pass


class Modelle:
    def __init__(self, verzeichnis: Path):
        self.verzeichnis = verzeichnis
        self._locks: dict[str, asyncio.Lock] = {}
        self.zustand: dict[str, str] = {}       # name → "laedt" | "fehler: …"

    def pfad(self, rel: str) -> Path:
        return self.verzeichnis / rel

    def vorhanden(self, name: str) -> bool:
        return all(self.pfad(d.pfad).is_file() and self.pfad(d.pfad).stat().st_size == d.groesse
                   for d in KATALOG[name])

    def status(self) -> dict:
        out = {}
        for name, dateien in KATALOG.items():
            out[name] = {"vorhanden": self.vorhanden(name), "mb": round(sum(d.groesse for d in dateien) / 1e6),
                         "zustand": self.zustand.get(name, "")}
        return out

    async def sicherstellen(self, name: str) -> Path:
        """Lädt fehlende Dateien des Modells; gibt das Verzeichnis der ersten Datei zurück."""
        if name not in KATALOG:
            raise ModellFehler(f"Unbekanntes Modell: {name}")
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            if not self.vorhanden(name):
                self.zustand[name] = "laedt"
                try:
                    for d in KATALOG[name]:
                        if not (self.pfad(d.pfad).is_file() and self.pfad(d.pfad).stat().st_size == d.groesse):
                            await self._laden(d)
                except ModellFehler as exc:
                    self.zustand[name] = f"fehler: {exc}"
                    raise
                self.zustand.pop(name, None)
        return self.pfad(KATALOG[name][0].pfad).parent

    async def _laden(self, d: Datei):
        ziel = self.pfad(d.pfad)
        ziel.parent.mkdir(parents=True, exist_ok=True)
        teil = ziel.with_suffix(ziel.suffix + ".part")
        h = hashlib.sha256()
        log.info("Modell laden: %s (%d MB)", d.url, d.groesse // 1_000_000)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=120), follow_redirects=True) as c:
                async with c.stream("GET", d.url) as r:
                    if r.status_code >= 400:
                        raise ModellFehler(f"{d.url}: HTTP {r.status_code}")
                    with open(teil, "wb") as fh:
                        async for stueck in r.aiter_bytes(1 << 20):
                            h.update(stueck)
                            fh.write(stueck)
        except httpx.HTTPError as exc:
            teil.unlink(missing_ok=True)
            raise ModellFehler(f"{d.url}: {type(exc).__name__}: {exc}") from exc
        if h.hexdigest() != d.sha256:
            teil.unlink(missing_ok=True)
            raise ModellFehler(f"{d.pfad}: Prüfsumme stimmt nicht – Datei verworfen")
        teil.replace(ziel)
