"""0.11.41: Schule – Lernaufträge des Menschen, Prüfungen und Behaltensprüfung durch den Controller."""

import asyncio
import json
import time
import uuid

import pytest

import lifespace
from controller import entwicklung as ew
from controller import erziehung as ez
from controller import schule as sch
from controller.store import SHARED, Store
from lifespace import kognition as kg
from lifespace.client import LifespaceError

PRIMZAHLEN = "2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71"


def test_exakt_richtig():
    assert sch.exakt_richtig(PRIMZAHLEN, f"Die ersten 20 Primzahlen: {PRIMZAHLEN}.")
    assert sch.exakt_richtig("17", "Die 7. Primzahl ist 17.")
    assert not sch.exakt_richtig("17", "Die 7. Primzahl ist 19.")
    assert not sch.exakt_richtig("2, 3, 5, 7", "3, 2, 5, 7")                 # Reihenfolge zählt
    assert not sch.exakt_richtig(PRIMZAHLEN, "2, 3, 5, 7, 11, 13")         # unvollständig
    assert sch.exakt_richtig("3,5", "etwa 3.5")
    assert sch.exakt_richtig("Newton", "Das war Isaac Newton.")
    assert not sch.exakt_richtig("Newton", "Das war Galilei.")


def test_fragen_aus():
    text = json.dumps({"fragen": [{"frage": "Was ist die 3. Primzahl?", "erwartet": 5, "pruefung": "exakt"},
                                  {"frage": "Warum?", "erwartet": "", "pruefung": "inhalt"},
                                  {"frage": "Erkläre Trägheit.", "erwartet": "Körper behalten ihre Bewegung bei"}]})
    f = sch.fragen_aus(text)
    assert f == [{"frage": "Was ist die 3. Primzahl?", "erwartet": "5", "art": "exakt"},
                 {"frage": "Erkläre Trägheit.", "erwartet": "Körper behalten ihre Bewegung bei", "art": "inhalt"}]
    assert sch.fragen_aus("kein JSON") == []


class FakeLLM:
    def __init__(self):
        self.antworten, self.prompts = [], []
        self.cfg = type("C", (), {"aktiv": True})()

    async def chat(self, messages, max_tokens=None, **_):
        self.prompts.append(messages[-1]["content"])
        return {"content": self.antworten.pop(0) if self.antworten else "", "stop_reason": "end_turn"}


FRAGEN = json.dumps({"fragen": [
    {"frage": "Nenne die ersten 20 Primzahlen.", "erwartet": PRIMZAHLEN, "pruefung": "exakt"},
    {"frage": "Welche ist die 7. Primzahl?", "erwartet": "17", "pruefung": "exakt"},
    {"frage": "Warum ist 1 keine Primzahl?", "erwartet": "Primzahlen haben genau zwei Teiler", "pruefung": "inhalt"}]})
ANTWORTEN = {"ersten 20": f"Das sind {PRIMZAHLEN}.", "7. Primzahl": "Die 7. ist 17.",
             "1 keine": "Weil eine Primzahl genau zwei verschiedene Teiler hat, 1 aber nur einen."}


def schule(tmp_path, geist=True, **kw):
    store = Store(tmp_path / f"{uuid.uuid4().hex}.sqlite")
    llm, gesendet = FakeLLM(), []

    async def publish(topic, daten):
        gesendet.append((topic, daten))
        if topic == "dialog.eingabe" and geist:
            frage = daten["text"].split("\n")[1] if "pruefung" in daten else ""     # nur die Frage, nicht der Auftrag
            text = next((a for k, a in ANTWORTEN.items() if k in frage), "Danke, gemerkt.")
            s.antwort_empfangen({"topic": "dialog.antwort", "data": {"an": "schule", "text": text}})

    opt = {"mensch_da": lambda: False, "ist_pausiert": lambda: False, **kw}
    s = sch.Schule(store, publish, llm, **opt)
    return s, store, llm, gesendet


