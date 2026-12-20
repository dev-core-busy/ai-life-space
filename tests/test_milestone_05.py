"""Meilenstein 0.5: Mikrofon + STT, Kamera, Lautsprecher (simuliert), Vision, Schnittstellen-Anzeige."""

import asyncio
import base64
import json
import math
import shutil
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import lifespace
from controller.hardware import (HardwareConfig, HardwareError, KameraConfig, Lautsprecher, LautsprecherConfig,
                                 MikrofonConfig, STT, STTConfig, motion_score, pcm_to_wav, rms, to_pcm,
                                 ohne_weckwort, weckwort_gefunden, weckwort_noetig, weckwort_treffer)
from controller.llm import to_anthropic, to_openai
from lifespace.client import Client, LifespaceError

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg fehlt")


def tone(seconds=0.5, amp=6000):
    n = int(16000 * seconds)
    return struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(n)))


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- Hilfsfunktionen
def test_audio_helpers():
    pcm = tone(0.2)
    assert run(to_pcm(pcm_to_wav(pcm))) == pcm               # WAV 16 kHz mono ohne Umwandlung
    assert rms(bytes(3200)) == 0 and rms(pcm) > 3000
    assert motion_score(bytes(100), bytes(100)) == 0 and motion_score(bytes(100), bytes([50]) * 100) == 50


def test_vision_parts_conversion():
    msg = [{"role": "user", "content": [{"type": "text", "text": "Was ist das?"},
                                        {"type": "image", "media_type": "image/jpeg", "data": "QUJD"}]}]
    o, _ = to_openai(msg, [], "")
    assert o[0]["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}
    _, a, _ = to_anthropic(msg, [], "")
    assert a[0]["content"][1]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}


# --------------------------------------------------------------------------- Lautsprecher
def test_speaker_priority_queue(tmp_path):
    async def go():
        ls = Lautsprecher(LautsprecherConfig(aktiv=True, quelle="sim"), tmp_path)
        wav = pcm_to_wav(tone(0.3))
        await ls.play(wav, "erst", 5, warten=False)            # spielt sofort
        await ls.play(wav, "unwichtig", 9, warten=False)
        await ls.play(wav, "dringend", 1, warten=True)
        while ls.current or not ls.queue.empty():
            await asyncio.sleep(0.05)
        return [p["skript"] for p in ls.played]
    assert run(go()) == ["erst", "dringend", "unwichtig"]
    assert (tmp_path / "letzte_wiedergabe.wav").exists()
    with pytest.raises(HardwareError, match="nicht aktiviert"):
        run(Lautsprecher(LautsprecherConfig(aktiv=False), tmp_path).play(b"x", "s"))


