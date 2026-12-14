"""Nur Aufnahmen mit einer Stimme gehen an die Spracherkennung (Geräusche ergäben erfundene Texte)."""

import asyncio

import numpy as np
import pytest

from controller import stimme
from controller.hardware import RATE, HardwareConfig, HardwareHub, MikrofonConfig, STTConfig, rms

rng = np.random.default_rng(1)


def pcm(x) -> bytes:
    return np.clip(x, -32767, 32767).astype(np.int16).tobytes()


def rauschen(s, pegel):
    x = rng.normal(size=int(RATE * s))
    return x / np.sqrt((x ** 2).mean()) * pegel


def tippen():
    k = np.arange(800)
    klick = rauschen(0.4, 15)
    klick[:800] += rng.normal(size=800) * 4000 * np.exp(-k / 150)
    return np.concatenate([np.tile(klick, 6), rauschen(0.8, 15)])


GERAEUSCHE = {"stille": rauschen(2, 15), "rauschen": rauschen(4, 700), "tippen": tippen(),
              "brummen": np.sin(2 * np.pi * 120 * np.arange(RATE * 4) / RATE) * 900}


@pytest.mark.parametrize("name", GERAEUSCHE)
def test_geraeusche_sind_keine_stimme(name):
    assert stimme.nur_stimme(pcm(GERAEUSCHE[name])) == b"" and not stimme._gemeldet


def test_zuschnitt_auf_das_gesprochene(monkeypatch):
    ton = pcm(np.arange(RATE * 4) % 1000)
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps",
                        lambda *a, **k: [{"start": RATE, "end": RATE + 800}, {"start": RATE * 2, "end": RATE * 3}])
    rand = RATE * stimme.RAND_MS // 1000
    assert stimme.nur_stimme(ton) == ton[(RATE - rand) * 2:(RATE * 3 + rand) * 2]
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", lambda *a, **k: [{"start": 100, "end": RATE * 4}])
    assert stimme.nur_stimme(ton) == ton                        # Rand ragt nicht über die Aufnahme hinaus


def test_ohne_pruefung_wird_weiter_zugehoert(monkeypatch):
    def kaputt(*a, **k):
        raise RuntimeError("kein Modell")
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", kaputt)
    monkeypatch.setattr(stimme, "_gemeldet", False)
    assert stimme.nur_stimme(b"\x01\x00" * 1000) == b"\x01\x00" * 1000


def test_geraeusch_erreicht_den_erkennungsdienst_nicht(tmp_path, monkeypatch):
    monkeypatch.setattr("controller.hardware.nur_stimme", stimme.nur_stimme)
    gesendet, ereignisse = [], []

    async def erkennen(ton, sprache):
        gesendet.append(ton)
        return "Untertitelung des ZDF, 2020"

    async def publish(topic, data):
        ereignisse.append(topic)

    async def go():
        hub = HardwareHub(HardwareConfig(mikrofon=MikrofonConfig(aktiv=True, quelle="sim"),
                                         stt=STTConfig(anbieter="lokal")), tmp_path, publish)
        monkeypatch.setattr(hub.stt, "_lokal_erkennen", erkennen)
        ton = pcm(GERAEUSCHE["tippen"])
        assert rms(ton[:3200]) > 500                             # laut genug, um als Äußerung zu gelten
        await hub._utterance(ton)
    asyncio.run(go())
    assert gesendet == [] and ereignisse == ["mikrofon.sprache"]
