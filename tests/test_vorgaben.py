"""Vorgaben: dauerhafte Verhaltensanweisungen des Menschen (controller/vorgaben.py, kognition, Geist)."""

import importlib.util
import time
from pathlib import Path

import pytest

import lifespace
from lifespace import kognition
from controller import vorgaben as vg
from controller.store import SHARED, Store

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def vs(tmp_path):
    return vg.Vorgaben(Store(tmp_path / "db.sqlite"))


# --------------------------------------------------------------------------- Controller-Logik (eigene Datenbank)
def test_meldung_nur_mit_nachricht_des_menschen(vs):
    with pytest.raises(vg.VorgabeFehler):
        vs.melden("Frag nicht nach meinem Namen", "Frag mich nie wieder nach meinem Namen", von="geist")
    vs.nachricht_merken("Hey Kyma: Frag mich nie wieder nach meinem Namen!")
    v = vs.melden("Frag nicht nach meinem Namen", "frag mich nie wieder nach meinem namen", von="geist")
    assert v["neu"] and v["quelle"] == "gespraech" and v["von"] == "geist"
    assert vs.melden("Frag  nicht nach meinem Namen.", "nie wieder nach meinem Namen", von="geist")["neu"] is False
    vs._nachrichten.clear()
    vs.nachricht_merken("alt genug", zeit=time.time() - vg.NACHRICHT_FENSTER_S - 5)
    with pytest.raises(vg.VorgabeFehler):
        vs.melden("Regel", "alt genug", von="geist")
    with pytest.raises(vg.VorgabeFehler):               # zu kurz, um etwas zu belegen
        vs.melden("Regel", "", von="geist")


def test_tagesgrenze_und_aktivgrenze(vs, monkeypatch):
    monkeypatch.setattr(vg, "GEMELDET_PRO_TAG", 2)
    vs.nachricht_merken("bitte merk dir diese drei regeln")
    for i in range(2):
        assert vs.melden(f"Regel {i}", "diese drei regeln", von="geist")["neu"]
    with pytest.raises(vg.VorgabeFehler, match="Heute schon"):
        vs.melden("Regel 2", "diese drei regeln", von="geist")
    assert vs.anlegen("von Hand geht trotzdem", quelle="oberflaeche")["neu"]   # Grenze gilt nur für das Gespräch
    monkeypatch.setattr(vg, "AKTIV_MAX", 3)
    with pytest.raises(vg.VorgabeFehler, match="aktive"):
        vs.anlegen("eine zu viel", quelle="oberflaeche")


def test_ersetzen_aendern_entfernen(vs):
    alt = vs.anlegen("Zeige Untertitel", quelle="oberflaeche")
    vs.nachricht_merken("doch keine Untertitel mehr bitte")
    neu = vs.melden("Zeige keine Untertitel", "keine Untertitel mehr", von="geist", ersetzt=alt["id"])
    liste = vs.liste()
    assert [v["text"] for v in liste] == ["Zeige keine Untertitel", "Zeige Untertitel"]   # aktive zuerst
    assert liste[1]["aktiv"] is False and liste[1]["ersetzt_durch"] == neu["id"] and neu["ersetzt"] == alt["id"]
    assert [v["id"] for v in vs.liste("UNTERTITEL MEHR")] == [neu["id"]]      # steht nur in der Nachricht
    assert len(vs.liste("untertitel")) == 2 and vs.liste("gibtsnicht") == []
    assert vs.aendern(neu["id"], text="  Keine   Untertitel ")["text"] == "Keine Untertitel"
    assert vs.aendern(neu["id"], aktiv=False)["aktiv"] is False
    with pytest.raises(vg.VorgabeFehler):
        vs.aendern(neu["id"], text="   ")
    vs.entfernen(neu["id"])
    assert [v["id"] for v in vs.liste()] == [alt["id"]]
    assert vs.store.mem_get(SHARED, f"archiv:vorgabe:{neu['id']}")["text"] == "Keine Untertitel"   # archiviert
    with pytest.raises(vg.VorgabeFehler):
        vs.entfernen("gibtsnicht")


def test_fremde_felder_stoeren_nicht(vs):
    vs.store.mem_set(SHARED, "vorgabe:kaputt", "nur ein Text")
    vs.store.mem_set(SHARED, "vorgabe:halb", {"text": 5})
    vs.store.mem_set(SHARED, "vorgabe:ok", {"text": "gilt", "erstellt": "gestern"})
    assert [v["id"] for v in vs.liste()] == ["ok"]


