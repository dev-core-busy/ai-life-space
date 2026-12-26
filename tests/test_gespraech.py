"""Schnelles Gespräch (0.11.55): sofort antworten, satzweise sprechen, ins Wort fallen."""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

import lifespace
from controller import einwurf, llm as llm_mod
from controller.config import LLMConfig
from controller.llm import LLMService
from controller.hardware import (B_TON, HardwareConfig, HardwareError, HardwareHub, LautsprecherConfig, MikrofonConfig, STTConfig,
                                 TTSConfig, pcm_to_wav)
from test_sinne import ausgeredet, lade, spricht


@pytest.fixture
def verbunden(make_config, controller_factory, monkeypatch):
    """Echter Controller; das SDK spricht als Skript mit ihm."""
    def start(**kw):
        cfg = make_config(allow_unidentified=True)
        for k, v in kw.items():
            setattr(cfg, k, v)
        rc = controller_factory(cfg)
        monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
        monkeypatch.setattr(lifespace.client, "_default", None)
        return rc
    yield start
    if lifespace.client._default:
        lifespace.client._default.close()


def test_laufende_antwort_abbrechen(verbunden):
    """Abbrechen beendet das Iterieren sofort und stellt den Aufruf im Controller wirklich ein."""
    rc = verbunden()
    beendet = threading.Event()

    async def endlos(messages, tools, max_tokens, on_delta, state, denken=None):
        import asyncio
        try:
            while True:
                await on_delta("Wort ")
                await asyncio.sleep(0.02)
        finally:
            beendet.set()
    rc.controller.llm.default.chat = endlos
    strom = lifespace.llm.stream([{"role": "user", "content": "erzähl"}], denken=False)
    start, n = time.monotonic(), 0
    for _ in strom:
        n += 1
        if n == 3:
            strom.abbrechen()
    assert n == 3 and strom.result is None and time.monotonic() - start < 5
    assert beendet.wait(5)
    ende = time.monotonic() + 5
    while rc.controller._llm_laufend and time.monotonic() < ende:
        time.sleep(0.02)
    assert not rc.controller._llm_laufend and not rc.controller._llm_abgebrochen
    strom.abbrechen()                                   # zweimal schadet nicht


# --------------------------------------------------------------------------- Ist das ein Mensch oder mein Echo?
@pytest.mark.parametrize("gehoert, urteil", [
    ("", "nein"), ("Das Wetter wird morgen sonnig", "echo"), ("Das Wetta wird morgn", "echo"),      # leicht verhört
    ("Stopp!", "ja"), ("wird morgen stopp", "ja"), ("mhm", "nein"),
    ("wird morgen sonnig und was ist mit Sonntag", "ja"), ("Kyma", "ja")])
def test_einwurf_oder_echo(gehoert, urteil):
    gesagt = ["Das Wetter wird morgen sonnig und warm."]
    assert einwurf.bewerten(gehoert, gesagt, lambda t: "Kyma" in t) == urteil


def test_selbst_gesagtes_stoppwort_ist_kein_einwurf():
    assert einwurf.bewerten("Warte einen Moment", ["Warte einen Moment, ich sehe nach."]) == "echo"


def test_nur_stopp():
    for t in ("Stopp!", "Warte mal kurz", "Ja, danke, das reicht, stopp", "Halt"):
        assert einwurf.nur_stopp(t), t
    for t in ("Stopp, wie wird das Wetter?", "Danke", "Warte, ich meinte Sonntag", ""):
        assert not einwurf.nur_stopp(t), t


# --------------------------------------------------------------------------- Mikrofon und Lautsprecher zusammen
class Browser:
    """Browser als Gerät: spielt „endlos“, bis ihn der Controller stoppt."""

    def __init__(self, hub):
        self.hub, self.json, self.laufend = hub, [], None

    async def send_json(self, daten):
        self.json.append(daten)
        if daten.get("typ") == "wiedergabe":
            self.laufend = daten["id"]
        elif daten.get("typ") == "stopp":
            self.fertig()

    def fertig(self):
        self.hub.browser.nachricht(self, {"typ": "fertig", "id": self.laufend})

    async def send_bytes(self, daten):
        pass

    async def close(self, code=1000):
        pass

    def ton(self, *ms_laut):
        """Mikrofonton: (Dauer ms, laut?) …"""
        for ms, laut in ms_laut:
            for _ in range(ms // 100):
                self.hub.browser.empfangen(self, bytes([B_TON]) + (b"\x00\x20" if laut else b"\x00\x00") * 1600)


async def bis(bedingung, s=5):
    ende = time.monotonic() + s
    while not bedingung():
        assert time.monotonic() < ende, "nicht eingetreten"
        await asyncio.sleep(0.01)


async def gespraechspartner(tmp_path, monkeypatch, erkannt, **mikrofon):
    """Hub mit Browser als Mikrofon und Lautsprecher; ``erkannt(sekunden)`` ist die Spracherkennung."""
    ereignisse = []

    async def publish(topic, data):
        ereignisse.append((topic, data))
    hub = HardwareHub(HardwareConfig(
        mikrofon=MikrofonConfig(aktiv=True, quelle="browser", zuhoeren=True, weckwort="Kyma", **mikrofon),
        lautsprecher=LautsprecherConfig(aktiv=True, quelle="browser"), stt=STTConfig(anbieter="openai", url="http://x/v1"),
        tts=TTSConfig(aktiv=True)), tmp_path, publish=publish)

    async def erzeugen(text):
        yield pcm_to_wav(b"\x01\x00" * 16000)
    monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)

    async def vorwaermen():
        pass
    monkeypatch.setattr(hub.tts, "vorwaermen", vorwaermen)

    async def transcribe(wav):
        out = erkannt(round((len(wav) - 44) / 32000, 1))
        return await out if asyncio.iscoroutine(out) else out
    monkeypatch.setattr(hub.stt, "transcribe", transcribe)
    await hub.start()
    b = Browser(hub)
    await hub.browser.verbinden(b, ["mikrofon", "lautsprecher"])
    await bis(lambda: hub.mikrofon.quelle_laufend == "browser")
    return hub, b, ereignisse


def test_ins_wort_fallen(tmp_path, monkeypatch):
    """Wer dazwischenredet, wird gehört: Die Ausgabe verstummt samt wartender Sätze, das Gesagte kommt vollständig an –
    ohne Weckwort. Das eigene Echo davor bewirkt nichts."""
    async def go():
        text = {"t": "der erste Satz"}
        hub, b, ereignisse = await gespraechspartner(tmp_path, monkeypatch, lambda s: text["t"])
        for satz in ("Das ist der erste Satz.", "Und hier kommt der zweite."):
            assert not (await hub.sagen(satz, "geist", warten=False, sitzung="a1")).get("unterbrochen")
        await bis(lambda: b.laufend)
        b.ton((600, True))                                        # Echo der eigenen Stimme
        await bis(lambda: hub.mikrofon.mithoeren.echos == 1)
        assert hub.lautsprecher.current and not ereignisse
        text["t"] = "Nein, ich meinte den Sonntag"
        b.ton((700, True))
        await bis(lambda: hub.mikrofon.mithoeren.angenommen)
        b.ton((100, True))
        await bis(lambda: any(t == "gespraech.unterbrochen" for t, _ in ereignisse))
        assert ereignisse[0] == ("gespraech.unterbrochen", {"sitzungen": ["a1"]})
        await bis(lambda: not hub.lautsprecher.spielt())
        b.ton((500, True), (900, False))
        await bis(lambda: any(t == "mikrofon.transkript" for t, _ in ereignisse))
        d = next(d for t, d in ereignisse if t == "mikrofon.transkript")
        assert d["folgefrage"] is True and d["einwurf"] is True and "nur_stopp" not in d
        # Weitere Sätze der abgebrochenen Antwort werden nicht mehr gesprochen
        assert (await hub.sagen("Dritter Satz.", "geist", warten=False, sitzung="a1"))["unterbrochen"]
        stand = await hub.ausgesprochen("a1")
        assert stand["unterbrochen"] and stand["gehoert_s"] < 1
        await hub.stop()
    asyncio.run(go())


