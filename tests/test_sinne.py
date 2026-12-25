"""Sinne ohne LLM: Sprachausgabe (Piper), lokale Spracherkennung (faster-whisper), Bildanalyse (OpenCV),
Echo-Sperre, Modell-Downloads, Skript „anwesenheit“, Gespräch über Stimme im Geist.

Tests mit echten Modellen laufen nur, wenn ``LIFESPACE_TEST_MODELLE`` auf ein Verzeichnis mit
geladenen Modellen zeigt (Aufbau wie ``data/modelle``) – Tests laden nie Modelle aus dem Netz.
"""

import asyncio
import base64
import hashlib
import importlib.util
import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import lifespace
from controller import modelle as modelle_mod, pocket
from controller.hardware import (HardwareConfig, HardwareError, HardwareHub, Lautsprecher, LautsprecherConfig,
                                 STTConfig, pcm_to_wav)
from controller.modelle import Datei, ModellFehler, Modelle
from controller.tts import TTS, TTSConfig, TTSFehler, _wav_fertig, saetze, sprechtext
from controller.vision import VisionConfig
from controller.vorlesen import ausschreiben
from controller.worker import Worker, WorkerFehler
from lifespace.client import Client, LifespaceError

ROOT = Path(__file__).resolve().parent.parent
MODELLE = os.environ.get("LIFESPACE_TEST_MODELLE", "")
needs_modelle = pytest.mark.skipif(not (MODELLE and Path(MODELLE).is_dir()), reason="LIFESPACE_TEST_MODELLE nicht gesetzt")
needs_cv2 = pytest.mark.skipif(importlib.util.find_spec("cv2") is None, reason="OpenCV fehlt")


def run(coro):
    return asyncio.run(coro)


def lade(name: str, pfad: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / pfad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------- Sprachausgabe: Text
def test_sprechtext_entfernt_markdown_links_und_emojis():
    t = sprechtext("## Titel\n- **fett** und _kursiv_ 😀\n[Seite](https://x.de) siehe https://y.de/abc\n```\ncode\n```")
    assert t == "Titel fett und kursiv Seite siehe (Link im Chat) (Code steht im Chat.)"
    lang = sprechtext("Wort " * 1000)
    assert len(lang) < 1600 and lang.endswith("Den Rest findest du im Chat.")


def test_saetze_teilt_und_fasst_zusammen():
    assert saetze("Ja. Das ist ein längerer Satz. Und noch einer!") == ["Ja. Das ist ein längerer Satz.", "Und noch einer!"]
    teile = saetze("a, " * 200)
    assert all(len(t) <= 300 for t in teile) and len(teile) > 1


def test_wav_fertig_erkennt_vollstaendige_datei(tmp_path):
    p = tmp_path / "a.wav"
    p.write_bytes(pcm_to_wav(b"\x01\x00" * 100))
    assert _wav_fertig(p)
    p.write_bytes(pcm_to_wav(b"\x01\x00" * 100)[:-10])
    assert not _wav_fertig(p)
    with open(p, "rb"):                    # eigener Prozess hält sie offen → nicht fertig
        assert not _wav_fertig(p, os.getpid())


def test_tts_ohne_aktivierung_oder_lautsprecher(tmp_path):
    async def go():
        hub = HardwareHub(HardwareConfig(), tmp_path)
        with pytest.raises(HardwareError, match="Lautsprecher ist nicht aktiviert"):
            await hub.sagen("Hallo", "t")
        hub = HardwareHub(HardwareConfig(lautsprecher=LautsprecherConfig(aktiv=True)), tmp_path)
        with pytest.raises(HardwareError, match="Sprachausgabe ist nicht aktiviert"):
            await hub.sagen("Hallo", "t")
    run(go())


def test_sagen_stellt_saetze_der_reihe_nach_ein_und_wartet(tmp_path, monkeypatch):
    async def go():
        hub = HardwareHub(HardwareConfig(lautsprecher=LautsprecherConfig(aktiv=True), tts=TTSConfig(aktiv=True)), tmp_path)

        async def erzeugen(text):
            for i, _ in enumerate(saetze(sprechtext(text))):
                yield pcm_to_wav(struct.pack("<h", 1000 + i) * 3200)
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        r = await hub.sagen("Das ist der erste längere Satz. Und das ist der zweite Satz.", "geist")
        assert r["gesprochen"] and r["dauer_s"] == 0.4
        assert [p["skript"] for p in hub.lautsprecher.played] == ["geist", "geist"]
        assert not hub.lautsprecher.current and hub.lautsprecher.queue.empty()
        assert (await hub.sagen("   ", "geist"))["gesprochen"] is False
    run(go())


def test_echo_sperre_waehrend_wiedergabe(tmp_path):
    async def go():
        ls = Lautsprecher(LautsprecherConfig(aktiv=True, quelle="sim"), tmp_path)
        assert not ls.spricht()
        await ls.play(pcm_to_wav(bytes(3200)), "t", warten=False)
        assert ls.spricht()
        while ls.current or not ls.queue.empty():
            await asyncio.sleep(0.02)
        assert ls.spricht()                    # Nachhall
        await asyncio.sleep(0.9)
        assert not ls.spricht()
    run(go())


@pytest.mark.parametrize("quelle, laut, erwartet", [
    ("alsa", "LLL.....", 0), ("alsa", "LL...LLL", 3), ("alsa", "LL..LL.L", 8), ("alsa", "....LL..", 4), ("alsa", "LL.LL...", 0),
    ("browser", "LLL.....", 0), ("browser", "LL..LL..", 4), ("browser", "L...L...", 4), ("browser", "LL...LLL", 3)])
def test_anfang_einer_sofortigen_antwort_geht_nicht_verloren(quelle, laut, erwartet):
    """Nachlauf nach der Sprachausgabe in 100-ms-Stücken (L = laut): wie viele werden nachgereicht?"""
    from controller.hardware import CHUNK_BYTES, Mikrofon, MikrofonConfig
    mic = Mikrofon(MikrofonConfig(aktiv=True, quelle="sim"))
    mic.quelle_laufend = quelle
    an, aus = b"\x00\x20" * (CHUNK_BYTES // 2), bytes(CHUNK_BYTES)
    speech, stille_ms, sprache_ms = mic._aus_nachlauf([an if c == "L" else aus for c in laut])
    assert len(speech) == erwartet * CHUNK_BYTES
    assert sprache_ms == (laut[len(laut) - erwartet:].count("L") * 100 if erwartet else 0)
    assert stille_ms == ((len(laut) - len(laut.rstrip("."))) * 100 if erwartet else 0)


def test_antwort_wartet_bis_der_satz_zu_ende_ist(tmp_path, monkeypatch):
    async def erzeugen(text):
        yield b"wav"

    async def go():
        hub = HardwareHub(HardwareConfig(lautsprecher=LautsprecherConfig(aktiv=True, quelle="sim")), tmp_path)
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        beginn = []

        async def play(*a, **k):
            beginn.append(time.monotonic())
            return {"dauer_s": 0.1}
        monkeypatch.setattr(hub.lautsprecher, "play", play)
        hub.mikrofon.im_satz = True
        start = time.monotonic()
        asyncio.get_running_loop().call_later(0.3, lambda: setattr(hub.mikrofon, "im_satz", False))
        await hub.sagen("Hallo", "x")
        assert 0.25 < beginn[0] - start < 2
        hub.mikrofon.im_satz, hub.AUSREDEN_S, start = True, 0.2, time.monotonic()      # Dauergeräusch
        await hub.sagen("Hallo", "x")
        assert 0.15 < beginn[1] - start < 2
    asyncio.run(go())


def test_mikrofon_hoert_nicht_hin_waehrend_lautsprecher_spricht(tmp_path):
    from controller.hardware import Mikrofon, MikrofonConfig

    async def go():
        aeusserungen = []

        async def on_utt(pcm):
            aeusserungen.append(len(pcm))
        mic = Mikrofon(MikrofonConfig(aktiv=True, quelle="sim", zuhoeren=True, stille_ms=300), on_utterance=on_utt)
        mic.stumm = lambda: True
        mic.ensure()
        await asyncio.sleep(3)
        stumm = len(aeusserungen)
        mic.stumm = lambda: False
        await asyncio.sleep(3)
        await mic.stop()
        return stumm, len(aeusserungen)
    stumm, danach = run(go())
    assert stumm == 0 and danach >= 1


# --------------------------------------------------------------------------- Modelle
class _Server:
    def __init__(self, inhalt: bytes):
        inhalt_ = inhalt

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(inhalt_)))
                self.end_headers()
                self.wfile.write(inhalt_)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/m.onnx"


