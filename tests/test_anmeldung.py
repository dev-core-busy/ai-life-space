"""Anmeldung an der Weboberfläche (controller/anmeldung.py, controller/web.py)."""

import re
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from controller import anmeldung as anm_mod
from controller.anmeldung import Anmeldung
from controller.config import Config
from controller.web import COOKIE, create_app, oberflaeche

LIVE = "/api/live?stand=" + oberflaeche()[1]


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr("controller.web.FEHLER_PAUSE_S", 0)
    aufrufe = []

    async def call_admin(method, params):
        aufrufe.append(method)
        return {"ok": method}

    async def status(ctx, params):
        return {"version": "x"}

    gesehen = []
    ctrl = SimpleNamespace(live_wecker=set(), beendet=False, dialog_nr=0, anmeldung=Anmeldung(tmp_path), cfg=Config(data_dir=tmp_path), gesehen=gesehen,
                           audit=SimpleNamespace(ipc=lambda *a: gesehen.append(a)),
                           call_admin=call_admin, admin_methods={"controller.status": status})
    client = TestClient(create_app(ctrl), base_url="http://als.test")
    client.ctrl, client.aufrufe = ctrl, aufrufe
    return client


def test_ohne_sitzung_gesperrt(web):
    r = web.get("/")
    assert r.status_code == 200 and "Anmeldung" in r.text and 'id="abmelden"' not in r.text
    assert web.post("/api/rpc", json={"method": "controller.status"}).status_code == 401
    assert web.get("/api/dialog-bild/" + "0" * 20 + ".jpg").status_code == 401
    assert web.aufrufe == []
    with pytest.raises(Exception):
        with web.websocket_connect(LIVE) as ws:
            ws.receive_json()


def test_erste_anmeldung_setzt_passwort(web):
    anm = web.ctrl.anmeldung
    assert web.get("/api/anmeldung").json() == {"eingerichtet": False, "angemeldet": False, "rolle": None}
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 401
    assert web.post("/api/einrichten", json={"benutzer": "jemand", "passwort": "geheim-123"}).status_code == 401
    assert web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "kurz"}).status_code == 400
    r = web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "geheim-123"})
    assert r.status_code == 200 and COOKIE in r.cookies
    assert anm.pfad.stat().st_mode & 0o777 == 0o600
    assert web.get("/api/anmeldung").json() == {"eingerichtet": True, "angemeldet": True, "rolle": "admin",
                                                "gast_eingerichtet": False}
    # danach nie wieder über die Einrichtung
    assert web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "anderes-123"}).status_code == 409
    assert anm.pruefe_passwort("geheim-123")


def test_anmelden_rpc_live_abmelden(web):
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "falsch-123"}).status_code == 401
    assert web.post("/api/anmelden", json={"benutzer": "root", "passwort": "geheim-123"}).status_code == 401
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 200
    assert 'id="abmelden"' in web.get("/").text
    assert web.post("/api/rpc", json={"method": "script.list"}).json() == {"result": {"ok": "script.list"}}
    # Passwortmethoden des Admin-Sockets sind über das Web gesperrt
    assert web.post("/api/rpc", json={"method": "anmeldung.passwort_setzen",
                                      "params": {"passwort": "x" * 10}}).status_code == 404
    # Der TestClient reicht seine Cookies nicht an WebSockets weiter – wie ein Browser von Hand setzen
    with web.websocket_connect(LIVE, headers={"Cookie": f"{COOKIE}={web.cookies[COOKIE]}"}) as ws:
        assert ws.receive_json() == {"version": "x"}
    web.post("/api/abmelden")
    assert web.post("/api/rpc", json={"method": "script.list"}).status_code == 401


