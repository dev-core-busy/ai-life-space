"""0.11.40: KI-Erzieher – übt mit dem Geist, wenn der Mensch nicht da ist; vom Controller geführt und begrenzt."""

import asyncio
import json
import time
import uuid

import pytest

from controller import erziehung as ez
from controller.config import GeistConfig
from controller.store import SHARED, Store
from lifespace import kognition as kg

STUFEN = {"stufen": [
    {"kennung": "kontingenz", "name": "Ich und Welt", "bestanden": True},
    {"kennung": "wiedererkennen", "name": "Wiedererkennen", "bestanden": False},   # braucht den Menschen
    {"kennung": "bezug", "name": "Gemeinsamer Bezug", "bestanden": False, "ziel": "z", "kriterium": "k", "stand": "s"},
    {"kennung": "autobiografie", "name": "Autobiografie", "bestanden": False, "ziel": "z", "kriterium": "k", "stand": "s"},
]}


class FakeLimiter:
    def __init__(self, tokens=0, limit=1000):
        self.tokens, self.limits = tokens, type("L", (), {"tokens_per_hour": limit, "requests_per_hour": 0})()

    def usage(self):
        return {"hour": {"tokens": self.tokens, "requests": 0}}

    def sperre(self):
        return {"frei_in_s": self.tokens} if self.tokens else None


class FakeLLM:
    def __init__(self, antworten):
        self.antworten, self.aufrufe = list(antworten), []
        self.cfg = type("C", (), {"aktiv": True})()
        self.limiter = FakeLimiter()
        self.sperre = self.limiter.sperre

    async def chat(self, messages, max_tokens=None, **_):
        self.aufrufe.append(list(messages))
        return {"content": self.antworten.pop(0) if self.antworten else "{}", "stop_reason": "end_turn"}


def erzieher(tmp_path, llm, geist_antwortet=True, **kw):
    store = Store(tmp_path / f"{uuid.uuid4().hex}.sqlite")
    store.mem_set(SHARED, "selbst:entwicklung", STUFEN)
    gesendet = []

    async def publish(topic, daten):
        gesendet.append((topic, daten))
        if topic == "dialog.eingabe" and geist_antwortet:
            e.antwort_empfangen({"topic": "dialog.antwort", "data": {"an": "erzieher",
                                                                      "text": f"Antwort {len(gesendet)}"}})

    opt = {"aktiv": lambda: True, "sitzungen_pro_tag": lambda: 2, "wechsel": lambda: 3, "mensch_da": lambda: False,
           "ist_pausiert": lambda: False, **kw}
    e = ez.Erziehung(store, publish, llm, **opt)
    return e, store, gesendet


def test_stufe_waehlen_nur_was_eine_ki_begleiten_kann():
    jetzt = time.time()
    assert ez.stufe_waehlen(STUFEN, [], jetzt)["kennung"] == "bezug"
    # am seltensten geübt zuerst
    assert ez.stufe_waehlen(STUFEN, [{"stufe": "bezug", "start": jetzt - 3600}], jetzt)["kennung"] == "autobiografie"
    assert ez.stufe_waehlen({"stufen": [{"kennung": "wiedererkennen"}, {"kennung": "fuersorge"}]}, [], jetzt) is None
    assert ez.stufe_waehlen({}, [], jetzt) is None


def test_nachricht_aus():
    assert ez.nachricht_aus('{"nachricht": " Hallo ", "ende": true}') == ("Hallo", True)
    assert ez.nachricht_aus("Einfach Text") == ("Einfach Text", False)
    assert ez.nachricht_aus('{"nachricht": ""}') == ("", True)
    assert ez.nachricht_aus("") == ("", True)


def test_grenzen(tmp_path):
    da, aus, nacht = [False], [True], [12]
    e, store, _ = erzieher(tmp_path, FakeLLM([]), aktiv=lambda: aus[0], mensch_da=lambda: da[0])
    mittag = time.mktime(time.strptime("2026-12-17 12:00", "%Y-%m-%d %H:%M"))
    assert e.grund_gegen_sitzung(mittag) is None
    aus[0] = False
    assert e.grund_gegen_sitzung(mittag) == "Erzieher ist aus"
    assert e.grund_gegen_sitzung(mittag, von_hand=True) is None           # von Hand auch, wenn aus
    aus[0], da[0] = True, True
    assert "Vorrang" in e.grund_gegen_sitzung(mittag)
    da[0] = False
    nachts = time.mktime(time.strptime("2026-12-17 03:00", "%Y-%m-%d %H:%M"))
    assert e.grund_gegen_sitzung(nachts) == "Nachtruhe"
    store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [{"start": mittag - 4 * 3600}, {"start": mittag - 3.5 * 3600}]})
    assert e.grund_gegen_sitzung(mittag) == "Tagesgrenze erreicht"
    store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [{"start": mittag - 3600}]})
    assert e.grund_gegen_sitzung(mittag) == "Abstand zur letzten Sitzung"
    store.mem_set(SHARED, ez.SCHLUESSEL, {})
    e.llm.limiter.tokens = 600                                            # nur diese Stunde: Er stellt sich an
    assert e.grund_gegen_sitzung(mittag, von_hand=True) is None
    e.llm.limiter.tokens = 20000                                          # Tageslimit gilt auch von Hand
    assert "Kontingent" in e.grund_gegen_sitzung(mittag, von_hand=True)