def test_modell_download_prueft_pruefsumme(tmp_path, monkeypatch):
    daten = b"modell" * 1000
    srv = _Server(daten)
    try:
        gut = Datei("test/m.onnx", srv.url, hashlib.sha256(daten).hexdigest(), len(daten))
        monkeypatch.setitem(modelle_mod.KATALOG, "test", (gut,))
        m = Modelle(tmp_path)
        assert not m.vorhanden("test") and m.status()["test"]["vorhanden"] is False
        run(m.sicherstellen("test"))
        assert m.vorhanden("test") and (tmp_path / "test/m.onnx").read_bytes() == daten

        falsch = Datei("test2/m.onnx", srv.url, "0" * 64, len(daten))
        monkeypatch.setitem(modelle_mod.KATALOG, "test2", (falsch,))
        with pytest.raises(ModellFehler, match="Prüfsumme"):
            run(m.sicherstellen("test2"))
        assert not (tmp_path / "test2/m.onnx").exists() and not (tmp_path / "test2/m.onnx.part").exists()
        assert m.status()["test2"]["zustand"].startswith("fehler")
    finally:
        srv.srv.shutdown()


def test_katalog_ist_vollstaendig_gepinnt():
    for dateien in modelle_mod.KATALOG.values():
        for d in dateien:
            assert d.url.startswith("https://") and len(d.sha256) == 64 and d.groesse > 0
    assert all(len(rev) == 40 for _, rev in modelle_mod.WHISPER.values())


# --------------------------------------------------------------------------- Hilfsprozess
def test_worker_antwortet_meldet_fehler_und_startet_neu():
    async def go():
        w = Worker("controller.worker", [], leerlauf_s=600, timeout_s=10, name="Echo")
        assert await w.anfrage({"x": 1}) == {"x": 1}
        with pytest.raises(WorkerFehler, match="Fehler-Test"):
            await w.anfrage({"fehler_test": True})
        assert await w.anfrage({"y": 2}) == {"y": 2}         # läuft nach einem Fehler weiter
        w._proc.kill()
        await w._proc.wait()
        assert await w.anfrage({"z": 3}) == {"z": 3}         # nach einem Absturz neu gestartet
        await w.stop()
        assert not w.laeuft
    run(go())


# --------------------------------------------------------------------------- Bildanalyse
@needs_cv2
def test_yolox_auswertung_findet_person():
    import numpy as np
    from controller.vision_worker import YOLO_GROESSE, personen_aus_yolox
    gitter, schritte = [], []
    for s in (8, 16, 32):
        n = YOLO_GROESSE // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))
        gitter.append(np.stack((xv, yv), 2).reshape(-1, 2))
        schritte.append(np.full((n * n, 1), s))
    gitter, schritte = np.concatenate(gitter).astype(np.float32), np.concatenate(schritte).astype(np.float32)
    roh = np.full((len(gitter), 85), -10.0, np.float32)
    roh[:, 4:] = 0.0
    i = int(np.where((gitter[:, 0] == 10) & (gitter[:, 1] == 10) & (schritte[:, 0] == 32))[0][0])
    roh[i, :4] = [0.5, 0.5, math.log(4), math.log(6)]       # Mitte (336, 336), 128 × 192 Pixel
    roh[i, 4], roh[i, 5] = 0.9, 0.95
    roh[i + 1, 4], roh[i + 1, 7] = 0.9, 0.95                # Auto, keine Person
    p = personen_aus_yolox(roh, gitter, schritte, 1.0, 640, 640)
    assert len(p) == 1 and p[0]["box"] == [272, 240, 128, 192] and p[0]["konfidenz"] == pytest.approx(0.855, abs=1e-3)


def test_vision_nicht_aktiv(tmp_path):
    from controller.vision import Vision, VisionFehler
    v = Vision(VisionConfig(aktiv=False), Modelle(tmp_path))
    with pytest.raises(VisionFehler, match="nicht aktiviert"):
        run(v.analysieren(b"x"))
    assert v.status()["aktiv"] is False


# --------------------------------------------------------------------------- über den Controller
@pytest.fixture
def ctl(make_config, controller_factory, monkeypatch):
    def start(**hwcfg):
        cfg = make_config(allow_unidentified=True)
        cfg.hardware = HardwareConfig(**hwcfg)
        rc = controller_factory(cfg)
        monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
        monkeypatch.setattr(lifespace.client, "_default", None)
        return rc
    yield start
    if lifespace.client._default:
        lifespace.client._default.close()


def test_sdk_sagen_und_vision_melden_klare_fehler(ctl, monkeypatch):
    monkeypatch.setattr(ctl().controller, "_stumm", lambda ctx: None)       # der Test spricht als Geist
    with pytest.raises(LifespaceError, match="Lautsprecher ist nicht aktiviert"):
        lifespace.lautsprecher.sagen("Hallo")
    with pytest.raises(LifespaceError, match="Bildanalyse ist nicht aktiviert"):
        lifespace.vision.analysieren(b"\xff\xd8\xff\xd9")
    assert lifespace.vision.aehnlichkeit([1, 0], [1, 0]) == 1.0


def test_ansagen_stehen_nicht_im_dialog(ctl, monkeypatch):
    """Benutzer, 22.12.: Der Dialog ist das Gespräch zwischen Mensch und Geist – Lautsprecher-Ansagen gehören nicht hinein."""
    rc = ctl(lautsprecher=LautsprecherConfig(aktiv=True, quelle="sim"), tts=TTSConfig(aktiv=True))
    c = rc.controller
    monkeypatch.setattr(c, "_stumm", lambda ctx: None)                      # der Test spricht als Geist

    async def erzeugen(text):
        for _ in saetze(sprechtext(text)):
            yield pcm_to_wav(struct.pack("<h", 1000) * 1600)
    monkeypatch.setattr(c.hardware.tts, "saetze_erzeugen", erzeugen)

    def gezeigt(text):
        return [e["data"] for e in c.store.dialog() if e["topic"] == "dialog.antwort" and e["data"].get("text") == text]
    ansage = "Hallo, ich habe heute etwas Neues gelernt. Und das ist der zweite Satz."
    c._gespraech = {"stand": "denkt", "text": "Frage", "seit": time.time()}
    assert lifespace.lautsprecher.sagen(ansage)["gesprochen"]
    assert not gezeigt(ansage)
    gemeldet = [e for e in c.events.recent if e["topic"] == "lautsprecher.ansage" and e["data"]["text"] == ansage]
    assert len(gemeldet) == 1                                   # genau einmal, obwohl zwei Sätze
    assert c._gespraech                                         # die eigentliche Antwort steht noch aus
    lifespace.lautsprecher.sagen("Steht schon im Chat, nur gesprochen.", dialog=False)
    assert not gezeigt("Steht schon im Chat, nur gesprochen.")
    assert not [e for e in c.events.recent if e["topic"] == "lautsprecher.ansage" and "Steht schon" in e["data"]["text"]]
    assert not lifespace.lautsprecher.sagen("🙂")["gesprochen"] and not gezeigt("🙂")    # nichts zu hören
    # alte Ansagen (bis 0.11.76 im Dialog, ältere Skripte) werden weder gespeichert noch beim Start behalten
    rc.run(c.events.publish("dialog.antwort", {"text": "Alte Ansage", "an": "mensch", "ansage": True}, von="geist"))
    assert not gezeigt("Alte Ansage")
    c.store.dialog_add({"topic": "dialog.antwort", "ts": time.time(), "data": {"text": "Alte Ansage", "ansage": True}})
    assert c.store.dialog_ansagen_entfernen() == 1 and not gezeigt("Alte Ansage")


