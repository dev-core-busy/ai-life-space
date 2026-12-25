"""Übersicht im Dashboard (Aufgaben, Anweisungen, Offenes) und Wiederholen aufgegebener Vorhaben."""

import time
import uuid

import pytest

from controller import uebersicht as ue
from controller.store import SHARED, Store
from lifespace.client import Client, LifespaceError


def _vorhaben(status="aufgegeben", **mehr):
    return {"text": "Wetterstation bauen", "status": status, "umplanungen": 2, "erstellt": time.time(),
            "meilensteine": [{"text": "Daten holen", "erfolgskriterium": "x", "status": "erreicht", "versuche": 1},
                             {"text": "Anzeigen", "erfolgskriterium": "y", "status": "blockiert", "versuche": 2,
                              "ziel": "ziel:alt", "ergebnis": "ging nicht"}],
            "grund": "zu oft umgeplant", "erledigt": time.time() - 60, **mehr}


def test_zaehlt_ziele_vorhaben_vorgaben(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    jetzt = time.time()
    for i, (status, quelle, erledigt) in enumerate([
            ("offen", "mensch", None), ("in_arbeit", "admin", None), ("unterbrochen", "vorhaben", None),
            ("offen", "neugier", None), ("offen", "schule", None), ("erreicht", "neugier", jetzt - 3600),
            ("gescheitert", "mensch", jetzt - 3600), ("erreicht", "neugier", jetzt - 10 * 86400)]):
        st.mem_set(SHARED, f"ziel:{i}", {"text": "t", "status": status, "quelle": quelle, "erledigt": erledigt})
    st.mem_set(SHARED, "ziel:kaputt", "kein dict")                        # fremdbeschreibbar: wird übergangen
    st.mem_set(SHARED, "vorhaben:a", _vorhaben("aktiv"))
    st.mem_set(SHARED, "vorhaben:b", _vorhaben())
    st.mem_set(SHARED, "vorhaben:c", {"status": "aktiv", "meilensteine": "kaputt"})
    vorgaben = [{"aktiv": True, "erfuellung": {"prozent": 90}}, {"aktiv": True, "erfuellung": {"prozent": 40}},
                {"aktiv": True, "erfuellung": {"prozent": None}}, {"aktiv": False, "erfuellung": {"prozent": 0}}]
    d = ue.daten(st, vorgaben_liste=vorgaben, freigaben=2, schulauftraege=1, jetzt=jetzt)
    assert d["ziele"]["offen"] == 5
    assert d["ziele"]["herkunft"] == {"mensch": 2, "vorhaben": 1, "schule": 1, "eigene": 1}
    assert d["ziele"]["woche"] == {"erreicht": 1, "gescheitert": 1}
    assert [(v["key"], v["fertig"], v["gesamt"], v["blockiert"]) for v in d["vorhaben"]["aktiv"]] == [("vorhaben:a", 1, 2, 1)]
    assert d["vorhaben"]["aufgegeben_zahl"] == 1 and d["vorhaben"]["aufgegeben"][0]["grund"] == "zu oft umgeplant"
    assert d["vorgaben"] == {"aktiv": 3, "bewertet": 2, "mittel": 65, "schwach": 1}
    assert d["offen"] == {"freigaben": 2, "unterbrochen": 1, "schule": 1, "fragen": 0}


def test_wiederholen(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set(SHARED, "vorhaben:x", _vorhaben())
    r = ue.wiederholen(st, "vorhaben:x")
    assert r["wiederholt"] == 1
    v = st.mem_get(SHARED, "vorhaben:x")
    assert v["status"] == "aktiv" and v["umplanungen"] == 0 and "grund" not in v and "erledigt" not in v
    assert v["frueher"][0]["grund"] == "zu oft umgeplant"
    erreicht, offen = v["meilensteine"]
    assert erreicht["status"] == "erreicht" and erreicht["versuche"] == 1          # Erreichtes bleibt
    assert offen["status"] == "offen" and offen["versuche"] == 0 and "ziel" not in offen
    with pytest.raises(ValueError, match="nicht aufgegeben"):
        ue.wiederholen(st, "vorhaben:x")                                          # läuft schon wieder
    with pytest.raises(ValueError):
        ue.wiederholen(st, "ziel:x")
    with pytest.raises(ValueError, match="gibt es nicht"):
        ue.wiederholen(st, "vorhaben:fehlt")
    st.mem_set(SHARED, "vorhaben:oft", _vorhaben(wiederholt=ue.WIEDERHOLUNGEN_MAX))
    with pytest.raises(ValueError, match="neues Vorhaben"):
        ue.wiederholen(st, "vorhaben:oft")


def test_ziel_wiederholen(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set(SHARED, "ziel:a", {"text": "Wetter für Bonn nachsehen", "status": "gescheitert", "quelle": "neugier",
                                  "kategorie": "wissen", "erfolgskriterium": "Temperatur genannt", "runden": 3})
    r = ue.ziel_wiederholen(st, "ziel:a")
    neu = st.mem_get(SHARED, r["key"])
    assert neu["status"] == "offen" and neu["quelle"] == "mensch" and neu["wiederholung_von"] == "ziel:a"
    assert neu["kategorie"] == "wissen" and neu["erfolgskriterium"] == "Temperatur genannt" and "runden" not in neu
    assert st.mem_get(SHARED, "ziel:a")["wiederholt_durch"] == r["key"]
    with pytest.raises(ValueError, match="schon wiederholt"):
        ue.ziel_wiederholen(st, "ziel:a")
    with pytest.raises(ValueError, match="nicht gescheitert"):
        ue.ziel_wiederholen(st, r["key"])
    st.mem_set(SHARED, "ziel:m", {"text": "Meilenstein", "status": "gescheitert", "quelle": "vorhaben"})
    with pytest.raises(ValueError, match="über sein Vorhaben"):
        ue.ziel_wiederholen(st, "ziel:m")
    with pytest.raises(ValueError, match="gibt es nicht"):
        ue.ziel_wiederholen(st, "ziel:fehlt")


def test_admin_methoden(make_config, controller_factory):
    cfg = make_config()
    rc = controller_factory(cfg)
    key = f"vorhaben:{uuid.uuid4().hex[:10]}"                 # Gedächtnis je Worker geteilt: eindeutiger Schlüssel
    rc.controller.store.mem_set(SHARED, key, _vorhaben())
    admin = Client(str(cfg.admin_socket))
    try:
        u = admin.call("dashboard.daten", {"stunden": 1})["uebersicht"]
        assert key in [v["key"] for v in u["vorhaben"]["aufgegeben"]]
        assert admin.call("geist.vorhaben_wiederholen", {"key": key})["wiederholt"] == 1
        assert rc.controller.store.mem_get(SHARED, key)["status"] == "aktiv"
        with pytest.raises(LifespaceError, match="nicht aufgegeben"):
            admin.call("geist.vorhaben_wiederholen", {"key": key})
        zkey = f"ziel:{uuid.uuid4().hex[:10]}"
        rc.controller.store.mem_set(SHARED, zkey, {"text": "x", "status": "gescheitert", "quelle": "mensch"})
        neu = admin.call("geist.ziel", {"wiederholen": zkey})["key"]
        assert rc.controller.store.mem_get(SHARED, neu)["wiederholung_von"] == zkey
        for k in (zkey, neu):
            rc.controller.store.mem_delete(SHARED, k)
        with pytest.raises(LifespaceError, match="Sitzung nicht gefunden"):
            admin.call("geist.erziehung", {"wiederholen": "gibtsnicht"})
        with pytest.raises(LifespaceError, match="Facharbeit nicht gefunden"):
            admin.call("oberstufe.facharbeit_setzen", {"wiederholen": "gibtsnicht"})
        ev = admin.call("events.recent", {"limit": 20})
        assert any(e.get("topic") == "vorhaben.wiederholt" for e in (ev if isinstance(ev, list) else ev.get("events", [])))
    finally:
        rc.controller.store.mem_delete(SHARED, key)
        admin.close()