# --------------------------------------------------------------------------- STT
def test_stt_fern_protocol():
    import websockets

    received = {}

    async def handler(ws):
        received["auth"] = ws.request.headers.get("Authorization")
        audio = b""
        async for raw in ws:
            m = json.loads(raw)
            if m["type"] == "start":
                received["start"] = m
                await ws.send(json.dumps({"type": "ready"}))
            elif m["type"] == "audio":
                audio += base64.b64decode(m["pcmBase64"])
                if m["endOfUtterance"]:
                    await ws.send(json.dumps({"type": "final", "text": f"{len(audio)} Bytes gehört"}))
            elif m["type"] == "stop":
                await ws.send(json.dumps({"type": "stopped"}))

    async def go():
        async with websockets.serve(handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            stt = STT(STTConfig(anbieter="fern", url=f"ws://127.0.0.1:{port}/ws/stt", token="geheim"))
            return await stt.transcribe(pcm_to_wav(tone(1.0)))
    assert run(go()) == "32000 Bytes gehört"
    assert received["start"]["sampleRate"] == 16000 and received["start"]["language"] == "de"
    assert received["auth"] is None                          # Token nur über wss://


def test_stt_ablehnung_wird_verstaendlich_gemeldet():
    import websockets

    async def ablehnen(conn, req):
        return conn.respond(403, "Forbidden")

    async def go():
        async with websockets.serve(lambda ws: None, "127.0.0.1", 0, process_request=ablehnen) as srv:
            stt = STT(STTConfig(anbieter="fern", url=f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/ws/stt"))
            with pytest.raises(HardwareError, match="HTTP 403.*Token prüfen"):
                await stt.transcribe(pcm_to_wav(tone(0.3)))
            return stt.status()["letzter_fehler"]
    assert "lehnt den Zugang ab" in run(go())


def test_einzelner_aussetzer_ist_keine_stoerung(tmp_path, monkeypatch):
    from controller.hardware import HardwareHub

    async def go():
        hub = HardwareHub(HardwareConfig(mikrofon=MikrofonConfig(aktiv=True, quelle="sim"),
                                         stt=STTConfig(anbieter="lokal")), tmp_path)
        folge = []

        async def erkennen(pcm, sprache):
            if (f := folge.pop(0)):
                raise f
            return "Hallo"
        monkeypatch.setattr(hub.stt, "_lokal_erkennen", erkennen)

        async def versuch(fehler=None):
            folge.append(fehler)
            try:
                await hub.stt.transcribe(pcm_to_wav(tone(0.3)))
            except HardwareError:
                pass
            return hub.status()["stt"]["gestoert"]
        assert await versuch(asyncio.TimeoutError()) == ""                  # einmal zu spät: keine Meldung
        assert hub.stt.status()["letzter_fehler"] == "Der Dienst hat nicht rechtzeitig geantwortet"
        assert "nicht rechtzeitig" in await versuch(asyncio.TimeoutError())   # wiederholt: Störung
        hub.cfg.mikrofon.quelle = "browser"                                 # Mikrofon aus (kein Browser verbunden)
        assert hub.status()["stt"]["gestoert"] == ""
        hub.cfg.mikrofon.quelle = "sim"
        hub.stt._fehler_zeit -= hub.stt.STOERUNG_S                          # lange her
        assert hub.status()["stt"]["gestoert"] == ""
        assert "lehnt den Zugang ab" in await versuch(HardwareError(hub.stt._abgelehnt(403)))     # sofort und dauerhaft
        hub.cfg.mikrofon.quelle = "browser"
        assert "lehnt den Zugang ab" in hub.status()["stt"]["gestoert"]
        hub.cfg.mikrofon.quelle = "sim"
        assert await versuch() == "" and hub.stt.letzter_fehler == ""
    run(go())


@pytest.mark.parametrize("text, erwartet", [
    ("Hallo Kyma, wie geht es dir?", True), ("Kima, bist du da?", True), ("hey KÜMA!", True), ("Kimma hörst du", True),
    ("Chyma?", True), ("Das Klima ist warm.", False), ("Er kam nie an.", False), ("Komm mal her", False),
    ("Prima!", False), ("Kim aß ein Eis", False), ("", False)])
def test_weckwort_nach_klang(text, erwartet):
    assert weckwort_gefunden(text, "Kyma") is erwartet


def test_mehrere_und_mehrteilige_weckwoerter():
    assert weckwort_gefunden("Okay Jarwis, Licht an", "Kyma, jarvis")
    assert weckwort_gefunden("hei, hey Kima!", "Hey Kyma") and not weckwort_gefunden("Kima allein", "Hey Kyma")
    assert not weckwort_gefunden("irgendetwas", "") and not weckwort_gefunden("irgendetwas", " , ")


@pytest.mark.parametrize("text, gehoert, aehnlichkeit", [
    ("Kima, bist du da?", "Kima", 1.0), ("Das Klima ist warm.", "Klima", 0.8), ("Kim aß ein Eis", "Kim", 0.75),
    ("Prima!", "Prima", 0.6), ("Untertitelung des ZDF für funk, 2017", "für", 0.25), ("Kima-Test", "Kima", 1.0)])
def test_weckwort_aehnlichkeit(text, gehoert, aehnlichkeit):
    t = weckwort_treffer(text, "Kyma")
    assert t["gehoert"] == gehoert and t["aehnlichkeit"] == aehnlichkeit and t["weckwort"] == "Kyma"


def test_weckwort_schwelle_regelt_die_erkennung():
    assert not weckwort_gefunden("Das Klima ist warm.", "Kyma")                    # Standard 100 %: nur gleich klingend
    assert weckwort_gefunden("Das Klima ist warm.", "Kyma", 0.8)
    assert weckwort_gefunden("Kim aß ein Eis", "Kyma", 0.75) and not weckwort_gefunden("Kim aß ein Eis", "Kyma", 0.8)
    assert not weckwort_gefunden("Untertitelung des ZDF für funk, 2017", "Kyma", 0.1)   # unter 50 % zählt nie
    assert weckwort_gefunden("Er kam nie an.", "Kyma", 0.5)                       # „kam“: genau 50 %
    assert weckwort_treffer("hei, hey Kima!", "Hey Kyma")["gehoert"] == "hey Kima"
    assert weckwort_treffer("nichts", "")["aehnlichkeit"] == 0.0
    assert ohne_weckwort("Klima, ja", "Kyma", 0.8) == "ja" and ohne_weckwort("Klima, ja", "Kyma") == "Klima, ja"


def test_weckwort_aehnlichkeit_einstellen(make_config, tmp_path):
    from controller import settings
    assert MikrofonConfig().weckwort_aehnlichkeit == 1.0
    for falsch in (0.3, 1.2, "viel"):
        with pytest.raises(ValueError, match="weckwort_aehnlichkeit"):
            MikrofonConfig(weckwort_aehnlichkeit=falsch)
    cfg = make_config()
    cfg.config_path, cfg.secrets_path = tmp_path / "controller.toml", tmp_path / "secrets.toml"
    hw = settings.save(cfg, {"mikrofon": {"weckwort": "Kyma", "weckwort_aehnlichkeit": 0.8}})[4]
    assert hw.mikrofon.weckwort_aehnlichkeit == 0.8 and "weckwort_aehnlichkeit = 0.8" in cfg.config_path.read_text()
    with pytest.raises(ValueError):
        settings.save(cfg, {"mikrofon": {"weckwort_aehnlichkeit": 0.2}})


def test_gespraech_nachlauf_einstellen(make_config, tmp_path):
    from controller import settings
    assert MikrofonConfig().gespraech_nachlauf_s == 10
    for falsch in (0, 61, "zehn", True):
        with pytest.raises(ValueError, match="gespraech_nachlauf_s"):
            MikrofonConfig(gespraech_nachlauf_s=falsch)
    cfg = make_config()
    cfg.config_path, cfg.secrets_path = tmp_path / "controller.toml", tmp_path / "secrets.toml"
    hw = settings.save(cfg, {"mikrofon": {"gespraech_nachlauf_s": 25}})[4]
    assert hw.mikrofon.gespraech_nachlauf_s == 25 and "gespraech_nachlauf_s = 25" in cfg.config_path.read_text()


def test_folgefrage_ohne_weckwort_nur_kurz_nach_gesprochener_antwort(tmp_path):
    """Nach einer gesprochenen Antwort geht das Gespräch ``gespraech_nachlauf_s`` ohne Weckwort weiter – danach,
    oder ohne vorherige Antwort, zählt nur Gesagtes mit Weckwort."""
    from controller.hardware import HardwareHub

    async def go():
        gesendet = []

        async def publish(topic, data):
            gesendet.append((topic, data))
        hub = HardwareHub(HardwareConfig(mikrofon=MikrofonConfig(aktiv=True, quelle="sim", weckwort="Kyma",
                                                                 gespraech_nachlauf_s=10),
                                         stt=STTConfig(anbieter="lokal")), tmp_path, publish=publish)
        text = {"t": ""}

        async def erkennen(pcm, sprache):
            return text["t"]
        hub.stt._lokal_erkennen = erkennen

        async def sag(t, vor_s=None):
            text["t"] = t
            if vor_s is not None:
                hub.lautsprecher.sprache_ende = time.monotonic() - vor_s - 0.5   # Äußerung dauert 0,5 s
            hub._satzende = 0.0                                     # kein Nachsatz zur vorigen Äußerung
            gesendet.clear()
            await hub._utterance(tone(0.5))
            return next(d for top, d in gesendet if top == "mikrofon.transkript"), [top for top, _ in gesendet]

        d, _ = await sag("Wie spät ist es?")                       # nie gesprochen: Weckwort nötig
        assert d["angesprochen"] is False and d["folgefrage"] is False and d["weckwort_noetig"] is True
        d, topics = await sag("Und morgen?", vor_s=3)               # 3 s nach der Antwort: Folgefrage
        assert d["angesprochen"] is True and d["folgefrage"] is True and "mikrofon.weckwort" not in topics
        d, _ = await sag("Und übermorgen?", vor_s=15)               # zu spät
        assert d["angesprochen"] is False and d["folgefrage"] is False
        d, topics = await sag("Kyma, hallo")                        # Weckwort: keine Folgefrage, eigenes Ereignis
        assert d["angesprochen"] is True and d["folgefrage"] is False and "mikrofon.weckwort" in topics
        hub.cfg.mikrofon.weckwort = ""
        d, _ = await sag("Ohne Weckwort eingestellt", vor_s=3)      # ohne Weckwort gibt es keine Folgefragen
        assert d["folgefrage"] is False and d["weckwort_noetig"] is False
        await hub.stop()
    run(go())


def test_weckwort_noetig_und_entfernen():
    assert weckwort_noetig("Kyma") and weckwort_noetig("Kyma, jarvis")
    assert not weckwort_noetig("") and not weckwort_noetig(" , ") and not weckwort_noetig(None)
    assert ohne_weckwort("Kyma, ja", "Kyma") == "ja"
    assert ohne_weckwort("Kima: nein 2", "Kyma") == "nein 2"                       # nach Gehör geschrieben
    assert ohne_weckwort("ja, Kyma!", "Kyma") == "ja, !"
    assert ohne_weckwort("Okay Jarwis, ok", "Kyma, jarvis") == "Okay , ok"
    assert ohne_weckwort("Das Klima ist warm", "Kyma") == "Das Klima ist warm"


def test_stt_openai():
    got = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got["path"], got["auth"] = self.path, self.headers.get("Authorization")
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"text": "Hallo Welt"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        stt = STT(STTConfig(anbieter="openai", url=f"http://127.0.0.1:{srv.server_port}/v1", token="k"))
        assert run(stt.transcribe(pcm_to_wav(tone(0.3)))) == "Hallo Welt"
        assert got == {"path": "/v1/audio/transcriptions", "auth": "Bearer k"}
    finally:
        srv.shutdown()
    with pytest.raises(HardwareError, match="Kein STT"):
        run(STT(STTConfig()).transcribe(b"x"))


# --------------------------------------------------------------------------- über den Controller
@pytest.fixture
def hw(make_config, controller_factory, monkeypatch):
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


def test_microphone_record_and_disabled(hw):
    hw(mikrofon=MikrofonConfig(aktiv=True, quelle="sim"), stt=STTConfig(anbieter="fake"))
    wav = lifespace.mikrofon.aufnehmen(0.5)
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 16000
    assert lifespace.mikrofon.transkribieren(0.3).startswith("Erkannt: 0.3")
    with pytest.raises(LifespaceError, match="nicht aktiviert"):
        lifespace.kamera.foto()


def test_listening_events_and_wakeword(hw):
    rc = hw(mikrofon=MikrofonConfig(aktiv=True, quelle="sim", zuhoeren=True, stille_ms=300, weckwort="erkannt"),
            stt=STTConfig(anbieter="fake"))
    admin = Client(str(rc.cfg.admin_socket))
    try:
        end = time.time() + 15
        topics = set()
        while time.time() < end and not {"mikrofon.sprache", "mikrofon.transkript", "mikrofon.weckwort"} <= topics:
            time.sleep(0.2)
            topics = {e["topic"] for e in admin.call("events.recent", {"limit": 50})}
        assert {"mikrofon.sprache", "mikrofon.transkript", "mikrofon.weckwort"} <= topics
        transkript = next(e for e in admin.call("events.recent", {"limit": 50}) if e["topic"] == "mikrofon.transkript")
        assert transkript["von"] == "controller"
        assert transkript["data"]["angesprochen"] is True and transkript["data"]["weckwort_noetig"] is True
    finally:
        admin.close()


def test_weckwort_test_ueber_das_mikrofon(hw):
    """„Jetzt testen“: hört auch ohne „dauerhaft zuhören“ zu, bis das Weckwort fällt – Skripte bekommen nichts davon."""
    rc = hw(mikrofon=MikrofonConfig(aktiv=True, quelle="sim", stille_ms=300, weckwort="Kyma"),
            stt=STTConfig(anbieter="fake"))
    admin = Client(str(rc.cfg.admin_socket))
    try:
        # die Simulation „spricht“ Töne, die fake-STT schreibt „Erkannt: … Sekunden“
        r = admin.call("mikrofon.weckwort_test", {"sekunden": 15, "weckwort": "erkannt"}, 30)
        assert r["erkannt"] and r["gehoert"][-1]["text"].startswith("Erkannt") and r["gehoert"][-1]["aehnlichkeit"] == 1.0
        r = admin.call("mikrofon.weckwort_test", {"sekunden": 5, "aehnlichkeit": 1.0}, 30)    # „Kyma“ fällt nie
        assert not r["erkannt"] and r["sekunden"] == 5
        topics = {e["topic"] for e in admin.call("events.recent", {"limit": 200})}
        assert not topics & {"mikrofon.sprache", "mikrofon.transkript", "mikrofon.weckwort"}
        assert rc.controller.hardware.mikrofon.test_lauscher == 0
    finally:
        admin.close()


def test_weckwort_test_meldet_fehlende_voraussetzungen(hw):
    rc = hw(mikrofon=MikrofonConfig(aktiv=True, quelle="browser", weckwort="Kyma"), stt=STTConfig(anbieter="fake"))
    admin = Client(str(rc.cfg.admin_socket))
    try:
        with pytest.raises(LifespaceError, match="Kein Browser als Mikrofon verbunden.*Kopfzeile"):
            admin.call("mikrofon.weckwort_test", {"sekunden": 5})
        with pytest.raises(LifespaceError, match="Zahl"):
            admin.call("mikrofon.weckwort_test", {"aehnlichkeit": "viel"})
    finally:
        admin.close()


@needs_ffmpeg
def test_camera_photo_stream_and_usage(hw):
    rc = hw(kamera=KameraConfig(aktiv=True, quelle="sim", breite=160, hoehe=120, fps=10))
    jpg = lifespace.kamera.foto()
    assert jpg[:2] == b"\xff\xd8" and jpg[-2:] == b"\xff\xd9"
    bilder = list(lifespace.kamera.bilder(anzahl=3, fps=10))
    assert len(bilder) == 3 and all(b[:2] == b"\xff\xd8" for b in bilder)
    assert "Kamera" in rc.controller._in_use("extern")
    st = Client(str(rc.cfg.admin_socket))
    try:
        assert st.call("hardware.status")["kamera"]["offen"] is True
    finally:
        st.close()