def test_auftrag_lernziel_pruefung_und_behalten(tmp_path):
    s, store, llm, gesendet = schule(tmp_path)
    a = asyncio.run(s.anlegen("aufgabe", "Lerne die ersten 20 Primzahlen auswendig", "alle in der richtigen Reihenfolge"))
    # Lernziel für den Geist, Quelle schule (zählt nicht als Auftrag für „Fürsorge“)
    ziel = store.mem_get(SHARED, a["ziele"][0])
    assert ziel["quelle"] == "schule" and "Primzahlen" in ziel["text"] and ziel["schule"] == a["id"]
    assert ("ziel.neu", {"key": a["ziele"][0], "text": ziel["text"], "kategorie": "lernen"}) in gesendet
    assert a["naechste_pruefung"] > time.time() and a["status"] == "lernt"

    llm.antworten = [FRAGEN, json.dumps({"urteile": [{"nr": 3, "richtig": True, "grund": "trifft es"}]})]
    p = asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=2))
    assert p["richtig"] == 3 and p["bestanden"] and p["art"] == "erst"
    fragen = [d for t, d in gesendet if t == "dialog.eingabe" and "pruefung" in d]
    assert len(fragen) == 3 and all(d["von"] == "schule" for d in fragen)
    assert "ohne nachzuschlagen" in fragen[0]["text"] and PRIMZAHLEN not in fragen[0]["text"]   # nichts verraten
    rueck = [d for t, d in gesendet if t == "dialog.eingabe" and "pruefung_ergebnis" in d]
    assert rueck and "3 von 3 richtig" in rueck[0]["text"]
    a = s._get(a["id"])
    assert a["status"] == "bestanden" and a["naechste_art"] == "wiederholung"
    assert a["naechste_pruefung"] > time.time() + 6 * 86400
    assert {z["frage"] for z in store.schule_pruefungen(a["id"])} >= {"Welche ist die 7. Primzahl?"}

    # Wiederholung: neue Fragen (der Prüfer bekommt die alten zum Vermeiden), eine falsch → 2/3 < 80 % → vergessen
    llm.antworten = [json.dumps({"fragen": [
        {"frage": "Welche ist die 10. Primzahl?", "erwartet": "29", "pruefung": "exakt"},
        {"frage": "Welche ist die 7. Primzahl?", "erwartet": "17", "pruefung": "exakt"},
        {"frage": "Nenne die ersten 20 Primzahlen.", "erwartet": PRIMZAHLEN, "pruefung": "exakt"}]})]
    p = asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=2))
    assert "Welche ist die 7. Primzahl?" in llm.prompts[2]
    assert p["art"] == "wiederholung" and p["richtig"] == 2 and not p["bestanden"]
    a = s._get(a["id"])
    assert a["status"] == "vergessen" and a["naechste_art"] == "erst" and not sch.behalten(a)
    assert "richtig wäre: 29" in [d for t, d in gesendet if "pruefung_ergebnis" in d][-1]["text"]

    # erneut gelernt, bestanden und eine Woche später behalten
    for _ in range(2):
        llm.antworten = [FRAGEN, json.dumps({"urteile": [{"nr": 3, "richtig": True, "grund": "ok"}]})]
        asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=2))
    a = s._get(a["id"])
    assert a["status"] == "behalten" and sch.behalten(a) and a["naechste_pruefung"] is None


def test_schwerpunkt_steigt_im_niveau(tmp_path):
    s, store, llm, gesendet = schule(tmp_path)
    a = asyncio.run(s.anlegen("schwerpunkt", "Konzentriere dich auf ein Physikverständnis"))
    assert "Niveau 1" in store.mem_get(SHARED, a["ziele"][0])["text"]
    for _ in range(2):
        llm.antworten = [FRAGEN, json.dumps({"urteile": [{"nr": 3, "richtig": True}]})]
        asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=2))
    a = s._get(a["id"])
    assert a["behalten_niveau"] == 1 and a["niveau"] == 2 and a["naechste_art"] == "erst" and len(a["ziele"]) == 2
    assert "Niveau 2" in store.mem_get(SHARED, a["ziele"][1])["text"]
    assert "Niveau 1 von 5" in llm.prompts[0] and "Verständnisaufgaben" in llm.prompts[0]