def test_abgebrochene_sitzung_wird_von_selbst_fortgesetzt(tmp_path, monkeypatch):
    llm = FakeLLM([json.dumps({"nachricht": "Weiter geht es: Was fiel dir auf?", "ende": True}), json.dumps({"zusammenfassung": "gut"})])
    e, store, gesendet = erzieher(tmp_path, llm, sitzungen_pro_tag=lambda: 1)
    monkeypatch.setattr(ez, "STUNDEN", range(24))
    jetzt = time.time()
    alt = {"id": "abc", "start": jetzt - 1300, "ende": jetzt - 1200, "stufe": "bezug", "abbruch": "Geist hat nicht geantwortet", "wechsel": 1}
    store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [alt]})
    store.erziehung_add("abc", "erzieher", "Worum geht es mir bei dieser Bitte?")
    s = asyncio.run(e.sitzung())                      # trotz Abstand und Tagesgrenze: Sie gehört noch zur ersten
    assert s["wiederholung_von"] == "abc" and s["fortgesetzt"] == 1 and not s.get("abbruch")
    assert "Worum geht es mir" in llm.aufrufe[0][0]["content"]
    assert e.abgebrochene(jetzt + 3000) is None
    for grund in ({"ende": jetzt - 60}, {"fortgesetzt": ez.FORTSETZEN_MAX}, {"ende": jetzt - 86400}):
        store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [{**alt, **grund}]})
        assert e.abgebrochene(jetzt) is None


def test_sitzung_ablauf_und_verlauf(tmp_path, monkeypatch):
    llm = FakeLLM([json.dumps({"nachricht": "Worum geht es dir, wenn ich sage: mach es schöner?"}),
                   json.dumps({"nachricht": "Gut nachgefragt. Noch eine Übung?", "ende": False}),
                   json.dumps({"nachricht": "Heute gelungen: Nachfragen.", "ende": True}),
                   json.dumps({"zusammenfassung": "Nachfragen geübt", "naechstes_mal": "Anliegen erraten"})])
    monkeypatch.setattr(ez, "STUNDEN", range(24))                       # unabhängig davon, wann die Tests laufen
    e, store, gesendet = erzieher(tmp_path, llm)
    eintrag = asyncio.run(e.sitzung(warten_s=2))
    assert eintrag["stufe"] == "bezug" and eintrag["wechsel"] == 3 and "abbruch" not in eintrag
    eingaben = [d for t, d in gesendet if t == "dialog.eingabe"]
    assert len(eingaben) == 3 and all(d["von"] == "erzieher" for d in eingaben) and eingaben[-1]["erziehung"]["letzte"]
    assert ("erziehung.sitzung", {"id": eintrag["id"], "stufe": "bezug", "wechsel": 3,
                                  "zusammenfassung": "Nachfragen geübt", "abbruch": None}) in gesendet
    nachrichten = store.erziehung_nachrichten(eintrag["id"])
    assert [n["rolle"] for n in nachrichten] == ["erzieher", "geist"] * 3
    # der Erzieher kennt seine Rolle und die Stufe; die Antworten des Geistes stehen im Verlauf
    assert "NICHT sein Mensch" in llm.aufrufe[0][0]["content"] and "Gemeinsamer Bezug" in llm.aufrufe[0][0]["content"]
    assert llm.aufrufe[1][-1] == {"role": "user", "content": "Antwort 1"}
    z = e.zustand()
    assert z["sitzungen"][-1]["naechstes_mal"] == "Anliegen erraten" and e.laeuft is None
    # nächste Sitzung: andere Stufe (seltener geübt), mit Erinnerungsübung an einem echten alten Gespräch
    e.erinnerungen = lambda n: [{"ts": 1700000000.0, "von": "admin", "text": "Mein Fahrrad hat einen Platten."}]
    llm.antworten = [json.dumps({"nachricht": "Worum ging es am 14.11.2023?", "ende": True}), "{}"]
    eintrag = asyncio.run(e.sitzung(von_hand=True, warten_s=2))
    assert eintrag["stufe"] == "autobiografie" and "Fahrrad" in llm.aufrufe[4][0]["content"]
    assert 1700000000.0 in e.geuebt()                                    # später nicht mehr geprüft