def test_stopp_braucht_keine_antwort(tmp_path, monkeypatch):
    async def go():
        hub, b, ereignisse = await gespraechspartner(tmp_path, monkeypatch, lambda s: "Stopp!")
        await hub.sagen("Ich erzähle jetzt eine lange Geschichte.", "geist", warten=False, sitzung="a1")
        await bis(lambda: b.laufend)
        b.ton((300, True), (400, False))                         # kurzer Ruf
        await bis(lambda: hub.mikrofon.mithoeren.angenommen)
        b.ton((100, False))
        await bis(lambda: ereignisse and ereignisse[0][0] == "gespraech.unterbrochen")
        b.ton((900, False))
        await bis(lambda: any(t == "mikrofon.transkript" for t, _ in ereignisse))
        assert next(d for t, d in ereignisse if t == "mikrofon.transkript")["nur_stopp"] is True
        await hub.stop()
    asyncio.run(go())


def test_ins_wort_fallen_abschaltbar(tmp_path, monkeypatch):
    async def go():
        hub, b, ereignisse = await gespraechspartner(tmp_path, monkeypatch, lambda s: pytest.fail("nicht mithören"),
                                                     unterbrechen=False)
        await hub.sagen("Hallo.", "geist", warten=False, sitzung="a1")
        await bis(lambda: b.laufend)
        b.ton((1500, True), (900, False))
        await asyncio.sleep(0.2)
        assert hub.lautsprecher.current and not ereignisse
        await hub.stop()
    asyncio.run(go())


def test_vorab_erkannt_steht_der_text_sofort_bereit(tmp_path, monkeypatch):
    """Schon in der Pause am Satzende wird erkannt; spricht der Mensch weiter, verfällt das und der ganze Satz zählt."""
    async def go():
        laengen, freigabe = [], asyncio.Event()

        async def erkennen(s):
            laengen.append(s)
            if len(laengen) == 1:
                await freigabe.wait()                             # wird verworfen, bevor es fertig ist
            return f"Kyma {s}"
        hub, b, ereignisse = await gespraechspartner(tmp_path, monkeypatch, erkennen)
        b.ton((500, True), (300, False))
        await bis(lambda: len(laengen) == 1)
        assert not any(t == "mikrofon.transkript" for t, _ in ereignisse)
        b.ton((500, True), (300, False))
        await bis(lambda: len(laengen) == 2)
        b.ton((500, False))
        await bis(lambda: any(t == "mikrofon.transkript" for t, _ in ereignisse))
        assert laengen == [0.8, 1.6]                              # keine dritte Erkennung am Ende
        assert next(d["text"] for t, d in ereignisse if t == "mikrofon.transkript") == "Kyma 1.6"
        await hub.stop()
    asyncio.run(go())


def test_nachsatz_vor_der_antwort_macht_sie_hinfaellig(tmp_path, monkeypatch):
    """„Kyma, wie wird das Wetter … am Sonntag?“ – der Nachsatz braucht kein Weckwort, die Antwort auf die halbe Frage
    wird nicht mehr gesprochen."""
    async def go():
        texte = iter(["Kyma, wie wird das Wetter", "am Sonntag?"])
        hub, b, ereignisse = await gespraechspartner(tmp_path, monkeypatch, lambda s: next(texte))
        b.ton((600, True), (800, False))
        await bis(lambda: any(t == "mikrofon.weckwort" for t, _ in ereignisse))
        hub._satzende -= 2                                       # der Test liefert Ton schneller als in Echtzeit
        b.ton((300, True))
        await bis(lambda: hub.mikrofon.im_satz)
        antwort = asyncio.create_task(hub.sagen("Heute sonnig.", "geist", warten=False, sitzung="a1"))
        await asyncio.sleep(0.1)
        b.ton((300, True), (800, False))
        r = await asyncio.wait_for(antwort, 5)
        assert r["unterbrochen"] and r["ueberholt"] and not r["gesprochen"] and b.laufend is None
        d = [d for t, d in ereignisse if t == "mikrofon.transkript"][-1]
        assert d["text"] == "am Sonntag?" and d["folgefrage"] is True
        await hub.stop()
    asyncio.run(go())


def test_gespraechsknopf_hoert_dauerhaft_zu_und_sendet_von_selbst(tmp_path, monkeypatch):
    """Ein Klick genügt: Auch wenn Mikrofon und Lautsprecher sonst aus sind, gilt jede Äußerung ohne Weckwort und ohne
    „Senden“; das Mikrofon bleibt offen, Dazwischenreden unterbricht. Der nächste Klick beendet alles wieder."""
    async def go():
        ereignisse, text = [], {"t": "Wie wird das Wetter?"}

        async def publish(topic, data):
            ereignisse.append((topic, data))
        hub = HardwareHub(HardwareConfig(mikrofon=MikrofonConfig(weckwort="Kyma"), lautsprecher=LautsprecherConfig(),
                                         stt=STTConfig(anbieter="openai", url="http://x/v1"), tts=TTSConfig(aktiv=True)),
                          tmp_path, publish=publish)

        async def erzeugen(t):
            yield pcm_to_wav(b"\x01\x00" * 16000)

        async def nichts():
            pass

        async def transcribe(wav):
            return text["t"]
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        monkeypatch.setattr(hub.tts, "vorwaermen", nichts)
        monkeypatch.setattr(hub.stt, "transcribe", transcribe)
        await hub.start()
        b = Browser(hub)
        await hub.browser.verbinden(b, ["mikrofon", "lautsprecher"])
        assert not hub.mikrofon.running and not hub.kann_sprechen()      # nur verbunden: alles wie eingestellt
        await hub.browser.gespraech_setzen(b, True)
        await bis(lambda: hub.mikrofon.quelle_laufend == "browser")
        assert hub.kann_sprechen() and hub.status()["browser"]["gespraech"]

        def transkripte():
            return [d for t, d in ereignisse if t == "mikrofon.transkript"]
        b.ton((600, True), (900, False))
        await bis(lambda: len(transkripte()) == 1)
        assert transkripte()[0]["text"] == text["t"] and transkripte()[0]["angesprochen"] and transkripte()[0]["folgefrage"]
        text["t"] = "Und am Sonntag?"                                    # viel später, ohne Weckwort, ohne Klick
        hub._satzende -= 60
        b.ton((600, True), (900, False))
        await bis(lambda: len(transkripte()) == 2)
        assert transkripte()[1]["angesprochen"] and hub.mikrofon.running
        await hub.sagen("Am Sonntag regnet es den ganzen Tag.", "geist", warten=False, sitzung="a1")
        await bis(lambda: b.laufend)
        text["t"] = "Nein, ich meinte nächste Woche"
        b.ton((700, True))
        await bis(lambda: hub.mikrofon.mithoeren.angenommen)
        b.ton((100, True))
        await bis(lambda: any(t == "gespraech.unterbrochen" for t, _ in ereignisse))
        b.ton((900, False))
        await bis(lambda: len(transkripte()) == 3)
        await hub.browser.gespraech_setzen(b, False)
        assert not hub.mikrofon.running and not hub.browser.bedarf["mikrofon"]      # sofort zu, nicht erst nach 30 s
        b.ton((600, True), (900, False))
        await asyncio.sleep(0.2)
        assert len(transkripte()) == 3 and not hub.kann_sprechen()
        with pytest.raises(HardwareError):
            await hub.sagen("Hallo?", "geist")
        await hub.stop()
    asyncio.run(go())


def test_gespraech_endet_mit_der_verbindung(tmp_path):
    async def go():
        hub = HardwareHub(HardwareConfig(), tmp_path)
        a, b = Browser(hub), Browser(hub)
        await hub.browser.verbinden(a, ["mikrofon", "lautsprecher"], gespraech=True)
        assert hub.browser.im_gespraech() and hub.browser.im_gespraech("lautsprecher") and not hub.browser.im_gespraech("kamera")
        await hub.browser.verbinden(b, ["lautsprecher"])                 # anderer Browser, ohne Gespräch
        assert not hub.browser.im_gespraech()
        await hub.browser.gespraech_setzen(a, True)                      # der alte hat nichts mehr zu sagen
        assert not hub.browser.gespraech
        await hub.browser.gespraech_setzen(b, True)
        assert not hub.browser.im_gespraech() and hub.browser.im_gespraech("lautsprecher")     # ohne Mikrofon
        await hub.browser.trennen(b)
        assert not hub.browser.gespraech
        await hub.browser.verbinden(c := Browser(hub), ["mikrofon", "lautsprecher"], gespraech=True)
        hub.mikrofon.ensure()
        geoeffnet = []
        hub.mikrofon.neu_oeffnen = lambda: geoeffnet.append(1)           # das ausgeschaltete Mikrofon des Rechners
        await hub.browser.trennen(c)
        assert not hub.mikrofon.running and not geoeffnet
        await hub.stop()
    asyncio.run(go())