def test_offene_seite_laedt_sich_nach_einer_aktualisierung_neu(web):
    """Live: Nach dem Update lief im offenen Tab die alte Oberfläche weiter – samt altem Mikrofonknopf."""
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    keks = {"Cookie": f"{COOKIE}={web.cookies[COOKIE]}"}
    for alt in ("/api/live", "/api/live?stand=vorher"):                   # jede ältere Fassung nennt gar keinen Stand
        with pytest.raises(WebSocketDisconnect) as aus:
            with web.websocket_connect(alt, headers=keks) as ws:
                ws.receive_json()
        assert aus.value.code == 4401                                     # darauf lädt die Seite neu
    seite = web.get("/").text
    stand = re.search(r'const OBERFLAECHE = "([0-9a-f]{12})"', seite).group(1)
    with web.websocket_connect(f"/api/live?stand={stand}", headers=keks) as ws:
        assert ws.receive_json() == {"version": "x"}


def test_fremder_ursprung_abgewiesen(web):
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    r = web.post("/api/rpc", json={"method": "script.list"}, headers={"Origin": "http://boese.example"})
    assert r.status_code == 403
    assert web.post("/api/rpc", json={"method": "script.list"},
                    headers={"Origin": "http://als.test"}).status_code == 200
    with pytest.raises(Exception):
        with web.websocket_connect(LIVE, headers={"Origin": "http://boese.example",
                                                         "Cookie": f"{COOKIE}={web.cookies[COOKIE]}"}) as ws:
            ws.receive_json()


def test_passwortwechsel_beendet_sitzungen(web):
    anm = web.ctrl.anmeldung
    anm.setze_passwort("geheim-123")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    alt = web.cookies[COOKIE]
    assert web.post("/api/passwort", json={"alt": "falsch-123", "neu": "neu-12345"}).status_code == 401
    assert web.post("/api/passwort", json={"alt": "geheim-123", "neu": "neu-12345"}).status_code == 200
    assert web.post("/api/rpc", json={"method": "script.list"}).status_code == 200   # neues Cookie
    assert not anm.sitzung_gueltig(alt)
    assert anm.pruefe_passwort("neu-12345") and not anm.pruefe_passwort("geheim-123")
    # bleibt nach Neustart (neue Instanz) gültig
    assert Anmeldung(anm.pfad.parent).sitzung_gueltig(web.cookies[COOKIE])


def test_sitzung_manipuliert_oder_abgelaufen(tmp_path, monkeypatch):
    anm = Anmeldung(tmp_path)
    assert not anm.sitzung_gueltig("123.abc")          # ohne Passwort nie gültig
    anm.setze_passwort("geheim-123")
    s = anm.neue_sitzung()
    ablauf, sig = s.split(".")
    assert anm.sitzung_gueltig(s)
    assert not anm.sitzung_gueltig(f"{int(ablauf) + 999}.{sig}")
    assert not anm.sitzung_gueltig("kaputt")
    monkeypatch.setattr(anm_mod.time, "time", lambda: int(ablauf) + 1)
    assert not anm.sitzung_gueltig(s)


def test_bremse_nach_fehlversuchen(web, monkeypatch):
    monkeypatch.setattr(anm_mod, "FEHLVERSUCHE_MAX", 3)
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    for _ in range(3):
        assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "falsch-123"}).status_code == 401
    r = web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    assert r.status_code == 429 and "Fehlversuche" in r.json()["error"]
    jetzt = time.time()
    monkeypatch.setattr(anm_mod.time, "time", lambda: jetzt + anm_mod.FEHLVERSUCHE_FENSTER_S + 1)
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 200


