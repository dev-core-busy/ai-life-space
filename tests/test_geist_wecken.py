"""Der Mensch spricht den Geist an, während der nicht läuft: Der Controller startet ihn und reicht die Nachricht nach."""

import time

import pytest

from lifespace.client import Client

from conftest import needs_bwrap
from test_milestone_03 import wait_for, write

# Hört wie der echte Geist zu – aber erst nach einer Weile – und schreibt mit, was ankommt
GEIST = {"skript.yaml": "autostart: false\n", "main.py": """
    import time, lifespace
    def merken(ev):
        with open("gehoert.txt", "a") as f:
            f.write(ev["topic"] + "|" + ev["data"]["text"] + "\\n")
    time.sleep(0.5)
    for muster in ("dialog.eingabe", "mikrofon.weckwort", "mikrofon.transkript"):
        lifespace.events.subscribe(muster, merken)
    open("bereit", "w").close()
    time.sleep(60)
"""}


@pytest.fixture
def aufbau(make_config, controller_factory):
    cfg = make_config()
    ordner = write(cfg, "geist", GEIST)
    rc = controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    yield rc.controller, rc, admin, ordner
    # die Tabelle dialog teilen sich alle Tests eines Workers
    for e in admin.call("dialog.verlauf", {"limit": 50}):
        if str((e.get("data") or {}).get("text") or "").startswith("wecktest"):
            admin.call("dialog.loeschen", {"id": e["id"]})
    admin.close()


def schreiben(admin, text):
    admin.call("events.publish", {"topic": "dialog.eingabe", "data": {"text": text, "von": "mensch"}})


def gehoert(ordner):
    f = ordner / "gehoert.txt"
    return f.read_text().splitlines() if f.exists() else []


def laeuft(ctl):
    run = ctl.sandbox.runs.get("geist")
    return bool(run and run.running)


@needs_bwrap
def test_nachricht_startet_den_geist_und_kommt_an(aufbau):
    ctl, _, admin, ordner = aufbau
    schreiben(admin, "wecktest eins")
    assert laeuft(ctl) and ctl._gespraechsstand()["stand"] == "weckt"
    schreiben(admin, "wecktest zwei")                # er fährt noch hoch
    wait_for(lambda: len(gehoert(ordner)) >= 2)
    schreiben(admin, "wecktest drei")                # jetzt hört er selbst zu
    wait_for(lambda: len(gehoert(ordner)) >= 3)
    time.sleep(0.3)
    assert gehoert(ordner) == [f"dialog.eingabe|wecktest {n}" for n in ("eins", "zwei", "drei")]     # Reihenfolge, nichts doppelt
    assert not ctl._fuer_geist


@needs_bwrap
def test_auch_von_hand_gestoppt_oder_angehalten(aufbau):
    ctl, _, admin, ordner = aufbau
    admin.call("script.start", {"name": "geist"})
    wait_for(lambda: (ordner / "bereit").exists())
    admin.call("script.pause", {"name": "geist"})
    schreiben(admin, "wecktest angehalten")
    wait_for(lambda: gehoert(ordner) == ["dialog.eingabe|wecktest angehalten"])
    admin.call("script.stop", {"name": "geist"})
    assert not laeuft(ctl)
    schreiben(admin, "wecktest gestoppt")
    wait_for(lambda: len(gehoert(ordner)) == 2)
    assert not ctl.sandbox.state("geist").manually_stopped


@needs_bwrap
def test_systempause_bleibt_bestehen(aufbau):
    ctl, _, admin, ordner = aufbau
    admin.call("system.pause")
    try:
        schreiben(admin, "wecktest pause")
        assert not laeuft(ctl)
        assert ctl._gespraechsstand()["stand"] == "wartet" and "pausiert" in ctl._gespraechsstand()["grund"]
    finally:
        admin.call("system.fortsetzen")
    wait_for(lambda: gehoert(ordner) == ["dialog.eingabe|wecktest pause"])


@needs_bwrap
def test_nur_wer_ihn_wirklich_anspricht_weckt_ihn(aufbau):
    ctl, rc, admin, ordner = aufbau

    def melden(topic, von="controller", **data):
        rc.run(ctl.events.publish(topic, {"text": "wecktest", **data}, von=von))

    melden("mikrofon.transkript")                                   # Fernseher, kein Weckwort eingestellt
    melden("mikrofon.transkript", weckwort_noetig=True)
    melden("mikrofon.weckwort", von="irgendein-skript")              # nachgemacht
    melden("mikrofon.transkript", folgefrage=True, nur_stopp=True)
    melden("dialog.eingabe", von="admin", freigabe_antwort=True)
    melden("dialog.eingabe", von="pruefstand")
    assert not laeuft(ctl) and not ctl._fuer_geist
    melden("mikrofon.weckwort")
    assert laeuft(ctl)
    wait_for(lambda: gehoert(ordner) == ["mikrofon.weckwort|wecktest"])


def test_altes_gesprochenes_verfaellt_geschriebenes_nicht(aufbau, monkeypatch):
    ctl, *_ = aufbau
    zugestellt, alt = [], time.time() - 3600
    monkeypatch.setattr(ctl.events, "zustellen", lambda conn, ev: zugestellt.append(ev["topic"]))
    ctl._fuer_geist.extend([{"topic": "mikrofon.weckwort", "ts": alt, "data": {}}, {"topic": "dialog.eingabe", "ts": alt, "data": {}}])
    for muster in ("dialog.eingabe", "mikrofon.weckwort"):
        ctl._geist_nachreichen(None, muster)
    assert zugestellt == ["dialog.eingabe"] and not ctl._fuer_geist


def test_ohne_skript_geist_passiert_nichts(make_config, controller_factory):
    rc = controller_factory(make_config())
    rc.run(rc.controller._on_event({"topic": "mikrofon.weckwort", "von": "controller", "ts": time.time(), "data": {"text": "x"}}))
    assert not rc.controller._fuer_geist and rc.controller._gespraechsstand() is None