def abgerissen_hub(tmp_path, **laut):
    return HardwareHub(HardwareConfig(lautsprecher=LautsprecherConfig(**laut), tts=TTSConfig(aktiv=True)), tmp_path)


@pytest.mark.parametrize("gespraech", (False, True))
def test_abgerissene_verbindung_verschluckt_keine_antwort(tmp_path, monkeypatch, gespraech):
    """Live: Der Controller stockte, der Browser war 46 s weg – die Antwort kam stumm und ohne Hinweis."""
    async def go():
        hub = abgerissen_hub(tmp_path, **({} if gespraech else {"aktiv": True, "quelle": "browser"}))

        async def erzeugen(t):
            yield pcm_to_wav(b"\x01\x00" * 1600)
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        a, b, c = Browser(hub), Browser(hub), Browser(hub)
        await hub.browser.verbinden(a, ["mikrofon", "lautsprecher"], gespraech=gespraech)
        await hub.browser.trennen(a)                                     # abgerissen, nicht ausgeschaltet
        assert hub.kann_sprechen()
        satz = asyncio.create_task(hub.sagen("Morgen regnet es.", "geist"))
        await asyncio.sleep(0.1)
        assert not satz.done()
        await hub.browser.verbinden(b, ["mikrofon", "lautsprecher"], gespraech=gespraech)
        await bis(lambda: b.laufend)
        await hub.browser.trennen(b)                                     # … und noch einmal, mitten im Satz
        await asyncio.sleep(0.05)
        await hub.browser.verbinden(c, ["mikrofon", "lautsprecher"], gespraech=gespraech)
        await bis(lambda: c.laufend)
        c.fertig()
        assert (await asyncio.wait_for(satz, 3))["gesprochen"]
        await hub.browser.trennen(c, absicht=True)                       # ausgeschaltet heißt ausgeschaltet
        assert not hub.kann_sprechen()
        await hub.stop()
    asyncio.run(go())


def test_kommt_der_browser_nicht_wieder_wartet_nur_eine_antwort(tmp_path, monkeypatch):
    async def go():
        monkeypatch.setattr("controller.hardware.VERMISST_WARTEN_S", 0.1)
        hub = abgerissen_hub(tmp_path)
        ausgegeben = []
        monkeypatch.setattr("controller.hardware.effektive_quelle", lambda *a: ausgegeben.append(a) or "sim")

        async def erzeugen(t):
            yield pcm_to_wav(b"\x01\x00" * 1600)
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        await hub.browser.verbinden(a := Browser(hub), ["mikrofon", "lautsprecher"], gespraech=True)
        await hub.browser.trennen(a)
        ausgegeben.clear()
        with pytest.raises(HardwareError, match="ausgeschaltet"):
            await hub.lautsprecher.play(pcm_to_wav(b"\x01\x00" * 1600), "geist", sprache=True)
        assert not ausgegeben and not hub.kann_sprechen()                # nie auf den Lautsprecher des Rechners
        await hub.stop()
    asyncio.run(go())


def test_innensicht_gibt_den_speicher_frei_sobald_jemand_da_ist(tmp_path):
    from controller.innensicht import Innensicht
    from controller.worker import Worker

    async def go():
        da = {"mensch": False}
        kern = Innensicht(None, SimpleNamespace(pfad=lambda m: tmp_path), tmp_path, lambda: True, lambda: False, None,
                          mensch_da=lambda: da["mensch"])
        (tmp_path / "schlaeft.py").write_text("import time\ntime.sleep(60)\n")
        kern.worker = Worker("schlaeft", [], timeout_s=60)
        import controller.worker as w
        alt, w.ROOT = w.ROOT, tmp_path
        try:
            lauf = asyncio.create_task(kern.allein(kern.worker.anfrage({"x": 1})))
            await bis(lambda: kern.worker.laeuft)
            proc = kern.worker._proc
            da["mensch"] = True
            await asyncio.wait_for(lauf, 5)
            await asyncio.wait_for(proc.wait(), 5)
            assert not kern.worker.laeuft
        finally:
            w.ROOT = alt
    asyncio.run(go())


# --------------------------------------------------------------------------- Vortritt am Sprachmodell
class LangsamesLLM:
    """Server, der nur einen Aufruf zur Zeit rechnet (``einzeln``) – ein Abbruch gibt ihn frei."""

    def __init__(self, dienst, monkeypatch, einzeln=True):
        self.schloss = asyncio.Lock() if einzeln else None
        self.begonnen, self.fertig, self.abgebrochen, self.weiter = [], [], [], asyncio.Event()
        monkeypatch.setattr(dienst.default, "chat", self.chat)

    async def chat(self, messages, tools, max_tokens, on_delta, state, denken=None):
        name = messages[-1]["content"]
        if self.schloss:
            async with self.schloss:
                return await self.rechnen(name, on_delta, state)
        return await self.rechnen(name, on_delta, state)

    async def rechnen(self, name, on_delta, state):
        self.begonnen.append(name)
        try:
            if name.startswith("Mensch"):
                state["begonnen"] = True
                await asyncio.sleep(0.02)
            else:
                if name == "strömt":
                    state["streamed"] = True
                await self.weiter.wait()
        except asyncio.CancelledError:
            self.abgebrochen.append(name)
            raise
        self.fertig.append(name)
        return {"content": name, "tool_calls": [], "stop_reason": "stop", "usage": {"input_tokens": 1, "output_tokens": 1}}


def frage_an(dienst, name, **k):
    return asyncio.ensure_future(dienst.chat([{"role": "user", "content": name}], **k))


def test_gespraech_verdraengt_hintergrundarbeit_die_danach_weiterlaeuft(monkeypatch):
    async def go():
        monkeypatch.setattr(llm_mod, "ENGPASS_NACH_S", 0.1)
        monkeypatch.setattr(llm_mod, "VORTRITT_NACHLAUF_S", 0.3)
        dienst = LLMService(LLMConfig(provider="fake"))
        server = LangsamesLLM(dienst, monkeypatch)
        grund = frage_an(dienst, "Gedankenstrom")
        await asyncio.sleep(0.02)
        r = await asyncio.wait_for(frage_an(dienst, "Mensch 1", sofort=True), 2)
        assert r["content"] == "Mensch 1" and server.abgebrochen == ["Gedankenstrom"] and not grund.done()
        neu = frage_an(dienst, "Skript")                                 # beginnt erst nach dem Nachlauf
        t0 = time.monotonic()
        await asyncio.wait_for(frage_an(dienst, "Mensch 2", sofort=True), 2)
        assert time.monotonic() - t0 < 0.1 and "Skript" not in server.begonnen      # Engpass bekannt: kein Abwarten mehr
        server.weiter.set()
        assert (await asyncio.wait_for(grund, 3))["content"] == "Gedankenstrom"     # der Aufrufer merkt nichts davon
        assert (await asyncio.wait_for(neu, 3))["content"] == "Skript"
        assert not dienst._hintergrund and not dienst._verdraengt
        await dienst.close()
    asyncio.run(go())


def test_verbindungstest_hat_vortritt(monkeypatch):
    """Live: Der Test wartete 90 s hinter vier Hintergrundaufrufen und gab dann auf."""
    async def go():
        monkeypatch.setattr(llm_mod, "ENGPASS_NACH_S", 0.05)
        monkeypatch.setattr(llm_mod, "VORTRITT_NACHLAUF_S", 0.1)
        monkeypatch.setattr(llm_mod, "TEST_MAX_S", 1.0)
        dienst = LLMService(LLMConfig(provider="fake"), LLMConfig(provider="fake", aktiv=True))
        server = LangsamesLLM(dienst, monkeypatch)
        fallback = LangsamesLLM(dienst, monkeypatch)
        monkeypatch.setattr(dienst.default, "chat", server.chat)
        monkeypatch.setattr(dienst.fallback, "chat", fallback.chat)
        arbeit = [frage_an(dienst, f"Skript {i}") for i in range(4)]
        await bis(lambda: len(dienst._hintergrund) == 4)
        assert (await dienst.testen("fallback", "Mensch"))["content"] == "Mensch"
        assert not server.abgebrochen and dienst._frei.is_set()          # das unbenutzte Fallback stört die Arbeit nicht
        assert (await dienst.testen("default", "Mensch"))["content"] == "Mensch"
        assert server.abgebrochen == ["Skript 0"] and not any(a.done() for a in arbeit)     # die übrigen warteten noch auf den Server
        server.weiter.set()
        assert [r["content"] for r in await asyncio.wait_for(asyncio.gather(*arbeit), 3)] == [f"Skript {i}" for i in range(4)]
        assert not dienst._sofort and dienst.nutzung.anzahl == 0
        await dienst.close()
    asyncio.run(go())


