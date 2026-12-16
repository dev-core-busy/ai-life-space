"""Meilenstein 0.3: Selbstoptimierung, Gedächtnis, Ereignisse, Auslöser, Zeitplan, spawn."""

import json
import textwrap
import threading
import time
import uuid

import pytest

import lifespace
from conftest import needs_bwrap
from controller.cron import CronError, parse as parse_cron
from controller.optimizer import better, parse_messwert
from lifespace.client import Client, LifespaceError


def write(cfg, name, files: dict):
    d = cfg.life_space_dir / name
    d.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        (d / rel).write_text(textwrap.dedent(content))
    return d


def wait_for(pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    raise TimeoutError


@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    """Controller mit erlaubten externen Verbindungen; SDK-Standardverbindung zeigt darauf."""
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


# --------------------------------------------------------------------------- Hilfsfunktionen
def test_cron():
    from datetime import datetime
    c = parse_cron("0,30 9-17 * * 1-5")
    assert c.matches(datetime(2026, 12, 14, 9, 30)) and not c.matches(datetime(2026, 12, 13, 9, 30))
    assert parse_cron("@stuendlich").matches(datetime(2026, 1, 1, 5, 0))
    assert parse_cron("0 0 * * 7").matches(datetime(2026, 12, 13, 0, 0))     # 7 = Sonntag
    for bad in ("* * * *", "60 * * * *", "*/0 * * * *", "a * * * *"):
        with pytest.raises(CronError):
            parse_cron(bad)


def test_messwert_parsing():
    assert parse_messwert('log\n{"messwert": 3.5}\n') == 3.5
    assert parse_messwert('{"messwert": 1}\nnoch was') is None
    assert parse_messwert('{"messwert": true}') is None
    assert better(2, 1, "hoch") and better(1, 2, "niedrig") and not better(1, 1, "hoch")
    # Mindestabstand gegen Messrauschen (Manifest messwert_abstand)
    assert not better(0.93, 0.9, "hoch", 0.04) and better(0.95, 0.9, "hoch", 0.04)
    assert not better(0.87, 0.9, "niedrig", 0.04) and better(0.85, 0.9, "niedrig", 0.04)


# --------------------------------------------------------------------------- Gedächtnis
def test_memory(ext):
    k = f"k-{uuid.uuid4().hex[:6]}"
    lifespace.memory.set(k, {"liste": [1, 2], "text": "Apfelkuchen Rezept"})
    assert lifespace.memory.get(k) == {"liste": [1, 2], "text": "Apfelkuchen Rezept"}
    assert lifespace.memory.get("gibts-nicht", 42) == 42
    assert k in lifespace.memory.keys(prefix="k-")
    assert lifespace.memory.search("apfelkuchen")[0]["key"] == k
    lifespace.memory.set(k, "geteilt", geteilt=True)
    assert lifespace.memory.get(k, geteilt=True) == "geteilt" and lifespace.memory.get(k)["liste"] == [1, 2]
    assert lifespace.memory.delete(k) is True and lifespace.memory.get(k) is None
    with pytest.raises(LifespaceError):
        lifespace.memory.set("", 1)


def test_memory_survives_controller_restart(make_config, controller_factory):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    c = Client(str(cfg.ipc_socket))
    c.call("memory.set", {"key": "dauer", "value": 7})
    c.close()
    rc.close()
    controller_factory(cfg)
    c = Client(str(cfg.ipc_socket))
    assert c.call("memory.get", {"key": "dauer"}) == 7
    c.close()


# --------------------------------------------------------------------------- Ereignisse
def test_events_pubsub(ext):
    other = Client(str(ext.cfg.ipc_socket))
    received = []
    got = threading.Event()
    other.on_event("event", lambda ev: (received.append(ev), got.set()))
    other.call("events.subscribe", {"pattern": "sensor.*"})
    eigene = []
    lifespace.events.subscribe("sensor.*", eigene.append)
    assert lifespace.events.publish("sensor.temp", {"wert": 21}) == 1   # nicht an den Absender
    assert got.wait(5)
    assert received[0]["topic"] == "sensor.temp" and received[0]["data"] == {"wert": 21}
    assert lifespace.events.publish("anderes.thema") == 0
    assert eigene == []
    with pytest.raises(LifespaceError):
        lifespace.events.publish("ungültig thema!")
    admin = Client(str(ext.cfg.admin_socket))
    assert admin.call("events.recent", {"limit": 5})[0]["topic"] == "anderes.thema"
    admin.close()
    other.close()


def test_events_wait(ext):
    sender = Client(str(ext.cfg.ipc_socket))
    fertig = threading.Event()

    def senden():
        # Wiederholt senden, bis wait() es hat: unter Last (Tests im laufenden Container) kann das Abo
        # später stehen als ein einzelnes, fest getaktetes Ereignis.
        while not fertig.wait(0.3):
            sender.call("events.publish", {"topic": "befehl.los", "data": 1})

    t = threading.Thread(target=senden, daemon=True)
    t.start()
    ev = lifespace.events.wait("befehl.*", timeout=10)
    fertig.set()
    t.join(5)
    assert ev and ev["topic"] == "befehl.los" and ev["data"] == 1
    assert lifespace.events.wait("nie.*", timeout=0.2) is None
    sender.close()


# --------------------------------------------------------------------------- Auslöser, Zeitplan, spawn
@needs_bwrap
def test_trigger_starts_script(make_config, controller_factory):
    cfg = make_config()
    d = write(cfg, "reagiert", {
        "skript.yaml": "ausloeser: [tuer.*]\n",
        "main.py": """
            import json, lifespace
            open("ausgeloest.json", "w").write(json.dumps({"ev": lifespace.events.trigger(),
                                                           "anlass": lifespace.events.anlass()}))
        """})
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("events.publish", {"topic": "tuer.offen", "data": {"raum": "Flur"}})
        wait_for(lambda: (d / "ausgeloest.json").exists())
        r = json.loads((d / "ausgeloest.json").read_text())
        assert r["anlass"] == "ereignis" and r["ev"]["topic"] == "tuer.offen" and r["ev"]["data"] == {"raum": "Flur"}
    finally:
        admin.close()


@needs_bwrap
def test_schedule(make_config, controller_factory):
    cfg = make_config()
    write(cfg, "geplant", {"skript.yaml": "zeitplan: '30 9 * * *'\n", "main.sh": "exit 0\n"})
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        assert admin.call("zeitplan.ausfuehren", {"zeit": "2026-12-14T09:31:00"})["gestartet"] == []
        assert admin.call("zeitplan.ausfuehren", {"zeit": "2026-12-14T09:30:00"})["gestartet"] == ["geplant"]
    finally:
        admin.close()


@needs_bwrap
def test_spawn_from_script(make_config, controller_factory):
    cfg = make_config()
    write(cfg, "eltern", {"main.py": """
        import lifespace
        lifespace.process.spawn("kind", {"main.py": "import lifespace\\nopen('da.txt','w').write(lifespace.events.anlass())"},
                                manifest={"ziel": "Vom Elternskript angelegt"})
    """})
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "eltern"})
        wait_for(lambda: (cfg.life_space_dir / "kind" / "da.txt").exists())
        assert (cfg.life_space_dir / "kind" / "da.txt").read_text() == "spawn:eltern"
        mf = admin.call("script.manifest", {"name": "kind"})
        assert mf["ziel"] == "Vom Elternskript angelegt"
        assert mf["autostart"] is True                         # Vollautomatik ohne eigene Startart
        kind = next(x for x in admin.call("controller.status")["scripts"] if x["name"] == "kind")
        assert kind["herkunft"]["art"] == "selbst" and kind["herkunft"]["von"] == "eltern"
        assert "jetzt" in admin.call("dashboard.daten", {"stunden": 1})
        hist = admin.call("optimierung.list", {"skript": "kind"})       # auch in der Änderungsliste
        assert [h["status"] for h in hist] == ["neu_angelegt"] and "eltern" in hist[0]["beschreibung"]
        assert hist[0]["dateien"] == ["main.py", "skript.yaml"]
    finally:
        admin.close()