# --------------------------------------------------------------------------- Gast (nur ansehen, 0.11.44)
# Alles, was der Gast NICHT darf. Neue Admin-Methode → hier oder in web.LESEN eintragen (bewusste Entscheidung).
GESPERRT = {
    "aufgaben.setzen", "aufgaben.streichen", "geist.vertretung_setzen",
    "anmeldung.gast_entfernen", "anmeldung.gast_setzen", "anmeldung.passwort_setzen", "anmeldung.status", "config.set",
    "dialog.loeschen", "events.publish", "freigabe.entscheiden", "geist.aufraeumen", "geist.entwicklung_pruefen",
    "geist.vorgabe_entfernen", "gespraech.berichtigen", "geist.vorgabe_setzen", "geist.vorgaben_pruefen", "geist.vorhaben_wiederholen", "geist.ziel", "git.commit",
    "git.rollback", "internet.listen_aktualisieren", "internet.pruefen", "internet.urteil_setzen", "kamera.foto",
    "lautsprecher.sagen", "lautsprecher.stopp", "lautsprecher.testton", "lebenszyklus.pruefen", "leinwand.fehler",
    "leinwand.zustand", "llm.test", "mikrofon.test", "mikrofon.weckwort_pruefen", "mikrofon.weckwort_test",
    "modelle.laden", "mount.mount", "mount.umount", "netzfilter.ziele_setzen", "oberflaeche.anordnung_setzen", "oberstufe.facharbeit_entfernen", "oberstufe.facharbeit_setzen",
    "oberstufe.starten", "optimierung.zuruecknehmen", "packages.install", "personen.benennen", "personen.loeschen",
    "sicherung.liste", "sicherung.starten", "sicherung.wiederherstellen", "stimme.anlernen", "stimme.loeschen", "stimme.test", "schule.entfernen", "schule.pruefen", "schule.setzen", "script.pause", "script.resume", "script.start",
    "script.stop", "stt.transkribieren", "stt.zertifikat_holen", "system.fortsetzen", "system.pause",
    "update.installieren", "update.pruefen", "verbund.pruefen", "verbund.wissen_pruefen", "verbund.schluessel_erzeugen", "vision.analysieren",
    "web.fetch", "web.search", "zeitplan.ausfuehren"}


def test_jede_methode_bewusst_eingeordnet(make_config):
    from controller.app import Controller
    from controller.web import LESEN
    alle = set(Controller(make_config(), web=False).admin_methods)
    assert not set(LESEN) & GESPERRT
    assert set(LESEN) <= alle and GESPERRT <= alle
    assert alle - set(LESEN) - GESPERRT == set(), "neue Admin-Methode: in web.LESEN oder GESPERRT eintragen"


def test_gast_konto_und_sitzungen(tmp_path):
    anm = Anmeldung(tmp_path)
    with pytest.raises(ValueError):
        anm.setze_gast_passwort("gast-passwort")          # erst muss der Admin eingerichtet sein
    anm.setze_passwort("geheim-123")
    assert anm.anmelden("gast", "gast-passwort") is None and not anm.gast_eingerichtet
    with pytest.raises(ValueError):
        anm.setze_gast_passwort("kurz")
    anm.setze_gast_passwort("gast-passwort")
    assert anm.anmelden(" gast ", "gast-passwort") == "gast" and anm.anmelden("admin", "geheim-123") == "admin"
    assert anm.anmelden("Gast", "gast-passwort") == "gast" and anm.anmelden("Admin", "geheim-123") == "admin"
    assert anm.anmelden("gast", "geheim-123") is None and anm.anmelden("admin", "gast-passwort") is None
    assert anm.anmelden("jemand", "geheim-123") is None and anm.anmelden(None, "x") is None
    g, a = anm.neue_sitzung("gast"), anm.neue_sitzung()
    assert anm.rolle(g) == "gast" and anm.rolle(a) == "admin"
    assert anm.rolle(g[2:]) is None and anm.rolle("g." + a) is None        # Rollen nicht vertauschbar
    assert Anmeldung(tmp_path).rolle(g) == "gast"                           # übersteht einen Neustart
    anm.setze_gast_passwort("anderes-gast")                                 # beendet nur Gast-Sitzungen
    assert anm.rolle(g) is None and anm.rolle(a) == "admin"
    g = anm.neue_sitzung("gast")
    anm.setze_passwort("neu-geheim-1")                                      # beendet beide …
    assert anm.rolle(g) is None and anm.rolle(a) is None
    assert anm.anmelden("gast", "anderes-gast") == "gast"                   # … der Gast-Zugang bleibt
    g = anm.neue_sitzung("gast")
    anm.gast_entfernen()
    assert anm.rolle(g) is None and anm.anmelden("gast", "anderes-gast") is None and anm.eingerichtet


