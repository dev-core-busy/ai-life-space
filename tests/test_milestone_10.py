"""Bewusstseins-orientierte Architektur: Ereignis-Zustellung, Prüfstand, Injektion, Dauerbetrieb."""

import shutil
import threading
import time

import pytest

import lifespace
from conftest import ROOT, needs_bwrap
from lifespace import indikatoren
from lifespace import kognition as kg
from lifespace.client import Client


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


def test_handler_may_use_sdk_without_deadlock(ext):
    """Früher liefen Handler im Lese-Thread: ein publish im Handler blockierte für immer."""
    fertig = threading.Event()

    def handler(ev):
        lifespace.events.publish("antwort.kette", {"auf": ev["topic"]})   # SDK-Aufruf im Handler
        lifespace.memory.set("im-handler", True)
        fertig.set()

    lifespace.events.subscribe("start.kette", handler)
    Client(str(ext.cfg.ipc_socket)).call("events.publish", {"topic": "start.kette"})
    assert fertig.wait(5) and lifespace.memory.get("im-handler") is True


def test_indikatoren_stufen(ext):
    kg.setze_selbst("aufmerksamkeit", {"fokus": "dialog", "trefferquote": 0.7, "gewichte": {"gedanke": 0.6},
                                       "verlauf": ["dialog", "gedanke"] * 6})
    kg.setze_selbst("vorhersage", {"ueberraschung_mittel": 0.4, "trend": -0.05, "kontingenzen": 3,
                                   "kontingenz_trefferquote": 0.5})
    lifespace.memory.set("metrik:metakognition", {"anzahl": 12, "brier": 0.18}, geteilt=True)
    lifespace.memory.set("metrik:workspace", {"broadcasts": 20, "rekurrent": 5}, geteilt=True)
    e = indikatoren.bewerte({"ausgewaehlt": True, "aufgegriffen": True, "rekurrent": False, "introspektion": True})
    stufe = {k: v["stufe"] for k, v in e.items()}
    assert stufe["AST-1 Aufmerksamkeitsschema"] == "kausal"          # 0,7 > Grundrate 0,5
    assert stufe["HOT-2 Metakognition"] == "kausal"
    assert stufe["PP-1 Vorhersage und Überraschung"] == "kausal"
    assert stufe["AE-2 Handlungsfolgen (Embodiment)"] == "kausal"
    assert stufe["GWT-3 globale Verbreitung"] == "kausal" and stufe["Introspektion mit Ground Truth"] == "kausal"
    assert stufe["RPT-1 Rekurrenz"] == "nominell"                    # nicht durch Injektion belegt
    assert stufe["IIT (integrierte Information)"] == "fehlt"
    kg.setze_selbst("aufmerksamkeit", {"trefferquote": 0.4, "verlauf": ["dialog"] * 12, "gewichte": {}})
    assert indikatoren.bewerte()["AST-1 Aufmerksamkeitsschema"]["stufe"] == "nominell"   # nicht besser als Grundrate


@needs_bwrap
def test_injection_reaches_workspace(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    for name in ("geist", "strom", "aufmerksamkeit"):
        shutil.copytree(ROOT / "examples" / name, cfg.life_space_dir / name)
    controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    monkeypatch.setattr(lifespace.events, "_registered_on", None)
    admin = Client(str(cfg.admin_socket))
    try:
        end = time.time() + 30
        while "Geist bereit" not in admin.call("script.logs", {"name": "geist"})["log"] and time.time() < end:
            time.sleep(0.2)
        r = indikatoren.injektionstest(timeout=30, nachlauf=3)
        assert r["ausgewaehlt"] and r["introspektion"] is not None     # Test-LLM kennt das Codewort nicht
        att = admin.call("geist.zustand")["aufmerksamkeit"]
        assert att and att["verlauf"]                                   # Aufmerksamkeitsmodell hat reagiert
    finally:
        admin.close()
        lifespace.client._default.close()


@needs_bwrap
def test_revive_keeps_autostart_scripts_alive(make_config, controller_factory):
    cfg = make_config()
    d = cfg.life_space_dir / "dauer"
    d.mkdir()
    (d / "main.sh").write_text("sleep 60\n")
    (d / "skript.yaml").write_text("autostart: true\n")
    rc = controller_factory(cfg)
    sb = rc.controller.sandbox
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.stop", {"name": "dauer"})
        assert rc.run(sb.revive(pause_s=0)) == []                     # von Hand gestoppt: bleibt aus
        rc.run(sb.start("dauer"))
        import os, signal
        os.killpg(sb.runs["dauer"].proc.pid, signal.SIGKILL)            # Absturz, nicht von Hand beendet
        rc.run(sb.runs["dauer"].proc.wait())
        time.sleep(0.5)
        assert rc.run(sb.revive(pause_s=0)) == ["dauer"]
    finally:
        admin.close()