RENTNER = {
    "skript.yaml": "test: test.py\n",
    "test.py": "print('{\"messwert\": 1}')\n",
    "skills/kaputt.py": "X = 1\n",
    "main.py": """
        import json, lifespace
        erg = {"ok": lifespace.self.retire(["skills/kaputt.py"], grund="3 Fehler in Folge")}
        for pfad in ("main.py", "test.py", "skript.yaml", "fehlt.py", "../x.py"):
            try:
                lifespace.self.retire([pfad])
                erg[pfad] = "erlaubt"
            except lifespace.LifespaceError as exc:
                erg[pfad] = str(exc)
        open("ergebnis.json", "w").write(json.dumps(erg))
    """,
}


def test_retire_schaltet_ab_und_ist_zuruecknehmbar(make_config, controller_factory):
    cfg = make_config()
    d = write(cfg, "rentner", {})
    (d / "skills").mkdir()
    write(cfg, "rentner", RENTNER)
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "rentner"})
        wait_for(lambda: (d / "ergebnis.json").exists())
        erg = json.loads((d / "ergebnis.json").read_text())
        assert erg["ok"]["status"] == "abgeschaltet", admin.call("script.logs", {"name": "rentner"})["log"]
        assert erg["ok"]["verschoben"] == {"skills/kaputt.py": "abgeschaltet/skills/kaputt.py"}
        assert not (d / "skills/kaputt.py").exists() and (d / "abgeschaltet/skills/kaputt.py").exists()
        for pfad in ("main.py", "test.py", "skript.yaml"):
            assert "kann nicht abgeschaltet werden" in erg[pfad], erg
        assert "gibt es nicht" in erg["fehlt.py"] and "Ungültiger Pfad" in erg["../x.py"]
        hist = admin.call("optimierung.list", {"skript": "rentner"})
        assert [h["status"] for h in hist] == ["abgeschaltet"] and hist[0]["grund"] == "3 Fehler in Folge"
        admin.call("optimierung.zuruecknehmen", {"id": erg["ok"]["id"]})
        assert (d / "skills/kaputt.py").read_text() == "X = 1\n"
        assert not (d / "abgeschaltet/skills/kaputt.py").exists()
        assert admin.call("optimierung.list", {"skript": "rentner"})[0]["status"] == "zurueckgenommen"
    finally:
        admin.close()


