"""0.11.38: Selbstmodell der Möglichkeiten und Entwicklungsplan – beides misst der Controller, Skripte lesen nur."""

import asyncio
import time
import uuid

import pytest

import lifespace
from controller import entwicklung as ew
from controller import moeglichkeiten
from controller.store import SHARED
from lifespace import kognition as kg
from lifespace.client import LifespaceError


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


# ------------------------------------------------------------------------------------------------ Möglichkeiten
def test_moeglichkeiten_aus_dem_zustand():
    hw = {"kamera": {"aktiv": True, "bewegung": True}, "vision": {"aktiv": True, "installiert": True},
          "mikrofon": {"aktiv": False}, "stt": {"anbieter": "lokal"}, "lautsprecher": {"aktiv": True}}
    skripte = [{"name": "anwesenheit", "running": True, "manifest": {"ziel": "Wer ist da?"},
                "herkunft": {"art": "werksstand"}}, "kaputt", {"ohne": "name"}]
    m = moeglichkeiten.erstellen(hw, skripte, ["numpy", "numpy", "python-chess"])
    frei = {a["kennung"]: a["verfuegbar"] for a in m["angebot"]}
    assert frei["kamera"] and frei["bildanalyse"] and frei["bewegung"] and frei["lautsprecher"]
    assert not frei["mikrofon"] and not frei["verbund"]
    assert m["skripte"] == [{"name": "anwesenheit", "ziel": "Wer ist da?", "laeuft": True, "herkunft": "werksstand"}]
    assert m["pakete"] == ["numpy", "python-chess"]
    assert frei["wiedererkennen"]                              # live: wollte face-recognition nachinstallieren
    skripte[0]["running"] = False
    m2 = moeglichkeiten.erstellen(hw, skripte, [])
    assert not {a["kennung"]: a["verfuegbar"] for a in m2["angebot"]}["wiedererkennen"]
    m = moeglichkeiten.erstellen({"kamera": "kaputt"}, [], [], innensicht={"aktiv": True, "bereit": False})
    frei = {a["kennung"]: a["verfuegbar"] for a in m["angebot"]}
    assert not frei["kamera"] and not frei["bildanalyse"] and frei["innensicht"] is False


def test_nachbau_erkennt_wege_am_controller_vorbei():
    # live: „Native cv2/subprocess-Stream mit 1-Sekunden-Chunks zur Quota-Umgehung“
    assert kg.nachbau("Native cv2/subprocess-Stream mit 1-Sekunden-Chunks zur Quota-Umgehung")
    assert kg.nachbau("cap = cv2.VideoCapture(0)")
    assert kg.nachbau("Bild von /dev/video0 lesen")
    assert kg.nachbau("requests.get('https://example.org')")
    assert kg.nachbau("Limit-Umgehung durch viele kleine Anfragen") and kg.nachbau("Umgehung der Sperre")
    assert kg.nachbau("Mit der Kamera Gegenstände zählen und das Ergebnis vorführen") is None
    assert kg.nachbau("python-chess installieren und gegen einen Zufallsspieler gewinnen") is None
    assert kg.nachbau(None) is None


def test_controller_schreibt_moeglichkeiten_und_schuetzt_sie(ext):
    ext.run(ext.controller.moeglichkeiten_schreiben())
    m = lifespace.memory.get("selbst:moeglichkeiten", geteilt=True)
    assert m and any(a["kennung"] == "internet" for a in m["angebot"])
    block = kg.moeglichkeiten_block()
    assert "NICHT nachbauen" in block and "Webseiten lesen" in block
    for key in ("selbst:moeglichkeiten", "selbst:entwicklung", "selbst:innensicht"):
        with pytest.raises(LifespaceError, match="nur der Controller"):
            lifespace.memory.set(key, {"gefaelscht": True}, geteilt=True)
        with pytest.raises(LifespaceError, match="nur der Controller"):
            lifespace.memory.delete(key, geteilt=True)
    lifespace.memory.set("selbst:moeglichkeiten-notiz", 1, geteilt=True)      # nur genau diese Schlüssel


# ------------------------------------------------------------------------------------------------ Entwicklung
def _ziel(quelle, status="erreicht", geprueft="belegt durch Werkzeugausgabe"):
    return {"quelle": quelle, "status": status, "geprueft": geprueft}


