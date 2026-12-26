"""Lebenszyklus selbst entwickelter Skripte: Befund, Vorlage beim Entwickler, verbessern oder archivieren."""

import time
import uuid

import lifespace
from conftest import needs_bwrap
from controller import lebenszyklus as lz_mod
from controller.lebenszyklus import Lebenszyklus
from lifespace.client import Client, LifespaceError
from test_milestone_03 import wait_for, write
from test_ziele import lade

STUNDE = 3600


# --------------------------------------------------------------------------- Befund (ohne Controller)
def test_befunde():
    lz = Lebenszyklus(None, None, None, None, None)
    jetzt = lz.start + 30 * STUNDE
    assert lz.befund("x", lz.start, None, jetzt) == ""                                  # 30 h: noch nicht wirkungslos
    assert lz.befund("x", lz.start, None, lz.start + 80 * STUNDE).startswith("wirkungslos")
    assert lz.befund("x", lz.start, lz.start + 70 * STUNDE, lz.start + 80 * STUNDE) == ""  # hat kürzlich gewirkt
    for _ in range(lz_mod.ABSTURZ_MAX):
        lz.absturz("kaputt")
    assert lz.befund("kaputt", lz.start - STUNDE, time.time(), time.time()).startswith("kaputt: 3 Abstürze")
    for i in range(60):
        lz.aufruf("fehlerhaft", "memory.get", "error" if i % 2 else "ok")
    assert "30 von 60" in lz.befund("fehlerhaft", lz.start - STUNDE, time.time(), time.time())
    lz.start -= 3 * STUNDE                                                    # drei Stunden beobachtet
    for _ in range(3000):
        lz.aufruf("schleife", "events.subscribe", "ok")
    assert lz.befund("schleife", lz.start, time.time(), time.time()).startswith("unruhig")
    lz.aufruf("bote", "verbund.senden", "ok")
    lz.aufruf("bote@probe", "verbund.senden", "ok")                           # Probeläufe zählen nicht
    lz.aufruf("maler", "leinwand.erstellen", "ok")                            # seine Leinwand zeigt niemand: keine Wirkung
    lz.aufruf("redner", "lautsprecher.sagen", "ok")                           # Skripte sind stumm: keine Wirkung
    assert set(lz.wirkung_neu) == {"bote"}


# --------------------------------------------------------------------------- mit Controller
async def _abonnieren(c, thema):
    """Ein Empfänger für ``thema`` – erst damit bewirkt ein Ereignis etwas."""
    class Hoerer:
        script = "hoerer"

        async def notify(self, *a, **k):
            pass
    c.events.subscribe(Hoerer(), thema)


def eigenes_skript(cfg, rc):
    """Skript „eltern-…“ entwickelt „kind_…“ (ein Skript ohne jede Wirkung)."""
    sid = uuid.uuid4().hex[:6]
    eltern, kind = f"eltern{sid}", f"kind_{sid}"
    write(cfg, eltern, {"main.py": f"""
        import lifespace
        lifespace.process.spawn("{kind}", {{"main.py": "print('nichts')"}}, manifest={{"ziel": "Tut nichts"}})
    """})
    return eltern, kind


