"""Pocket TTS (Kyutai) als Hilfsprozess der Sprachausgabe – lokal, nur CPU, ohne Netz.

Genutzt wird das fertige Programm ``pocket-tts`` aus dem Modellkatalog (feste Prüfsumme). Es bleibt
zwischen Ansagen geladen und nimmt Sätze nur über 127.0.0.1 an; die Sandbox der Skripte hat ein eigenes
Netz und erreicht es nicht. Tempo (ohne Änderung der Tonhöhe) und Lautstärke werden am fertigen Satz eingestellt.
"""

from __future__ import annotations

import asyncio
import functools
import io
import os
import shutil
import socket
import struct
import tarfile
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from .modelle import POCKET_PROGRAMM, maschine

START_TIMEOUT_S = 60
SPITZE = 0.95              # Zielpegel je Satz (Piper steuert ebenfalls voll aus)
VERSTAERKUNG_MAX = 4.0     # leise Sätze nicht samt Rauschen hochziehen

# Entspricht pocket_tts/config/german.yaml, aber ausschließlich mit lokalen Dateien.
KONFIG = """\
weights_path: {modell}
weights_path_without_voice_cloning: {modell}
remove_semicolons: true
replace_characters:
  '"': ''
  '“': ''
  '”': ''
  '„': ''
  '«': ''
  '»': ''
  '’': ''''
  '‘': ''''
  '(': ''
  ')': ''
  '[': ''
  ']': ''
  '–': ','
  '—': ','
flow_lm:
  insert_bos_before_voice: true
  dtype: float32
  flow: {{depth: 6, dim: 512}}
  transformer: {{d_model: 1024, hidden_scale: 4, max_period: 10000, num_heads: 16, num_layers: 6}}
  lookup_table:
    dim: 1024
    n_bins: 4000
    tokenizer: tokenizers
    tokenizer_path: {tokenizer}
mimi:
  dtype: float32
  sample_rate: 24000
  inner_dim: 32
  outer_dim: 512
  channels: 1
  frame_rate: 12.5
  seanet:
    dimension: 512
    channels: 1
    n_filters: 64
    n_residual_layers: 1
    ratios: [6, 5, 4]
    kernel_size: 7
    residual_kernel_size: 3
    last_kernel_size: 3
    dilation_base: 2
    pad_mode: constant
    compress: 2
  transformer:
    d_model: 512
    num_heads: 8
    num_layers: 2
    layer_scale: 0.01
    context: 250
    dim_feedforward: 2048
    input_dimension: 512
    output_dimensions: [512]
  quantizer: {{dimension: 32, output_dimension: 512}}
"""


class PocketFehler(Exception):
    pass


def ist_pocket(stimme: str) -> bool:
    return stimme.endswith("-pocket")


@functools.lru_cache(maxsize=1)
def hindernis() -> str:
    """Warum Pocket TTS auf diesem Rechner nicht läuft ("" = läuft)."""
    if maschine() not in POCKET_PROGRAMM:
        return f"Diese Stimme braucht einen Prozessor mit x86-64 oder ARM64 (hier: {maschine()})"
    try:
        if maschine() == "x86_64" and "avx2" not in Path("/proc/cpuinfo").read_text().split():
            return "Diese Stimme braucht einen Prozessor mit AVX2"
    except OSError:
        pass
    return "" if shutil.which("ffmpeg") else "ffmpeg fehlt"


def _vorbereiten(modelle: Path, stimme: str, arbeit: Path) -> list[str]:
    """Programm auspacken und Konfiguration schreiben; gibt den Programmaufruf (ohne Port) zurück."""
    programm = arbeit / "pocket-tts"
    with tarfile.open(modelle / Path(POCKET_PROGRAMM[maschine()].pfad).name) as tar:
        # Nur diese eine Datei, unter festem Namen – Pfade aus dem Archiv werden nie benutzt.
        eintrag = next(m for m in tar if m.isfile() and m.name.rsplit("/", 1)[-1] == "pocket-tts")
        with open(programm, "wb") as fh:
            shutil.copyfileobj(tar.extractfile(eintrag), fh)
    programm.chmod(0o700)
    konfig = arbeit / "german.yaml"
    konfig.write_text(KONFIG.format(modell=modelle / "german.safetensors", tokenizer=modelle / "german-tokenizer.json"),
                      encoding="utf-8")
    name = stimme.split("-")[1]                     # de_DE-<name>-pocket
    return [str(programm), "serve", "--host", "127.0.0.1", "--config", str(konfig),
            "--default-voice", str(modelle / f"{name}.safetensors"), "--quantize"]