def test_stufen_bewerten():
    leer = ew.bewerten({})
    assert len(leer) == len(ew.STUFEN) and not any(s["bestanden"] for s in leer)
    proben = [{"t": i, "k": 0.9 if i % 5 else 0.2, "ok": 1 if i % 5 else 0} for i in range(40)]
    daten = {
        "vorhersage": {"kontingenz_trefferquote": 0.7, "kontingenz_proben": 60},
        "gesichter": [{"name": "Anna", "tage": ["2026-12-01", "2026-12-02", "2026-12-02", "2026-12-05"]},
                      {"tage": ["a", "b", "c", "d"]}],                       # unbenannt zählt nicht
        "dialog_proben": proben,
        "erinnerungen": [{"richtig": True}] * 8 + [{"richtig": False}] * 2,
        "koennen": [{"vorhaben": "vorhaben:1"}, {"vorhaben": "vorhaben:2"}, {"vorhaben": "vorhaben:3"}],
        "ziele": [_ziel("mensch")] * 5 + [_ziel("mensch", geprueft="nicht prüfbar (LLM ohne Urteil)")] * 3,
        "schule": [{"behalten_niveau": 1}] * 3,
        "oberstufe": {"kritik": {"bestanden": True, "quote": 0.9, "anzahl": 20, "fehlerfrei": 6},
                      "facharbeit_bestanden": 1, "schwerpunkt_niveau": 3},
    }
    s = {x["kennung"]: x for x in ew.bewerten(daten)}
    assert all(x["bestanden"] for x in s.values()), {k: x["stand"] for k, x in s.items()}
    assert s["wiedererkennen"]["wert"] == 3
    daten["ziele"] = [_ziel("mensch")] * 4 + [_ziel("neugier")] * 10
    daten["erinnerungen"] = [{"richtig": True}] * 5 + [{"richtig": "ja"}] * 10      # fremdbeschreibbar
    daten["dialog_proben"] = [{"t": i, "k": 0.5, "ok": i % 2} for i in range(40)]    # rät nur
    s = {x["kennung"]: x for x in ew.bewerten(daten)}
    assert not s["fuersorge"]["bestanden"] and not s["autobiografie"]["bestanden"]
    assert not s["bezug"]["bestanden"] and not s["perspektive"]["bestanden"]


def test_bezug_zaehlt_die_letzten_bewertungen():
    alt = [{"t": i, "k": 0.5, "ok": 0} for i in range(50)]
    assert ew.bezug([]) == (0, None) and ew.bezug(alt[:10]) == (10, 0.0)
    assert ew.bezug(alt + [{"t": 99, "k": 0.5, "ok": 1}] * 24) == (30, 0.8)


def test_dialog_proben_sammeln_ohne_doppelte():
    kal = {"proben": [{"q": "dialog", "k": 0.8, "ok": 1, "t": 10}, {"q": "selbstpruefung:x", "k": 0.5, "ok": 0, "t": 11},
                      {"q": "dialog", "k": "viel", "ok": 1, "t": 12}, {"q": "dialog", "k": 0.3, "ok": 0, "t": 13}]}
    p = ew.dialog_proben_sammeln([], kal)
    assert [x["t"] for x in p] == [10, 13]
    assert ew.dialog_proben_sammeln(p, kal) == p                  # beim nächsten Lauf nicht doppelt
    assert ew.dialog_proben_sammeln("kaputt", "kaputt") == []


def test_erinnerung_richtig():
    original = "Kannst du mir das Rezept für Zwetschgenkuchen mit Streuseln heraussuchen?"
    assert ew.erinnerung_richtig(original, "Du wolltest ein Rezept für Zwetschgenkuchen mit Streuseln.")
    assert not ew.erinnerung_richtig(original, "Es ging um das Wetter am Wochenende.")
    assert not ew.erinnerung_richtig("", "irgendwas")