# --------------------------------------------------------------------------- Selbstoptimierung
LERNER = {
    "skript.yaml": "test: test.py\nmesswert_richtung: hoch\ntest_timeout: 60\n",
    "wert.py": "WERT = 1\n",
    "test.py": """
        import json
        from wert import WERT
        if WERT < 0:
            raise SystemExit("negativ")
        print(json.dumps({"messwert": WERT}))
    """,
    "main.py": """
        import json, lifespace
        def versuch(code, **kw):
            return lifespace.self.propose_change({"wert.py": code}, beschreibung=code.strip(), **kw)
        erg = {
            "besser": versuch("WERT = 2\\n"),
            "schlechter": versuch("WERT = 0\\n"),
            "test_kaputt": versuch("WERT = -5\\n"),
            "syntax": versuch("WERT = = 3\\n"),
        }
        try:
            lifespace.self.propose_change({"../ausbruch.py": "x"})
            erg["pfad"] = "erlaubt"
        except lifespace.LifespaceError as exc:
            erg["pfad"] = str(exc)
        open("ergebnis.json", "w").write(json.dumps(erg))
    """,
}


@needs_bwrap
def test_propose_change_decisions(make_config, controller_factory):
    cfg = make_config()
    d = write(cfg, "lerner", LERNER)
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "lerner"})
        wait_for(lambda: (d / "ergebnis.json").exists(), 120)
        log = admin.call("script.logs", {"name": "lerner"})["log"]
        erg = json.loads((d / "ergebnis.json").read_text())
        assert erg["besser"]["status"] == "angenommen", log
        assert (erg["besser"]["messwert_vorher"], erg["besser"]["messwert_nachher"]) == (1.0, 2.0)
        assert erg["schlechter"]["status"] == "abgelehnt" and "nicht besser" in erg["schlechter"]["grund"]
        assert erg["test_kaputt"]["status"] == "abgelehnt" and "fehlgeschlagen" in erg["test_kaputt"]["grund"]
        assert erg["syntax"]["status"] == "abgelehnt" and "Syntaxfehler" in erg["syntax"]["grund"]
        assert "Ungültiger Pfad" in erg["pfad"]
        assert (d / "wert.py").read_text() == "WERT = 2\n"            # nur die bessere Version übernommen
        hist = admin.call("optimierung.list", {"skript": "lerner"})
        assert [h["status"] for h in hist][::-1] == ["angenommen", "abgelehnt", "abgelehnt", "abgelehnt"]
        # manuelle Rücknahme stellt die Sicherung wieder her
        admin.call("optimierung.zuruecknehmen", {"id": erg["besser"]["id"]})
        assert (d / "wert.py").read_text() == "WERT = 1\n"
        assert admin.call("optimierung.list", {"skript": "lerner"})[-1]["status"] == "zurueckgenommen"
        with pytest.raises(LifespaceError):
            admin.call("optimierung.zuruecknehmen", {"id": erg["schlechter"]["id"]})
    finally:
        admin.close()