def test_schneller_server_verdraengt_niemanden(monkeypatch):
    async def go():
        monkeypatch.setattr(llm_mod, "ENGPASS_NACH_S", 0.2)
        dienst = LLMService(LLMConfig(provider="fake"))
        server = LangsamesLLM(dienst, monkeypatch, einzeln=False)
        grund = frage_an(dienst, "Gedankenstrom")
        await asyncio.sleep(0.02)
        await frage_an(dienst, "Mensch", sofort=True)
        await asyncio.sleep(0.25)
        assert not server.abgebrochen and not grund.done()
        server.weiter.set()
        await grund
        assert (await asyncio.wait_for(frage_an(dienst, "gleich danach"), 1))["content"] == "gleich danach"
        await dienst.close()
    asyncio.run(go())


def test_nicht_alles_laesst_sich_anhalten(monkeypatch):
    """Was schon Text ausgeliefert hat, darf nicht von vorn beginnen; ein Abbruch durch den Aufrufer bleibt einer."""
    async def go():
        monkeypatch.setattr(llm_mod, "ENGPASS_NACH_S", 0.05)
        monkeypatch.setattr(llm_mod, "VORTRITT_NACHLAUF_S", 0.05)
        dienst = LLMService(LLMConfig(provider="fake"))
        server = LangsamesLLM(dienst, monkeypatch)
        stroemt = frage_an(dienst, "strömt")
        await asyncio.sleep(0.02)
        mensch = frage_an(dienst, "Mensch", sofort=True)
        await asyncio.sleep(0.15)
        assert not server.abgebrochen and not mensch.done()
        stroemt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stroemt
        await asyncio.wait_for(mensch, 2)
        zaeh = frage_an(dienst, "zäh")                                   # höchstens VERDRAENGEN_MAX-mal
        for i in range(llm_mod.VERDRAENGEN_MAX):
            await bis(lambda: server.begonnen.count("zäh") == i + 1)
            await asyncio.wait_for(frage_an(dienst, f"Mensch {i}", sofort=True), 2)
        await bis(lambda: server.begonnen.count("zäh") == llm_mod.VERDRAENGEN_MAX + 1)
        letzter = frage_an(dienst, "Mensch zuletzt", sofort=True)
        await asyncio.sleep(0.15)
        assert server.abgebrochen.count("zäh") == llm_mod.VERDRAENGEN_MAX and not letzter.done()
        server.weiter.set()
        await asyncio.wait_for(asyncio.gather(zaeh, letzter), 2)
        await dienst.close()
    asyncio.run(go())


# --------------------------------------------------------------------------- Geist: Antwort entsteht
@pytest.fixture
def g(monkeypatch):
    g = lade("geist_gespraech_test", "examples/geist/main.py")
    speicher, gezeigt = {}, []
    monkeypatch.setattr(g.lifespace.memory, "get", lambda k, d=None, geteilt=False: speicher.get(k, d))
    monkeypatch.setattr(g.lifespace.memory, "set", lambda k, v, geteilt=False: speicher.__setitem__(k, v))
    monkeypatch.setattr(g.lifespace.memory, "keys", lambda p="", geteilt=False: [])
    monkeypatch.setattr(g, "zeige_teil", lambda text="", taetigkeit="": gezeigt.append((text, taetigkeit)))
    monkeypatch.setattr(g, "denken_melden", lambda *a: None)
    monkeypatch.setattr(g, "gespraech_werkzeuge", lambda: [])
    monkeypatch.setattr(g, "nachbereiten", lambda *a: None)
    for name, f in {"kontextblock": lambda *a, **k: "KONTEXT", "zaehle": lambda *a, **k: None, "vorgaben_block": lambda: "",
                    "identitaet_block": lambda: "", "anteil_geist": lambda *a: 0.5,
                    "ziel_anlegen": lambda *a, **k: None}.items():
        monkeypatch.setattr(g.kg, name, f)
    monkeypatch.setattr(g.kg, "lautsprecher_an", lambda: False)
    g.gesendet = []
    monkeypatch.setattr(g, "antwort_senden", lambda d: g.gesendet.append(d))
    g.gezeigt = gezeigt
    return g


def frage(text="Was ist los?", kanal="sprache", eingang=None):
    return {"typ": "dialog", "quelle": "x", "basis": 1.0, "inhalt": text, "topic": "mikrofon.weckwort" if kanal else "dialog.eingabe",
            "daten": {"text": text, **({"kanal": kanal} if kanal else {"von": "mensch"})}, "eingang": eingang or time.time()}


def test_satzende_kennt_abkuerzungen(g):
    t = "Das ist z. B. am 3. Mai bei Dr. Maier so. Und jetzt? Ja: gut"
    teile, ab = [], 0
    while (e := g.satz_ende(t, ab)):
        teile.append(t[ab:e].strip())
        ab = e
    assert teile == ["Das ist z. B. am 3. Mai bei Dr. Maier so.", "Und jetzt?", "Ja:"] and t[ab:].strip() == "gut"


def test_erster_satz_klingt_bevor_der_letzte_geschrieben_ist(g, monkeypatch):
    erster, gesagt = threading.Event(), []

    class Strom:
        result = None

        def __init__(self, *a, **k):
            pass

        def __iter__(self):
            yield "Alles ist ruhig. Und "
            assert erster.wait(5), "erster Satz wartete auf den Rest"
            yield "nun der Rest."
            self.result = {"content": "x", "tool_calls": []}
    monkeypatch.setattr(g.lifespace.llm, "stream", Strom)
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append((t, k["sitzung"])) or erster.set()
                        or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    g.dialog(frage(), {})
    ausgeredet(g)
    assert [t for t, _ in gesagt] == ["Alles ist ruhig.", "Und nun der Rest."] and len({s for _, s in gesagt}) == 1
    assert g.gesendet[0]["text"] == "Alles ist ruhig. Und nun der Rest." and "unterbrochen" not in g.gesendet[0]
    assert g.gezeigt[0][0] == "Alles ist ruhig. Und "


def test_lautsprecher_an_auch_getipptes_wird_laut_beantwortet(g, monkeypatch):
    """Live: „Wieso antwortest du nicht über den eingeschalteten Lautsprecher?“ – ohne Bitte und ohne Werkzeug."""
    aufrufe = spricht(monkeypatch, g, "Morgen regnet es.", "Ja, gern.")
    gesagt = []
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append((t, k["dialog"])) or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    monkeypatch.setattr(g.kg, "lautsprecher_an", lambda: True)
    g.dialog(frage("Wie wird das Wetter?", kanal=None), {})
    ausgeredet(g)
    assert gesagt == [("Morgen regnet es.", False)] and "Lautsprecher ist an" in aufrufe[0][0][0]["content"]
    assert g.gesendet[0]["vorgelesen"] is True and "kanal" not in g.gesendet[0]       # die Frage war getippt
    monkeypatch.setattr(g.kg, "lautsprecher_an", lambda: False)
    g.dialog(frage("Danke, noch etwas?", kanal=None), {})
    assert len(gesagt) == 1 and "gerade AUS" in aufrufe[1][0][0]["content"] and "vorgelesen" not in g.gesendet[1]