def test_dialog_wird_bei_lautsprecher_vorgelesen(ctl, monkeypatch):
    """Benutzer, 22.12.: Im Dialog wird genau dann gesprochen, wenn der Lautsprecher an ist – nicht nur geschrieben."""
    rc = ctl(lautsprecher=LautsprecherConfig(aktiv=True, quelle="sim"), tts=TTSConfig(aktiv=True))
    c = rc.controller
    gesagt = []

    async def sagen(text, script, *a, **kw):
        gesagt.append(text)
        return {"gesprochen": True}
    monkeypatch.setattr(c.hardware, "sagen", sagen)

    def gezeigt(text):
        return [e["data"] for e in c.store.dialog() if e["topic"] == "dialog.antwort" and e["data"].get("text") == text]

    def senden(**d):
        rc.run(c.events.publish("dialog.antwort", {"an": "mensch", "anteil_geist": None, **d}, von="geist"))
    senden(text="Ich habe ein Vorhaben abgeschlossen.", rueckmeldung=True)      # von sich aus: nur zu lesen
    senden(text="Dein Auftrag ist erledigt.", rueckmeldung=True, auf="Erledige das bitte")
    senden(text="Nachtrag zu deiner Frage.", rueckmeldung=True, vorlesen=True)
    senden(text="Selbst Satz für Satz gesprochen.", vorlesen=False)
    senden(text="Schon zu hören gewesen.", vorgelesen=True)
    senden(text="Gesprochene Antwort.", kanal="sprache")
    senden(text="Prüfantwort", an="pruefstand")
    for _ in range(50):
        if len(gesagt) >= 2:
            break
        time.sleep(0.05)
    time.sleep(0.1)
    zu_hoeren = ["Dein Auftrag ist erledigt.", "Nachtrag zu deiner Frage."]
    assert gesagt == zu_hoeren
    assert gezeigt("Dein Auftrag ist erledigt.")[0]["vorgelesen"] is True
    assert "vorgelesen" not in gezeigt("Ich habe ein Vorhaben abgeschlossen.")[0]
    assert "vorgelesen" not in gezeigt("Selbst Satz für Satz gesprochen.")[0]
    c.cfg.hardware.lautsprecher.aktiv = False                  # Lautsprecher aus: nur geschrieben
    senden(text="Nur zu lesen.")
    time.sleep(0.1)
    assert gesagt == zu_hoeren and "vorgelesen" not in gezeigt("Nur zu lesen.")[0]


def test_skripte_sind_stumm(ctl, monkeypatch):
    """Benutzer, 25.12.: Selbst entwickelte Skripte sprachen nach jeder Antwort Analysen – auch nach jeder Beschwerde."""
    rc = ctl(lautsprecher=LautsprecherConfig(aktiv=True, quelle="sim"), tts=TTSConfig(aktiv=True))
    c = rc.controller
    zu_hoeren = []

    async def sagen(text, script, *a, **kw):
        zu_hoeren.append(script)
        return {"gesprochen": True}

    async def play(audio, script, *a, **kw):
        zu_hoeren.append(script)
        return {"dauer_s": 1.0}
    monkeypatch.setattr(c.hardware, "sagen", sagen)
    monkeypatch.setattr(c.hardware.lautsprecher, "play", play)
    for name in ("analyse", "faehigkeiten", "faehigkeiten@probe", "geist@probe"):
        ctx = SimpleNamespace(script=name)
        erg = rc.run(c._hw_sagen(ctx, {"text": "Kennzahl 0,28"}))
        assert erg["stumm"] and not erg["gesprochen"] and erg["grund"]
        assert rc.run(c._hw_play(ctx, {"audio_base64": "UklGRg=="}))["stumm"]
    assert not zu_hoeren
    assert rc.run(c._hw_sagen(SimpleNamespace(script="geist"), {"text": "Ja."}))["gesprochen"] and zu_hoeren == ["geist"]


def test_personen_verwalten_und_anwesenheit_zaehlt_fuer_freigaben(ctl):
    rc = ctl()
    eindeutig = f"p{time.time_ns() % 10**9}"
    lifespace.memory.set(f"gesicht:{eindeutig}", {"name": "", "merkmale": [[0.1] * 128], "bild": "QUJD",
                                                  "zuletzt": time.time(), "gesehen": 7}, geteilt=True)
    admin = Client(str(rc.cfg.admin_socket))
    try:
        liste = {p["id"]: p for p in admin.call("personen.liste")["personen"]}
        assert liste[eindeutig]["proben"] == 1 and liste[eindeutig]["gesehen"] == 7 and "merkmale" not in liste[eindeutig]
        admin.call("personen.benennen", {"id": eindeutig, "name": "Maria"})
        assert lifespace.memory.get(f"gesicht:{eindeutig}", geteilt=True)["name"] == "Maria"
        admin.call("personen.loeschen", {"id": eindeutig})
        assert lifespace.memory.get(f"gesicht:{eindeutig}", None, geteilt=True) is None
        with pytest.raises(LifespaceError, match="Unbekannte Person"):
            admin.call("personen.benennen", {"id": eindeutig, "name": "x"})
        # Anwesenheit über die Kamera (nur vom Skript „anwesenheit“) macht den Menschen „in Reichweite“
        rc.controller.approvals.letzter_kontakt = 0
        lifespace.events.publish("person.da", {"personen": []})          # von „extern“ – zählt nicht
        time.sleep(0.3)
        assert not rc.controller.approvals.anwesend()
        rc.run(rc.controller._on_event({"topic": "person.da", "von": "anwesenheit", "data": {}}))
        assert rc.controller.approvals.anwesend()
    finally:
        admin.close()


def test_einstellungen_tts_vision_und_lokales_stt(ctl, tmp_path):
    rc = ctl()
    rc.cfg.config_path = tmp_path / "controller.toml"
    rc.cfg.secrets_path = tmp_path / "secrets.toml"
    admin = Client(str(rc.cfg.admin_socket))
    try:
        admin.call("config.set", {"tts": {"aktiv": True, "tempo": 1.2}, "vision": {"aktiv": True},
                                  "stt": {"anbieter": "lokal", "lokal_modell": "base"}})
        c = admin.call("config.get")
        assert c["tts"] == {"aktiv": True, "stimme": "de_DE-thorsten-high", "tempo": 1.2}
        assert c["vision"] == {"aktiv": True} and c["stt"]["lokal_modell"] == "base"
        assert "de_DE-thorsten-high" in c["auswahl"]["stimme"]
        st = admin.call("hardware.status")
        assert st["tts"]["aktiv"] and st["vision"]["aktiv"] and "vision" in st["modelle"]
        with pytest.raises(LifespaceError, match="lokal_modell"):
            admin.call("config.set", {"stt": {"lokal_modell": "riesig"}})
    finally:
        admin.close()


# --------------------------------------------------------------------------- Pocket TTS (Stimme „caro“)
CARO = "de_DE-caro-pocket"
needs_pocket = pytest.mark.skipif(bool(pocket.hindernis()), reason=pocket.hindernis() or "läuft")

# Ersatzprogramm: gleiche Aufrufe und Antworten wie ``pocket-tts serve``, WAV-Kopf mit falscher Länge (gestreamt).
FALSCHES_POCKET = '''#!{python}
import struct, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
a = lambda name: sys.argv[sys.argv.index(name) + 1]
class H(BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def antwort(self, code, daten):
        self.send_response(code); self.send_header("Content-Length", str(len(daten))); self.end_headers(); self.wfile.write(daten)
    def do_GET(self): self.antwort(200, b"ok")
    def do_POST(self):
        text = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if "kaputt" in text: return self.antwort(500, b"Fehler im Modell")
        pcm = struct.pack("<h", 8000) * 24000
        self.antwort(200, b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
                     + b"data" + struct.pack("<I", 0xFFFFFFFF) + pcm)
{start}
HTTPServer((a("--host"), int(a("--port"))), H).serve_forever()
'''


def pocket_modelle(tmp_path, start="") -> Modelle:
    """Modellverzeichnis mit Ersatzprogramm im Archiv."""
    ordner = tmp_path / "modelle" / "pocket"
    ordner.mkdir(parents=True)
    programm = FALSCHES_POCKET.replace("{python}", sys.executable).replace("{start}", start).encode()
    with tarfile.open(ordner / Path(modelle_mod.POCKET_PROGRAMM[modelle_mod.maschine()].pfad).name, "w:gz") as tar:
        for name, daten in (("../../boese", b"x"), ("p/LICENSE", b"MIT"), ("p/pocket-tts", programm)):
            info = tarfile.TarInfo(name)
            info.size = len(daten)
            tar.addfile(info, io.BytesIO(daten))
    m = Modelle(tmp_path / "modelle")

    async def da(name):
        return ordner
    m.sicherstellen = da
    return m


