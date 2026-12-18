"""Vorgaben: dauerhafte Verhaltensanweisungen des Menschen (controller/vorgaben.py, kognition, Geist)."""

import asyncio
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


# --------------------------------------------------------------------------- Erfüllungsstand (Controller prüft)
class FakeLLM:
    def __init__(self, *antworten):
        self.antworten, self.prompts = list(antworten), []

    async def chat(self, messages, tools=None, max_tokens=None, **_):
        self.prompts.append(messages[-1]["content"])
        return {"content": self.antworten.pop(0) if self.antworten else "", "stop_reason": "end_turn"}


def _eintrag(ts, topic, text, von="admin", **daten):
    return {"id": int(ts * 1000), "ts": ts, "topic": topic, "von": von, "data": {"text": text, **daten}}


def test_gespraech_fuer_die_pruefung():
    t = time.time()
    dialog = [_eintrag(t, "dialog.eingabe", "Hallo"),
              _eintrag(t + 1, "dialog.antwort", "Hi!", von="geist", an="mensch"),
              _eintrag(t + 2, "dialog.eingabe", "ja", freigabe_antwort=True),
              _eintrag(t + 3, "dialog.antwort", "Danke, ist notiert.", von="controller", an="mensch"),
              _eintrag(t + 4, "dialog.antwort", "Testlauf", von="pruefstand", an="pruefstand"),
              _eintrag(t + 6, "dialog.antwort", "Gern.", von="geist", an="mensch", kanal="sprache", auf="Spielst du Go?",
                       auf_ts=t + 5),
              _eintrag(t + 7, "dialog.antwort", "x" * 2000, von="geist", an="mensch"),
              _eintrag(t + 8, "dialog.antwort", "(Ich kann gerade nicht denken: Token-Limit pro hour erreicht (400000))",
                       von="geist", an="mensch"),
              _eintrag(t + 9, "dialog.antwort", "egal", von="geist", an="mensch", stoerung=True)]
    g = vg.gespraech(dialog)
    assert [(n["nr"], n["wer"], n["text"][:14]) for n in g] == [
        (1, "Mensch", "Hallo"), (2, "Geist", "Hi!"), (3, "Mensch", "Spielst du Go?"), (4, "Geist", "Gern."),
        (5, "Geist", "x" * 14)]
    assert len(g[-1]["text"]) < vg.BEWERTUNG_ZEICHEN + 5


def test_bewertungen_aus_der_antwort():
    assert vg._bewertungen_aus('Also: {"bewertungen": [{"id": "a", "erfuellung": 80, "begruendung": "b"}]} fertig') \
        == [{"id": "a", "erfuellung": 80, "begruendung": "b"}]
    assert vg._bewertungen_aus('{"bewertungen": [{"id": "a", "erfuellung": 50}, {"id": "b", "erf') == [{"id": "a", "erfuellung": 50}]
    assert vg._bewertungen_aus("Echo: nichts") == []
    assert [vg._prozent(x) for x in (80, "75 %", 0.8, 150, -3, True, None, "viel")] == [80, 75, 80, 100, 0, None, None, None]


def test_erfuellungsstand(vs):
    t0 = time.time() - 600
    a = vs.anlegen("Antworte immer auf Deutsch", quelle="oberflaeche")
    b = vs.anlegen("Nenn mich Kapitän", quelle="oberflaeche")
    c = vs.anlegen("Sag nie Moin", quelle="oberflaeche")
    for v, seit in ((a, t0), (b, t0), (c, time.time() + 60)):          # c gilt erst nach dem Gespräch
        vs.store.mem_set(SHARED, vg.PREFIX + v["id"], {**vs.store.mem_get(SHARED, vg.PREFIX + v["id"]), "gilt_seit": seit})
    dialog = [_eintrag(t0 + 10, "dialog.eingabe", "Hello, how are you?"),
              _eintrag(t0 + 20, "dialog.antwort", "I am fine.", von="geist", an="mensch"),
              _eintrag(t0 + 30, "dialog.eingabe", "Und jetzt?"),
              _eintrag(t0 + 40, "dialog.antwort", "Gut, danke.", von="geist", an="mensch")]
    llm = FakeLLM('Ergebnis: {"bewertungen": [{"id": "%s", "betroffen": [2, 4], "verstoesse": [2], '
                  '"begruendung": "In [2] auf Englisch."}, {"id": "%s", "betroffen": [], "verstoesse": [], '
                  '"begruendung": "Kein Bezug, also 0 %%."}, {"id": "%s", "betroffen": [2], "verstoesse": [2]}]}'
                  % (a["id"], b["id"], c["id"]))
    r = asyncio.run(vs.bewerten(llm, dialog))
    assert r == {"bewertet": 2, "kandidaten": 2}
    assert f'id "{a["id"]}" (gilt ab Nachricht 1)' in llm.prompts[0] and c["id"] not in llm.prompts[0]
    ea = vs.store.mem_get(SHARED, vg.PREFIX + a["id"])["erfuellung"]
    assert ea["prozent"] == 50 and ea["begruendung"] == "In [2] auf Englisch." and ea["antworten"] == 2
    assert ea["betroffen"] == 2 and ea["verstoesse"] == [2]
    eb = vs.store.mem_get(SHARED, vg.PREFIX + b["id"])["erfuellung"]
    assert eb["prozent"] is None and "keine passende Situation" in eb["begruendung"]
    assert "erfuellung" not in vs.store.mem_get(SHARED, vg.PREFIX + c["id"])
    assert any(v.get("erfuellung") for v in vs.liste())                    # Oberfläche bekommt das Feld mit

    # Abstand: ohne neue Antworten und innerhalb von 30 min kein LLM-Aufruf
    assert asyncio.run(vs.bewerten(llm, dialog))["bewertet"] == 0 and len(llm.prompts) == 1
    vs._zuletzt = time.time() - vg.BEWERTUNG_ABSTAND_S - 1
    assert "keine neuen Antworten" in asyncio.run(vs.bewerten(llm, dialog))["grund"] and len(llm.prompts) == 1

    # von Hand: jederzeit; „keine Situation“ lässt die letzte echte Bewertung stehen
    llm.antworten.append('{"bewertungen": [{"id": "%s", "betroffen": [], "verstoesse": [], "begruendung": "nichts"}]}'
                         % a["id"])
    assert asyncio.run(vs.bewerten(llm, dialog, erzwingen=True))["kandidaten"] == 2
    assert vs.store.mem_get(SHARED, vg.PREFIX + a["id"])["erfuellung"]["prozent"] == 50

    # Neuer Text: alte Bewertung gilt nicht mehr, neue Zählung ab jetzt
    vs.aendern(a["id"], text="Antworte immer auf Deutsch, auch bei englischen Fragen")
    neu = vs.store.mem_get(SHARED, vg.PREFIX + a["id"])
    assert "erfuellung" not in neu and neu["gilt_seit"] > t0 + 40
    vs.aendern(b["id"], text="Nenn mich Kapitän")                          # gleicher Text: Bewertung bleibt
    assert "erfuellung" in vs.store.mem_get(SHARED, vg.PREFIX + b["id"])


