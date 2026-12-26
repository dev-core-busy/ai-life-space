"""Bewusstseins-orientierte Architektur: Ereignis-Zustellung, Prüfstand, Injektion, Dauerbetrieb."""

import shutil
import threading
import time
import uuid

import pytest

import lifespace
from conftest import ROOT, needs_bwrap
from lifespace import indikatoren
from lifespace import kognition as kg
from lifespace.client import Client, LifespaceError
from controller.store import SHARED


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
    kg.setze_selbst("vorhersage", {"ueberraschung_mittel": 0.4, "trend": -0.05, "proben": 40, "kontingenzen": 3,
                                   "kontingenz_trefferquote": 0.7, "kontingenz_proben": 12,
                                   "fenster": [0.5, 0.48, 0.45, 0.4, 0.38, 0.35]})
    ext.controller.store.mem_set(SHARED, "selbst:innensicht", {})
    lifespace.memory.set("metrik:metakognition", {"anzahl": 12, "brier": 0.18, "trefferquote": 0.5}, geteilt=True)
    lifespace.memory.set("metrik:workspace", {"broadcasts": 20, "rekurrent": 5}, geteilt=True)
    e = indikatoren.bewerte({"ausgewaehlt": True, "konkurrenten": 2, "aufgegriffen": True, "rekurrent": False,
                             "introspektion": True})
    stufe = {k: v["stufe"] for k, v in e.items()}
    assert stufe["AST-1 Aufmerksamkeitsschema"] == "kausal"          # 0,7 > Grundrate 0,5
    assert stufe["HOT-2 Metakognition"] == "kausal"
    assert stufe["PP-1 Vorhersage und Überraschung"] == "kausal"
    assert stufe["AE-2 Handlungsfolgen (Embodiment)"] == "kausal"
    assert stufe["GWT-3 globale Verbreitung"] == "kausal" and stufe["Introspektion mit Ground Truth"] == "kausal"
    assert stufe["RPT-1 Rekurrenz"] == "nominell"                    # nicht durch Injektion belegt
    assert stufe["IIT (integrierte Information)"] == "ausgeschlossen"   # prinzipbedingt, zählt nicht zu „gesamt“
    z = indikatoren.pruefen(mit_injektion=False)
    assert z["ausgeschlossen"] == 1 and z["gesamt"] == len(z["indikatoren"]) - 1
    assert z["kausal"] + z["nominell"] + z["fehlt"] == z["gesamt"]
    kg.setze_selbst("aufmerksamkeit", {"trefferquote": 0.4, "verlauf": ["dialog"] * 12, "gewichte": {}})
    assert indikatoren.bewerte()["AST-1 Aufmerksamkeitsschema"]["stufe"] == "nominell"   # nicht besser als Grundrate
    # Metakognition ohne Unterscheidungsvermögen: 85 % richtig, Brier 0,13 < 0,25 – aber nicht besser als 0,85·0,15
    lifespace.memory.set("metrik:metakognition", {"anzahl": 50, "brier": 0.13, "trefferquote": 0.85}, geteilt=True)
    kg.setze_selbst("vorhersage", {"ueberraschung_mittel": 0.4, "trend": -0.05, "proben": 2,
                                   "kontingenz_trefferquote": 1.0, "kontingenz_proben": 1, "kontingenzen": 1})
    e = indikatoren.bewerte({"ausgewaehlt": True, "konkurrenten": 0})
    assert e["HOT-2 Metakognition"]["stufe"] != "kausal"
    assert e["PP-1 Vorhersage und Überraschung"]["stufe"] != "kausal"     # zu wenige Ereignisse
    assert e["AE-2 Handlungsfolgen (Embodiment)"]["stufe"] != "kausal"   # ein Treffer reicht nicht
    assert e["GWT-2 Engpass mit Auswahl"]["stufe"] != "kausal"           # ohne Konkurrenz kein Engpass
    e = indikatoren.bewerte({"ausgewaehlt": True, "konkurrenten": 3, "ablenker_zuerst": True})
    assert e["GWT-2 Engpass mit Auswahl"]["stufe"] != "kausal"           # der schwächere Reiz kam zuerst durch


