"""Anmeldung an der Weboberfläche (controller/anmeldung.py, controller/web.py)."""

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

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
    assert web.get("/api/anmeldung").json() == {"eingerichtet": False, "angemeldet": False}
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 401
    assert web.post("/api/einrichten", json={"benutzer": "jemand", "passwort": "geheim-123"}).status_code == 401
    assert web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "kurz"}).status_code == 400
    r = web.post("/api/einrichten", json={"benutzer": "admin", "passwort": "geheim-123"})
    assert r.status_code == 200 and COOKIE in r.cookies
    assert anm.pfad.stat().st_mode & 0o777 == 0o600
    assert web.get("/api/anmeldung").json() == {"eingerichtet": True, "angemeldet": True}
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
