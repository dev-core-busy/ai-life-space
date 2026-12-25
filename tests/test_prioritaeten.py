"""Prioritätenliste: Reihenfolge aus der Herkunft, von Hand umordnen, anhalten, streichen; Rang am LLM."""

import asyncio
import time

import pytest

from controller.prioritaeten import PrioritaetFehler, Prioritaeten
from controller.store import SHARED, Store
from test_ziele import lade


@pytest.fixture
def liste(tmp_path):
    store, jetzt = Store(tmp_path / "s.sqlite"), time.time()
    for key, quelle, vor in (("eigen", "neugier", 50), ("mensch", "mensch", 40), ("schule", "schule", 30), ("alt", "neugier", 8 * 86400)):
        store.mem_set(SHARED, f"ziel:{key}", {"text": f"Ziel {key}", "status": "offen", "quelle": quelle, "erstellt": jetzt - vor})
    store.mem_set(SHARED, "ziel:fertig", {"text": "x", "status": "erreicht", "quelle": "mensch"})
    store.mem_set(SHARED, "ziel:kaputt", ["fremd"])
    store.mem_set(SHARED, "ziel:ms", {"text": "Meilenstein", "status": "unterbrochen", "quelle": "vorhaben", "vorhaben": "vorhaben:v",
                                      "erstellt": jetzt, "wartet": {"art": "llm", "bis": jetzt + 60, "grund": "Limit"}})
    store.mem_set(SHARED, "vorhaben:v", {"text": "Schach", "status": "aktiv", "erstellt": jetzt, "meilensteine": [
        {"text": "a", "status": "erreicht"}, {"text": "b", "status": "offen"}, "unsinn"]})
    store.mem_set(SHARED, "lernauftrag:l", {"text": "Zug prüfen", "status": "offen", "fuer": "ziel:ms", "erstellt": jetzt})
    return Prioritaeten(store, tmp_path), store


def keys(p):
    return [a["key"].split(":")[1] for a in p.liste(frisch=True)]


def test_reihenfolge_nach_herkunft_und_inhalt(liste):
    p, _ = liste
    assert keys(p) == ["mensch", "schule", "l", "v", "alt", "eigen"]        # Lernauftrag direkt vor dem Vorhaben, das auf ihn wartet
    v = p.finde("ziel:ms")
    assert v["key"] == "vorhaben:v" and (v["fertig"], v["gesamt"], v["naechstes"]) == (1, 2, "b") and v["wartet"]["art"] == "llm"
    assert [a["platz"] for a in p.liste()] == [1, 2, 3, 4, 5, 6]


def test_eben_entstandenes_wird_gefunden(liste):
    p, store = liste
    p.liste()                                        # jetzt zwischengespeichert
    store.mem_set(SHARED, "ziel:neu", {"text": "Eben erteilt", "status": "offen", "quelle": "mensch", "erstellt": time.time()})
    assert p.finde("ziel:neu")["text"] == "Eben erteilt" and p.finde("ziel:gibtesnicht") is None


def test_umordnen_bleibt_erhalten(liste, tmp_path):
    p, store = liste
    p.setzen("ziel:eigen", zuerst=True)
    assert keys(p)[0] == "eigen"
    p.setzen("ziel:schule", nach="ziel:alt")
    assert keys(p) == ["eigen", "mensch", "l", "v", "alt", "schule"]
    p.setzen("ziel:alt", vor="ziel:mensch")
    assert keys(p) == ["eigen", "alt", "mensch", "l", "v", "schule"]
    for _ in range(40):                                                     # oft an dieselbe Stelle: der Platz geht nie aus
        for k in ("ziel:mensch", "ziel:alt"):
            p.setzen(k, nach="ziel:eigen")
            assert keys(p)[:2] == ["eigen", k.split(":")[1]]
    for k in ("ziel:mensch", "ziel:alt", "ziel:schule") * 8:
        p.setzen(k, zuerst=True)
        assert keys(p)[0] == k.split(":")[1] and max(a["gewicht"] for a in p.liste()) <= 10
    vorher = keys(p)
    assert keys(Prioritaeten(store, tmp_path)) == vorher                    # nach einem Neustart
    p.setzen("ziel:eigen", automatisch=True)
    assert not p.finde("ziel:eigen")["gesetzt"]
    for schlecht in ({"key": "ziel:weg", "zuerst": True}, {"key": "ziel:eigen", "nach": "ziel:weg"}, {"key": "ziel:eigen", "gewicht": 11},
                     {"key": "ziel:eigen", "gewicht": True}):
        with pytest.raises(PrioritaetFehler):
            p.setzen(schlecht.pop("key"), **schlecht)