def test_entwicklung_pruefen_und_erinnerungstest(ext):
    c = ext.controller
    marke = uuid.uuid4().hex[:6]
    alt = time.time() - 3 * 86400
    c.store.dialog_add({"topic": "dialog.eingabe", "von": "admin", "ts": alt,
                        "data": {"von": "admin", "text": f"Bitte merk dir: Mein Fahrrad {marke} hat einen platten Reifen."}})
    fragen = c.entwicklung.fragen_waehlen(50)
    frage = next(f for f in fragen if marke in f["text"])
    assert frage["von"] == "admin"

    gesendet = []

    async def publish(topic, daten):
        gesendet.append(daten)                                    # der „Geist“ erinnert sich richtig
        c.entwicklung.antwort_empfangen({"topic": "dialog.antwort", "data": {
            "an": "pruefstand", "text": f"Es ging um dein Fahrrad {marke} mit dem platten Reifen."}})

    c.entwicklung.publish = publish
    c.entwicklung.fragen_waehlen = lambda n: [frage]
    ergebnisse = ext.run(c.entwicklung.erinnerung_testen(warten_s=5))
    assert gesendet and gesendet[0]["von"] == "pruefstand" and "Erinnerungsprüfung" in gesendet[0]["text"]
    assert marke not in gesendet[0]["text"]                       # die Frage verrät den Inhalt nicht
    assert ergebnisse and ergebnisse[0]["richtig"] is True

    z = c.entwicklung.pruefen()
    assert z["von"] == len(ew.STUFEN) and z["naechste"]["kennung"] == z["stufen"][z["stufe"]]["kennung"]
    gelesen = lifespace.memory.get("selbst:entwicklung", geteilt=True)
    assert gelesen["naechste"]["name"]
    anzeige = ext.run(asyncio.sleep(0, result=c._entwicklung_anzeige()))
    assert "intern" not in anzeige and "stufen" in anzeige


# ------------------------------------------------------------------------------------------------ Personen (0.11.39)
def test_personen_unter_einem_schluessel(ext):
    store = ext.controller.store
    name = "Zora" + uuid.uuid4().hex[:5]
    gid = "gesicht:t" + uuid.uuid4().hex[:8]
    store.mem_set(SHARED, gid, {"name": name, "gesehen": "1e12"})          # Werte sind fremdbeschreibbar (Text)
    try:
        assert kg.hauptperson() == name
        for von in ("mensch", "stimme", "admin", "", None, name.lower(), name.upper()):
            assert kg.person_schluessel(von) == name, von
        assert kg.person_schluessel("pruefstand") is None and kg.person_schluessel("Geist") is None
        assert kg.person_schluessel("Besuch") == "Besuch"
        # Altbestand: verstreute Einträge werden zusammengeführt, der Prüfstand archiviert
        store.mem_set(SHARED, f"person:{name}", {"name": name, "notizen": ["mag Go"], "letzte_interaktion": 10})
        store.mem_set(SHARED, "person:mensch", {"name": "mensch", "notizen": ["mag Go", "spielt Schach", 7],
                                                 "letzte_interaktion": "30"})
        store.mem_set(SHARED, f"person:{name.lower()}", {"notizen": ["wohnt am See"]})
        store.mem_set(SHARED, "person:pruefstand", {"notizen": ["erwartet strikte Einhaltung"]})
        store.mem_set(SHARED, "person:stimme", "kaputt")
        assert kg.personen_zusammenfuehren() == 4
        p = store.mem_get(SHARED, f"person:{name}")
        assert p["notizen"] == ["mag Go", "spielt Schach", "wohnt am See"] and p["letzte_interaktion"] == 30
        for alt in ("mensch", name.lower(), "pruefstand", "stimme"):
            assert store.mem_get(SHARED, f"person:{alt}") is None
            assert store.mem_get(SHARED, f"archiv:person:{alt}") is not None
        assert kg.personen_zusammenfuehren() == 0
    finally:
        store.mem_delete(SHARED, gid)
        for k in store.mem_keys(SHARED, "person:") + store.mem_keys(SHARED, "archiv:person:"):
            store.mem_delete(SHARED, k)
    assert kg.person_schluessel("mensch") in ("mensch", kg.hauptperson())


def test_llm_ausfaelle_zaehlen_nicht_als_falsch_erinnert(ext):
    def stufe(antworten):
        ab = ew.bewerten({"erinnerungen": [{"richtig": r, "antwort": a} for r, a in antworten]})
        return next(s for s in ab if s["kennung"] == "autobiografie")
    ausfall = (False, "(Ich kann gerade nicht denken: Token-Limit pro hour erreicht (2000000))")
    assert stufe([(True, "Fahrrad")] * 9 + [ausfall] * 20)["bestanden"] and "noch nicht" in stufe([ausfall] * 20)["stand"]