def _freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, trust_env=False)      # nie über einen Proxy


async def starten(modelle: Path, stimme: str, arbeit: Path) -> tuple[asyncio.subprocess.Process, int]:
    try:
        befehl = await asyncio.to_thread(_vorbereiten, modelle.resolve(), stimme, arbeit)
    except (OSError, tarfile.TarError, StopIteration, RuntimeError) as exc:
        raise PocketFehler(f"Pocket TTS lässt sich nicht auspacken: {exc}") from exc
    port, protokoll = _freier_port(), arbeit / "pocket.log"
    with open(protokoll, "wb") as fh:
        try:
            proc = await asyncio.create_subprocess_exec(
                *befehl, "--port", str(port), stdin=asyncio.subprocess.DEVNULL, stdout=fh, stderr=fh,
                env={**os.environ, "HF_HUB_OFFLINE": "1"})
        except OSError as exc:
            raise PocketFehler(f"Pocket TTS startet nicht: {exc}") from exc
    bereit = False
    try:
        ende = time.monotonic() + START_TIMEOUT_S
        async with _client(2) as c:
            while time.monotonic() < ende and proc.returncode is None:
                try:
                    if (await c.get(f"http://127.0.0.1:{port}/health")).status_code == 200:
                        bereit = True
                        return proc, port
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
        zeilen = protokoll.read_text(errors="replace").strip().splitlines()
        raise PocketFehler("Pocket TTS startet nicht" + (f": {zeilen[-1][:300]}" if zeilen else ""))
    finally:
        if not bereit and proc.returncode is None:
            proc.kill()
            await proc.wait()


def _pcm(wav: bytes) -> tuple[bytes, int]:
    """PCM und Abtastrate. Die Antwort wird gestreamt, die Längenangaben im Kopf gelten daher nicht."""
    pos, rate = 12, 0
    while wav[:4] == b"RIFF" and pos + 8 <= len(wav):
        kennung, laenge = wav[pos:pos + 4], struct.unpack("<I", wav[pos + 4:pos + 8])[0]
        pos += 8
        if kennung == b"fmt ":
            art, kanaele, rate, _, _, bits = struct.unpack("<HHIIHH", wav[pos:pos + 16])
            if (art, kanaele, bits) != (1, 1, 16):
                break
        elif kennung == b"data" and rate:
            daten = wav[pos:]
            return daten[:len(daten) // 2 * 2], rate
        pos += laenge
    raise PocketFehler("Pocket TTS lieferte kein verwertbares Audio")


def _aussteuern(pcm: bytes) -> bytes:
    x = np.frombuffer(pcm, "<i2").astype(np.float32)
    spitze = float(np.abs(x).max()) if x.size else 0.0
    if spitze < 1:
        return pcm
    return (x * min(SPITZE * 32767 / spitze, VERSTAERKUNG_MAX)).astype("<i2").tobytes()


async def _tempo(pcm: bytes, rate: int, tempo: float) -> bytes:
    if abs(tempo - 1) < 0.01:
        return pcm
    form = ["-f", "s16le", "-ar", str(rate), "-ac", "1"]
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", *form, "-i", "pipe:0", "-af", f"atempo={tempo:.3f}", *form, "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    aus, fehler = await proc.communicate(pcm)
    if proc.returncode or not aus:
        raise PocketFehler(f"Tempo lässt sich nicht einstellen: {fehler.decode(errors='replace').strip()[:200]}")
    return aus


async def sprechen(port: int, satz: str, tempo: float, timeout: float) -> bytes:
    """Einen Satz erzeugen; Ergebnis ist eine vollständige WAV-Datei."""
    try:
        async with _client(timeout) as c:
            r = await asyncio.wait_for(c.post(f"http://127.0.0.1:{port}/tts", files={"text": (None, satz)}), timeout)
    except (httpx.HTTPError, asyncio.TimeoutError) as exc:
        raise PocketFehler(f"Pocket TTS antwortet nicht ({type(exc).__name__})") from exc
    if r.status_code != 200:
        raise PocketFehler(f"Pocket TTS: HTTP {r.status_code} {r.text[:200]}")
    pcm, rate = _pcm(r.content)
    pcm = await _tempo(_aussteuern(pcm), rate, tempo)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()