def test_pruefung_zaehlt_nicht_bei_ausfall(tmp_path):
    s, _, llm, _ = schule(tmp_path)
    a = asyncio.run(s.anlegen("aufgabe", "Lerne die Hauptstädte Europas"))
    llm.antworten = ["kein JSON"]                                         # Prüfer unbrauchbar
    with pytest.raises(sch.SchulFehler):
        asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=1))
    llm.antworten = [FRAGEN, "{}"]                                        # Bewertung unbrauchbar
    with pytest.raises(sch.SchulFehler):
        asyncio.run(s.pruefen(a["id"], von_hand=True, warten_s=1))
    assert s._get(a["id"])["pruefungen"] == [] and s.laeuft is None
    s2, _, llm2, _ = schule(tmp_path, geist=False)                        # Geist antwortet nicht
    a2 = asyncio.run(s2.anlegen("aufgabe", "Lerne die Hauptstädte Europas"))
    llm2.antworten = [FRAGEN]
    with pytest.raises(sch.SchulFehler, match="nicht geantwortet"):
        asyncio.run(s2.pruefen(a2["id"], von_hand=True, warten_s=0.2))
    assert s2._get(a2["id"])["pruefungen"] == []


def test_grenzen_aendern_archivieren(tmp_path):
    da, belegt = [False], [False]
    s, store, _, _ = schule(tmp_path, mensch_da=lambda: da[0], belegt=lambda: belegt[0])
    mittag = time.mktime(time.strptime("2026-12-17 12:00", "%Y-%m-%d %H:%M"))
    assert s.grund_gegen_pruefung(mittag) is None
    da[0] = True
    assert "Vorrang" in s.grund_gegen_pruefung(mittag) and s.grund_gegen_pruefung(mittag, von_hand=True) is None
    belegt[0] = True
    assert "Erzieher" in s.grund_gegen_pruefung(mittag, von_hand=True)
    da[0] = belegt[0] = False
    assert s.grund_gegen_pruefung(time.mktime(time.strptime("2026-12-17 23:30", "%Y-%m-%d %H:%M"))) == "Nachtruhe"
    with pytest.raises(sch.SchulFehler):
        asyncio.run(s.anlegen("hausaufgabe", "Lerne etwas"))
    with pytest.raises(sch.SchulFehler):
        asyncio.run(s.anlegen("aufgabe", "x"))
    a = asyncio.run(s.anlegen("aufgabe", "Lerne die Hauptstädte Europas"))
    a = asyncio.run(s.aendern(a["id"], aktiv=False))
    assert not a["aktiv"] and not sch.faellig({**a, "naechste_pruefung": 0}, time.time())
    a = asyncio.run(s.aendern(a["id"], text="Lerne die Hauptstädte Afrikas", aktiv=True))
    assert a["status"] == "lernt" and len(a["ziele"]) == 2
    assert s.entfernen(a["id"]) and s._get(a["id"]) is None
    assert store.mem_get(SHARED, "archiv:schule:" + a["id"])["text"] == "Lerne die Hauptstädte Afrikas"


def test_stufe_grundschule():
    stufe = next(s for s in ew.STUFEN if s.kennung == "grundschule")
    assert stufe.mensch and ew.STUFEN[ew.STUFEN.index(stufe) + 1].kennung == "oberstufe"
    def bewertung(schule):
        return next(s for s in ew.bewerten({"schule": schule}) if s["kennung"] == "grundschule")
    assert "vergib welche" in bewertung([])["stand"]
    zwei = [{"behalten_niveau": 1}, {"behalten_niveau": 2}, {"behalten_niveau": 0}, "kaputt"]
    assert not bewertung(zwei)["bestanden"] and bewertung(zwei)["wert"] == 2
    assert bewertung(zwei + [{"behalten_niveau": 1}])["bestanden"]