def test_lerntrend_streng():
    # live: mittlere Überraschung 0,003 mit Trend −0,002 galt als „lernt“
    assert not indikatoren.lerntrend([0.004, 0.003, 0.003, 0.002, 0.002, 0.001])["lernt"]
    assert not indikatoren.lerntrend([0.5, 0.4, 0.3])["lernt"]                        # zu wenige Fenster
    assert not indikatoren.lerntrend([0.5, 0.52, 0.49, 0.5, 0.51, 0.48])["lernt"]     # Rauschen
    assert indikatoren.lerntrend([0.5, 0.48, 0.45, 0.4, 0.38, 0.35])["lernt"]
    assert not indikatoren.lerntrend("kaputt")["lernt"] and not indikatoren.lerntrend([True, "x", None, {}])["lernt"]


def test_homoeostase_zaehlt_erholungen():
    t = 1_000_000.0
    verlauf = [[t, 0.7], [t + 3600, 0.45], [t + 7200, 0.8], [t + 95000, 0.5], [t + 99000, 0.9], [t + 100000, 0.85]]
    assert indikatoren.homoeostase(verlauf)["erholungen"] == 1      # die zweite Erholung kam erst nach über 24 h
    assert indikatoren.homoeostase("kaputt") == {"erholungen": 0, "proben": 0}


def test_strenge_indikatoren(ext):
    kg.setze_selbst("antrieb", {"verlauf": [[i * 3600.0, 0.8 if i % 2 == 0 else 0.5] for i in range(12)],
                                "gesaettigt": {"wachstum": 0}})
    ext.controller.store.mem_set(SHARED, "selbst:innensicht", {"introspektion": {
        "injiziert": 24, "kontrolle": 24, "treffer": 12, "fehlalarme": 3, "benannt": 4}})
    kg.setze_selbst("biografie", "Ich bin ein Testsystem.")
    kg.setze_selbst("biografie_pruefung", {"widersprueche": ["Zahl 0,319 steht in keinem Messwert"]})
    e = indikatoren.bewerte()
    assert e["Homöostase (Regelung der Bedürfnisse)"]["stufe"] == "kausal"
    assert e["Introspektion mit privilegiertem Zugang"]["stufe"] == "kausal"          # 50 % gegen 12,5 % Fehlalarme
    assert e["Selbstmodell / Autobiografie"]["stufe"] == "nominell"                  # widerspricht den Messwerten
    kg.setze_selbst("antrieb", {"verlauf": [], "gesaettigt": {"wachstum": time.time() - 2 * 86400}})
    ext.controller.store.mem_set(SHARED, "selbst:innensicht", {"introspektion": {
        "injiziert": 24, "kontrolle": 24, "treffer": 6, "fehlalarme": 5}})
    with pytest.raises(LifespaceError, match="nur der Controller"):
        kg.setze_selbst("innensicht", {"introspektion": {"injiziert": 99}})        # Skripte können es nicht fälschen
    e = indikatoren.bewerte()
    assert e["Homöostase (Regelung der Bedürfnisse)"]["stufe"] == "nominell"
    assert "am Anschlag: wachstum" in e["Homöostase (Regelung der Bedürfnisse)"]["beleg"]
    assert e["Introspektion mit privilegiertem Zugang"]["stufe"] == "nominell"        # kaum über Fehlalarmen