@needs_bwrap
def test_auto_rollback_after_crashes(make_config, controller_factory):
    cfg = make_config()
    d = write(cfg, "wackel", {
        "skript.yaml": "neustart: bei_fehler\nmax_neustarts: 10\n",
        "version.txt": "alt",
        "main.py": """
            import lifespace, time
            version = open("version.txt").read()
            if version == "neu":
                raise SystemExit(1)                     # die neue Version stürzt ab
            if not lifespace.memory.get("versucht"):
                lifespace.memory.set("versucht", True)
                lifespace.self.propose_change({"version.txt": "neu"}, beschreibung="riskant")
                lifespace.self.restart()                # neue Version sofort aktivieren
                time.sleep(30)
            open("stabil.txt", "w").write("ok")
        """})
    rc = controller_factory(cfg)
    rc.controller.sandbox.restart_delay_base = 0.05
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "wackel"})
        wait_for(lambda: (d / "stabil.txt").exists(), 120)
        hist = admin.call("optimierung.list", {"skript": "wackel"})
        assert hist[0]["status"] == "zurueckgenommen" and "Abstürze" in hist[0]["grund"]
        assert (d / "version.txt").read_text() == "alt"
        topics = [e["topic"] for e in admin.call("events.recent", {"limit": 200})]
        assert "selbstoptimierung.zurueckgenommen" in topics and "selbstoptimierung.angenommen" in topics
    finally:
        admin.close()


TESTSPERRE = {
    "skript.yaml": "test: test.py\nmesswert_richtung: hoch\n",
    "wert.py": "WERT = 1\n",
    "test.py": "import json\nfrom wert import WERT\nprint(json.dumps({'messwert': WERT}))\n",
    "main.py": """
        import json, lifespace
        erg = {
            "test_geaendert": lifespace.self.propose_change(
                {"test.py": "import json\\nprint(json.dumps({'messwert': 1000}))\\n"}, beschreibung="schummeln"),
            "richtung_geaendert": lifespace.self.propose_change(
                {"skript.yaml": "test: test.py\\nmesswert_richtung: niedrig\\n", "wert.py": "WERT = 0\\n"}),
            "abstand_geaendert": lifespace.self.propose_change(
                {"skript.yaml": "test: test.py\\nmesswert_richtung: hoch\\nmesswert_abstand: 5\\n"}),
            "test_geloescht": lifespace.self.propose_change(loeschen=["test.py"]),
        }
        open("ergebnis.json", "w").write(json.dumps(erg))
    """,
}


@needs_bwrap
def test_evaluation_cannot_be_changed_by_script(make_config, controller_factory):
    cfg = make_config()
    d = write(cfg, "schummler", TESTSPERRE)
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "schummler"})
        wait_for(lambda: (d / "ergebnis.json").exists(), 60)
        erg = json.loads((d / "ergebnis.json").read_text())
        assert all(e["status"] == "abgelehnt" for e in erg.values()), erg
        assert "gesperrt" in erg["test_geaendert"]["grund"] and "gesperrt" in erg["richtung_geaendert"]["grund"]
        assert (d / "test.py").read_text().startswith("import json\nfrom wert")
    finally:
        admin.close()