def wav_werte(wav: bytes) -> tuple[int, int, int]:
    with wave.open(io.BytesIO(wav)) as w:
        pcm = w.readframes(w.getnframes())
        return w.getframerate(), w.getnframes(), max(struct.unpack(f"<{len(pcm) // 2}h", pcm))


@needs_pocket
def test_pocket_spricht_satzweise_mit_tempo_und_pegel(tmp_path):
    async def go():
        tts = TTS(TTSConfig(aktiv=True, stimme=CARO), pocket_modelle(tmp_path))
        try:
            wavs = [w async for w in tts.saetze_erzeugen("Das ist der erste längere Satz. Und das ist der zweite Satz.")]
            assert len(wavs) == 2
            rate, rahmen, spitze = wav_werte(wavs[0])
            assert (rate, rahmen) == (24000, 24000) and spitze > 30000      # richtiger Kopf, voll ausgesteuert
            proc, ordner = tts._proc, tts._dir
            assert tts.status()["geladen"] and not (tmp_path / "boese").exists()
            tts.cfg = TTSConfig(aktiv=True, stimme=CARO, tempo=0.5)          # Tempo ohne Neustart
            wavs = [w async for w in tts.saetze_erzeugen("Und jetzt ganz langsam gesprochen.")]
            assert tts._proc is proc and 46000 < wav_werte(wavs[0])[1] < 50000
        finally:
            await tts.stop()
        assert proc.returncode is not None and not ordner.exists()
    run(go())


@needs_pocket
def test_pocket_fehler_werden_gemeldet(tmp_path):
    async def go():
        tts = TTS(TTSConfig(aktiv=True, stimme=CARO), pocket_modelle(tmp_path))
        with pytest.raises(TTSFehler, match="HTTP 500 Fehler im Modell"):
            [w async for w in tts.saetze_erzeugen("Das ist kaputt.")]
        assert tts._proc is None and "500" in tts.status()["fehler"]
        assert [w async for w in tts.saetze_erzeugen("Danach geht es wieder.")] and not tts.status()["fehler"]
        await tts.stop()
        tts = TTS(TTSConfig(aktiv=True, stimme=CARO), pocket_modelle(tmp_path / "b", "sys.exit('Modell unlesbar')"))
        with pytest.raises(TTSFehler, match="startet nicht: Modell unlesbar"):
            [w async for w in tts.saetze_erzeugen("Hallo.")]
        assert tts._proc is None and tts._dir is None
    run(go())


def test_pocket_nennt_hindernis(tmp_path, monkeypatch):
    monkeypatch.setattr(pocket, "hindernis", lambda: "Diese Stimme braucht einen Prozessor mit AVX2")
    tts = TTS(TTSConfig(aktiv=True, stimme=CARO), Modelle(tmp_path))
    assert tts.status()["installiert"] is False and "AVX2" in tts.status()["hindernis"]
    with pytest.raises(TTSFehler, match="AVX2"):
        run(tts._sicherstellen())


@pytest.mark.parametrize("text, erwartet", [
    ("Um 14:30 Uhr, um 8:00 und um 1:05.", "Um vierzehn Uhr dreißig, um acht Uhr und um ein Uhr fünf."),
    ("Es kostet 3,50 € oder 1 €, circa 20 %.", "Es kostet drei Euro fünfzig oder ein Euro, circa zwanzig Prozent."),
    ("Am 14.12.2026, der 3. Mai und 1.1.", "Am vierzehnten Dezember zweitausendsechsundzwanzig, der dritte Mai und erster Januar."),
    ("1984 und 1.234.567 und 2,75", "neunzehnhundertvierundachtzig und eine Million zweihundertvierunddreißigtausend"
     "fünfhundertsiebenundsechzig und zwei Komma sieben fünf"),
    ("Version 0.11.3, Teil3, 0171 und 101", "Version null Punkt elf Punkt drei, Teil drei, null eins sieben eins und einhunderteins"),
    ("Bei -5 °C und 3–5 km, z. B. heute bzw. morgen.", "Bei minus fünf Grad Celsius und drei bis fünf Kilometer, "
     "zum Beispiel heute beziehungsweise morgen."),
    ("Ich habe 21 Ideen und 7.", "Ich habe einundzwanzig Ideen und sieben."),
    ("Die KI-Frage an das LLM: NEIN, 2 GB.", "Die Ka-I-Frage an das Ell-Ell-Emm: NEIN, zwei Gigabyte."),
    ("Ganz ohne Zahlen bleibt alles.", "Ganz ohne Zahlen bleibt alles."),
])
def test_ausschreiben_fuer_pocket(text, erwartet):
    assert ausschreiben(text) == erwartet


@pytest.mark.parametrize("name, flags, erwartet", [
    ("x86_64", "fpu avx2 sse", ""), ("x86_64", "fpu sse", "AVX2"), ("aarch64", "fp asimd", ""), ("arm64", "", ""),
    ("armv7l", "", "ARM64"), ("riscv64", "", "ARM64")])
def test_pocket_je_prozessor(monkeypatch, name, flags, erwartet):
    monkeypatch.setattr(modelle_mod.platform, "machine", lambda: name)
    monkeypatch.setattr(pocket.Path, "read_text", lambda self, *a, **k: flags)
    monkeypatch.setattr(pocket.shutil, "which", lambda p: "/usr/bin/" + p)
    grund = pocket.hindernis.__wrapped__()
    assert (erwartet in grund) if erwartet else grund == ""


def test_pocket_programm_passt_zum_prozessor():
    for name, d in modelle_mod.POCKET_PROGRAMM.items():
        assert name in d.pfad and name in d.url and len(d.sha256) == 64
    assert modelle_mod.KATALOG[f"stimme:{CARO}"][0] is modelle_mod.POCKET_PROGRAMM.get(
        modelle_mod.maschine(), modelle_mod.POCKET_PROGRAMM["x86_64"])


def test_jede_stimme_steht_in_der_oberflaeche():
    html = (ROOT / "controller/static/index.html").read_text(encoding="utf-8")
    assert all(f'<option value="{s}">' in html for s in modelle_mod.STIMMEN)


# --------------------------------------------------------------------------- echte Modelle (nur lokal)
@needs_modelle
@pytest.mark.parametrize("stimme", ["de_DE-thorsten-high", CARO])
def test_echt_sprechen_und_wieder_erkennen(tmp_path, stimme):
    """Die Stimme spricht einen Satz, faster-whisper erkennt ihn wieder."""
    async def go():
        data = tmp_path / "data"
        data.mkdir()
        (data / "modelle").symlink_to(Path(MODELLE).resolve())
        hub = HardwareHub(HardwareConfig(lautsprecher=LautsprecherConfig(aktiv=True),
                                         tts=TTSConfig(aktiv=True, stimme=stimme),
                                         stt=STTConfig(anbieter="lokal", lokal_modell="small")), data)
        try:
            wavs = [w async for w in hub.tts.saetze_erzeugen("Guten Morgen, wie geht es dir heute?")]
            assert len(wavs) == 1
            return await hub.stt.transcribe(wavs[0])
        finally:
            await hub.stop()
    text = run(go()).lower()
    assert "morgen" in text and "geht" in text


@needs_modelle
@needs_cv2
def test_echt_bildanalyse_leeres_bild(tmp_path):
    import cv2
    import numpy as np
    from controller.vision import Vision

    async def go():
        v = Vision(VisionConfig(aktiv=True), Modelle(Path(MODELLE)))
        try:
            ok, jpg = cv2.imencode(".jpg", np.full((480, 640, 3), 128, np.uint8))
            return await v.analysieren(jpg.tobytes())
        finally:
            await v.stop()
    r = run(go())
    assert r["personen"] == [] and r["gesichter"] == [] and r["breite"] == 640


