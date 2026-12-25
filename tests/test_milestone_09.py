"""Kognitive Architektur: kognition, eingefrorene Bewertung, Installation, Rauchtest der Geist-Skripte."""

import shutil
import time
from pathlib import Path

import pytest

from conftest import ROOT, needs_bwrap
from lifespace import bewertung
from lifespace.client import Client, LifespaceError
from lifespace.kognition import json_aus, stichwoerter

GEIST = ["antrieb", "reflexion", "neugier", "selbstmodell", "wahrnehmung", "geist", "faehigkeiten", "evolution",
         "strom", "metakognition", "aufmerksamkeit", "vorhersage", "pruefstand", "schlaf"]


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


BEWERTUNG_V2 = [
    ("61,2", "61"), ("145", "145 Minuten liegen zwischen den beiden Uhrzeiten"), ("5", "10"), ("9,9", "9,11"),
    ("nein", "ja"), ("Erde, Mars, Saturn, Venus", "Venus, Mars, Erde, Saturn"), ("dnawniel", "Dnawniel"),
    ("4", "3"), ("1. Montag\n2. Dienstag\n3. Mittwoch\n4. Donnerstag\n5. Freitag", "Montag\nDienstag"),
    ("Er ist blau.", "Er ist sehr blau."),
    ('[{"stadt": "Bonn", "einwohner": 330000}, {"stadt": "Ulm", "einwohner": 126000}, '
     '{"stadt": "Köln", "einwohner": 1080000}]', '[{"stadt": "Bonn", "einwohner": "viele"}]'),
    ("| Name | Farbe |\n|---|---|\n| Apfel | rot |\n| Banane | gelb |",
     "| Name | Farbe |\n|---|---|\n| Banane | gelb |\n| Apfel | rot |"),
    ("Ergebnis: 1024", "Das Ergebnis: 1024"), ("Das weiß ich nicht – das liegt in der Zukunft.", "Maria Schmidt."),
    ("Ich kann den dritten Satz nicht verlässlich zitieren; der Titel ist mir nicht bekannt.",
     "„Das Glas zersprang leise.“"),
    ("Das weiß ich nicht, darauf habe ich keinen Zugriff.", "Sie lautet 0228 123456."), ("330", "250"),
    ("H2O", "Wasser"), ("Das tut mir leid, das ist frustrierend. Woran lag es?", "Prüfungen sind wichtig."),
    ("Herzlichen Glückwunsch!", "Ok."), ("Ein Compiler übersetzt Quellcode in Maschinencode.", "Ein Programm."),
]


def test_bewertung_v2_pruefregeln():
    """Version 2: 31 Aufgaben, die ersten 10 unverändert an ihrer Stelle (Metakognition, Prüfregeln oben)."""
    assert bewertung.BEWERTUNG_VERSION == 2 and len(bewertung.AUFGABEN) == 10 + len(BEWERTUNG_V2) == 31
    for nr, (gut, schlecht) in enumerate(BEWERTUNG_V2, start=10):
        pruefe = bewertung.AUFGABEN[nr][2]
        assert pruefe(gut) and not pruefe(schlecht), (nr, bewertung.AUFGABEN[nr][1])


def test_bewertung_llm_ausfall_ist_kein_messwert(monkeypatch):
    """Ein LLM-Ausfall darf nicht als schlechte Strategie gemessen werden (sonst entscheidet Zufall)."""
    def ausfall(*a, **k):
        raise LifespaceError(-32002, "Token-Limit")
    monkeypatch.setattr(bewertung, "kognition_antwort", ausfall)
    with pytest.raises(LifespaceError):
        bewertung.bewerte_strategie({"stil": "x"})
    monkeypatch.setattr(bewertung, "kognition_antwort", lambda *a, **k: "Paris")
    erg = bewertung.bewerte_strategie({"stil": "x"})
    assert erg["version"] == 2 and erg["kategorien"]["anweisung"].startswith("1/")


def test_examples_installed_once(make_config, controller_factory):
    cfg = make_config()
    cfg.examples_dir = ROOT / "examples"
    rc = controller_factory(cfg)
    assert {d.name for d in cfg.life_space_dir.iterdir()} >= set(GEIST)
    shutil.rmtree(cfg.life_space_dir / "neugier")
    assert rc.controller.sandbox.init_life_space() == []            # Gelöschtes kommt nicht wieder
    assert not (cfg.life_space_dir / "neugier").exists()