@needs_bwrap
def test_wirkungsloses_skript_wird_vorgelegt_verbessert_und_bewaehrt(make_config, controller_factory):
    cfg = make_config()
    rc = controller_factory(cfg)
    eltern, kind = eigenes_skript(cfg, rc)
    lz = rc.controller.lebenszyklus
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": eltern})
        # Erst wenn spawn ganz fertig ist (gestartet): Der Ordner existiert schon direkt nach mkdir, die Dateien
        # schreibt spawn danach – wer vorher archiviert, dem legt spawn den Ordner neu an (Fehlschlag beim Aktualisieren).
        wait_for(lambda: kind in rc.controller.sandbox.runs)
        assert rc.run(lz.pruefen(time.time())) == []                          # Schonfrist
        aenderungen = rc.run(lz.pruefen(time.time() + 80 * STUNDE))
        assert {"name": kind, "status": "pruefung"} == {k: v for k, v in aenderungen[0].items() if k != "befund"}
        vorlage = next(e for e in reversed(rc.controller.events.recent) if e["topic"] == "skript.pruefung")
        assert vorlage["data"]["entwickler"] == eltern and "print('nichts')" in vorlage["data"]["dateien"]["main.py"]
        assert vorlage["data"]["befund"].startswith("wirkungslos") and vorlage["von"] == "controller"
        status = next(x for x in admin.call("controller.status")["scripts"] if x["name"] == kind)
        assert status["lebenszyklus"]["status"] == "pruefung"
        assert rc.run(lz.pruefen(time.time() + 81 * STUNDE)) == []           # vorgelegt: nicht jede Stunde erneut
        # Nur der Entwickler entscheidet
        try:
            rc.run(lz.entscheiden(kind, "archivieren", "", None, "fremder"))
            raise AssertionError("Fremder durfte entscheiden")
        except lz_mod.LebenszyklusFehler as exc:
            assert "Entwickler" in str(exc)
        thema = f"probe.{kind}"
        rc.run(_abonnieren(rc.controller, thema))
        neu = f"import lifespace\nlifespace.events.publish('{thema}', {{'text': 'hallo'}})\n"
        assert rc.run(lz.entscheiden(kind, "verbessern", "meldet sich jetzt", {"main.py": neu}, eltern))["status"] == "eingereicht"
        wait_for(lambda: rc.controller.store.lz_alle()[kind]["status"] == "bewaehrung")
        assert (cfg.life_space_dir / kind / "main.py").read_text() == neu
        e = rc.controller.store.lz_alle()[kind]
        assert e["verbesserungen"] == 1
        hist = admin.call("optimierung.list", {"skript": kind})
        assert hist[0]["status"].startswith("angenommen") and "meldet sich jetzt" in hist[0]["beschreibung"]
        wait_for(lambda: kind in lz.wirkung_neu)                             # neue Fassung erreicht jemanden
        aenderungen = rc.run(lz.pruefen(time.time() + 25 * STUNDE))
        assert {"name": kind, "status": "bewaehrt"} in aenderungen
        assert rc.controller.store.lz_alle()[kind]["status"] == ""
    finally:
        admin.close()


@needs_bwrap
def test_archivieren_und_zurueckholen(make_config, controller_factory, monkeypatch):
    cfg = make_config()
    rc = controller_factory(cfg)
    eltern, kind = eigenes_skript(cfg, rc)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": eltern})
        # Erst wenn spawn ganz fertig ist (gestartet): Der Ordner existiert schon direkt nach mkdir, die Dateien
        # schreibt spawn danach – wer vorher archiviert, dem legt spawn den Ordner neu an (Fehlschlag beim Aktualisieren).
        wait_for(lambda: kind in rc.controller.sandbox.runs)
        erg = rc.run(rc.controller.lebenszyklus.entscheiden(kind, "archivieren", "kreist nur um sich", None, eltern))
        assert erg["status"] == "archiviert" and not (cfg.life_space_dir / kind).exists()
        assert kind not in [x["name"] for x in admin.call("controller.status")["scripts"]]
        hist = admin.call("optimierung.list", {"skript": kind})
        assert hist[0]["status"] == "archiviert" and hist[0]["grund"] == "kreist nur um sich"
        admin.call("optimierung.zuruecknehmen", {"id": erg["id"]})
        assert (cfg.life_space_dir / kind / "main.py").is_file()
        assert admin.call("optimierung.list", {"skript": kind})[0]["status"] == "zurueckgenommen"
        assert rc.controller.store.lz_alle()[kind]["status"] == ""
        # Notbremse gegen endlose Verbesserungen: nach VERBESSERUNGEN_MAX archiviert der Controller selbst
        rc.controller.store.lz_setzen(kind, status="bewaehrung", verbesserungen=lz_mod.VERBESSERUNGEN_MAX,
                                      geaendert=time.time())
        aenderungen = rc.run(rc.controller.lebenszyklus.pruefen(time.time() + 80 * STUNDE))
        assert {"name": kind, "status": "archiviert"} in aenderungen and not (cfg.life_space_dir / kind).exists()
        assert "nach 3 Verbesserungen weiterhin wirkungslos" in admin.call("optimierung.list", {"skript": kind})[0]["grund"]
    finally:
        admin.close()


