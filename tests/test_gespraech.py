"""Schnelles Gespräch (0.11.55): sofort antworten, satzweise sprechen, ins Wort fallen."""

import asyncio
import threading
import time

import pytest

import lifespace
from controller import einwurf
from controller.hardware import (B_TON, HardwareConfig, HardwareHub, LautsprecherConfig, MikrofonConfig, STTConfig,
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
    for name, f in {"kontextblock": lambda *a: "KONTEXT", "zaehle": lambda *a, **k: None, "vorgaben_block": lambda: "",
                    "identitaet_block": lambda: "", "anteil_geist": lambda *a: 0.5,
                    "ziel_anlegen": lambda *a, **k: None}.items():
        monkeypatch.setattr(g.kg, name, f)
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
            yield "Guten Morgen. Und "
            assert erster.wait(5), "erster Satz wartete auf den Rest"
            yield "nun der Rest."
            self.result = {"content": "x", "tool_calls": []}
    monkeypatch.setattr(g.lifespace.llm, "stream", Strom)
    monkeypatch.setattr(g.lifespace.lautsprecher, "sagen", lambda t, **k: gesagt.append((t, k["sitzung"])) or erster.set()
                        or {"gesprochen": True, "dauer_s": 1})
    monkeypatch.setattr(g.lifespace.lautsprecher, "ausgesprochen", lambda *a, **k: {"unterbrochen": False})
    g.dialog(frage(), {})
    ausgeredet(g)
    assert [t for t, _ in gesagt] == ["Guten Morgen.", "Und nun der Rest."] and len({s for _, s in gesagt}) == 1
    assert g.gesendet[0]["text"] == "Guten Morgen. Und nun der Rest." and "unterbrochen" not in g.gesendet[0]
    assert g.gezeigt[0][0] == "Guten Morgen. Und "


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
    assert g.kg.selbst("dialogverlauf")[-1] == {"role": "assistant",
                                                 "content": "Erster Satz. … (Hier bin ich unterbrochen worden.)"}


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
    assert set(w) == neu.DIALOG_AKTIONEN | {"nachdenken", "geist_fragen", "geist_wissen"}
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
    lifespace.events.publish("dialog.antwort", {"text": "Das Wetter wird gut.", "an": "mensch", "auf": "?"})
    stand = c.live_dialog()
    # Die Datenbank teilen sich alle Tests eines Workers – die Antwort nicht liegen lassen.
    eigene = [e["id"] for e in c.store.dialog() if e["data"].get("text") == "Das Wetter wird gut."]
    assert eigene and all(c.store.dialog_loeschen(i) for i in eigene)
    assert stand["teil"] is None and stand["stand"] > 0