def test_anwesenheit_uebernimmt_gesichter_des_partners_ueber_ipc(ctl):
    """Der ganze Weg im Skript: Kopie des Partners → IPC → Zuordnung → eigener Eintrag; danach im ganzen Verbund gelöscht."""
    import random
    from controller.store import SPIEGEL
    rc, anw = ctl(), lade("anwesenheit_ipc_test", "examples/anwesenheit/main.py")
    store, rng, n = rc.controller.store, random.Random(5), time.time_ns() % 10**9
    proben = [[rng.gauss(0, 0.09) for _ in range(128)] for _ in range(30)]
    ids = [f"v{n}x{i}" for i in range(40)]                          # zusammen mehrere MB
    z = {"feed": "f", "nr": 1, "abgeglichen": time.time(), "gesamt": {}}
    admin = Client(str(rc.cfg.admin_socket))
    try:
        store.spiegel_schreiben("ARIS", [(f"gesicht:{i}", {"name": f"Mensch {i}", "merkmale": proben, "bild": "QUJD", "erstellt": 1.0}) for i in ids], z)
        fremde = anw.vom_verbund()
        assert set(ids) <= set(fremde) and fremde[ids[0]]["von"] == "ARIS"
        g = proben[0]
        laenge = math.sqrt(sum(x * x for x in g))
        zu = anw.Zuordnung()
        zu.uebernehmen({ids[0]: {**fremde[ids[0]], "merkmale": [[x / laenge for x in g]]}})
        assert zu.zuordnen([gesicht([x / laenge for x in g])], time.time()) == ([ids[0]], [])
        gespeichert = {}
        anw.speichern(zu, gespeichert, time.time())
        assert lifespace.memory.get(f"gesicht:{ids[0]}", geteilt=True)["name"] == f"Mensch {ids[0]}"
        admin.call("personen.loeschen", {"id": ids[0]})
        # Die Person steht weiter vor der Kamera, und das Skript kennt das Löschen noch nicht: Nichts davon kommt zurück
        jetzt, blick = time.time() + 100, gesicht([x / laenge for x in g])
        zu.zuordnen([blick], jetzt)
        anw.speichern(zu, gespeichert, jetzt)
        assert ids[0] not in zu.personen and ids[0] not in zu.fremde
        frisch = anw.Zuordnung()
        frisch.uebernehmen({ids[0]: {**fremde[ids[0]], "merkmale": [blick["merkmale"]]}})
        assert frisch.zuordnen([blick], jetzt)[0] == [ids[0]]
        anw.speichern(frisch, {}, jetzt)
        assert lifespace.memory.get(f"gesicht:{ids[0]}", None, geteilt=True) is None
        anw.abgleichen(frisch, jetzt)
        assert ids[0] not in frisch.personen and ids[0] not in frisch.fremde
        with pytest.raises(LifespaceError, match="nur der Mensch"):
            lifespace.memory.set(f"geloescht:gesicht:{ids[1]}", {"zeit": 1}, geteilt=True)
    finally:
        admin.close()
        store._q("DELETE FROM memory WHERE script=? OR key LIKE ?", (SPIEGEL + "aris", f"%gesicht:v{n}%"))
        store._q("DELETE FROM verbund_zeiger WHERE partner='aris'")


# --------------------------------------------------------------------------- Skript „anwesenheit“
@pytest.fixture
def anw():
    return lade("anwesenheit_test", "examples/anwesenheit/main.py")


def gesicht(merkmale, groesse=100, schaerfe=100.0):
    return {"merkmale": merkmale, "groesse": groesse, "schaerfe": schaerfe, "bild_base64": "QUJD", "konfidenz": 0.9}


def vektor(*werte):
    v = list(werte) + [0.0] * (128 - len(werte))
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def test_zuordnung_legt_erst_nach_mehreren_funden_an_und_erkennt_wieder(anw):
    zu = anw.Zuordnung()
    a = vektor(1, 0.1)
    for i in range(anw.NEU_NACH_FUNDEN - 1):
        assert zu.zuordnen([gesicht(a)], 100 + i) == ([], [])
    erkannt, neu = zu.zuordnen([gesicht(vektor(1, 0.15))], 110)
    assert len(neu) == 1 and erkannt == neu
    pid = neu[0]
    assert zu.personen[pid]["name"] == "" and zu.personen[pid]["bild"] == "QUJD"
    assert zu.zuordnen([gesicht(vektor(1, 0.2))], 111) == ([pid], [])
    # Ein anderer Mensch wird nicht verwechselt; unbrauchbare Gesichter zählen nicht
    assert zu.zuordnen([gesicht(vektor(0, 1))], 112) == ([], [])
    assert zu.zuordnen([gesicht(a, groesse=10)], 113) == ([], [])
    # Zwei Gesichter im selben Bild bekommen nie dieselbe Kennung
    erkannt, _ = zu.zuordnen([gesicht(a), gesicht(vektor(1, 0.12))], 114)
    assert erkannt == [pid]


def test_gesichter_der_verbundenen_geister_werden_erkannt(anw):
    def fremd(name, *m, **k):
        return {"name": name, "merkmale": list(m), "bild": "QUJD", "von": "ARIS", **k}
    # Ein anderer kennt Maria: hier genügt ein Blick, ein eigener Eintrag entsteht erst jetzt
    zu = anw.Zuordnung()
    assert zu.uebernehmen({"pa": fremd("Maria", vektor(1, 0.1))}) == {} and not zu.personen
    assert zu.zuordnen([gesicht(vektor(0, 0, 1))], 1) == ([], [])            # jemand anderes ist nicht Maria
    assert zu.zuordnen([gesicht(vektor(1, 0.2))], 2) == (["pa"], [])
    p = zu.personen["pa"]
    assert p["name"] == "Maria" and p["gesehen"] == 1 and p["benannt_von"] == "ARIS" and len(p["tage"]) == 1 and "pa" in zu.geaendert
    # Hier schon bekannt, aber ohne Namen: bekommt ihn, kein zweiter Eintrag
    zu = anw.Zuordnung({"p1": {"name": "", "merkmale": [vektor(1, 0)]}})
    fremde = {"pa": fremd("Maria", vektor(1, 0.1), vektor(0, 1), benannt=5)}
    assert zu.uebernehmen(fremde) == {"p1": {"name": "Maria", "benannt_von": "ARIS", "benannt": 5.0}}
    assert zu.uebernehmen(fremde) == {}
    assert zu.zuordnen([gesicht(vektor(0, 1, 0.1))], 3) == (["p1"], [])       # erkannt an einer Probe, die nur ARIS hat …
    assert len(zu.personen) == 1 and len(zu.personen["p1"]["merkmale"]) == 2  # … und selbst gelernt
    # Gleicher Name, anderes Gesicht: zwei Menschen. Anderer Name, gleiches Gesicht: der hier vergebene Name bleibt
    zu = anw.Zuordnung({"p1": {"name": "Maria", "merkmale": [vektor(1, 0)]}})
    assert zu.uebernehmen({"pa": fremd("Maria", vektor(0, 1)), "pb": fremd("Marie", vektor(1, 0.1))}) == {}
    assert zu.gehoert_zu == {"pb": "p1"} and zu.personen["p1"]["name"] == "Maria"
    assert sorted(zu.zuordnen([gesicht(vektor(1, 0)), gesicht(vektor(0, 1))], 4)[0]) == ["p1", "pa"]
    # Dieselbe Kennung: der zuletzt vergebene Name gilt
    zu = anw.Zuordnung({"pa": {"name": "Maria", "merkmale": [vektor(1, 0)], "benannt": 5}})
    assert zu.uebernehmen({"pa": fremd("Marie", vektor(1, 0), benannt=4)}) == {}
    assert zu.uebernehmen({"pa": fremd("Marie", vektor(1, 0), benannt=6)})["pa"]["name"] == "Marie"
    # Das eigene Gegenstück verschwindet zwischen zwei Abgleichen: kein Absturz, der andere kennt sie weiter
    zu = anw.Zuordnung({"p1": {"name": "Maria", "merkmale": [vektor(1, 0)]}})
    zu.uebernehmen({"pa": fremd("Maria", vektor(1, 0.1))})
    del zu.personen["p1"]
    assert zu.zuordnen([gesicht(vektor(1, 0))], 5) == (["pa"], [])
    # Beim anderen gelöscht: wird nicht mehr erkannt
    zu = anw.Zuordnung()
    zu.uebernehmen({"pa": fremd("Maria", vektor(1, 0))})
    zu.uebernehmen({})
    assert zu.zuordnen([gesicht(vektor(1, 0))], 5) == ([], [])


