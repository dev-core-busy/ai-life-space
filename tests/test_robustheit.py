"""Robustheit aus dem Code-Review: JSON aus LLM-Antworten, atomare Zähler, Zeitüberschreitung im Client,
Schutz vor Ereignisketten und Messwerte aus beschreibbarem Gedächtnis."""

import asyncio
import json
import time

import pytest

import lifespace
from lifespace.client import Client, LifespaceTimeout
from controller.store import SHARED
from lifespace.kognition import json_aus


# --------------------------------------------------------------------------- json_aus (ohne Controller)
def test_json_aus_liste_von_objekten():
    text = 'Ich denke nach … {"egal": 1}\n```json\n[{"a": 1}, {"b": 2}]\n```'
    assert json_aus(text) == [{"a": 1}, {"b": 2}]


def test_json_aus_gerades_schlusszeichen():
    """„Fehler!" mit geradem Schlusszeichen beendete die Zeichenkette – ganze Antworten gingen verloren."""
    assert json_aus('{"aktion":"merken","eingabe":"Vor dem Urteil „Fehler!" jeden Schritt [1, 2] prüfen"}') == {
        "aktion": "merken", "eingabe": "Vor dem Urteil „Fehler!“ jeden Schritt [1, 2] prüfen"}
    assert json_aus('{"antwort": "Wortlaut „ungültiger Name", dann „weg"", "beenden": false}') == {
        "antwort": "Wortlaut „ungültiger Name“, dann „weg“", "beenden": False}
    assert json_aus('{"a": "er sagte „Hallo", "b": "und „Tschüss" dann"}') == {"a": "er sagte „Hallo", "b": "und „Tschüss“ dann"}
    assert json_aus('{"a": "Zeile 1\nZeile 2"}') == {"a": "Zeile 1\nZeile 2"}
    assert json_aus('{"a": "sauber „zitiert“"}') == {"a": "sauber „zitiert“"}


def test_lesbar_macht_aus_objekten_text():
    from lifespace.kognition import lesbar
    assert lesbar({"typ": "bewusstsein_frage", "fragen": ["Wie geht es?", "Was nun?"]}) == "1. Wie geht es?\n2. Was nun?"
    assert lesbar({"typ": "frage", "thema": "Go", "fragen": ["A?", "B?"]}) == "Thema: Go\nFragen:\n1. A?\n2. B?"
    assert lesbar({"text": " Hallo "}) == "Hallo" and lesbar({"typ": "gruss"}) == "gruss" and lesbar(["eins"]) == "eins"
    assert lesbar({"geprueft": True, "gewissheit": 0.5}) == '{"geprueft": true, "gewissheit": 0.5}'   # Daten bleiben Daten
    assert lesbar('{"a": "b"}') == '{"a": "b"}' and lesbar(None) == "" and lesbar({}) == "" and lesbar(5) == "5"


def test_json_aus_letztes_und_kaputtes():
    assert json_aus('erst {"x": 1} dann {"x": 2}') == {"x": 2}
    assert json_aus('{"aussen": {"innen": [1, 2]}}') == {"aussen": {"innen": [1, 2]}}
    assert json_aus("kein json { hier", standard="leer") == "leer"
    assert json_aus("", standard=None) is None


# --------------------------------------------------------------------------- mit Controller
@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_memory_erhoehen_mit_obergrenze(ext):
    assert lifespace.memory.erhoehen("zaehler") == 1
    assert lifespace.memory.erhoehen("zaehler", 2) == 3
    assert lifespace.memory.erhoehen("zaehler", 1, maximum=4) == 4
    assert lifespace.memory.erhoehen("zaehler", 1, maximum=4) is None      # Grenze erreicht → nichts gebucht
    assert lifespace.memory.get("zaehler") == 4
    assert lifespace.memory.erhoehen("zaehler", geteilt=True) == 1          # eigener Namensraum


def test_client_zeitueberschreitung_raeumt_auf(ext):
    async def langsam(ctx, params):
        await asyncio.sleep(2)
        return "spät"
    ext.controller.ipc.methods["test.langsam"] = langsam
    c = Client(str(ext.cfg.ipc_socket))
    try:
        with pytest.raises(LifespaceTimeout):
            c.call("test.langsam", timeout=0.2)
        assert not c._pending                        # abgelaufener Aufruf hängt nicht mehr herum
        assert c.call("memory.get", {"key": "x", "default": 5}) == 5   # Verbindung bleibt benutzbar
        time.sleep(2.2)                              # späte Antwort wird verworfen, nicht falsch zugeordnet
        assert c.call("memory.get", {"key": "y", "default": 6}) == 6
    finally:
        c.close()


def test_messwerte_ignorieren_unsinn(ext):
    st = ext.controller.store
    st.mem_set(SHARED, "selbst:aufmerksamkeit", {"verlauf": [["liste"], {"d": 1}, "frage", "frage"],
                                                  "trefferquote": "hoch"})
    st.mem_set(SHARED, "selbst:antrieb", {"stimmung": "gut", "bedarf": {"neugier": 0.5, "x": True}})
    st.mem_set(SHARED, "metrik:workspace", ["kein", "objekt"])
    st.mem_set(SHARED, "ziel:kaputt", "nur text")
    w = ext.controller.messwerte()
    assert w["aufmerksamkeit_grundrate"] == 1.0 and w["aufmerksamkeit_treffer"] is None
    assert w["stimmung_valenz"] is None and w["rekurrenz_quote"] is None
    assert w["bedarf_neugier"] == 0.5 and w["bedarf_x"] is None
    json.dumps(w)