def test_sitzung_bricht_ab(tmp_path, monkeypatch):
    monkeypatch.setattr(ez, "STUNDEN", range(24))
    e, _, _ = erzieher(tmp_path, FakeLLM([json.dumps({"nachricht": "Hallo?"})]), geist_antwortet=False)
    eintrag = asyncio.run(e.sitzung(warten_s=0.2))
    assert eintrag["abbruch"] == "Geist hat nicht geantwortet" and eintrag["wechsel"] == 1
    # Mensch kommt dazu → er hat Vorrang, die Sitzung endet nach der laufenden Runde
    da = [False]
    llm = FakeLLM([json.dumps({"nachricht": "Eins"}), json.dumps({"nachricht": "Zwei"})])
    e, _, _ = erzieher(tmp_path, llm, mensch_da=lambda: da[0])
    e.antwort_empfangen = (lambda alt: lambda ev: (da.__setitem__(0, True), alt(ev)))(e.antwort_empfangen)
    eintrag = asyncio.run(e.sitzung(warten_s=2))
    assert eintrag["abbruch"].startswith("Mensch kam dazu") and eintrag["wechsel"] == 1
    # unbrauchbare Antwort des LLM
    e, _, _ = erzieher(tmp_path, FakeLLM(["{}"]))
    assert asyncio.run(e.sitzung(warten_s=1))["abbruch"] == "Erzieher ohne verwertbare Nachricht"


def test_abgebrochene_sitzung_wiederholen(tmp_path, monkeypatch):
    monkeypatch.setattr(ez, "STUNDEN", range(24))
    e, _, _ = erzieher(tmp_path, FakeLLM([json.dumps({"nachricht": "Hallo?"})]), geist_antwortet=False)
    # erste Sitzung wäre „bezug“ – nach dem Abbruch dort wählte die Stufenwahl „autobiografie“ (seltener geübt)
    alt = asyncio.run(e.sitzung(warten_s=0.2))
    assert alt["stufe"] == "bezug" and alt["abbruch"]
    assert ez.stufe_waehlen(STUFEN, e.sitzungen(), time.time())["kennung"] == "autobiografie"
    with pytest.raises(ValueError, match="nicht gefunden"):
        e.wiederholbar("gibtsnicht")
    e.llm.antworten = [json.dumps({"nachricht": "Noch einmal: worum geht es dir?"})]
    neu = asyncio.run(e.sitzung(von_hand=True, warten_s=0.2, wiederholen=e.wiederholbar(alt["id"])))
    assert neu["stufe"] == "bezug" and neu["wiederholung_von"] == alt["id"]          # dieselbe Stufe
    with pytest.raises(ValueError, match="schon wiederholt"):
        e.wiederholbar(alt["id"])
    assert e.wiederholbar(neu["id"])["id"] == neu["id"]          # die Wiederholung brach auch ab: wieder wiederholbar
    e.store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [{**neu, "abbruch": None}]})
    with pytest.raises(ValueError, match="nicht abgebrochen"):
        e.wiederholbar(neu["id"])
    # Stufe gibt es nicht mehr → klare Meldung statt einer anderen Stufe
    with pytest.raises(RuntimeError, match="gibt es nicht mehr"):
        e.stufe_von({"id": "x", "stufe": "verschwunden", "abbruch": "y"})


def test_einstellungen_pruefen():
    assert GeistConfig().erzieher is False
    with pytest.raises(ValueError):
        GeistConfig(erzieher_sitzungen_pro_tag=13)
    with pytest.raises(ValueError):
        GeistConfig(erzieher_wechsel=0)
    assert GeistConfig(erzieher_wechsel="4").erzieher_wechsel == 4


def test_erzieher_ist_keine_person_und_nicht_im_dialog(make_config, controller_factory):
    assert kg.person_schluessel("erzieher") is None and "erzieher" in kg.INTERNE_PARTNER
    rc = controller_factory(make_config())
    c = rc.controller
    marke = uuid.uuid4().hex[:8]
    rc.run(c.events.publish("dialog.eingabe", {"von": "erzieher", "text": f"Übung {marke}"}, von="controller"))
    rc.run(c.events.publish("dialog.antwort", {"an": "erzieher", "text": f"Antwort {marke}"}, von="geist"))
    assert not any(marke in str(e.get("data", {}).get("text")) for e in c.store.dialog(c.store.DIALOG_MAX))
    assert "selbst:erziehung" in c.CONTROLLER_SCHLUESSEL
    a = rc.run(c._a_erziehung(None, {}))
    assert a["status"]["aktiv"] is False and isinstance(a["sitzungen"], list)