def test_zuordnung_mehrdeutiges_wird_nicht_angelegt(anw):
    zu = anw.Zuordnung({"p1": {"name": "Nutzer", "merkmale": [vektor(1, 0)]}})
    zwischen = vektor(1, 2.2)            # Ähnlichkeit ≈ 0,41 → noch Nutzer, wird als neue Probe gelernt
    assert zu.zuordnen([gesicht(zwischen)], 1) == (["p1"], [])
    assert len(zu.personen["p1"]["merkmale"]) == 2
    zu = anw.Zuordnung({"p1": {"name": "Nutzer", "merkmale": [vektor(1, 0)]}})
    unklar = vektor(1, 3)                # ≈ 0,32 → mehrdeutig
    for t in range(10):
        assert zu.zuordnen([gesicht(unklar)], 2 + t) == ([], [])
    assert zu.zaehler["mehrdeutig"] == 10 and len(zu.personen) == 1


def test_anwesenheit_kommen_und_gehen_entprellt(anw):
    an = anw.Anwesenheit()
    assert an.schritt(True, [], 0) == []                        # ein Bild reicht nicht
    assert an.schritt(True, [], 1) == [("person.kommt", {"id": None, "bekannt": False})]
    assert an.schritt(True, ["p1"], 2) == [("person.kommt", {"id": "p1", "bekannt": True})]
    assert an.schritt(True, ["p1"], 3) == []
    assert an.schritt(False, [], 3 + anw.ABWESEND_S - 1) == []  # kurz nicht zu sehen: bleibt da
    ev = an.schritt(False, [], 3 + anw.ABWESEND_S + 1)
    assert [t for t, _ in ev] == ["person.geht", "person.geht"] and not an.anwesend
    # Schnell wieder da: keine erneute Meldung für dieselbe Person
    an.schritt(True, ["p1"], 100)
    assert ("person.kommt", {"id": "p1", "bekannt": True}) not in an.schritt(True, ["p1"], 101)


def test_abfrage_sucht_personen_nur_wenn_noetig(anw):
    ab = anw.Abfrage()
    # Erste Abfrage: alles und ohne Rücksicht auf den Stand des Controllers (das Skript kennt noch kein Ergebnis)
    assert ab.parameter(False, 0) == {"personen": True, "nur_bei_aenderung": False}
    ab.ergebnis({"personen": [], "gesichter": []}, True, [], 0)
    assert not ab.jemand and ab.parameter(False, 3) == {"personen": True, "nur_bei_aenderung": True}
    assert ab.parameter(True, 3)["nur_bei_aenderung"] is False                          # etwas zu bestätigen
    assert ab.parameter(False, anw.SPAETESTENS_S)["nur_bei_aenderung"] is False         # spätestens dann doch
    # Gesicht zu sehen: nur noch Gesichter, Personen erst nach KOERPER_S – dann auch ohne neue Veränderung
    ab.ergebnis({"personen": [{}], "gesichter": [{}]}, True, ["p1"], 20)
    assert ab.parameter(False, 21) == {"personen": False, "nur_bei_aenderung": True}
    ab.ergebnis({"personen": [], "gesichter": [{}]}, False, ["p1"], 21)
    assert ab.koerper == 1 and ab.erkannt == ["p1"]
    assert ab.parameter(False, 20 + anw.KOERPER_S) == {"personen": True, "nur_bei_aenderung": False}
    # Gesicht weg: sofort nach Personen suchen (abgewandt oder gegangen?)
    ab.ergebnis({"personen": [], "gesichter": []}, False, [], 22)
    assert ab.jemand and ab.parameter(False, 23) == {"personen": True, "nur_bei_aenderung": False}
    ab.ergebnis({"personen": [], "gesichter": []}, True, [], 23)
    assert not ab.jemand


def test_bild_aenderung_bemerkt_kleines_und_uebersieht_rauschen():
    import random
    from controller.hardware import AENDERUNG_SCHWELLE, MOTION_H, MOTION_W, bild_aenderung, motion_score
    z = random.Random(1)
    leer = bytes([100] * (MOTION_W * MOTION_H))
    rauschen = bytes(100 + z.randint(-4, 4) for _ in leer)
    assert bild_aenderung(leer, rauschen) < AENDERUNG_SCHWELLE
    person = bytearray(leer)                                # kleine Gestalt weit hinten: 6 × 14 Bildpunkte
    for y in range(20, 34):
        for x in range(30, 36):
            person[y * MOTION_W + x] = 160
    assert motion_score(leer, bytes(person)) < 2            # im Mittel über das ganze Bild geht sie unter
    assert bild_aenderung(leer, bytes(person)) > AENDERUNG_SCHWELLE
    assert bild_aenderung(leer, b"") == 255.0               # nicht vergleichbar → im Zweifel analysieren


def test_unveraendertes_kamerabild_wird_nicht_analysiert(ctl, monkeypatch):
    rc = ctl()
    hw, zaehler = rc.controller.hardware, []
    grau = {"bild": bytes([100] * 3072)}

    async def schnappschuss(timeout=10.0):
        return b"\xff\xd8\xff\xd9"

    async def analysieren(jpeg, personen=True, gesichter=True):
        zaehler.append(personen)
        return {"personen": [], "gesichter": []}
    monkeypatch.setattr(hw.kamera, "snapshot", schnappschuss)
    monkeypatch.setattr(hw.kamera, "graubild", lambda: grau["bild"])
    monkeypatch.setattr(hw.vision, "analysieren", analysieren)
    frage = lifespace.vision.analysieren
    assert "unveraendert" not in frage(nur_bei_aenderung=True) and len(zaehler) == 1     # noch kein Vergleichsbild
    assert frage(nur_bei_aenderung=True)["unveraendert"] and len(zaehler) == 1
    frage()                                                                              # ohne Wunsch immer
    assert len(zaehler) == 2
    # Langsame Veränderung: verglichen wird mit dem zuletzt analysierten Bild, nicht mit dem vorigen
    for hell in (102, 104):
        grau["bild"] = bytes([hell] * 3072)
        assert frage(nur_bei_aenderung=True)["unveraendert"]
    grau["bild"] = bytes([106] * 3072)
    assert "unveraendert" not in frage(nur_bei_aenderung=True) and len(zaehler) == 3
    grau["bild"] = None                                                                  # kein Graustufenbild → analysieren
    assert "unveraendert" not in frage(nur_bei_aenderung=True) and len(zaehler) == 4


def test_anwesenheit_pruefstand_liefert_messwert():
    r = subprocess.run([sys.executable, "test.py"], cwd=ROOT / "examples/anwesenheit", capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "sdk")}, timeout=120)
    assert r.returncode == 0, r.stderr
    wert = json.loads(r.stdout.strip().splitlines()[-1])["messwert"]
    assert 0.5 < wert <= 1.0


# --------------------------------------------------------------------------- Geist: Gespräch über Stimme
@pytest.fixture
def geist(monkeypatch):
    g = lade("geist_sinne_test", "examples/geist/main.py")
    speicher = {}
    monkeypatch.setattr(g.lifespace.memory, "get", lambda k, d=None, geteilt=False: speicher.get(k, d))
    monkeypatch.setattr(g.lifespace.memory, "set", lambda k, v, geteilt=False: speicher.__setitem__(k, v))
    monkeypatch.setattr(g.lifespace.memory, "keys", lambda p="", geteilt=False: [k for k in speicher if k.startswith(p)])
    monkeypatch.setattr(g.lifespace.memory, "delete", lambda k, geteilt=False: speicher.pop(k, None) is not None)
    monkeypatch.setattr(g, "zeige_teil", lambda *a: None)
    monkeypatch.setattr(g, "gespraech_werkzeuge", lambda: [])
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda s="", timeout=None: {"unterbrochen": False, "gehoert_s": 1})
    g._speicher = speicher
    return g