def test_entscheiden_nur_ueber_rpc_des_entwicklers(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    try:
        lifespace.process.entscheiden("gibtsnicht", "archivieren")
        raise AssertionError("ohne Herkunft entschieden")
    except LifespaceError as exc:
        assert "kein selbst entwickeltes Skript" in str(exc)
    finally:
        if lifespace.client._default:
            lifespace.client._default.close()
    assert cfg and lz_mod.VERBESSERUNGEN_MAX == 3


def ohne_werkstatt(monkeypatch, modul):
    """Der Rückfall: ein LLM ohne Werkzeugaufrufe bzw. keine freie Werkstatt (Agent selbst: test_werkstatt.py)."""
    monkeypatch.setattr(modul.lifespace.programmierer, "arbeite", lambda *a, **k: {
        "status": "werkstatt", "grund": "", "dateien": {}, "schritte": 0, "tokens": 0, "dauer_s": 0})


# --------------------------------------------------------------------------- Geist entscheidet
def geist_pruefung(monkeypatch, antwort):
    g = lade("geist")
    aufrufe = []
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: antwort)
    monkeypatch.setattr(g.kg, "vorhaben", lambda *a, **k: [])
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: d)
    for attr in ("zaehle", "merke"):
        monkeypatch.setattr(g.kg, attr, lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.process, "entscheiden", lambda *a: aufrufe.append(a) or {"status": "ok"})
    k = {"daten": {"name": "rhythmus_basis", "befund": "unruhig", "dateien": {"main.py": "while True: pass"}}}
    return g, k, aufrufe


def test_geist_verbessert_mit_gueltigem_code(monkeypatch):
    g, k, aufrufe = geist_pruefung(monkeypatch, {"entscheidung": "verbessern", "begruendung": "Pause fehlt",
                                                 "dateien": {"main.py": "import time\ntime.sleep(60)\n"}})
    g.skript_pruefen(k)
    assert aufrufe == [("rhythmus_basis", "verbessern", "Pause fehlt", {"main.py": "import time\ntime.sleep(60)\n"})]


def test_geist_archiviert_und_verwirft_kaputten_code(monkeypatch):
    g, k, aufrufe = geist_pruefung(monkeypatch, {"entscheidung": "archivieren", "begruendung": "kreist um sich"})
    g.skript_pruefen(k)
    assert aufrufe == [("rhythmus_basis", "archivieren", "kreist um sich", None)]
    g, k, aufrufe = geist_pruefung(monkeypatch, {"entscheidung": "verbessern", "dateien": {"main.py": "def ("}})
    g.skript_pruefen(k)
    g, k2, _ = geist_pruefung(monkeypatch, None)                    # LLM ohne Antwort: später erneut vorgelegt
    g.skript_pruefen(k2)
    assert aufrufe == []


def test_geist_legt_skripte_mit_ausloeser_statt_dauerlauf_an(monkeypatch):
    g = lade("geist")
    plan = {"code": "print(1)", "ziel": "z", "ausloeser": ["dialog.antwort"], "autostart": True}
    angelegt = []
    monkeypatch.setattr(g.lifespace.memory, "erhoehen", lambda *a, **k: 1)
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: plan)
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: None)
    ohne_werkstatt(monkeypatch, g)
    monkeypatch.setattr(g.lifespace.process, "spawn", lambda n, d, manifest: angelegt.append(manifest) or {})
    g.skript_anlegen({"name": "haken", "zweck": "z"})
    assert angelegt[0]["ausloeser"] == ["dialog.antwort"] and "autostart" not in angelegt[0]
    plan["ausloeser"] = []
    g.skript_anlegen({"name": "dauer", "zweck": "z"})
    assert angelegt[1]["autostart"] is True
    plan["code"] = " "
    assert g.skript_anlegen({"name": "leer", "zweck": "z"}).startswith("Fehler") and len(angelegt) == 2


def test_geist_nimmt_nur_eigene_pruefungen_vom_controller_an():
    g = lade("geist")
    while not g.eingang.empty():
        g.eingang.get_nowait()
    g.einlassen({"topic": "skript.pruefung", "von": "strom", "data": {"entwickler": "geist", "name": "x"}})
    g.einlassen({"topic": "skript.pruefung", "von": "controller", "data": {"entwickler": "anderes", "name": "x"}})
    assert g.eingang.empty()
    g.einlassen({"topic": "skript.pruefung", "von": "controller", "data": {"entwickler": "geist", "name": "x",
                                                                           "text": "auffällig"}})
    k = g.kandidat(g.eingang.get_nowait())
    assert k["typ"] == "pruefung" and k["inhalt"] == "auffällig"