def test_kein_gruss_statt_einer_antwort(g, monkeypatch):
    """Live dreimal hintereinander „Hallo Maria.“, egal was der Mensch schrieb."""
    g.kg.setze_selbst("dialogverlauf", [
        {"role": "user", "content": "Hallo Küma."}, {"role": "assistant", "content": "Hallo Maria."},
        {"role": "user", "content": "Sprich Text über den Lautsprecher."}, {"role": "assistant", "content": "Hallo Maria."}])
    aufrufe = spricht(monkeypatch, g, "Hallo Maria.", "Hallo Maria!")
    neu = []
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: neu.append(msgs[-1]["content"]) or "Bei mir ist er noch aus.")
    g.dialog(frage("Jetzt ist mein Lautsprecher eingeschaltet.", kanal=None), {})
    assert g.gesendet[0]["text"] == "Bei mir ist er noch aus." and "Jetzt ist mein Lautsprecher eingeschaltet." in neu[0]
    verlauf = [m["content"].split("\n\n(Vom System")[0] for m in aufrufe[0][0][1:]]
    assert verlauf == ["Hallo Küma.", "Hallo Maria.", "Jetzt ist mein Lautsprecher eingeschaltet."]   # kein schlechtes Vorbild
    assert not any(t for t, _ in g.gezeigt if t)                             # … und er stand auch nicht kurz im Chat
    g.dialog(frage("Hallo Küma!", kanal=None), {})
    assert g.gesendet[1]["text"] == "Hallo Maria!" and len(neu) == 1          # auf einen Gruß gehört ein Gruß


def test_dieselbe_antwort_nur_auf_dieselbe_frage(g):
    lang = "Ich kann mit dem Werkzeug Texte vorlesen, sag einfach Bescheid."
    verlauf = [{"role": "user", "content": "Was kannst du?"}, {"role": "assistant", "content": lang}]
    assert g.geht_vorbei(lang, "Warum ist es still?", verlauf) and not g.geht_vorbei(lang, "Was kannst du?", verlauf)
    assert not g.geht_vorbei("Gern.", "Danke!", [{"role": "user", "content": "x"}, {"role": "assistant", "content": "Gern."}])
    assert not g.geht_vorbei("Hallo Maria, morgen regnet es den ganzen Tag.", "Wetter?", [])


def test_gruss_vorneweg_faellt_mitten_im_gespraech_weg(g, monkeypatch):
    gesagt = []
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append(t) or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    for mitten, gefragt, soll in ((True, "Wie wird das Wetter?", "Morgen regnet es. Nimm einen Schirm mit."),
                                  (False, "Wie wird das Wetter?", "Hallo Maria. Morgen regnet es. Nimm einen Schirm mit."),
                                  (True, "Hallo! Wie wird das Wetter?", "Hallo Maria. Morgen regnet es. Nimm einen Schirm mit.")):
        for n in (1, 5, 100):                    # egal, in welchen Stücken der Text kommt
            gesagt.clear()
            v = g.Vortrag(True, gefragt)
            v.mitten = mitten
            text = "Hallo Maria. Morgen regnet es. Nimm einen Schirm mit."
            for i in range(0, len(text), n):
                v.stueck(text[i:i + n])
            assert v.text == soll
            v.abschluss(v.text)
            v.schluss()
            v._faden.join(5)
            assert " ".join(gesagt) == soll, (mitten, gefragt, n)


def test_tatsachen_stehen_an_der_frage(g, monkeypatch):
    """Live: „Der Lautsprecher ist jetzt aktiv“, obwohl er aus war, und eine erfundene Nacht voller Training."""
    jetzt = time.time()
    monkeypatch.setattr(g.kg, "ziele", lambda **k: [
        {"text": "Wetterdaten lesen", "status": "erreicht", "erledigt": jetzt - 3600, "ergebnis": "7 Tage gelesen"},
        {"text": "Go üben", "status": "gescheitert", "zuletzt": jetzt - 1800}, {"text": "alt", "status": "erreicht", "erledigt": 5},
        {"text": "offen", "status": "offen", "zuletzt": jetzt}, {"text": "kaputt", "status": "erreicht", "erledigt": "gestern"}])
    monkeypatch.setattr(g.kg, "letzte_episoden", lambda *a: [{"typ": "lernen", "text": "Fähigkeit gelernt", "erstellt": jetzt - 60},
                                                             {"typ": "gedanke", "text": "Grübelei", "erstellt": jetzt}])
    s = g.gemessen("Was hast du heute Nacht gemacht?", False)
    assert s.index("Wetterdaten lesen → geschafft: 7 Tage gelesen") < s.index("Go üben → nicht geschafft") < s.index("Fähigkeit gelernt")
    assert not any(x in s for x in ("alt", "offen\n", "kaputt", "Grübelei", "Lautsprecher"))
    assert "AUS" in g.gemessen("Jetzt ist mein Lautsprecher eingeschaltet.", False)
    assert "AN" in g.gemessen("Sprich bitte lauter", True) and g.gemessen("Wie wird das Wetter?", False) == ""
    aufrufe = spricht(monkeypatch, g, "Er ist bei mir noch aus.")
    g.dialog(frage("Jetzt ist mein Lautsprecher eingeschaltet.", kanal=None), {})
    assert "AUS" in aufrufe[0][0][-1]["content"] and g.gesendet[0]["auf"] == "Jetzt ist mein Lautsprecher eingeschaltet."
    assert g.kg.selbst("dialogverlauf")[-2]["content"] == "Jetzt ist mein Lautsprecher eingeschaltet."    # gemerkt wird nur, was er sagte


def test_regeln_stehen_nach_den_notizen(g):
    """Was zuletzt steht, wirkt am stärksten – nicht die Notiz „wünscht eine Begrüßung mit ‚Hallo …‘“."""
    s = g.gespraech_system("Maria", "KONTEXT", {}, {"notizen": ["wünscht eine Begrüßung"]}, False, mitten=True)
    assert s.index("KONTEXT") < s.index("wünscht eine Begrüßung") < s.index("SO SPRICHST DU") < s.index("Grüße NICHT noch einmal")
    assert "Grüße NICHT" not in g.gespraech_system("Maria", "KONTEXT", {}, {}, False)


def test_behauptung_wird_vor_dem_pruefen_nicht_ausgesprochen(g, monkeypatch):
    """Gesprochenes lässt sich nicht zurücknehmen: Ein angekündigtes Bild, das es nicht gibt, wird erst richtiggestellt."""
    gesagt = []
    spricht(monkeypatch, g, "Gern. Ich hole dir jetzt ein Bild. Viel Spaß!")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "Ein Bild habe ich nicht geladen.")
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append(t) or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    g.dialog(frage("Zeig mir was"), {})
    ausgeredet(g)
    assert gesagt == ["Gern.", "Ein Bild habe ich nicht geladen."]
    assert g.gesendet[0]["text"] == "Ein Bild habe ich nicht geladen."


def test_fremde_schrift_wird_vor_dem_sprechen_ersetzt(g, monkeypatch):
    gesagt, gefragt = [], []
    spricht(monkeypatch, g, "Regen fällt. Die Luft kühlt sich 一般而言 ab. Dann regnet es.", "Danke heißt 谢谢.")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: gefragt.append(msgs[-1]["content"]) or "Die Luft kühlt sich ab.")
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append(t) or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    g.dialog(frage("Wie entsteht Regen?"), {})
    ausgeredet(g)
    assert g.gesendet[0]["text"] == "Regen fällt. Die Luft kühlt sich ab. Dann regnet es."
    assert gesagt == ["Regen fällt.", "Die Luft kühlt sich ab. Dann regnet es."] and len(gefragt) == 1
    g.dialog(frage("Was heißt Danke auf Chinesisch?"), {})             # hier ist sie gewollt
    ausgeredet(g)
    assert g.gesendet[1]["text"] == "Danke heißt 谢谢." and len(gefragt) == 1
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "immer noch 一般")
    assert g.fremdschrift_ersetzen("Es ist 一般 warm.", "Wetter?") == "Es ist warm."


def test_unterbrochen_hoert_auch_das_formulieren_auf(g, monkeypatch):
    """Im Verlauf steht nur, was zu hören war."""
    abgebrochen, aus = [], threading.Event()

    class Strom:
        result = None

        def __init__(self, *a, **k):
            pass

        def abbrechen(self):
            abgebrochen.append(1)
            aus.set()

        def __iter__(self):
            yield "Erster Satz. Zweiter Satz. Dritter "
            v = next(iter(g.laufend))
            ende = time.time() + 5
            while len(v.saetze) < 2 and time.time() < ende:
                time.sleep(0.005)
            g.ins_wort_gefallen({"von": "skript", "data": {"sitzungen": [v.id]}})          # nur der Controller zählt
            assert not abgebrochen
            g.ins_wort_gefallen({"von": "controller", "data": {"sitzungen": [v.id]}})
            while not aus.is_set():
                yield "nie "
    monkeypatch.setattr(g.lifespace.llm, "stream", Strom)
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: {"gesprochen": True, "dauer_s": 2})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": True, "gehoert_s": 2.3})
    g.dialog(frage(), {})
    ausgeredet(g)
    assert abgebrochen and g.gesendet[0]["unterbrochen"] is True and g.gesendet[0]["text"].endswith("…")
    assert g.kg.selbst("dialogverlauf")[-1]["content"] == "Erster Satz. … (Hier bin ich unterbrochen worden.)"