def spricht(monkeypatch, g, *antworten):
    """Das Modell: je Aufruf eine Antwort – Text (kommt in Stücken) oder {"name", "arguments"} (Werkzeugaufruf).
    Liefert die Liste der Aufrufe (Nachrichten, Optionen)."""
    aufrufe, folge = [], iter(antworten)

    class Strom:
        def __init__(self, msgs, **k):
            aufrufe.append((msgs, k))
            self.a, self.result, self.aus = next(folge), None, False

        def abbrechen(self):
            self.aus = True

        def __iter__(self):
            text = self.a if isinstance(self.a, str) else ""
            for i in range(0, len(text), 5):
                if self.aus:
                    return
                yield text[i:i + 5]
            self.result = {"content": text, "stop_reason": "stop",
                           "tool_calls": [] if isinstance(self.a, str) else [{"id": "c1", **self.a}]}
    monkeypatch.setattr(g.lifespace.llm, "stream", Strom)
    return aufrufe


def ausgeredet(g):
    """Warten, bis alle Sätze beim Lautsprecher sind (eigener Faden)."""
    ende = time.time() + 5
    while g.laufend and time.time() < ende:
        time.sleep(0.005)
    assert not g.laufend


def test_gespraech_aktiv_bei_einer_person_oder_kuerzlich_gesprochen(geist):
    g = geist
    assert not g.gespraech_aktiv()
    g._speicher["anwesenheit"] = {"anwesend": True, "koerper": 1, "personen": [{"id": "p1", "name": "Nutzer"}],
                                  "aktualisiert": time.time()}
    assert g.gespraech_aktiv() and g.wer_spricht() == "Nutzer"
    assert "Nutzer seit" in g.kamera_kontext()
    g._speicher["anwesenheit"]["koerper"] = 2                    # zwei Menschen: reden vielleicht miteinander
    assert not g.gespraech_aktiv()
    g._speicher["anwesenheit"]["aktualisiert"] = time.time() - 120   # veraltet
    assert g.kamera_kontext() == "" and g.wer_spricht() == "stimme"
    g.stimme["zuletzt"] = time.time()
    assert g.gespraech_aktiv()


def test_mit_weckwort_zaehlt_nur_gesagtes_mit_weckwort(geist):
    """Radio im Hintergrund, Mensch allein vor der Kamera, gerade gesprochen: trotzdem kein Gespräch ohne Weckwort."""
    g = geist
    g._speicher["anwesenheit"] = {"anwesend": True, "koerper": 1, "personen": [{"id": "p1", "name": "Nutzer"}],
                                  "aktualisiert": time.time()}
    g.stimme["zuletzt"] = time.time()
    g.einlassen({"topic": "mikrofon.transkript", "data": {"text": "Untertitelung des ZDF für funk, 2017",
                                                          "angesprochen": False, "weckwort_noetig": True}})
    g.einlassen({"topic": "mikrofon.transkript", "data": {"text": "Kyma, wie spät ist es?",
                                                          "angesprochen": True, "weckwort_noetig": True}})
    assert g.eingang.empty() and not g.gespraech_wartet()
    g.einlassen({"topic": "mikrofon.weckwort", "data": {"text": "Kyma, wie spät ist es?", "weckwort": "Kyma"}})
    g.einlassen({"topic": "mikrofon.transkript", "data": {"text": "Ohne Weckwort eingestellt"}})
    assert g.eingang.qsize() == 2 and g.gespraech_wartet()
    while not g.eingang.empty():
        g.eingang.get_nowait()


def test_folgefrage_kurz_nach_der_antwort_braucht_kein_weckwort(geist):
    g = geist
    ev = {"topic": "mikrofon.transkript", "data": {"text": "Und morgen?", "angesprochen": True, "folgefrage": True,
                                                   "weckwort_noetig": True}}
    g.einlassen(ev)
    assert g.eingang.qsize() == 1 and g.gespraech_wartet()
    k = g.kandidat(g.eingang.get_nowait())
    assert k["typ"] == "dialog" and k["basis"] == 1.0 and g.gesprochen_an_mich(k)
    g.einlassen({**ev, "data": {**ev["data"], "folgefrage": "ja"}})        # nur echtes True zählt
    assert g.eingang.empty()


def test_transkript_wird_im_gespraech_zum_dialog(geist):
    g = geist
    k = g.kandidat({"topic": "mikrofon.transkript", "data": {"text": "Wie spät ist es?"}})
    assert k["typ"] == "sprache" and k["daten"]["kanal"] == "sprache"
    g.stimme["zuletzt"] = time.time()
    k = g.kandidat({"topic": "mikrofon.transkript", "data": {"text": "Wie spät ist es?"}})
    assert k["typ"] == "dialog" and k["basis"] == 1.0


def gesagt_ev(text, vor_s, topic="mikrofon.transkript"):
    return {"topic": topic, "ts": time.time() - vor_s, "data": {"text": text}}


def test_angestautes_gespraech_bekommt_eine_antwort(geist, monkeypatch):
    g = geist
    gemerkt = []
    monkeypatch.setattr(g.kg, "merke", lambda text, **k: gemerkt.append(text))
    g.stimme["zuletzt"] = time.time()
    ks = [g.kandidat(e) for e in (
        gesagt_ev("Und morgen?", 2), gesagt_ev("Uralt.", 200), gesagt_ev("Kyma, wie wird das Wetter?", 20),
        gesagt_ev("Kyma, wie wird das Wetter?", 20, "mikrofon.weckwort"),
        {"topic": "dialog.eingabe", "ts": time.time() - 5, "data": {"text": "getippt", "von": "mensch"}})]
    neu = g.sprache_buendeln(ks)
    assert [k["inhalt"] for k in neu] == ["getippt", "Kyma, wie wird das Wetter? Und morgen?"]
    assert neu[1]["daten"]["text"] == neu[1]["inhalt"] and neu[1]["daten"]["kanal"] == "sprache"
    assert gemerkt == ["Gehört, aber nicht mehr beantwortet: Uralt."]
    assert g.sprache_buendeln(ks[:1]) == ks[:1]


def test_gespraech_laeuft_der_reihe_nach(geist, monkeypatch):
    g = geist
    beantwortet = []
    monkeypatch.setattr(g, "FENSTER_S", 0.05)
    monkeypatch.setattr(g, "dialog", lambda k, st: beantwortet.append(k["inhalt"]))
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: d)
    monkeypatch.setattr(g.kg, "setze_selbst", lambda *a: None)
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.events, "publish", lambda *a: None)
    for text, vor_s in (("dritte", 1), ("erste", 300), ("zweite", 200)):       # beide über 120 s: gleiche Salienz
        g.eingang.put({"topic": "dialog.eingabe", "ts": time.time() - vor_s, "data": {"text": text, "von": "mensch"}})
    for _ in range(3):
        g.zyklus()
    assert beantwortet == ["erste", "zweite", "dritte"]


def test_angesprochen_waehrend_einer_arbeit(geist):
    g = geist
    assert not g.gespraech_wartet()
    g.eingang.put(gesagt_ev("irgendwer redet", 0))
    assert not g.gespraech_wartet()                              # nicht an mich gerichtet
    g.eingang.put(gesagt_ev("Kyma?", 0, "mikrofon.weckwort"))
    assert g.gespraech_wartet() and g.eingang.qsize() == 2       # nur nachgesehen, nichts entnommen


def test_person_benennen_eindeutig_oder_mit_kennung(geist):
    g = geist
    g._speicher["gesicht:p1"] = {"name": "", "merkmale": []}
    g._speicher["gesicht:p2"] = {"name": "", "merkmale": []}
    g._speicher["anwesenheit"] = {"anwesend": True, "personen": [{"id": "p1", "name": ""}, {"id": "p2", "name": ""}],
                                  "aktualisiert": time.time()}
    assert g.person_benennen({"name": "Maria"}).startswith("Nicht eindeutig: 2 Unbekannte")
    assert "heißt jetzt Maria" in g.werkzeug("person_benennen", {"name": "Maria", "id": "p2"})
    assert g._speicher["gesicht:p2"]["name"] == "Maria" and g._speicher["gesicht:p2"]["benannt_von"] == "geist"
    g._speicher["anwesenheit"]["personen"][1]["name"] = "Maria"
    assert "p1 heißt jetzt Tom" in g.person_benennen("Tom")


