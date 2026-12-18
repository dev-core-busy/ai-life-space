"""Anmeldung an der Weboberfläche (controller/anmeldung.py, controller/web.py)."""

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from controller import anmeldung as anm_mod
from controller.anmeldung import Anmeldung
from controller.web import COOKIE, create_app


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr("controller.web.FEHLER_PAUSE_S", 0)
    aufrufe = []

    async def call_admin(method, params):
        aufrufe.append(method)
        return {"ok": method}

    async def status(ctx, params):
        return {"version": "x"}

    ctrl = SimpleNamespace(anmeldung=Anmeldung(tmp_path), cfg=SimpleNamespace(data_dir=tmp_path),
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
        with web.websocket_connect("/api/live") as ws:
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
    with web.websocket_connect("/api/live", headers={"Cookie": f"{COOKIE}={web.cookies[COOKIE]}"}) as ws:
        assert ws.receive_json() == {"version": "x"}
    web.post("/api/abmelden")
    assert web.post("/api/rpc", json={"method": "script.list"}).status_code == 401


def test_fremder_ursprung_abgewiesen(web):
    web.ctrl.anmeldung.setze_passwort("geheim-123")
    web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"})
    r = web.post("/api/rpc", json={"method": "script.list"}, headers={"Origin": "http://boese.example"})
    assert r.status_code == 403
    assert web.post("/api/rpc", json={"method": "script.list"},
                    headers={"Origin": "http://als.test"}).status_code == 200
    with pytest.raises(Exception):
        with web.websocket_connect("/api/live", headers={"Origin": "http://boese.example",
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
    "anmeldung.gast_entfernen", "anmeldung.gast_setzen", "anmeldung.passwort_setzen", "anmeldung.status", "config.set",
    "dialog.loeschen", "events.publish", "freigabe.entscheiden", "geist.aufraeumen", "geist.entwicklung_pruefen",
    "geist.vorgabe_entfernen", "geist.vorgabe_setzen", "geist.vorgaben_pruefen", "geist.ziel", "git.commit",
    "git.rollback", "internet.listen_aktualisieren", "internet.pruefen", "internet.urteil_setzen", "kamera.foto",
    "lautsprecher.sagen", "lautsprecher.stopp", "lautsprecher.testton", "lebenszyklus.pruefen", "leinwand.fehler",
    "leinwand.zustand", "llm.test", "mikrofon.test", "mikrofon.weckwort_pruefen", "mikrofon.weckwort_test",
    "modelle.laden", "mount.mount", "mount.umount", "netzfilter.ziele_setzen", "oberstufe.facharbeit_entfernen", "oberstufe.facharbeit_setzen",
    "oberstufe.starten", "optimierung.zuruecknehmen", "packages.install", "personen.benennen", "personen.loeschen",
    "schule.entfernen", "schule.pruefen", "schule.setzen", "script.pause", "script.resume", "script.start",
    "script.stop", "stt.transkribieren", "stt.zertifikat_holen", "system.fortsetzen", "system.pause",
    "update.installieren", "update.pruefen", "verbund.pruefen", "verbund.schluessel_erzeugen", "vision.analysieren",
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
    with web.websocket_connect("/api/live", headers=keks) as ws:         # Live-Status sieht er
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
