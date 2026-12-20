"""Browser als Gerät: Kamera, Mikrofon, Lautsprecher über WS /api/geraet (controller/hardware.py, web.py)."""

import asyncio
import math
import struct
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from controller.anmeldung import Anmeldung
from controller.hardware import (B_GRAU, B_JPEG, B_TON, CHUNK_BYTES, MOTION_H, MOTION_W, HardwareConfig,
                                 HardwareError, HardwareHub, KameraConfig, LautsprecherConfig, MikrofonConfig)
from controller.web import COOKIE, create_app

JPEG = b"\xff\xd8" + b"bild" + b"\xff\xd9"


def ton(n=CHUNK_BYTES, amp=6000):
    return struct.pack(f"<{n // 2}h", *(int(amp * math.sin(i / 3)) for i in range(n // 2)))


class FakeBrowser:
    """Verbindung wie _WsVerbindung; meldet Wiedergaben sofort als fertig."""

    def __init__(self, hub, fertig=True):
        self.hub, self.fertig = hub, fertig
        self.json, self.bytes, self.closed = [], [], None
        self._kopf = None

    async def send_json(self, d):
        self.json.append(d)
        if d.get("typ") == "wiedergabe":
            self._kopf = d

    async def send_bytes(self, b):
        self.bytes.append(b)
        if self._kopf and self.fertig:
            self.hub.browser.nachricht(self, {"typ": "fertig", "id": self._kopf["id"]})

    async def close(self, code=1000):
        self.closed = code

    def bedarf(self, name):
        werte = [d[name] for d in self.json if d.get("typ") == "bedarf" and name in d]
        return werte[-1] if werte else None


async def bis(bedingung, timeout=3.0):
    ende = asyncio.get_running_loop().time() + timeout
    while not bedingung():
        if asyncio.get_running_loop().time() > ende:
            raise AssertionError("Bedingung nicht erfüllt")
        await asyncio.sleep(0.02)


def hub_mit(tmp_path, **hw):
    return HardwareHub(HardwareConfig(**hw), tmp_path)


def test_mikrofon_nur_browser(tmp_path):
    async def go():
        hub = hub_mit(tmp_path, mikrofon=MikrofonConfig(aktiv=True, quelle="browser"))
        assert hub.status()["mikrofon"]["quelle_aktiv"] is None
        with pytest.raises(HardwareError, match="Kein Browser"):
            await hub.mikrofon.record(0.2)
        fb = FakeBrowser(hub)
        await hub.browser.verbinden(fb, ["mikrofon", "unsinn"], "Test")
        assert fb.json[0]["typ"] == "bereit" and fb.json[0]["geraete"] == ["mikrofon"]
        assert hub.status()["browser"]["verbunden"] and hub.status()["mikrofon"]["quelle_aktiv"] == "browser"
        aufnahme = asyncio.create_task(hub.mikrofon.record(0.25))
        await bis(lambda: fb.bedarf("mikrofon") is True)           # erst bei Bedarf sendet der Browser
        for _ in range(10):                                        # Stückgröße egal, Controller schneidet neu
            hub.browser.empfangen(fb, bytes([B_TON]) + ton(1000))
        pcm = await asyncio.wait_for(aufnahme, 3)
        assert len(pcm) == 8000 and pcm == (ton(1000) * 10)[:8000]
        await hub.browser.trennen(fb)
        assert hub.status()["browser"]["verbunden"] is False
        await hub.stop()
    asyncio.run(go())


def test_vorrang_und_rueckfall(tmp_path):
    """Browser ersetzt die Simulation nur, solange er verbunden ist – Zuhören läuft durch."""
    async def go():
        hub = hub_mit(tmp_path, mikrofon=MikrofonConfig(aktiv=True, quelle="sim", zuhoeren=True, browser_vorrang=True))
        await hub.start()
        await bis(lambda: hub.mikrofon.quelle_laufend == "sim")
        fb = FakeBrowser(hub)
        await hub.browser.verbinden(fb, ["mikrofon"])
        await bis(lambda: hub.mikrofon.quelle_laufend == "browser" and hub.mikrofon.running)
        assert fb.bedarf("mikrofon") is True
        await hub.browser.trennen(fb)
        await bis(lambda: hub.mikrofon.quelle_laufend == "sim" and hub.mikrofon.running)
        assert hub.browser.bedarf["mikrofon"] is False
        await hub.stop()
    asyncio.run(go())


def test_ohne_vorrang_bleibt_quelle(tmp_path):
    async def go():
        hub = hub_mit(tmp_path, mikrofon=MikrofonConfig(aktiv=True, quelle="sim"))
        await hub.browser.verbinden(FakeBrowser(hub), ["mikrofon"])
        assert hub.status()["mikrofon"]["quelle_aktiv"] == "sim"
        assert len(await hub.mikrofon.record(0.1)) == 3200
        await hub.stop()
    asyncio.run(go())


def test_kamera_bilder_und_bewegung(tmp_path):
    async def go():
        ereignisse = []

        async def publish(topic, data):
            ereignisse.append((topic, data))
        hub = HardwareHub(HardwareConfig(kamera=KameraConfig(aktiv=True, quelle="browser", bewegung=True,
                                                             bewegung_pause_s=0)), tmp_path, publish)
        fb = FakeBrowser(hub)
        await hub.browser.verbinden(fb, ["kamera"])
        await bis(lambda: fb.bedarf("kamera") is True)            # Bewegungserkennung öffnet die Kamera
        assert fb.json[0]["kamera"]["breite"] == 640
        foto = asyncio.create_task(hub.kamera.snapshot(3))
        await asyncio.sleep(0.05)
        hub.browser.empfangen(fb, bytes([B_JPEG]) + JPEG)
        assert await foto == JPEG
        hub.browser.empfangen(fb, bytes([B_GRAU]) + bytes(MOTION_W * MOTION_H))
        hub.browser.empfangen(fb, bytes([B_GRAU]) + bytes([200]) * (MOTION_W * MOTION_H))
        await bis(lambda: any(t == "kamera.bewegung" for t, _ in ereignisse))
        # neue Kamera-Einstellungen gehen an den Browser
        await hub.reconfigure(HardwareConfig(kamera=KameraConfig(aktiv=True, quelle="browser", breite=320, hoehe=240)))
        assert fb.json[-1]["typ"] == "konfig" or any(d.get("typ") == "konfig" and d["kamera"]["breite"] == 320
                                                     for d in fb.json)
        await hub.stop()
    asyncio.run(go())


def test_lautsprecher_im_browser(tmp_path):
    async def go():
        hub = hub_mit(tmp_path, lautsprecher=LautsprecherConfig(aktiv=True, quelle="sim", browser_vorrang=True,
                                                                lautstaerke=0.5))
        wav_pcm = ton(3200)
        from controller.hardware import pcm_to_wav
        await hub.lautsprecher.play(pcm_to_wav(wav_pcm), "s", warten=True)   # ohne Browser: Simulation
        assert (tmp_path / "lautsprecher" / "letzte_wiedergabe.wav").exists()
        fb = FakeBrowser(hub)
        await hub.browser.verbinden(fb, ["lautsprecher"])
        assert hub.status()["lautsprecher"]["quelle_aktiv"] == "browser"
        info = await hub.lautsprecher.play(pcm_to_wav(wav_pcm), "s", warten=True)
        kopf = [d for d in fb.json if d.get("typ") == "wiedergabe"][0]
        assert info["gespielt"] and kopf["lautstaerke"] == 0.5 and fb.bytes == [wav_pcm]
        assert kopf["sprache"] is False                            # Ton eines Skripts: kein sprechendes Gesicht
        # Browser getrennt mitten in der Wiedergabe → Fehler statt Hängen
        fb.fertig = False
        laeuft = asyncio.create_task(hub.lautsprecher.play(pcm_to_wav(wav_pcm), "s", warten=True))
        await bis(lambda: len(fb.bytes) == 2)
        assert await hub.lautsprecher.stop_current() is True and fb.json[-1] == {"typ": "stopp"}
        await hub.browser.trennen(fb, absicht=True)
        with pytest.raises(HardwareError, match="getrennt"):
            await laeuft
        await hub.stop()
    asyncio.run(go())


def test_gesprochenes_ist_fuer_den_browser_gekennzeichnet(tmp_path, monkeypatch):
    async def go():
        from controller.hardware import pcm_to_wav
        hub = hub_mit(tmp_path, lautsprecher=LautsprecherConfig(aktiv=True, quelle="browser"))

        async def saetze(text):
            for _ in text.split("."):
                yield pcm_to_wav(ton(3200))
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", saetze)
        fb = FakeBrowser(hub)
        await hub.browser.verbinden(fb, ["lautsprecher"])
        assert (await hub.sagen("Eins. Zwei", "geist"))["gesprochen"]
        assert [d["sprache"] for d in fb.json if d.get("typ") == "wiedergabe"] == [True, True]
        await hub.stop()
    asyncio.run(go())


def test_nur_ein_browser(tmp_path):
    async def go():
        hub = hub_mit(tmp_path)
        a, b = FakeBrowser(hub), FakeBrowser(hub)
        await hub.browser.verbinden(a, ["mikrofon"])
        await hub.browser.verbinden(b, ["kamera"])
        assert a.closed == 4409 and hub.browser.verbindung is b and hub.browser.geraete == {"kamera"}
        await hub.browser.trennen(a)                               # alter Browser trennt nicht den neuen
        assert hub.browser.verbindung is b
        hub.browser.empfangen(a, bytes([B_JPEG]) + JPEG)           # Daten des alten werden verworfen
        assert hub.browser.bilder.empty()
    asyncio.run(go())


# --------------------------------------------------------------------------- über die Weboberfläche
@pytest.fixture
def web(tmp_path):
    hub = hub_mit(tmp_path, mikrofon=MikrofonConfig(aktiv=True, quelle="browser"))
    ctrl = SimpleNamespace(anmeldung=Anmeldung(tmp_path), cfg=SimpleNamespace(data_dir=tmp_path), hardware=hub)
    ctrl.anmeldung.setze_passwort("geheim-123")
    client = TestClient(create_app(ctrl), base_url="http://als.test")
    client.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    client.hub = hub
    client.keks = {"Cookie": f"{COOKIE}={client.cookies[COOKIE]}"}
    return client


def test_web_geraet_braucht_anmeldung(web):
    for kopf in ({}, {**web.keks, "Origin": "http://boese.example"}):
        with pytest.raises(Exception):
            with web.websocket_connect("/api/geraet", headers=kopf) as ws:
                ws.receive_json()
    assert web.hub.browser.verbindung is None


def test_web_geraet_verbindet_und_empfaengt(web):
    with web.websocket_connect("/api/geraet", headers=web.keks) as ws:
        ws.send_json({"typ": "hallo", "geraete": ["mikrofon", "lautsprecher"], "name": "Testbrowser"})
        bereit = ws.receive_json()
        assert bereit["typ"] == "bereit" and bereit["geraete"] == ["lautsprecher", "mikrofon"]
        st = web.hub.status()["browser"]
        assert st["verbunden"] and st["name"] == "Testbrowser"
        ws.send_bytes(bytes([B_TON]) + ton(320))
        ws.send_json({"typ": "fertig", "id": "kaputt"})            # Unsinn wird ignoriert
        ws.send_text("kein json")
        # ein zweiter Browser übernimmt, der erste wird geschlossen
        with web.websocket_connect("/api/geraet", headers=web.keks) as ws2:
            ws2.send_json({"typ": "hallo", "geraete": ["kamera"]})
            assert ws2.receive_json()["typ"] == "bereit"
            with pytest.raises(Exception):
                while True:
                    ws.receive_json()
            assert web.hub.browser.geraete == {"kamera"}
    assert web.hub.browser.verbindung is None


def test_web_geraet_ohne_hallo(web):
    with web.websocket_connect("/api/geraet", headers=web.keks) as ws:
        ws.send_json({"typ": "etwas"})
        with pytest.raises(Exception):
            ws.receive_json()
    assert web.hub.browser.verbindung is None


@pytest.mark.parametrize("code, gewartet", ((1000, False), (1005, True), (1006, True)))
def test_nur_ausgeschaltet_ist_absicht(tmp_path, code, gewartet):
    """uvicorn meldet auch einen harten Abriss als 1005 – live galt das Mikrofon dann als ausgeschaltet."""
    hub = hub_mit(tmp_path)
    anm = Anmeldung(tmp_path)
    anm.setze_passwort("geheim-123")
    app = create_app(SimpleNamespace(hardware=hub, anmeldung=anm, cfg=SimpleNamespace(data_dir=tmp_path), admin_methods={}))
    with TestClient(app, cookies={COOKIE: anm.neue_sitzung()}) as client:
        with client.websocket_connect("/api/geraet") as ws:
            ws.send_json({"typ": "hallo", "geraete": ["mikrofon"], "gespraech": False, "leitung": "x"})
            assert ws.receive_json()["typ"] == "bereit"
            ws.close(code)
        for _ in range(100):
            if hub.browser.verbindung is None:
                break
            __import__("time").sleep(0.02)
        assert hub.browser.haelt is gewartet