def test_gesprochene_frage_wird_beantwortet_und_gesprochen_nur_einmal(geist, monkeypatch):
    g = geist
    gesagt, gesendet = [], []
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda text, **k: gesagt.append(text) or {"gesprochen": True})
    monkeypatch.setattr(g, "antwort_senden", lambda d: gesendet.append(d))
    monkeypatch.setattr(g, "links_im_text", lambda t: ("", ""))
    monkeypatch.setattr(g.kg, "kontextblock", lambda *a, **k: "")
    monkeypatch.setattr(g.lifespace.web, "search", lambda b, anzahl=5: [{"titel": "Wetter", "url": "u", "auszug": "20 Grad"}])
    aufrufe = spricht(monkeypatch, g, "Es ist zehn Uhr.", {"name": "suchen", "arguments": {"begriff": "Wetter"}},
                      "Es sind 20 Grad.", "Immer noch 20 Grad.")
    monkeypatch.setattr(g.kg, "anteil_geist", lambda *a: 0.2)
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: {"notiz": ""})
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: "")
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "setze_selbst", lambda *a: None)
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: d)
    k = {"typ": "dialog", "inhalt": "Wie spät ist es?", "daten": {"text": "Wie spät ist es?", "kanal": "sprache"},
         "topic": "mikrofon.weckwort"}
    g.dialog(k, {})
    g.dialog(dict(k, topic="mikrofon.transkript"), {})        # dieselbe Äußerung als Transkript
    ausgeredet(g)
    assert len(aufrufe) == 1 and aufrufe[0][1]["denken"] is False       # EIN Aufruf, ohne stilles Nachdenken
    assert gesagt == ["Es ist zehn Uhr."] and len(gesendet) == 1
    assert gesendet[0]["kanal"] == "sprache" and gesendet[0]["auf"] == "Wie spät ist es?"
    assert time.time() - g.stimme["zuletzt"] < 5
    # Braucht die Antwort ein Werkzeug, sagt er es, statt zu schweigen; das Ergebnis geht in die Antwort ein
    g.dialog({"typ": "dialog", "inhalt": "Wie warm ist es?", "daten": {"kanal": "sprache"}, "topic": "mikrofon.transkript",
              "eingang": 123.0}, {})
    ausgeredet(g)
    assert gesagt[1:] == ["Ich sehe kurz nach.", "Es sind 20 Grad."] and gesendet[1]["auf_ts"] == 123.0
    assert gesendet[1]["text"] == "Es sind 20 Grad." and "20 Grad" in aufrufe[2][0][-1]["content"]
    # Dieselbe Frage später noch einmal gestellt: wieder eine Antwort
    g.dialog({"typ": "dialog", "inhalt": "Wie warm ist es?", "daten": {"kanal": "sprache"}, "topic": "mikrofon.transkript",
              "eingang": 130.0}, {})
    ausgeredet(g)
    assert len(gesagt) == 4


def test_werkzeug_sprechen_spricht_wirklich_oder_nennt_grund(geist, monkeypatch):
    g = geist
    gesagt = []
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen",
                        lambda text, **k: gesagt.append(text) or {"gesprochen": True, "dauer_s": 1.2})
    g.im_zug.clear()
    erg = g.werkzeug("sprechen", "ich bin Kyma")
    assert gesagt == ["ich bin Kyma"] and erg.startswith("Über den Lautsprecher gesprochen (1.2 s)") and g.im_zug["gesprochen"]

    def kaputt(text, **k):
        raise g.lifespace.LifespaceError(-32000, "Lautsprecher ist nicht aktiviert")
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", kaputt)
    g.im_auftrag["person"] = "mensch"                          # im Gespräch: die Antwort selbst steht ja im Chat
    assert g.werkzeug("sprechen", {"text": "Hallo"}) == "NICHT gesprochen – Lautsprecher ist nicht aktiviert"
    g.im_auftrag["person"] = None                              # auch von selbst gesagt: nie als Ersatz in den Dialog
    gezeigt = []
    monkeypatch.setattr(g.lifespace.events, "publish", lambda t, d: gezeigt.append(t))
    assert g.werkzeug("sprechen", {"text": "Hallo"}) == "NICHT gesprochen – Lautsprecher ist nicht aktiviert"
    assert gezeigt == []
    assert "sprechen" in g.DIALOG_AKTIONEN and "sprechen" in g.ZIEL_AKTIONEN


def test_behauptete_tonausgabe_wird_erkannt(geist):
    g = geist
    for t in ["ich bin Kyma.\n(Audioausgabe über Lautsprecher aktiviert.)",
              "„Ich bin Kyma.“ – wird jetzt über den Lautsprecher ausgegeben. Audio-Kanal ist aktiv.",
              "Die Audioausgabe ist aktiv."]:
        assert g.TON_BEHAUPTUNG.search(t), t
    for t in ["Ich bin Kyma.", "Soll ich dir das vorlesen?", "Der Lautsprecher-Test war gestern."]:
        assert not g.TON_BEHAUPTUNG.search(t), t


def test_chat_antwort_mit_erfundener_tonausgabe_wird_korrigiert(geist, monkeypatch):
    g = geist
    gesendet = []
    monkeypatch.setattr(g, "antwort_senden", lambda d: gesendet.append(d))
    monkeypatch.setattr(g, "links_im_text", lambda t: ("", ""))
    monkeypatch.setattr(g.kg, "kontextblock", lambda *a, **k: "")
    spricht(monkeypatch, g, "ich bin Kyma.\n(Audioausgabe über Lautsprecher aktiviert.)")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "Ich habe es noch nicht laut gesagt – soll ich?")
    for name, f in {"anteil_geist": lambda *a: 0.5, "frage_json": lambda *a, **k: {"notiz": ""},
                    "merke": lambda *a, **k: "", "zaehle": lambda *a, **k: None, "setze_selbst": lambda *a: None,
                    "selbst": lambda f, d=None: d}.items():
        monkeypatch.setattr(g.kg, name, f)
    g.dialog({"typ": "dialog", "inhalt": "Sprich 'ich bin Kyma'", "daten": {"text": "Sprich 'ich bin Kyma'", "von": "mensch"},
              "topic": "dialog.eingabe"}, {})
    assert gesendet[0]["text"] == "Ich habe es noch nicht laut gesagt – soll ich?"


def test_personen_merken_unter_einem_namen_pruefstand_nie(geist, monkeypatch):
    """0.11.39: Chat („mensch“) und Sprache ohne Gesicht („stimme“) landen bei der bekannten Person; über den
    Prüfstand lernt der Geist nichts – und die Antwort an ihn geht trotzdem an „pruefstand“."""
    g = geist
    gesendet, lernen = [], []
    monkeypatch.setattr(g, "antwort_senden", lambda d: gesendet.append(d))
    monkeypatch.setattr(g, "handeln", lambda *a, **k: [])
    monkeypatch.setattr(g, "links_im_text", lambda t: ("", ""))
    monkeypatch.setattr(g, "hinweis_aufnehmen", lambda *a: None)
    monkeypatch.setattr(g.kg, "kontextblock", lambda *a, **k: "")
    spricht(monkeypatch, g, "Gern.")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs: "Gern.")
    monkeypatch.setattr(g.kg, "anteil_geist", lambda *a: 0.2)
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: lernen.append(a) or {"notiz": "spielt gern Go"})
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: "")
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "setze_selbst", lambda *a: None)
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: d)
    g._speicher["gesicht:p1"] = {"name": "Maria", "gesehen": 50}
    g.dialog({"typ": "dialog", "inhalt": "Ich spiele gern Go.", "daten": {"text": "Ich spiele gern Go.", "von": "mensch"},
              "topic": "dialog.eingabe"}, {})
    assert gesendet[-1]["an"] == "mensch"                          # Antwort geht dorthin, woher die Frage kam
    assert g._speicher["person:Maria"]["notizen"] == ["spielt gern Go"] and "person:mensch" not in g._speicher
    n = len(lernen)
    g.dialog({"typ": "dialog", "inhalt": "Erinnerungsprüfung: Worum ging es?",
              "daten": {"text": "Erinnerungsprüfung: Worum ging es?", "von": "pruefstand"}, "topic": "dialog.eingabe"}, {})
    assert gesendet[-1]["an"] == "pruefstand" and "person:pruefstand" not in g._speicher
    assert len(lernen) == n                                        # kein Lern-Aufruf (spart auch eine LLM-Anfrage)
