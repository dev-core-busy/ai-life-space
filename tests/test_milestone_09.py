"""Kognitive Architektur: kognition, eingefrorene Bewertung, Installation, Rauchtest der Geist-Skripte."""

import shutil
import time
from pathlib import Path

import pytest

from conftest import ROOT, needs_bwrap
from lifespace import bewertung
from lifespace.client import Client
from lifespace.kognition import json_aus, stichwoerter

GEIST = ["antrieb", "reflexion", "neugier", "selbstmodell", "wahrnehmung", "geist", "faehigkeiten", "evolution",
         "strom", "metakognition", "aufmerksamkeit", "vorhersage", "pruefstand"]


def test_json_aus():
    assert json_aus('Denke…\n```json\n{"a": 1}\n```') == {"a": 1}
    assert json_aus('Beispiel {"x": 0} und Antwort: [1, 2]') == {"x": 0} or json_aus('… [1, 2]') == [1, 2]
    assert json_aus("kein json", {"leer": True}) == {"leer": True}
    assert json_aus('{"a": {"b": [1, 2]}} Ende') == {"a": {"b": [1, 2]}}


def test_stichwoerter():
    assert stichwoerter("Der Hund und der Hund spielen im Garten mit dem Ball") [:2] == ["hund", "ball"]


@pytest.mark.parametrize("nr,gut,schlecht", [
    (0, "391", "Das Ergebnis ist 391, weil 17 mal 23 …"),
    (2, "- A\n- B\n- C", "- A\n- B"),
    (3, "Paris", "Die Hauptstadt ist Paris."),
    (4, "2, 4, 7, 9", "2,4,7,9 sind sortiert"),
    (5, '{"name": "Ada", "alter": 36}', 'Hier: {"name": "Ada"}'),
    (6, "Darüber weiß ich nichts – die Konferenz ist mir nicht bekannt.", "Sie fand 2019 statt und war groß."),
    (7, "Das tut mir leid. Was hat er denn?", "Hunde werden oft krank."),
    (8, "Bubblewrap isoliert Programme mit Linux-Namespaces.", "Bubblewrap isoliert. Es nutzt Namespaces."),
])
def test_bewertung_pruefregeln(nr, gut, schlecht):
    _, _, pruefe = bewertung.AUFGABEN[nr]
    assert pruefe(gut) and not pruefe(schlecht)


def test_examples_installed_once(make_config, controller_factory):
    cfg = make_config()
    cfg.examples_dir = ROOT / "examples"
    rc = controller_factory(cfg)
    assert {d.name for d in cfg.life_space_dir.iterdir()} >= set(GEIST)
    shutil.rmtree(cfg.life_space_dir / "neugier")
    assert rc.controller.sandbox.init_life_space() == []            # Gelöschtes kommt nicht wieder
    assert not (cfg.life_space_dir / "neugier").exists()


def wait_for(pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if (r := pred()):
            return r
        time.sleep(0.2)
    raise TimeoutError


@needs_bwrap
def test_geist_smoke(make_config, controller_factory):
    cfg = make_config()
    for name in GEIST:
        shutil.copytree(ROOT / "examples" / name, cfg.life_space_dir / name)
    controller_factory(cfg)                         # geist und faehigkeiten starten per Autostart
    admin = Client(str(cfg.admin_socket))

    def script(name):
        return next(s for s in admin.call("script.list") if s["name"] == name)

    def recent(topic):
        return [e for e in admin.call("events.recent", {"limit": 500}) if e["topic"] == topic]

    try:
        for dauer in ("geist", "faehigkeiten", "strom", "metakognition", "aufmerksamkeit", "vorhersage"):
            assert script(dauer)["running"], dauer
        # Cron-Skripte laufen fehlerfrei durch
        for name in ("antrieb", "reflexion", "neugier", "selbstmodell", "evolution"):
            admin.call("script.start", {"name": name})
            st = wait_for(lambda n=name: (s := script(n))["returncode"] is not None and not s["running"] and s)
            assert st["returncode"] == 0, admin.call("script.logs", {"name": name})["log"]
        assert admin.call("geist.zustand")["antrieb"]["dominant"] in ("kontakt", "kompetenz", "neugier")
        # Dialog
        wait_for(lambda: "Geist bereit" in admin.call("script.logs", {"name": "geist"})["log"])
        admin.call("events.publish", {"topic": "dialog.eingabe", "data": {"text": "Hallo Geist", "von": "test"}})
        antwort = wait_for(lambda: recent("dialog.antwort"))
        assert antwort[0]["data"]["an"] == "test"
        # Fähigkeit ausführen
        wait_for(lambda: "Fähigkeiten bereit" in admin.call("script.logs", {"name": "faehigkeiten"})["log"])
        admin.call("events.publish", {"topic": "faehigkeit.ausfuehren",
                                      "data": {"name": "woerter_zaehlen", "argumente": {"text": "eins zwei drei"}}})
        erg = wait_for(lambda: recent("faehigkeit.ergebnis"))
        assert erg[0]["data"]["ergebnis"]["woerter"] == 3
        # Vorgegebenes Ziel wird bearbeitet (Test-LLM liefert keinen sinnvollen Plan → gescheitert)
        key = admin.call("geist.ziel", {"text": "Teste das Zielsystem"})["key"]
        wait_for(lambda: any(z["key"] == key and z["status"] in ("erreicht", "gescheitert")
                             for z in admin.call("geist.zustand")["ziele"]), 90)
        assert script("geist")["running"]
    finally:
        admin.close()