def test_ueberholte_antwort_wird_mit_dem_nachsatz_neu_gegeben(g, monkeypatch):
    aufrufe = spricht(monkeypatch, g, "Heute sonnig.", "Am Sonntag Regen.")
    ergebnisse = iter([{"gesprochen": False, "unterbrochen": True, "ueberholt": True}, {"gesprochen": True, "dauer_s": 1}])

    def sagen(t, **k):
        r = next(ergebnisse)
        if r.get("ueberholt"):
            g.gespraech.put({"_k": frage("am Sonntag?")})
        return r
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", sagen)
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    monkeypatch.setattr(g, "verbreiten", lambda *a: None)
    monkeypatch.setattr(g, "gespraech", __import__("queue").Queue())
    g.gespraech.put({"_k": frage("Wie wird das Wetter", eingang=time.time() - 3)})
    g.gespraech_schritt()
    assert not g.gesendet and g.gespraech.qsize() == 2
    g.gespraech_schritt()
    ausgeredet(g)
    assert aufrufe[1][0][-1]["content"] == "Wie wird das Wetter am Sonntag?"
    assert [d["text"] for d in g.gesendet] == ["Am Sonntag Regen."] and g.gespraech.empty()


def test_gespraech_und_ziel_haben_getrennten_arbeitszustand(g):
    g.gesehen.append({"quelle": "ziel"})
    g.kg.llm_fehler = "Limit"
    im_gespraech = []

    def faden():
        im_gespraech.append((list(g.gesehen), g.im_auftrag["person"], g.kg.llm_fehler))
        g.gesehen.append({"quelle": "chat"})
        g.gesehen.clear()
    t = threading.Thread(target=faden)
    t.start()
    t.join()
    assert im_gespraech == [([], None, "")] and g.gesehen == [{"quelle": "ziel"}] and g.kg.llm_fehler == "Limit"


def test_wer_mich_anspricht_kommt_ins_gespraech_alles_andere_in_den_zyklus(g, monkeypatch):
    monkeypatch.setattr(g, "gespraech", __import__("queue").Queue())
    ein = lambda topic, von="controller", **d: g.einlassen({"topic": topic, "von": von, "ts": time.time(), "data": d})   # noqa: E731
    ein("dialog.eingabe", text="Hallo")
    ein("mikrofon.weckwort", text="Kyma?")
    assert g.gespraech.qsize() == 2 and g.eingang.empty()
    g.einlassen({"topic": "dialog.eingabe", "data": {"text": "Wie viel ist 3+4?", "von": "pruefstand"}})
    g.einlassen({"topic": "dialog.eingabe", "data": {"text": "ja", "freigabe_antwort": True}})
    assert g.gespraech.qsize() == 2 and g.eingang.qsize() == 2
    ein("mikrofon.weckwort", text="Stopp", nur_stopp=True)
    assert g.gespraech.qsize() == 2


def test_werkzeugliste_und_eingaben(g, monkeypatch):
    neu = lade("geist_werkzeuge_test", "examples/geist/main.py")
    monkeypatch.setattr(neu, "verbund_werkzeuge", lambda: '- geist_fragen: einen anderen Geist fragen\n- geist_wissen: ansehen')
    monkeypatch.setattr(neu, "rueckfragen_werkzeug", lambda: "")
    w = {x["name"]: x["parameters"] for x in neu.gespraech_werkzeuge()}
    assert set(w) == neu.DIALOG_AKTIONEN - {"sprechen"} | {"nachdenken", "geist_fragen", "geist_wissen"}
    assert w["suchen"]["required"] == ["begriff"] and w["kamera_foto"]["required"] == [] \
        and w["nachdenken"]["required"] == ["frage"] and list(w["geist_fragen"]["properties"]) == ["an", "text"]
    assert neu.eingabe_aus("suchen", {"begriff": "Go"}) == "Go" == neu.eingabe_aus("suchen", {"query": "Go"})
    assert neu.eingabe_aus("zeichnen", {"titel": "T", "auftrag": "A", "basis": ""}) == {"titel": "T", "auftrag": "A"}
    assert "- suchen: Websuche" in neu.DIALOG_WERKZEUGE and "- antworten:" in neu.DIALOG_WERKZEUGE


def test_dieselbe_vorgabe_nicht_zweimal(g, monkeypatch):
    monkeypatch.setattr(g.kg, "vorgaben", lambda: [{"id": "1", "text": "Antworte mir künftig immer ohne Emojis."}])
    assert g.schon_vorgabe("Antworte immer ohne Emojis.")
    for t in ("Antworte immer mit Emojis.", "Antworte immer kurz und ohne Emojis.", "Duze mich."):
        assert not g.schon_vorgabe(t), t


# --------------------------------------------------------------------------- Oberfläche: sofort statt alle 2 s
def test_zwischenstand_erreicht_die_oberflaeche_sofort(verbunden):
    rc = verbunden()
    c = rc.controller
    wecker = asyncio.Event()
    rc.loop.call_soon_threadsafe(c.live_wecker.add, wecker)
    lifespace.dialog.teil("Das Wetter", "")
    ende = time.monotonic() + 5
    while not (c._teil and wecker.is_set()) and time.monotonic() < ende:
        time.sleep(0.01)
    assert c.live_dialog()["teil"] == {"text": "Das Wetter", "taetigkeit": ""} and wecker.is_set()
    rc.run(c.events.publish("dialog.antwort", {"text": "Das Wetter wird gut.", "an": "mensch", "auf": "?"}, von="geist"))
    stand = c.live_dialog()
    # Die Datenbank teilen sich alle Tests eines Workers – die Antwort nicht liegen lassen.
    eigene = [e["id"] for e in c.store.dialog() if e["data"].get("text") == "Das Wetter wird gut."]
    assert eigene and all(c.store.dialog_loeschen(i) for i in eigene)
    assert stand["teil"] is None and stand["stand"] > 0


def test_abriss_wird_ueberbrueckt(tmp_path, monkeypatch):
    """Live: Ein Dienst auf dem Rechner kappte die Verbindung alle paar Minuten für 5 s – mitten im Satz."""
    async def go():
        hub = HardwareHub(HardwareConfig(tts=TTSConfig(aktiv=True)), tmp_path)
        gemessen = []
        hub.messen = lambda art, wert, daten=None: gemessen.append((art, daten))
        stueck = bytes([1]) + b"\x01\x00" * 1600

        async def erzeugen(t):
            yield pcm_to_wav(b"\x01\x00" * 1600)
        monkeypatch.setattr(hub.tts, "saetze_erzeugen", erzeugen)
        a, b, c, d = (Browser(hub) for _ in range(4))
        beide = ["mikrofon", "lautsprecher"]
        await hub.browser.verbinden(a, beide, gespraech=True, leitung="x")
        aufnahme = asyncio.create_task(hub.mikrofon.record(0.5))
        await bis(lambda: hub.browser.bedarf["mikrofon"])
        for _ in range(2):
            hub.browser.empfangen(a, stueck)
        satz = asyncio.create_task(hub.sagen("Morgen regnet es.", "geist", sitzung="s"))
        await bis(lambda: a.laufend)
        nr = next(iter(hub.browser._wiedergaben))
        await hub.browser.trennen(a)
        assert hub.browser.im_gespraech() and hub.mikrofon.running and hub.kann_sprechen() and not aufnahme.done()
        # Er hat den Satz zu Ende gespielt und liefert nach, was der Controller nicht bekam
        await hub.browser.verbinden(b, beide, gespraech=True, leitung="x", wiedergabe={"fertig": [nr]})
        assert hub.browser._ton_nr == 2 and not b.laufend
        for _ in range(3):
            hub.browser.empfangen(b, stueck)
        assert len(await asyncio.wait_for(aufnahme, 3)) == 16000
        assert (await asyncio.wait_for(satz, 3))["gesprochen"]
        # Der nächste Satz kommt nie an → nach der Rückkehr noch einmal; der Browser merkt den Abriss zuerst
        satz = asyncio.create_task(hub.sagen("Nimm einen Schirm mit.", "geist", sitzung="s"))
        await bis(lambda: b.laufend)
        await hub.browser.verbinden(c, beide, gespraech=True, leitung="x", wiedergabe={"fertig": [nr], "spielt": None})
        await bis(lambda: c.laufend)
        await hub.browser.trennen(b)                                     # verspätete Meldung der alten Verbindung
        assert hub.browser.im_gespraech()
        c.fertig()
        assert (await asyncio.wait_for(satz, 3))["gesprochen"]
        assert [g for g in gemessen if g[0] != "antwortzeit"] == [("luecke", None)] * 2
        await hub.browser.trennen(c)                                     # ein anderer Browser ist keine Rückkehr
        await hub.browser.verbinden(d, beide, gespraech=True, leitung="y")
        assert hub.browser._ton_nr == 0 and gemessen[-1] == ("gespraech", {"grund": "abgelöst"})
        monkeypatch.setattr("controller.hardware.HALTEN_S", 0.05)        # … und irgendwann ist Schluss
        await hub.browser.trennen(d)
        await bis(lambda: not hub.browser.gespraech and not hub.mikrofon.running)
        assert gemessen[-1] == ("gespraech", {"grund": "abgerissen"})
        await hub.stop()
    asyncio.run(go())