def test_gast_darf_nur_ansehen(web):
    anm = web.ctrl.anmeldung
    anm.setze_passwort("geheim-123")
    anm.setze_gast_passwort("gast-passwort")
    r = web.post("/api/anmelden", json={"benutzer": "gast", "passwort": "gast-passwort"})
    assert r.status_code == 200 and r.json()["rolle"] == "gast"
    assert web.get("/api/anmeldung").json() == {"eingerichtet": True, "angemeldet": True, "rolle": "gast"}
    assert 'id="abmelden"' in web.get("/").text
    rpc = lambda m, p=None: web.post("/api/rpc", json={"method": m, "params": p or {}})  # noqa: E731
    assert rpc("controller.status").status_code == 200 and rpc("geist.erziehung").status_code == 200
    for m, p in (("script.start", {"name": "geist"}), ("events.publish", {"topic": "dialog.eingabe"}),
                 ("config.set", {}), ("geist.erziehung", {"starten": True}), ("geist.innensicht", {"art": "lesen"}),
                 ("anmeldung.gast_setzen", {"passwort": "x" * 9}), ("gibt.es_nicht", {})):
        r = rpc(m, p)
        assert r.status_code == 403 and "Nur lesen" in r.json()["error"]["message"], m
    assert web.aufrufe == ["controller.status", "geist.erziehung"]
    assert web.post("/api/passwort", json={"alt": "geheim-123", "neu": "uebernommen-1"}).status_code == 403
    assert anm.pruefe_passwort("geheim-123")
    keks = {"Cookie": f"{COOKIE}={web.cookies[COOKIE]}"}
    with web.websocket_connect(LIVE, headers=keks) as ws:         # Live-Status sieht er
        assert ws.receive_json() == {"version": "x"}
    with pytest.raises(WebSocketDisconnect) as aus:                       # Gerät anmelden nicht
        with web.websocket_connect("/api/geraet", headers=keks) as ws:
            ws.receive_json()
    assert aus.value.code == 4403
    # der Admin verwaltet den Gast-Zugang über die Oberfläche
    web.cookies.clear()
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    assert web.get("/api/anmeldung").json()["gast_eingerichtet"] is True
    assert rpc("anmeldung.gast_setzen", {"passwort": "x" * 9}).status_code == 200


def test_neues_passwort_geht_an_den_netzfilter(web, monkeypatch):
    from controller import netz
    anfragen = []

    async def aendern(anfrage):
        anfragen.append(anfrage)
        if anfrage["alt"] == "geheim-123":
            raise netz.FilterFehler("Passwort falsch")
        return {"ok": True}
    monkeypatch.setattr(netz, "filter_aendern", aendern)
    monkeypatch.setattr(netz, "filter_stand", lambda: {"filter": "an"})               # alter Container: nicht behelligen
    web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "geheim-000"})
    assert anfragen == []
    monkeypatch.setattr(netz, "filter_stand", lambda: {"filter": "an", "aenderbar": True})
    r = web.post("/api/passwort", json={"alt": "geheim-000", "neu": "geheim-123"})
    assert r.json() == {"ok": True, "hinweis": ""} and anfragen[-1] == {"aktion": "passwort", "alt": "geheim-000", "neu": "geheim-123"}
    r = web.post("/api/passwort", json={"alt": "geheim-123", "neu": "geheim-456"})   # kennt er nicht: Passwort gilt, mit Hinweis
    assert r.status_code == 200 and "alte Passwort" in r.json()["hinweis"]
    assert web.ctrl.anmeldung.pruefe_passwort("geheim-456")