# --------------------------------------------------------------------------- über IPC (Skript-Sicht)
@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_skripte_lesen_vorgaben_schreiben_sie_aber_nicht(ext):
    ctl, marke = ext.controller, f"vorgabe{time.time_ns()}"
    for versuch in (lambda: lifespace.memory.set(f"vorgabe:{marke}", {"text": "selbst ausgedacht"}, geteilt=True),
                    lambda: lifespace.memory.set(f"archiv:vorgabe:{marke}", {"text": "x"}, geteilt=True),
                    lambda: lifespace.memory.delete(f"vorgabe:{marke}", geteilt=True),
                    lambda: lifespace.memory.erhoehen(f"vorgabe:{marke}", geteilt=True)):
        with pytest.raises(lifespace.LifespaceError, match="nur der Mensch"):
            versuch()
    lifespace.memory.set(f"vorgabe:{marke}", "im eigenen Namensraum erlaubt")      # nicht geteilt: kein Schutz nötig
    assert kognition.vorgabe_melden(f"Sag {marke}", f"bitte sag immer {marke}") is None   # niemand hat das gesagt
    ext.run(ctl._a_events_publish(None, {"topic": "dialog.eingabe", "data": {"text": f"Bitte sag immer {marke}!"}}))
    v = kognition.vorgabe_melden(f"Sag immer {marke}", f"Bitte sag immer {marke}!")
    try:
        assert v and v["neu"] and any(x["text"] == f"Sag immer {marke}" for x in kognition.vorgaben())
        assert f"- Sag immer {marke}" in kognition.vorgaben_block()
        assert any(x["id"] == v["id"] for x in ext.run(ctl._a_vorgaben(None, {"suche": marke})))
        ext.run(ctl._a_vorgabe_setzen(None, {"id": v["id"], "aktiv": False}))
        assert marke not in kognition.vorgaben_block()                              # abgeschaltet: nicht im Kontext
    finally:
        ext.run(ctl._a_vorgabe_entfernen(None, {"id": v["id"]}))
        ctl.store.mem_delete(SHARED, f"archiv:vorgabe:{v['id']}")


def test_freigabe_antwort_belegt_keine_vorgabe(ext):
    ctl, marke = ext.controller, f"ja{time.time_ns()}"
    ext.run(ctl.events.publish("dialog.eingabe", {"text": f"ja {marke}", "freigabe_antwort": True}, von="admin"))
    ext.run(ctl.events.publish("dialog.eingabe", {"text": f"Regel {marke}"}, von="pruefstand"))   # ein Skript
    assert not ctl.vorgaben._vom_menschen(f"ja {marke}") and not ctl.vorgaben._vom_menschen(f"Regel {marke}")


# --------------------------------------------------------------------------- Geist
def lade_geist():
    spec = importlib.util.spec_from_file_location("geist_vorgaben_test", ROOT / "examples/geist/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_geist_meldet_erkannte_vorgabe_ehrlich(monkeypatch):
    g = lade_geist()
    gemeldet, gesendet = [], []
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g, "antwort_senden", gesendet.append)
    monkeypatch.setattr(g.kg, "vorgabe_melden", lambda t, n, e="": gemeldet.append((t, n, e)) or
                        {"neu": True, "text": t, "ersetzt": e or None})
    g.vorgabe_uebernehmen({"notiz": "", "vorgabe": "  Antworte kürzer ", "ersetzt": "abc"}, "nutzer", "Antworte kürzer!")
    assert gemeldet == [("Antworte kürzer", "Antworte kürzer!", "abc")]
    assert "Als feste Vorgabe gespeichert: „Antworte kürzer“ (ersetzt eine frühere)" in gesendet[0]["text"]
    for unbrauchbar in ({"vorgabe": ""}, {"vorgabe": ["x"]}, {"vorgabe": "ja"}, {}):
        g.vorgabe_uebernehmen(unbrauchbar, "nutzer", "x")
    monkeypatch.setattr(g.kg, "vorgabe_melden", lambda *a: {"neu": False, "text": "schon da"})
    g.vorgabe_uebernehmen({"vorgabe": "Antworte kürzer"}, "nutzer", "x")
    assert len(gemeldet) == 1 and len(gesendet) == 1                    # nichts Neues → keine Meldung im Chat


def test_lern_prompt_nennt_bekannte_vorgaben(monkeypatch):
    g = lade_geist()
    monkeypatch.setattr(g.kg, "vorgaben", lambda: [{"id": "v1", "text": "Antworte kürzer", "erstellt": 1}])
    p = g.lern_prompt("nutzer", "Hallo", "Hi")
    assert "[v1] Antworte kürzer" in p and '"vorgabe"' in p and '"ersetzt"' in p
