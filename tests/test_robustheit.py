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