# --------------------------------------------------------------------------- gespeicherte Kennwörter anzeigen (0.11.53)
def geheimnisse_setzen(cfg):
    """Je Quelle ein eindeutiger Wert, dazu zwei, die jemand in ein offenes Feld geschrieben hat."""
    from controller.config import LLMConfig
    from controller.verbund import PartnerConfig
    cfg.llm = LLMConfig(provider="fake", api_key="GEHEIM-llm", api_url="https://nutzer:GEHEIM-url@llm.test/v1?api_key=GEHEIM-frage")
    cfg.llm_fallback = LLMConfig(provider="fake", api_key="GEHEIM-fallback")
    cfg.internet.suche_key = "GEHEIM-suche"
    cfg.netzlaufwerk.passwort, cfg.netzlaufwerk.optionen = "GEHEIM-mount", "vers=3.0,password=GEHEIM-option"
    cfg.hardware.stt.token = "GEHEIM-stt"
    cfg.verbund.partner["KYMA"] = PartnerConfig(url="https://partner.test", schluessel="GEHEIM-verbund-" + "0" * 32, erlaubt=False)
    return {("llm", ""): "GEHEIM-llm", ("llm_fallback", ""): "GEHEIM-fallback", ("internet", ""): "GEHEIM-suche",
            ("netzlaufwerk", ""): "GEHEIM-mount", ("stt", ""): "GEHEIM-stt", ("verbund", "kyma"): "GEHEIM-verbund-" + "0" * 32}


def test_geheimnis_nur_bestaetigter_admin(web, monkeypatch):
    anm, alle = web.ctrl.anmeldung, geheimnisse_setzen(web.ctrl.cfg)
    anm.setze_passwort("geheim-123")
    holen = lambda b, n="": web.post("/api/geheimnis", json={"bereich": b, "name": n})  # noqa: E731
    assert holen("llm").status_code == 401 and web.post("/api/bestaetigen", json={"passwort": "geheim-123"}).status_code == 401
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    for (b, n) in alle:                                                  # angemeldet allein genügt nicht
        r = holen(b, n)
        assert r.status_code == 403 and r.json()["bestaetigen"] is True and "GEHEIM" not in r.text
    assert web.post("/api/bestaetigen", json={"passwort": "falsch-123"}).status_code == 403
    assert holen("llm").status_code == 403 and web.ctrl.gesehen == []
    assert web.post("/api/bestaetigen", json={"passwort": "geheim-123"}).status_code == 200
    for (b, n), wert in alle.items():
        r = holen(b, n)
        assert r.json() == {"wert": wert} and r.headers["cache-control"] == "no-store"
    assert [a[1] for a in web.ctrl.gesehen] == ["geheimnis.anzeigen"] * len(alle) and "GEHEIM" not in str(web.ctrl.gesehen)
    assert holen("gibtsnicht").status_code == 400 and holen("verbund", "niemand").json() == {"wert": ""}
    # gilt nur für diese Sitzung, nur fünf Minuten und nicht nach dem Abmelden
    alt = web.cookies[COOKIE]
    ablauf, _, _ = alt.partition(".")
    andere = f"{int(ablauf) + 1}." + anm._sig(str(int(ablauf) + 1))
    assert anm.rolle(andere) == "admin" and not anm.ist_bestaetigt(andere)
    jetzt = time.time()
    with monkeypatch.context() as m:
        m.setattr(anm_mod.time, "time", lambda: jetzt + anm_mod.BESTAETIGT_S + 1)
        assert holen("llm").status_code == 403
    assert holen("llm").status_code == 200
    web.post("/api/abmelden")
    assert not anm.ist_bestaetigt(alt)


def test_geheimnis_nie_fuer_den_gast(web):
    anm, alle = web.ctrl.anmeldung, geheimnisse_setzen(web.ctrl.cfg)
    anm.setze_passwort("geheim-123")
    anm.setze_gast_passwort("gast-passwort")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    web.post("/api/bestaetigen", json={"passwort": "geheim-123"})        # im selben Browser vorher bestätigt
    web.post("/api/anmelden", json={"benutzer": "gast", "passwort": "gast-passwort"})
    # selbst mit dem richtigen Admin-Passwort bekommt die Gast-Sitzung nichts
    assert web.post("/api/bestaetigen", json={"passwort": "geheim-123"}).status_code == 403
    for (b, n) in [*alle, ("gibtsnicht", "")]:
        r = web.post("/api/geheimnis", json={"bereich": b, "name": n})
        assert r.status_code == 403 and "Nur lesen" in r.text and "bestaetigen" not in r.json() and "GEHEIM" not in r.text
    assert web.ctrl.gesehen == []