@needs_bwrap
def test_injection_reaches_workspace(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    for name in ("geist", "strom", "aufmerksamkeit"):
        shutil.copytree(ROOT / "examples" / name, cfg.life_space_dir / name)
    # data_dir (und damit die Skript-Logs) teilen sich alle Tests eines Workers: nur Meldungen
    # NACH diesem Start zählen – sonst gilt das „Geist bereit“ eines früheren Tests.
    logdatei = cfg.log_dir / "geist.log"
    vorher = logdatei.read_text(errors="replace").count("Geist bereit") if logdatei.exists() else 0
    server = controller_factory(cfg).controller.ipc
    erkennen = server.identify                   # dieser Test ist der Prüfstand: Nur er darf im Dialog Fragen stellen
    monkeypatch.setattr(server, "identify", lambda pid: erkennen(pid) or "pruefstand")
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    monkeypatch.setattr(lifespace.events, "_registered_on", None)
    admin = Client(str(cfg.admin_socket))
    try:
        # Erst einspeisen, wenn der Arbeitsbereich wirklich lauscht – unter Last (Aktualisierung im
        # laufenden Container, Suite parallel) braucht der Start deutlich länger als lokal.
        end = time.time() + 120
        bereit = lambda: logdatei.exists() and logdatei.read_text(errors="replace").count("Geist bereit") > vorher  # noqa: E731
        while not bereit():
            assert time.time() < end, admin.call("script.logs", {"name": "geist"})["log"]
            time.sleep(0.2)
        r = indikatoren.injektionstest(timeout=60, nachlauf=3)
        assert r["ausgewaehlt"] and r["introspektion"] is not None, (     # Test-LLM kennt das Codewort nicht
            r, admin.call("script.logs", {"name": "geist", "lines": 40})["log"])
        att = admin.call("geist.zustand")["aufmerksamkeit"]
        assert att and att["verlauf"]                                   # Aufmerksamkeitsmodell hat reagiert
        # Der unterlegene Reiz steht (ohne Inhalt) in der Verbreitung, und das Modell hat daraus eine Vorhersage gemacht.
        # Das Gedächtnis teilen sich alle Tests eines Workers: Auch deren Ziele können hier noch warten.
        d = next(e["data"] for e in admin.call("events.recent", {"limit": 500})
                 if e["topic"] == "ws.broadcast" and r["code"] in e["data"]["inhalt"] and e["data"]["quelle"] != "strom")
        assert "test" in [w["typ"] for w in d["wartend"]] and "Nebenreiz" not in str(d["wartend"])
        assert isinstance(d["ziele"], int) and 0 <= d["zielrunde_s"] <= 600
        end = time.time() + 20
        while not admin.call("geist.zustand")["aufmerksamkeit"]["ablauf"]["warteschlange"]["proben"]:
            assert time.time() < end
            time.sleep(0.2)
    finally:
        admin.close()
        if lifespace.client._default:          # fehlt, wenn schon das Warten auf den Geist scheitert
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


@needs_bwrap
def test_dauerlaeufer_der_sich_gleich_beendet_wird_nicht_endlos_belebt(make_config, controller_factory):
    """Live: sechs Skripte starteten alle 5 Minuten, taten nichts und beendeten sich."""
    import os
    cfg = make_config()
    d = cfg.life_space_dir / "leerlauf"
    d.mkdir()
    (d / "main.sh").write_text("true\n")
    (d / "skript.yaml").write_text("autostart: true\n")
    rc = controller_factory(cfg)
    sb = rc.controller.sandbox

    def fertig():
        while sb.runs["leerlauf"].running:
            time.sleep(0.05)
        time.sleep(0.1)
    fertig()
    belebt = []
    for _ in range(5):
        belebt += rc.run(sb.revive(pause_s=0))
        fertig()
    assert belebt == ["leerlauf"] * 2 and sb.leerlauf("leerlauf")                 # drei Versuche, dann Ruhe
    assert "nicht mehr laufend neu gestartet" in sb.tail_log("leerlauf", 50)
    assert rc.controller.lebenszyklus.befund("leerlauf", 0, time.time()).startswith("leerlauf")
    spaeter = time.time() + 5
    (d / "main.sh").write_text("sleep 60\n")
    os.utime(d / "main.sh", (spaeter, spaeter))
    assert rc.run(sb.revive(pause_s=0)) == ["leerlauf"]                           # geändert: neuer Versuch


@needs_bwrap
def test_ereignis_waehrend_der_arbeit_geht_nicht_verloren(make_config, controller_factory):
    cfg = make_config()
    for name in ("haken_selbst", "haken_werk"):
        d = cfg.life_space_dir / name
        d.mkdir()
        (d / "main.py").write_text("import time, lifespace\nn = lifespace.events.trigger()['data']['n']\ntime.sleep(0.5)\n"
                                   "open('gesehen.txt', 'a').write(f'{n} ')\n")
        (d / "skript.yaml").write_text("ausloeser: [haken.*]\n")
    rc = controller_factory(cfg)
    ctl = rc.controller

    def gesehen(name):
        p = cfg.life_space_dir / name / "gesehen.txt"
        return p.read_text().split() if p.exists() else []
    ctl.store.herkunft_setzen("haken_selbst", "selbst", "geist", "")
    for n in range(3):
        rc.run(ctl.events.publish("haken.zug", {"n": n}, von="controller"))
    ende = time.time() + 15
    while time.time() < ende and len(gesehen("haken_selbst")) < 3:
        time.sleep(0.1)
    assert gesehen("haken_selbst") == ["0", "1", "2"]                             # eins nach dem anderen
    assert gesehen("haken_werk") == ["0"]                                         # Werksstand: Auslassen ist gewollt


@needs_bwrap
def test_unterricht_startet_keine_selbst_entwickelten_auswerter(make_config, controller_factory):
    cfg = make_config()
    d = cfg.life_space_dir / "auswerter"
    d.mkdir()
    (d / "main.py").write_text("pass\nprint(1)\n")
    (d / "skript.yaml").write_text("ausloeser: [dialog.antwort]\n")
    rc = controller_factory(cfg)
    ctl, gestartet = rc.controller, []
    ctl.store.herkunft_setzen("auswerter", "selbst", "geist", "")

    async def merken(name, mf, event):
        gestartet.append((name, event["data"]["an"]))
    ctl._durch_ereignis = merken
    for an in ("vertretung", "erzieher", "schule", "pruefstand", "mensch"):
        rc.run(ctl.events.publish("dialog.antwort", {"an": an, "text": "x", "stumm": True}, von="geist"))
    ende = time.time() + 5
    while time.time() < ende and not gestartet:
        time.sleep(0.05)
    ctl.store._q("DELETE FROM dialog WHERE topic='dialog.antwort' AND daten LIKE '%\"text\": \"x\"%'")
    assert [a for n, a in gestartet if n == "auswerter"] == ["mensch"]


def test_leeres_programm():
    from controller.manifest import leeres_programm
    for leer in ("", "\n# nur ein Kommentar\n", '"""Doku"""\n', "pass\n"):
        assert leeres_programm(leer)
    for voll in ("print(1)", "import os", "def ("):
        assert not leeres_programm(voll)


def test_next_cron_run():
    from datetime import datetime
    from controller.cron import naechster, parse
    assert naechster(parse("*/30 * * * *"), datetime(2026, 12, 12, 14, 7, 30)) == datetime(2026, 12, 12, 14, 30)
    assert naechster(parse("30 3 * * *"), datetime(2026, 12, 12, 14, 0)) == datetime(2026, 12, 13, 3, 30)


def test_removed_example_archived_and_start_view(make_config, controller_factory, tmp_path):
    beispiele = tmp_path / "examples"
    for name, manifest in (("alt", ""), ("dauer", "autostart: true\n"), ("plan", "zeitplan: '*/30 * * * *'\n"),
                           ("reiz", "ausloeser: [tuer.*]\n")):
        (beispiele / name).mkdir(parents=True)
        (beispiele / name / "main.sh").write_text("sleep 30\n")
        (beispiele / name / "skript.yaml").write_text(manifest or "neustart: nie\n")
    cfg = make_config()
    cfg.data_dir = tmp_path / "daten"
    cfg.examples_dir = beispiele
    rc = controller_factory(cfg)
    (cfg.life_space_dir / "alt" / "eigen.txt").write_text("vom System angelegt")
    shutil.rmtree(beispiele / "alt")                                   # aus dem Werksstand entfernt
    geaendert = rc.controller.sandbox.init_life_space()
    assert not (cfg.life_space_dir / "alt").exists()
    archiv = list((cfg.data_dir / "archiv").glob("alt-*"))
    assert archiv and (archiv[0] / "eigen.txt").exists() and any("archiviert" in g for g in geaendert)
    start = {s["name"]: s["start"] for s in rc.controller._scripts_view()}
    assert start["dauer"][0]["art"] == "dauerhaft"
    assert start["plan"][0]["art"] == "zeitplan" and start["plan"][0]["naechster"]
    assert start["reiz"][0] == {"art": "ereignis", "themen": ["tuer.*"]}


def test_feedback_loop_brakes(ext):
    """Tagesgrenze für eigene Ziele, Einsichten-Obergrenze, Aufräumen ins Archiv."""
    import time as _t
    grenze = kg.eigene_ziele_pro_tag()
    assert grenze == kg.EIGENE_ZIELE_PRO_TAG                          # Standard der Einstellung
    admin = Client(str(ext.cfg.admin_socket))
    try:
        # Das Gedächtnis teilen sich alle Tests eines Workers – der Tageszähler kann schon angebrochen sein,
        # und andere Tests können schon Ziele aus „neugier“ angelegt haben
        admin.call("geist.aufraeumen", {"ziele_quellen": ["neugier"], "einsichten_max": 1000})
        lifespace.memory.set(f"metrik:eigene_ziele:{_t.strftime('%Y-%m-%d')}", 0, geteilt=True)
        keys = [kg.ziel_anlegen(f"Ziel {i}", quelle="neugier") for i in range(grenze + 3)]
        assert all(keys[:grenze]) and keys[-1] is None
        assert kg.ziel_anlegen("vom Menschen", quelle="mensch")             # Menschen sind nicht begrenzt
        for i in range(kg.EINSICHTEN_MAX + 5):
            kg.einsicht_operation({"op": "ADD", "text": f"Einsicht {i}"})
        assert kg.einsichten_begrenzen() == 5 and len(lifespace.memory.keys("einsicht:", geteilt=True)) == kg.EINSICHTEN_MAX
        assert len(lifespace.memory.keys("archiv:einsicht:", geteilt=True)) == 5
        r = admin.call("geist.aufraeumen", {"ziele_quellen": ["neugier"], "einsichten_max": 50})
        assert r == {"ziele_archiviert": grenze, "einsichten_archiviert": 10}
        assert all(z.get("quelle") == "mensch" for z in kg.ziele(None, 100))
    finally:
        admin.close()


def test_neuversuche_tagesgrenze_im_controller(ext):
    """Die Grenze für Neuversuche gescheiterter Ziele kommt aus dem SDK, nicht vom Wert des Skripts."""
    tag = f"metrik:neuversuche:test-{uuid.uuid4().hex}"
    werte = [lifespace.memory.erhoehen(tag, 1, 999, geteilt=True) for _ in range(kg.NEUVERSUCHE_PRO_TAG + 2)]
    assert werte == list(range(1, kg.NEUVERSUCHE_PRO_TAG + 1)) + [None, None]
    # Ende zu Ende mit echtem Gedächtnis: neue Fähigkeit seit dem Scheitern → Neuversuch
    key = f"ziel:test-{uuid.uuid4().hex}"
    stand = kg.ziel_stand()
    lifespace.memory.set(key, {"text": "x", "status": "gescheitert", "quelle": "mensch", "erledigt": kg.jetzt() - 2 * 86400,
                               "ergebnis": "nicht geschafft", "stand": {**stand, "faehigkeiten": []}}, geteilt=True)
    vorher = lifespace.memory.get("selbst:faehigkeiten", None, geteilt=True)
    try:
        kg.setze_selbst("faehigkeiten", [{"name": f"neu_{uuid.uuid4().hex[:6]}"}])
        z = lifespace.memory.get(key, geteilt=True)
        gruende = kg.neuversuch_faellig(key, z, {})
        assert gruende and gruende[0].startswith("neue Fähigkeiten")
        assert kg.neuversuch_starten(key, z, gruende)
        assert lifespace.memory.get(key, geteilt=True)["status"] == "offen"
    finally:
        kg.setze_selbst("faehigkeiten", vorher or [])


def test_tagesgrenze_ist_einstellung_und_wird_im_controller_durchgesetzt(ext, tmp_path):
    ext.cfg.config_path = tmp_path / "controller.toml"            # nie die echte Konfiguration beschreiben
    ext.cfg.secrets_path = tmp_path / "secrets.toml"
    admin = Client(str(ext.cfg.admin_socket))
    try:
        assert admin.call("config.get")["geist"] == {"eigene_ziele_pro_tag": 10, "semantische_suche": False,
                                                     "innensicht": False, "erzieher": False,
                                                     "erzieher_sitzungen_pro_tag": 2, "erzieher_wechsel": 5,
                                                     "vertretung": False, "vertretung_pro_tag": 4}
        assert admin.call("config.set", {"geist": {"eigene_ziele_pro_tag": 3}})["geist"]["eigene_ziele_pro_tag"] == 3
        assert kg.eigene_ziele_pro_tag() == 3
        tag = f"metrik:eigene_ziele:test-{uuid.uuid4().hex}"
        # Ein Skript, das einen höheren Höchstwert schickt, kommt trotzdem nur bis zur Einstellung
        werte = [lifespace.memory.erhoehen(tag, 1, 999, geteilt=True) for _ in range(5)]
        assert werte == [1, 2, 3, None, None]
        assert "eigene_ziele_pro_tag = 3" in ext.cfg.config_path.read_text()
        with pytest.raises(LifespaceError):
            admin.call("config.set", {"geist": {"eigene_ziele_pro_tag": 500}})
        assert kg.eigene_ziele_pro_tag() == 3                          # ungültiger Wert ändert nichts
    finally:
        admin.call("config.set", {"geist": {"eigene_ziele_pro_tag": 10}})
        admin.close()


def test_llm_und_internet_lassen_sich_abschalten(ext, tmp_path):
    ext.cfg.config_path = tmp_path / "controller.toml"            # nie die echte Konfiguration beschreiben
    ext.cfg.secrets_path = tmp_path / "secrets.toml"
    admin = Client(str(ext.cfg.admin_socket))
    try:
        assert kg.eingeschaltet("llm") and admin.call("controller.status")["llm"]["eingeschaltet"]
        admin.call("config.set", {"llm": {"aktiv": False}, "internet": {"aktiv": False}})
        s = admin.call("controller.status")
        assert s["llm"]["eingeschaltet"] is False and s["internet"]["aktiv"] is False
        assert not kg.eingeschaltet("llm") and not kg.eingeschaltet("internet")
        with pytest.raises(LifespaceError, match="LLM ist abgeschaltet"):
            lifespace.llm.chat([{"role": "user", "content": "Hallo"}])
        with pytest.raises(LifespaceError, match="Internetzugang ist abgeschaltet"):
            lifespace.web.search("Hallo")
        admin.call("config.set", {"llm": {"aktiv": True}})
        assert lifespace.llm.chat([{"role": "user", "content": "Hallo"}])["content"]
        llm = admin.call("controller.status")["llm"]
        assert llm["genutzt"] and llm["aktivitaet"]["zuletzt"]["wer"]
    finally:
        admin.call("config.set", {"llm": {"aktiv": True}, "internet": {"aktiv": True}})
        admin.close()