def test_ereignis_startet_skript_nicht_ueber_sich_selbst(ext):
    """Ein Skript mit Auslöser ``skript.*`` darf durch die Meldung über sein eigenes Ende nicht neu starten."""
    ctl = ext.controller
    gestartet = []

    async def start(name, env=None):
        gestartet.append(name)
    ctl.sandbox.discover = lambda: ["waechter"]
    ctl.sandbox.manifest = lambda name: type("M", (), {"ausloeser": ["skript.*"]})()
    ctl.sandbox.start = start
    ext.run(ctl._on_event({"topic": "skript.beendet", "data": {"name": "waechter"}}))
    assert gestartet == []
    ext.run(ctl._on_event({"topic": "skript.beendet", "data": {"name": "anderes"}}))
    assert gestartet == ["waechter"]


def test_ereignisstarts_begrenzt(ext, monkeypatch):
    ctl = ext.controller
    gestartet = []

    async def start(name, env=None):
        gestartet.append(name)
    monkeypatch.setattr(type(ctl), "EREIGNISSTARTS_MAX", 3)
    ctl.sandbox.discover = lambda: ["reagiert"]
    ctl.sandbox.manifest = lambda name: type("M", (), {"ausloeser": ["tuer.*"]})()
    ctl.sandbox.start = start
    for _ in range(6):
        ext.run(ctl._on_event({"topic": "tuer.offen", "data": {}}))
    assert gestartet == ["reagiert"] * 3


def test_geist_ziele_filter(ext):
    """Zielfilter der Oberfläche: gefiltert wird VOR dem Kürzen auf 20 – sonst fehlen ältere erreichte Ziele."""
    st, ctl = ext.controller.store, ext.controller
    marke, jetzt = f"filtertest-{time.time_ns()}", time.time()
    schluessel = []
    for i in range(25):                          # neuere offene/gescheiterte und ältere erreichte Ziele
        for status, basis in (("erreicht", 1e6), ("gescheitert" if i % 2 else "offen", 2e6)):
            k = f"ziel:{marke}-{status}-{i}"
            st.mem_set(SHARED, k, {"text": marke, "status": status, "erstellt": jetzt + basis + i})
            schluessel.append(k)
    st.mem_set(SHARED, f"ziel:{marke}-kaputt", {"text": marke, "status": "erreicht", "erstellt": "gestern"})
    schluessel.append(f"ziel:{marke}-kaputt")
    try:
        alle = ext.run(ctl._a_geist(None, {}))["ziele"]
        assert len(alle) == 20 and all(z["status"] != "erreicht" for z in alle)
        erreicht = ext.run(ctl._a_geist(None, {"ziele_filter": "erreicht"}))["ziele"]
        assert len(erreicht) == 20 and all(z["status"] == "erreicht" and z["text"] == marke for z in erreicht)
        nicht = ext.run(ctl._a_geist(None, {"ziele_filter": "nicht_erreicht"}))["ziele"]
        assert len(nicht) == 20 and all(z["status"] in ("offen", "gescheitert") for z in nicht)
        assert ext.run(ctl._a_geist(None, {"ziele_filter": "unsinn"}))["ziele"] == alle
    finally:
        for k in schluessel:
            st.mem_delete(SHARED, k)