def test_erzieher_unterrichtet_lernauftraege(tmp_path):
    entw = {"stufen": [{"kennung": "bezug", "name": "Bezug", "bestanden": False},
                       {"kennung": "grundschule", "name": "Lernen und behalten", "bestanden": True}]}
    jetzt = time.time()
    assert ez.stufe_waehlen(entw, [], jetzt)["kennung"] == "bezug"
    sitz = [{"stufe": "bezug", "start": jetzt - 60}]
    assert ez.stufe_waehlen(entw, sitz, jetzt, lernauftraege=True)["kennung"] == "grundschule"
    store = Store(tmp_path / "e.sqlite")
    auftraege = [{"id": "a1", "art": "schwerpunkt", "text": "Physikverständnis", "niveau": 2, "status": "lernt",
                  "erstellt": 1}, {"id": "a2", "art": "aufgabe", "text": "Primzahlen", "status": "lernt", "erstellt": 2}]
    e = ez.Erziehung(store, None, None, aktiv=lambda: True, sitzungen_pro_tag=lambda: 2, wechsel=lambda: 3,
                     mensch_da=lambda: False, ist_pausiert=lambda: False, lernauftraege=lambda: auftraege)
    store.mem_set(SHARED, ez.SCHLUESSEL, {"sitzungen": [{"auftrag": "a1", "start": 1}]})
    a = e.auftrag_waehlen()
    assert a["id"] == "a2"                                                 # seltener unterrichtet
    lage, _ = e.kontext({"kennung": "grundschule", "name": "Lernen", "ziel": "z", "kriterium": "k", "stand": "s"},
                        auftraege[0])
    assert "Physikverständnis" in lage and "Niveau 2 von 5" in lage and "Prüfungsfragen nicht" in lage


def test_geist_prueft_ohne_nachschlagen():
    from test_sinne import lade
    g = lade("geist_schule_test", "examples/geist/main.py")
    wz, akt = g.lern_werkzeuge("schule", {"pruefung": {"auftrag": "a", "nr": 1}})
    assert akt == {"erinnern"} and "- suchen:" not in wz and "- lesen:" not in wz
    wz, akt = g.lern_werkzeuge("erzieher", {})
    assert "merken" in akt and "suchen" in akt
    assert g.lern_werkzeuge("mensch", {}) == (None, None)


@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    monkeypatch.setattr(lifespace.events, "_registered_on", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_controller_schule(ext):
    c = ext.controller
    marke = uuid.uuid4().hex[:8]
    a = ext.run(c._a_schule_setzen(None, {"art": "aufgabe", "text": f"Lerne das Wort {marke}"}))
    # Skripte lesen Lernaufträge, schreiben sie aber nicht
    assert any(x["id"] == a["id"] for x in kg.lernauftraege())
    with pytest.raises(LifespaceError):
        lifespace.memory.set("schule:" + a["id"], {"text": "gefälscht"}, geteilt=True)
    with pytest.raises(LifespaceError):
        lifespace.memory.delete("schule:" + a["id"], geteilt=True)
    # Prüfungsfragen und Antworten stehen nicht im Dialog
    ext.run(c.events.publish("dialog.eingabe", {"von": "schule", "text": f"Frage {marke}", "pruefung": {}}, von="controller"))
    assert not any(marke in str(e.get("data", {}).get("text")) for e in c.store.dialog(c.store.DIALOG_MAX))
    liste = ext.run(c._a_schule_liste(None, {}))
    assert any(x["id"] == a["id"] and x["fragen"] == [] for x in liste["auftraege"]) and "warum_nicht" in liste["status"]
    assert ext.run(c._a_schule_entfernen(None, {"id": a["id"]})) == {"ok": True}
    assert not any(x["id"] == a["id"] for x in kg.lernauftraege())