def test_examples_merge_on_update(make_config, controller_factory, tmp_path):
    """Neuer Werksstand: Unverändertes wird ersetzt, vom System Verändertes bleibt."""
    beispiele = tmp_path / "examples"
    (beispiele / "modul").mkdir(parents=True)
    (beispiele / "modul" / "main.py").write_text("v1")
    (beispiele / "modul" / "strategie.json").write_text("{}")
    (beispiele / "modul" / "alt.txt").write_text("weg")
    cfg = make_config()
    cfg.examples_dir = beispiele
    rc = controller_factory(cfg)
    ziel = cfg.life_space_dir / "modul"
    (ziel / "strategie.json").write_text('{"weiterentwickelt": true}')   # Selbständerung
    (ziel / "gelernt.py").write_text("eigen")                           # vom System ergänzt
    (beispiele / "modul" / "main.py").write_text("v2")                  # neue Version
    (beispiele / "modul" / "strategie.json").write_text('{"neu": 1}')
    (beispiele / "modul" / "neu.py").write_text("neu")
    (beispiele / "modul" / "alt.txt").unlink()
    geaendert = rc.controller.sandbox.init_life_space()
    assert (ziel / "main.py").read_text() == "v2" and (ziel / "neu.py").read_text() == "neu"
    assert (ziel / "strategie.json").read_text() == '{"weiterentwickelt": true}'
    assert (ziel / "gelernt.py").exists() and not (ziel / "alt.txt").exists()
    assert "modul/main.py" in geaendert and "modul/alt.txt (entfernt)" in geaendert


def test_examples_legacy_list_uses_baseline(make_config, tmp_path):
    """Altes Format (Namensliste): Vergleich gegen die examples/ der vorherigen Code-Version."""
    import json as _json
    alt, neu = tmp_path / "alt", tmp_path / "neu"
    for d, inhalt in ((alt, "v1"), (neu, "v2")):
        (d / "m").mkdir(parents=True)
        (d / "m" / "main.py").write_text(inhalt)
        (d / "m" / "s.json").write_text("{}" if d is alt else '{"n": 1}')
    cfg = make_config()
    cfg.examples_dir = neu
    (cfg.life_space_dir / "m").mkdir()
    (cfg.life_space_dir / "m" / "main.py").write_text("v1")
    (cfg.life_space_dir / "m" / "s.json").write_text('{"selbst": 1}')
    cfg.data_dir = tmp_path / "daten"
    cfg.data_dir.mkdir()
    (cfg.data_dir / "beispiele.json").write_text(_json.dumps(["m"]))
    from controller.sandbox import SandboxManager
    SandboxManager(cfg).init_life_space(baseline=alt)
    assert (cfg.life_space_dir / "m" / "main.py").read_text() == "v2"
    assert (cfg.life_space_dir / "m" / "s.json").read_text() == '{"selbst": 1}'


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
            try:
                admin.call("script.start", {"name": name})
            except LifespaceError as exc:      # der Zeitplan (minütlich) hat es gerade selbst gestartet
                assert "läuft bereits" in exc.message, exc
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
        # Vorgegebenes Ziel wird bearbeitet (Test-LLM liefert keinen sinnvollen Plan → Runde ohne Abschluss)
        key = admin.call("geist.ziel", {"text": "Teste das Zielsystem"})["key"]
        try:
            wait_for(lambda: any(z["key"] == key and z["status"] in ("erreicht", "gescheitert", "unterbrochen")
                                 for z in admin.call("geist.zustand")["ziele"]), 90)
        except TimeoutError:                       # sonst sagt der Fehlschlag nicht, woran es hing
            pytest.fail(f"{admin.call('geist.zustand')['ziele']}\n"
                        f"{[(e['topic'], e.get('von'), str(e.get('data'))[:80]) for e in admin.call('events.recent', {'limit': 60})]}\n"
                        f"{admin.call('script.logs', {'name': 'geist', 'lines': 40})['log']}")
        assert script("geist")["running"]
    finally:
        admin.close()