def test_messung_ziel_1(tmp_path):
    from controller.messung import Gespraechsmessung
    from controller.store import Store
    m = Gespraechsmessung(Store(tmp_path / "x.sqlite"))
    stand = lambda: {k["name"]: k for k in m.stand()["kriterien"]}                   # noqa: E731
    assert all(k["erfuellt"] is None for k in stand().values())
    for _ in range(48):
        m.notieren("stimme", 0.7, {"ich": True, "dauer_s": 2.0})
    for _ in range(102):
        m.notieren("stimme", 0.1, {"ich": False, "dauer_s": 2.0})
    for s in [1.5] * 19 + [4.0]:
        m.notieren("antwortzeit", s)
    assert stand()["Deine Stimme wird angenommen"]["erfuellt"] is None               # 48 von 50
    for e in m.stand()["stimmen"][:2]:
        assert m.berichtigen(e["nr"], True)                                          # zweimal verwarf er meine Stimme
    k = stand()
    assert k["Deine Stimme wird angenommen"]["stand"] == "96 %" and k["Deine Stimme wird angenommen"]["erfuellt"]
    assert k["Fremde Stimmen werden ausgewertet"]["erfuellt"] and k["Zeit bis zum ersten Ton"]["erfuellt"]
    assert not m.berichtigen(99999, True) and not m.berichtigen("1", True)
    m.notieren("gespraech", 2000, {"grund": "beendet"})
    assert stand()["Gespräch ohne Unterbrechung"]["erfuellt"] is False
    m.store.MESSUNG_MAX = 10
    m.notieren("stimme", 0.1, {"ich": False})
    assert len(m.store.messungen("stimme")) == 10 and len(m.store.messungen("antwortzeit")) == 20


# --------------------------------------------------------------------------- Passende Antworten (0.11.64)
def test_verlauf_trennt_pruefung_und_gespraech(g):
    """Live füllten Prüffragen den gemeinsamen Verlauf – auf „Ich bin müde“ ging es um blockierte Gedächtnissuchen."""
    g.verlauf_merken([{"role": "user", "content": "Moin"}, {"role": "assistant", "content": "Moin!"}], "mensch")
    for wer in ("pruefstand", "erzieher", "schule"):
        g.verlauf_merken([{"role": "user", "content": f"Frage {wer}"}], wer)
        assert [m["content"] for m in g.verlauf_lesen(wer)] == [f"Frage {wer}"]
    assert [m["content"] for m in g.verlauf_lesen("stimme")] == ["Moin", "Moin!"]


def test_alter_vermischter_verlauf_wird_einmal_neu_aufgebaut(g, monkeypatch):
    g.kg.setze_selbst("dialogverlauf", [{"role": "user", "content": "Prüffrage"}])
    monkeypatch.setattr(g.kg, "letzte_episoden", lambda n=10: [
        {"typ": "dialog", "quelle": "pruefstand", "text": "pruefstand: Was war?\nIch: Nichts.", "erstellt": 1},
        {"typ": "gedanke", "quelle": "strom", "text": "Ein Gedanke", "erstellt": 2},
        {"typ": "dialog", "quelle": "mensch", "text": "Maria: Wie geht: es?\nIch: Gut.\nUnd dir?", "erstellt": 3}])
    g.verlauf_aufbauen()
    assert g.verlauf_lesen() == [{"role": "user", "content": "Wie geht: es?", "zeit": 3},
                                 {"role": "assistant", "content": "Gut.\nUnd dir?", "zeit": 3}]
    monkeypatch.setattr(g.kg, "letzte_episoden", lambda n=10: pytest.fail("nur einmal"))
    g.verlauf_aufbauen()


def test_altes_im_verlauf_traegt_sein_alter(g):
    jetzt = time.time()
    m = g.mit_zeiten([{"role": "user", "content": "Gestern", "zeit": jetzt - 90000}, {"role": "assistant", "content": "x" * 5000, "zeit": jetzt - 90000},
                      {"role": "user", "content": "Eben", "zeit": jetzt - 20}])
    assert m[0]["content"] == "(vor 1 Tag) Gestern" and len(m[1]["content"]) < 900 and m[2]["content"] == "Eben"
    assert all(set(x) == {"role", "content"} for x in m)
    assert [x["role"] for x in g.mit_zeiten([{"role": "assistant", "content": "Achtung!", "zeit": jetzt}])] == ["user", "assistant"]
    assert g.mit_zeiten([]) == []


def test_ansagen_gehoeren_zum_gespraech(g):
    """Live: „Bitte bestätige per Ja oder Nein“ kam aus dem Lautsprecher, sein „ja“ wurde als Spielstart verstanden."""
    g.ansage_merken({"topic": "lautsprecher.ansage", "von": "waechter", "data": {"text": "Soll ich das ausschalten?"}})
    g.ansage_merken({"topic": "lautsprecher.ansage", "von": g.ICH, "data": {"text": "eigene – schon gemerkt"}})
    g.ansage_merken({"topic": "lautsprecher.ansage", "von": "waechter", "data": {"text": "  "}})
    assert [m["content"] for m in g.verlauf_lesen()] == ["Soll ich das ausschalten?"]


def test_behauptete_tat_ohne_werkzeug_wird_neu_gesagt(g, monkeypatch):
    assert g.leere_tat("Ich habe die Schachregeln gespeichert und integriert.", "Lerne Schach", [])
    assert not g.leere_tat("Ich habe die Schachregeln gelernt.", "Was hast du gestern gemacht", [])          # er fragt nach Früherem
    assert not g.leere_tat("Ich habe das Skript erstellt.", "Baue ein Skript", ["skript → fertig"])
    assert not g.leere_tat("Das nehme ich mir vor.", "Lerne Schach", [])
    fragen = spricht(monkeypatch, g, "Ich habe die Regeln gespeichert und integriert.")
    neu = []
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: neu.append(msgs) or "Gern, das schaue ich mir bis morgen an.")
    g.dialog(frage("Lerne bis morgen Schach.", kanal=None), {})
    assert len(fragen) == 1 and len(neu) == 1 and g.gesendet[0]["text"] == "Gern, das schaue ich mir bis morgen an."
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "Ich habe alles gelernt.")                        # bleibt er dabei, zählt die Wahrheit
    assert g.ohne_behauptung([], "x", "Lerne") == "Das nehme ich mir vor."


def test_plaudern_ist_keine_fehlende_faehigkeit(g, monkeypatch):
    monkeypatch.setattr(g.kg, "antwort", lambda *a, **k: "Nein.")
    assert not g.bitte_abgelehnt("Schlag was vor", "Ich kann nicht klagen, also Schach?")
    monkeypatch.setattr(g.kg, "antwort", lambda *a, **k: "ja")
    assert g.bitte_abgelehnt("Spiel mir ein Lied", "Ich kann keine Musik abspielen.")

    def aus(*a, **k):
        raise g.lifespace.LifespaceError("RATE_LIMITED", "Token-Limit")
    monkeypatch.setattr(g.kg, "antwort", aus)
    assert g.bitte_abgelehnt("Spiel mir ein Lied", "Ich kann keine Musik abspielen.")