def test_anhalten_und_streichen(liste):
    p, store = liste
    p.setzen("ziel:mensch", pausiert=True)
    assert keys(p)[-1] == "mensch" and p.rang("geist", "ziel:mensch") == 0.5
    p.setzen("ziel:mensch", pausiert=False)
    assert keys(p)[0] == "mensch"
    p.streichen("ziel:mensch")
    assert store.mem_get(SHARED, "ziel:mensch") is None and store.mem_get(SHARED, "archiv:ziel:mensch")["status"] == "gestrichen"
    p.streichen("vorhaben:v")
    assert store.mem_get(SHARED, "vorhaben:v")["status"] == "aufgegeben" and store.mem_get(SHARED, "ziel:ms") is None


def test_rang_am_llm(liste):
    p, _ = liste
    assert p.rang("geist", "ziel:mensch") > p.rang("geist", "ziel:ms") > p.rang("geist", "ziel:eigen") > p.rang("strom") > p.rang("evolution")
    assert p.rang("geist", None, "gespraech") > p.rang("geist", "ziel:mensch") and p.rang("x", "ziel:erfunden", "erfunden") == p.rang("x")


def test_admin_und_skript_methoden(make_config):
    from controller.app import Controller
    c = Controller(make_config(), web=False)
    ereignisse = []

    async def publish(topic, daten, von=None):
        ereignisse.append((topic, daten))
        return 0
    c.events.publish = publish
    ctx = type("X", (), {"script": "geist", "conn": None, "request_id": 1})()

    async def go():
        a, b = [(await c._a_geist_ziel(None, {"text": f"Prüfaufgabe {t}", "zuerst": t == "B"}))["key"] for t in "AB"]
        try:
            offen = [x["key"] for x in (await c._a_aufgaben(None, {}))["aufgaben"]]
            assert offen.index(b) < offen.index(a) and ereignisse[-1][1]["gewicht"] > 8
            await c._a_aufgabe_setzen(None, {"key": a, "zuerst": True})
            assert ereignisse[-1][1]["key"] == a
            with pytest.raises(Exception, match="nichts zu ändern"):
                await c._a_aufgabe_setzen(None, {"key": a})
            c.approvals.anwesend = lambda: False
            with pytest.raises(Exception, match="dein Mensch"):                       # von Hand Geordnetes ist tabu, solange er weg ist
                await c._geist_aufgabe_ordnen(ctx, {"key": a, "gewicht": 1})
            c.approvals.anwesend = lambda: True
            assert (await c._geist_aufgabe_ordnen(ctx, {"key": a, "pausiert": True}))["pausiert"]
            assert any(x["key"] == a for x in await c._geist_aufgaben(ctx, {}))
        finally:
            for k in (a, b):
                await c._a_aufgabe_streichen(None, {"key": k})
                c.store.mem_delete(SHARED, f"archiv:{k}")
    asyncio.run(go())


def test_im_gespraech_umordnen(monkeypatch):
    g = lade("geist")
    da = [{"key": "ziel:1", "art": "ziel", "platz": 1, "text": "Wetterstation bauen", "gewicht": 8, "quelle": "mensch", "status": "offen"},
          {"key": "vorhaben:2", "art": "vorhaben", "ziel": "ziel:9", "platz": 2, "text": "Schach gegen Menschen spielen", "gewicht": 5, "fertig": 1, "gesamt": 3}]
    monkeypatch.setattr(g.kg, "aufgaben", lambda: da)
    gerufen = []
    monkeypatch.setattr(g.kg, "aufgabe_ordnen", lambda key, grund="", **wie: gerufen.append((key, wie)) or {"key": key})
    assert g.aufgaben_ordnen("das mit dem Schach", "zuerst").startswith("Erledigt") and gerufen[-1] == ("vorhaben:2", {"zuerst": True, "pausiert": False})
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:9"
    assert g.aufgaben_ordnen("1", "später").startswith("Erledigt") and gerufen[-1][1]["gewicht"] < 5
    assert g.aufgaben_ordnen("Kuchen backen", "zuerst").startswith("Fehler") and g.aufgaben_ordnen("1", "tanzen").startswith("Fehler")
    monkeypatch.setattr(g, "leinwand_ausstehend", lambda: "")
    assert "1 von 3 Meilensteinen" in g.gemessen("Was steht noch an?", False) and "Aufgabenliste" not in g.gemessen("Wie geht es dir?", False)