def test_pruefung_von_hand_ueber_admin(ext):
    """Mit dem Test-LLM (Echo) kommt keine verwertbare Bewertung – die Methode bleibt trotzdem stabil."""
    ctl, marke = ext.controller, f"pruef{time.time_ns()}"
    v = ctl.vorgaben.anlegen(f"Sag {marke}", quelle="oberflaeche")
    try:
        ext.run(ctl.events.publish("dialog.antwort", {"text": f"Antwort {marke}", "an": "mensch"}, von="geist"))
        r = ext.run(ctl._a_vorgaben_pruefen(None, {}))
        assert r["bewertet"] == 0 and r.get("kandidaten", 0) >= 1
        assert "erfuellung" not in ctl.store.mem_get(SHARED, vg.PREFIX + v["id"])
    finally:
        ctl.vorgaben.entfernen(v["id"])
        ctl.store.mem_delete(SHARED, f"archiv:vorgabe:{v['id']}")


def test_bewertung_zaehlt_nur_belegte_verstoesse(vs):
    """Live: Vorgabe „lerne Go zu spielen …“ bekam 0 %, weil Begrüßung, Token-Limit-Meldung und eine Verbund-Bitte nicht
    von Go handelten. Antworten zu anderen Themen sind kein Verstoß; geschätzte Prozent ohne Belege zählen nicht."""
    t0 = time.time() - 600
    v = vs.anlegen("lerne GO zu spielen ohne das LLM zum Spielen zu verwenden", quelle="oberflaeche")
    vs.store.mem_set(SHARED, vg.PREFIX + v["id"], {**vs.store.mem_get(SHARED, vg.PREFIX + v["id"]), "gilt_seit": t0})
    dialog = [_eintrag(t0 + 10, "dialog.antwort", "Hallo Andreas, schön, dass du da bist.", von="geist", an="mensch"),
              _eintrag(t0 + 20, "dialog.eingabe", "Hör auf mit der Bildanalyse"),
              _eintrag(t0 + 30, "dialog.antwort", "(Ich kann gerade nicht denken: Token-Limit pro hour erreicht (400000))",
                       von="geist", an="mensch"),
              _eintrag(t0 + 40, "dialog.eingabe", "Frag ARIS, woran es arbeitet"),
              _eintrag(t0 + 50, "dialog.antwort", "Anfrage an ARIS gesendet.", von="geist", an="mensch")]
    assert "Token-Limit" not in "".join(n["text"] for n in vg.gespraech(dialog))
    # nur geschätzte Prozent (altes Format) → keine Zahl
    llm = FakeLLM('{"bewertungen": [{"id": "%s", "erfuellung": 0, "begruendung": "ignoriert"}]}' % v["id"])
    asyncio.run(vs.bewerten(llm, dialog, erzwingen=True))
    assert "erfuellung" not in vs.store.mem_get(SHARED, vg.PREFIX + v["id"])
    # Nummern, die keine Geist-Antworten sind (Mensch, erfunden), zählen nicht → keine passende Situation
    llm.antworten.append('{"bewertungen": [{"id": "%s", "betroffen": [2, 99], "verstoesse": [2, 99]}]}' % v["id"])
    asyncio.run(vs.bewerten(llm, dialog, erzwingen=True))
    e = vs.store.mem_get(SHARED, vg.PREFIX + v["id"])["erfuellung"]
    assert e["prozent"] is None and e["antworten"] == 2
    # Verstoß nur, wenn er auch betroffen ist
    llm.antworten.append('{"bewertungen": [{"id": "%s", "betroffen": [4], "verstoesse": [1]}]}' % v["id"])
    asyncio.run(vs.bewerten(llm, dialog, erzwingen=True))
    e = vs.store.mem_get(SHARED, vg.PREFIX + v["id"])["erfuellung"]
    assert e["prozent"] == 100 and e["verstoesse"] == [] and e["begruendung"] == "Eingehalten."