def test_aufgabe_annehmen_legt_ein_ziel_an(g, monkeypatch):
    """Live: „Ich baue gerade eine Zuglogik auf“ – und niemand baute."""
    angelegt, ziele, zaehler = [], [], []
    monkeypatch.setattr(g.kg, "ziel_anlegen", lambda text, art="", quelle="", **k: angelegt.append((text, quelle)) or "ziel:1")
    monkeypatch.setattr(g.kg, "ziele", lambda status=None, n=50: [z for z in ziele if status in (None, z.get("status"))])
    monkeypatch.setattr(g.lifespace.memory, "erhoehen", lambda *a, **k: zaehler.append(1) or (None if len(zaehler) > 1 else 1))
    monkeypatch.setitem(g.im_auftrag, "person", "mensch")
    assert g.werkzeug("aufgabe_annehmen", {"aufgabe": "Lerne die Grundregeln von Schach"}).startswith("Angenommen")
    assert angelegt == [("Lerne die Grundregeln von Schach", "mensch")] and g.lifespace.memory.get("ziel:1")["fuer"] == "mensch"
    ziele.append({"text": "Lerne die Grundregeln von Schach", "quelle": "mensch", "status": "in_arbeit", "erstellt": time.time() - 7200})
    assert "schon" in g.aufgabe_annehmen("Grundregeln von Schach lernen") and len(angelegt) == 1
    assert g.aufgabe_annehmen("Baue einen Wetterbericht für den Garten").startswith("Fehler")                 # Tagesgrenze
    monkeypatch.setitem(g.im_auftrag, "person", "erzieher")
    assert "keine Freigabe" in g.aufgabe_annehmen("Lerne etwas völlig Neues") and len(angelegt) == 1


def test_auftrag_gilt_nur_mit_den_worten_des_menschen(g):
    text = "Moin! Lerne bitte bis morgen Schach."
    assert g.erteilter_auftrag({"aufgabe": "Schach lernen", "zitat": "lerne bitte bis morgen Schach"}, text) == "Schach lernen"
    for lerne in ({"aufgabe": "Go lernen", "zitat": "lerne Go"}, {"aufgabe": "Schach lernen"}, {"aufgabe": "", "zitat": "Lerne bitte"},
                  {"aufgabe": ["x"], "zitat": "Lerne bitte"}, {"aufgabe": "Grüßen", "zitat": "Moin"}):
        assert g.erteilter_auftrag(lerne, text) == "", lerne


def test_notizen_streichen_und_zusammenfassen(g, monkeypatch):
    b = {"name": "Maria", "notizen": ["spielt Weiß", "mag Tee", "heißt Marta"], "letzte_interaktion": 5}
    n = g.notizen_pflegen(b, {"notiz": "spielt Schwarz", "streichen": [1, "3", "quatsch"]})
    assert n["notizen"] == ["mag Tee", "spielt Schwarz"] and n["notizen_alt"] == ["spielt Weiß", "heißt Marta"] and n["letzte_interaktion"] == 5
    assert g.notizen_pflegen(b, {"notiz": "", "streichen": "alle"})["notizen"] == b["notizen"]
    viele = {"name": "Maria", "notizen": [f"Notiz {i}" for i in range(20)]}
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: {"notizen": ["kurz", "Notiz 3"]})
    n = g.notizen_pflegen(viele, {"notiz": ""})
    assert n["notizen"] == ["kurz", "Notiz 3"] and len(n["notizen_alt"]) == 19                                # nichts geht verloren
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: None)                                             # LLM fällt aus: alles bleibt
    assert g.notizen_pflegen(viele, {"notiz": ""})["notizen"] == viele["notizen"]


@pytest.fixture
def mk(monkeypatch):
    mk = lade("metakognition_gespraech_test", "examples/metakognition/main.py")
    mk.gebucht, mk.urteil = [], {"gewissheit": 0.7}
    monkeypatch.setattr(mk, "brier", lambda p, ok, q, pk=None: mk.gebucht.append((ok, q)))
    monkeypatch.setattr(mk, "zustand", lambda **k: None)
    monkeypatch.setattr(mk.kalibrierung, "kalibriert", lambda p, q: p)
    monkeypatch.setattr(mk.kg, "frage_json", lambda *a, **k: mk.urteil)
    return mk


def test_gesprochene_reaktion_zaehlt(mk):
    """Bis 0.11.63 zählten nur getippte Reaktionen – und nur, wenn der Absender gleich hieß."""
    gehoert = {"topic": "mikrofon.transkript", "von": "controller", "data": {"text": "Nein, falsch", "angesprochen": True, "weckwort_noetig": True}}
    for reaktion, deutung, soll in ((gehoert, "daneben", [(False, "dialog")]), (gehoert, "passt", [(True, "dialog")]), (gehoert, "unklar", []),
                                    ({**gehoert, "data": {**gehoert["data"], "angesprochen": False}}, "daneben", []),       # Radio
                                    ({**gehoert, "von": "skript"}, "daneben", []),
                                    ({"topic": "dialog.eingabe", "von": "admin", "data": {"text": "Danke", "von": "mensch"}}, "passt", [(True, "dialog")]),
                                    ({"topic": "dialog.eingabe", "von": "x", "data": {"text": "Gut", "von": "erzieher"}}, "passt", [])):
        mk.gebucht.clear()
        mk.offen.clear()
        mk.urteil = {"gewissheit": 0.7}
        mk.verarbeite({"topic": "dialog.antwort", "data": {"an": "stimme", "auf": "Frage", "text": "Antwort"}})
        mk.urteil = {"urteil": deutung}
        mk.verarbeite(reaktion)
        assert mk.gebucht == soll, (reaktion, deutung)


def test_meldungen_und_stoerungen_sind_keine_antworten(mk):
    for d in ({"auf": ""}, {"auf": "x", "rueckmeldung": True}, {"auf": "x", "stoerung": True}, {"auf": "x", "ansage": True}):
        mk.verarbeite({"topic": "dialog.antwort", "data": {"an": "mensch", "text": "t", **d}})
    assert not mk.offen


def test_im_gespraech_keine_messwerte_und_keine_pruefgespraeche(monkeypatch):
    """Live machten Arbeitsbereich, Brier und Prüffragen aus jeder Antwort einen Bericht über Module."""
    from lifespace import kognition as kg
    speicher = {"selbst:biografie": "BIOGRAFIE", "selbst:antrieb": {"stimmung": {"valenz": 0.6}}}
    monkeypatch.setattr(kg.memory, "get", lambda k, d=None, geteilt=False: speicher.get(k, d))
    monkeypatch.setattr(kg, "innenwelt", lambda: "INNENWELT")
    monkeypatch.setattr(kg, "vorgaben_block", lambda: "")
    monkeypatch.setattr(kg, "identitaet_block", lambda: "")
    monkeypatch.setattr(kg, "ziele", lambda status=None, n=50: [
        {"status": "offen", "quelle": "mensch", "text": "Schach lernen"}, {"status": "offen", "quelle": "neugier", "text": "Nebensache"},
        {"status": "in_arbeit", "quelle": "neugier", "text": "Wolken verstehen"}])
    monkeypatch.setattr(kg, "erinnere", lambda *a, **k: [])
    monkeypatch.setattr(kg, "einsichten", lambda *a, **k: [])
    block = kg.kontextblock("Wie wird das Wetter?", gespraech=True)
    assert "INNENWELT" not in block and "BIOGRAFIE" not in block and "gut" in block
    assert "Schach lernen" in block and "Wolken verstehen" in block and "Nebensache" not in block
    assert "INNENWELT" in kg.kontextblock("Wie fühlst du dich?", gespraech=True)
    assert "INNENWELT" in kg.kontextblock("Wie wird das Wetter?")                                # außerhalb des Gesprächs wie bisher
    assert not kg.fuer_gespraech({"typ": "gedanke"}) and not kg.fuer_gespraech({"typ": "dialog", "quelle": "pruefstand"})
    assert kg.fuer_gespraech({"typ": "dialog", "quelle": "mensch"}) and kg.fuer_gespraech({"typ": "handlung", "quelle": "geist"})