def test_geist_suche_herkunft_und_archiv(ext):
    """Suche der Geist-Seite: wirkt vor dem Kürzen, durchsucht Auftrag und Gesprächszusammenhang eines Ziels,
    „nur von mir“ zeigt Ziele des Menschen, archivierte nur auf Wunsch. Fremdbeschreibbare Felder stören nicht."""
    st, ctl = ext.controller.store, ext.controller
    marke, jetzt = f"suchtest{time.time_ns()}", time.time()
    eintraege = {
        f"ziel:{marke}-alt": {"text": "Lösung entwickeln für die Bitte von mensch: ja, mach das", "status": "gescheitert",
                              "quelle": "mensch", "erstellt": jetzt - 9e6, "kontext": f"mensch: Lerne {marke} spielen"},
        f"archiv:ziel:{marke}-arch": {"text": f"{marke} im Archiv", "status": "gescheitert", "quelle": "neugier",
                                      "erstellt": jetzt},
        f"einsicht:{marke}": {"text": f"Einsicht über {marke}", "stimmen": "viele"},
        f"ziel:{marke}-protokoll": {"text": "anderes", "status": "offen", "quelle": "neugier", "erstellt": jetzt,
                                    "protokoll": [marke]},
    }
    for i in range(25):                          # viele neuere Ziele: das gesuchte steht weit hinten
        eintraege[f"ziel:{marke}-neu{i}"] = {"text": "neueres Ziel", "status": "erreicht", "quelle": "admin" if i == 0 else "strom",
                                             "erstellt": jetzt + i}
    for k, v in eintraege.items():
        st.mem_set(SHARED, k, v)
    try:
        g = ext.run(ctl._a_geist(None, {"suche": marke.upper()}))
        assert [z["key"] for z in g["ziele"]] == [f"ziel:{marke}-alt"]      # nicht im Protokoll, nicht im Archiv
        assert [e["key"] for e in g["einsichten"]] == [f"einsicht:{marke}"] and g["suche"] == marke
        mit_archiv = ext.run(ctl._a_geist(None, {"suche": marke, "ziele_archiv": True}))["ziele"]
        assert {z["key"]: z.get("archiviert", False) for z in mit_archiv} == {
            f"ziel:{marke}-alt": False, f"archiv:ziel:{marke}-arch": True}
        mensch = [z["key"] for z in ext.run(ctl._a_geist(None, {"ziele_quelle": "mensch"}))["ziele"]]
        assert f"ziel:{marke}-neu0" in mensch and f"ziel:{marke}-alt" in mensch
        assert not any(k.startswith(f"ziel:{marke}-neu") and k != f"ziel:{marke}-neu0" for k in mensch)
        assert ext.run(ctl._a_geist(None, {"suche": f"{marke}-gibtsnicht"}))["ziele"] == []
        st.mem_set(SHARED, "selbst:gedankenstrom", ["kaputt", {"gedanke": f"Gedanke zu {marke}"}])
        g = ext.run(ctl._a_geist(None, {"suche": marke}))
        assert g["gedankenstrom"] == [{"gedanke": f"Gedanke zu {marke}"}]
        assert len(ext.run(ctl._a_geist(None, {}))["gedankenstrom"]) == 1      # Nicht-Objekte fallen weg
    finally:
        for k in eintraege:
            st.mem_delete(SHARED, k)
        st.mem_delete(SHARED, "selbst:gedankenstrom")

def test_sprache_ohne_weckwort_oder_von_einem_skript_entscheidet_keine_freigabe(ext, monkeypatch):
    """Radio im Hintergrund sagt auch mal „Ja.“, und ein Skript darf kein Transkript nachmachen."""
    ctl = ext.controller
    gehoert = []

    async def antwort(text, quelle):
        gehoert.append(text)
    monkeypatch.setattr(ctl.approvals, "antwort_aus_text", antwort)
    monkeypatch.setattr(ctl.sandbox, "discover", lambda: [])
    monkeypatch.setattr(ctl.cfg.hardware.mikrofon, "weckwort", "Kyma")

    def ev(text, von="controller", **d):
        return {"topic": "mikrofon.transkript", "von": von, "ts": time.time(), "data": {"text": text, **d}}
    ext.run(ctl._on_event(ev("Ja.", angesprochen=False, weckwort_noetig=True)))                 # Radio
    ext.run(ctl._on_event(ev("Kyma, ja", "skript", angesprochen=True, weckwort_noetig=True)))   # nachgemacht
    ext.run(ctl._on_event(ev("ja", "skript")))
    assert gehoert == []
    ext.run(ctl._on_event(ev("Kyma, ja", angesprochen=True, weckwort_noetig=True)))
    ext.run(ctl._on_event(ev("nein", angesprochen=False, weckwort_noetig=False)))               # kein Weckwort eingestellt
    assert gehoert == ["ja", "nein"]


def test_skript_darf_nicht_wie_controller_oder_mensch_heissen():
    from controller.manifest import NAME_RE
    assert not any(NAME_RE.match(n) for n in ("controller", "admin", "Controller", "ADMIN"))
    assert all(NAME_RE.match(n) for n in ("controller2", "admin_hilfe", "geist"))


def test_weckwort_pruefen_mit_formularwerten(ext, monkeypatch):
    ctl = ext.controller
    monkeypatch.setattr(ctl.cfg.hardware.mikrofon, "weckwort", "Kyma")
    r = ext.run(ctl._a_weckwort_pruefen(None, {"text": "Das Klima ist warm."}))       # gespeicherte Werte: 100 %
    assert r == {"aehnlichkeit": 0.8, "gehoert": "Klima", "weckwort": "Kyma", "schwelle": 1.0, "eingestellt": True,
                 "erkannt": False}
    r = ext.run(ctl._a_weckwort_pruefen(None, {"text": "Das Klima ist warm.", "aehnlichkeit": 0.8}))
    assert r["erkannt"] and r["schwelle"] == 0.8
    r = ext.run(ctl._a_weckwort_pruefen(None, {"text": "Hallo Jarvis", "weckwort": "jarwis", "aehnlichkeit": 0.1}))
    assert r["erkannt"] and r["schwelle"] == 0.5                                     # Formularwert, Untergrenze 50 %
    assert not ext.run(ctl._a_weckwort_pruefen(None, {"text": "Hallo", "weckwort": ""}))["eingestellt"]
    with pytest.raises(Exception, match="Zahl"):
        ext.run(ctl._a_weckwort_pruefen(None, {"text": "x", "aehnlichkeit": "viel"}))