def test_bestaetigen_wird_gebremst(web, monkeypatch):
    monkeypatch.setattr(anm_mod, "FEHLVERSUCHE_MAX", 3)
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    for _ in range(3):
        assert web.post("/api/bestaetigen", json={"passwort": "falsch-123"}).status_code == 403
    assert web.post("/api/bestaetigen", json={"passwort": "geheim-123"}).status_code == 429
    assert web.post("/api/passwort", json={"alt": "geheim-123", "neu": "neu-12345"}).status_code == 429   # kein Umweg


def test_gast_sieht_in_keiner_antwort_ein_geheimnis(controller_factory, make_config):
    """Alle Lesemethoden am echten Controller – auch Log und Mount-Optionen, in denen ein Geheimnis stehen kann."""
    from controller import settings
    from controller.web import LESEN
    cfg = make_config()
    geheimnisse_setzen(cfg)
    rc = controller_factory(cfg)
    rc.controller.anmeldung = Anmeldung(cfg.life_space_dir.parent)
    anm = rc.controller.anmeldung
    anm.setze_passwort("geheim-123")
    anm.setze_gast_passwort("gast-passwort")
    rc.controller.audit.ipc("probe", "x", "error", 1, "Anmeldung mit GEHEIM-mount gescheitert")
    client = TestClient(create_app(rc.controller), base_url="http://als.test")

    async def im_controller(method, params=None):                        # der Controller läuft in eigener Schleife
        import asyncio
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(echt(method, params), rc.loop))
    echt, rc.controller.call_admin = rc.controller.call_admin, im_controller
    client.post("/api/anmelden", json={"benutzer": "gast", "passwort": "gast-passwort"})
    ok = {}
    for m in sorted(LESEN):
        r = client.post("/api/rpc", json={"method": m, "params": {"limit": 200}})
        assert "GEHEIM" not in r.text, m
        ok[m] = r
    assert ok["config.get"].status_code == 200 and "password=•••" in ok["config.get"].text
    assert "Anmeldung mit ••• gescheitert" in ok["audit.tail"].text
    assert sum(r.status_code == 200 for r in ok.values()) > 30           # die Schleife hat wirklich etwas gelesen
    # der Admin sieht die offenen Felder unverändert (er muss sie bearbeiten können), die Geheimnisse aber nicht
    client.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    text = client.post("/api/rpc", json={"method": "config.get"}).text
    assert "password=GEHEIM-option" in text
    assert not any(w in text for w in ("GEHEIM-llm", "GEHEIM-fallback", "GEHEIM-suche", "GEHEIM-mount", "GEHEIM-stt", "GEHEIM-verbund"))
    assert settings.schwaerzen({"a": ["x GEHEIM y"]}, ["GEHEIM"]) == {"a": ["x ••• y"]}


def test_jedes_kennwortfeld_hat_ein_auge(web):
    """Das Auge hängt am Feldtyp; jedes Feld mit gespeichertem Wert muss zusätzlich seine Quelle nennen."""
    import re
    from controller.web import STATIC
    assert web.get("/auge.js").status_code == 200                        # auch vor der Anmeldung (Anmeldeseite)
    haupt = (STATIC / "index.html").read_text()
    for seite in (haupt, (STATIC / "anmeldung.html").read_text()):
        assert '<script src="/auge.js"></script>' in seite
    felder = re.findall(r'<input[^>]*type="password"[^>]*>', haupt)
    assert len(felder) >= 12
    for f in felder:
        assert ("unverändert" in f) == ("data-geheim=" in f), f
