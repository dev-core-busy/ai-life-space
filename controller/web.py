"""Weboberfläche des Controllers: eine HTML-Seite plus JSON-API.

* ``GET /``            – die Oberfläche (controller/static/index.html)
* ``POST /api/rpc``    – ``{"method": ..., "params": {...}}`` → dieselben Methoden wie der Admin-Socket
* ``WS /api/live``     – schickt alle 2 s den Controller-Status (Live-Monitoring) und jede Änderung am Gespräch sofort
  (``{"dialog": …}``: entstehende Antwort, denkt/gehört, neue Nachricht)
* ``WS /api/geraet``   – dieser Browser als Kamera, Mikrofon, Lautsprecher (``hardware.BrowserGeraete``)
* ``GET /api/leinwand/<id>`` – vom Geist gezeichnete Leinwand, isoliert (``controller/leinwand.py``)
* ``POST /api/verbund`` – andere Installationen (Partner); ohne Sitzung, aber jede Anfrage signiert
  (``controller/verbund.py``)

Alles außer der Anmeldeseite und ``/api/anmeldung*`` verlangt eine Sitzung (``controller/anmeldung.py``).
Ohne Sitzung liefert ``GET /`` die Anmeldeseite (Status 200 – die Supervisor-Prüfung bleibt gültig).
Der Benutzer ``gast`` darf nur die Methoden aus ``LESEN`` aufrufen (Positivliste: neue Methoden sind für ihn
gesperrt, bis sie hier stehen), kein Passwort ändern und diesen Browser nicht als Gerät anmelden. Gespeicherte
Geheimnisse gibt nur ``/api/geheimnis`` heraus: einzeln, nur dem Admin, nur nach erneuter Passworteingabe und mit
Eintrag im Audit-Log. Was der Gast bekommt, wird zusätzlich geschwärzt (``settings.schwaerzen``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from lifespace import protocol

from . import leinwand, netz, settings
from .anmeldung import BENUTZER, GAST, SITZUNG_S
from .hardware import HardwareError
from .ipc import RpcError
from .verbund import BODY_MAX as VERBUND_BODY_MAX, PFAD as VERBUND_PFAD

STATIC = Path(__file__).parent / "static"
LIVE_INTERVAL = 2.0
COOKIE = "als_sitzung"
OFFEN = {"/", "/auge.js", "/api/anmeldung", "/api/anmelden", "/api/abmelden", "/api/einrichten", VERBUND_PFAD}
# Darf nur lokal (alsctl) bzw. über /api/passwort mit altem Passwort geändert werden:
NUR_ADMIN_SOCKET = {"anmeldung.passwort_setzen", "anmeldung.status"}
FEHLER_PAUSE_S = 1.0
# Was der Gast aufrufen darf – nur Ansehen. Wert: Parameter, mit denen dieselbe Methode etwas auslöst (gesperrt).
# Bewusst NICHT dabei, obwohl es nach Lesen klingt: llm.test (kostet Tokens), internet.pruefen (ruft Seiten ab),
# update.pruefen, verbund.pruefen, sicherung.liste, mikrofon.*/lautsprecher.* (Geräte), geist.entwicklung_pruefen,
# leinwand.zustand/leinwand.fehler (schreiben), events.publish (Chat), anmeldung.* (Zugang).
LESEN: dict[str, frozenset] = {m: frozenset(p) for m, p in {
    "controller.status": (), "update.status": (), "dashboard.daten": (), "hardware.status": (), "llm.status": (),
    "llm.models": (), "mount.status": (), "config.get": (), "internet.status": (), "verbund.status": (),
    "script.list": (), "script.manifest": (), "script.logs": (), "optimierung.list": (), "packages.list": (),
    "git.status": (), "git.log": (), "git.diff": (),
    "events.recent": (), "audit.tail": (), "freigabe.offen": (), "freigabe.liste": (),
    "internet.verlauf": (), "internet.urteile": (), "verbund.verlauf": (),
    "geist.zustand": (), "geist.vorgaben": (), "geist.einbettung": (), "memory.overview": (), "personen.liste": (),
    "geist.innensicht": ("art",), "gespraech.messung": (), "verbund.messung": (), "sicherung.status": (), "geist.erziehung": ("starten", "wiederholen"), "geist.vertretung": ("starten", "wiederholen"), "schule.liste": (), "oberstufe.liste": (),
    "aufgaben.liste": (), "dialog.verlauf": (), "leinwand.laden": (), "leinwand.nachrichten": (),
}.items()}


def gast_darf(method: str, params: dict) -> bool:
    verboten = LESEN.get(method)
    return verboten is not None and not any(params.get(k) for k in verboten)

HALLO_TIMEOUT_S = 10.0


class _WsVerbindung:
    """Sendet aus mehreren Aufgaben nacheinander über einen WebSocket."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._lock = asyncio.Lock()

    async def send_json(self, daten: dict):
        async with self._lock:
            await self.ws.send_json(daten)

    async def send_bytes(self, daten: bytes):
        async with self._lock:
            await self.ws.send_bytes(daten)

    async def close(self, code: int = 1000):
        async with self._lock:
            await self.ws.close(code=code)


def _https(request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"


def _gleicher_ursprung(headers) -> bool:
    """Gegen Cross-Site-Anfragen: ein gesendeter Origin muss zum Host passen."""
    origin = headers.get("origin")
    if not origin:
        return True
    return urlsplit(origin).netloc == headers.get("host", "")


def oberflaeche() -> tuple[str, str]:
    """Die Oberfläche und ihr Stand (Prüfsumme), den sie beim Live-Kanal nennt."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    stand = hashlib.sha256(html.encode()).hexdigest()[:12]
    return html.replace("__OBERFLAECHE__", stand), stand


def create_app(controller) -> FastAPI:
    app = FastAPI(title="ai-life-space Controller", docs_url=None, redoc_url=None, openapi_url=None)
    anm = controller.anmeldung
    _, app.state.stand = oberflaeche()

    def rolle(conn) -> str | None:
        return anm.rolle(conn.cookies.get(COOKIE))

    def angemeldet(conn) -> bool:
        return rolle(conn) is not None

    def fuer_gast(daten):
        """Letzte Sicherung: taucht ein gespeichertes Geheimnis irgendwo auf (Log, Fehlermeldung, Mount-Option), sieht
        der Gast nur Punkte."""
        return settings.schwaerzen(daten, settings.geheime_werte(controller.cfg))

    def nur_lesen(text: str) -> JSONResponse:
        return JSONResponse({"error": {"code": 403, "message": f"Nur lesen: {text} ist für den Gast gesperrt"}}, 403)

    def zu_viele(warten: int) -> JSONResponse:
        return JSONResponse({"error": f"Zu viele Fehlversuche – in {warten} s wieder möglich"}, 429)

    def mit_sitzung(request: Request, antwort: JSONResponse, wer: str = BENUTZER) -> JSONResponse:
        antwort.set_cookie(COOKIE, anm.neue_sitzung(wer), max_age=SITZUNG_S, httponly=True,
                           samesite="strict", secure=_https(request), path="/")
        return antwort

    @app.middleware("http")
    async def schutz(request: Request, call_next):
        if request.method not in ("GET", "HEAD") and not _gleicher_ursprung(request.headers):
            return JSONResponse({"error": "fremder Ursprung"}, 403)
        if request.url.path not in OFFEN and not angemeldet(request):
            return JSONResponse({"error": {"code": 401, "message": "Nicht angemeldet"}}, 401)
        return await call_next(request)

    @app.get("/")
    async def index(request: Request):
        if angemeldet(request):
            html, app.state.stand = oberflaeche()
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})
        return FileResponse(STATIC / "anmeldung.html", headers={"Cache-Control": "no-store"})

    @app.get("/auge.js")
    async def auge():
        return FileResponse(STATIC / "auge.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/api/anmeldung")
    async def anmeldung_status(request: Request):
        wer = rolle(request)
        return {"eingerichtet": anm.eingerichtet, "angemeldet": wer is not None, "rolle": wer,
                **({"gast_eingerichtet": anm.gast_eingerichtet} if wer == BENUTZER else {})}

    @app.post("/api/anmelden")
    async def anmelden(request: Request):
        if (warten := anm.gesperrt_s()):
            return zu_viele(warten)
        body = await _json(request)
        if (wer := anm.anmelden(body.get("benutzer"), body.get("passwort"))):
            anm.erfolg()
            return mit_sitzung(request, JSONResponse({"ok": True, "rolle": wer}), wer)
        anm.fehlversuch()
        await asyncio.sleep(FEHLER_PAUSE_S)
        return JSONResponse({"error": "Benutzer oder Passwort falsch"}, 401)

    async def netzfilter_passwort(alt, neu) -> str:
        """Der Netzfilter prüft Änderungen gegen einen eigenen Hash – ein neues Passwort muss er mitbekommen."""
        if "aenderbar" not in netz.filter_stand():
            return ""
        try:
            await netz.filter_aendern({"aktion": "passwort", "alt": alt, "neu": neu})
            return ""
        except netz.FilterFehler as exc:
            return f"Der Netzfilter verlangt für interne Ziele weiter das alte Passwort: {exc}"

    @app.post("/api/einrichten")
    async def einrichten(request: Request):
        """Erste Anmeldung: admin legt sein Passwort fest (nur solange keins gesetzt ist)."""
        if anm.eingerichtet:
            return JSONResponse({"error": "Passwort ist bereits festgelegt"}, 409)
        body = await _json(request)
        if not anm.pruefe_benutzer(body.get("benutzer")):
            return JSONResponse({"error": "Unbekannter Benutzer"}, 401)
        try:
            anm.setze_passwort(body.get("passwort"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        await netzfilter_passwort(None, body.get("passwort"))
        anm.erfolg()
        return mit_sitzung(request, JSONResponse({"ok": True}))

    @app.post("/api/abmelden")
    async def abmelden(request: Request):
        anm.bestaetigung_beenden(request.cookies.get(COOKIE))
        antwort = JSONResponse({"ok": True})
        antwort.delete_cookie(COOKIE, path="/")
        return antwort

    @app.post("/api/passwort")
    async def passwort_aendern(request: Request):
        if rolle(request) != BENUTZER:
            return nur_lesen("Passwort ändern")
        if (warten := anm.gesperrt_s()):
            return zu_viele(warten)
        body = await _json(request)
        if not anm.pruefe_passwort(body.get("alt")):
            anm.fehlversuch()
            await asyncio.sleep(FEHLER_PAUSE_S)
            return JSONResponse({"error": "Bisheriges Passwort falsch"}, 401)
        try:
            anm.setze_passwort(body.get("neu"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        hinweis = await netzfilter_passwort(body.get("alt"), body.get("neu"))
        return mit_sitzung(request, JSONResponse({"ok": True, "hinweis": hinweis}))

    @app.post("/api/bestaetigen")
    async def bestaetigen(request: Request):
        """Admin-Passwort erneut eingeben – danach darf DIESE Sitzung fünf Minuten lang Geheimnisse anzeigen."""
        if rolle(request) != BENUTZER:
            return nur_lesen("Kennwörter anzeigen")
        if (warten := anm.gesperrt_s()):
            return zu_viele(warten)
        if not anm.bestaetigen(request.cookies.get(COOKIE), (await _json(request)).get("passwort")):
            anm.fehlversuch()
            await asyncio.sleep(FEHLER_PAUSE_S)
            return JSONResponse({"error": "Passwort falsch"}, 403)      # nicht 401: die Sitzung selbst ist gültig
        anm.erfolg()
        return {"ok": True}

    @app.post("/api/geheimnis")
    async def geheimnis(request: Request):
        """EIN gespeichertes Geheimnis im Klartext (Auge am Kennwortfeld). Der Gast bekommt es nie."""
        if rolle(request) != BENUTZER:
            return nur_lesen("Kennwörter anzeigen")
        body = await _json(request)
        bereich, name = str(body.get("bereich") or ""), str(body.get("name") or "")
        try:
            wert = settings.geheimnis(controller.cfg, bereich, name)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if wert and not anm.ist_bestaetigt(request.cookies.get(COOKIE)):
            return JSONResponse({"error": "Bitte mit dem Admin-Passwort bestätigen", "bestaetigen": True}, 403)
        if wert:
            controller.audit.ipc("web", "geheimnis.anzeigen", "ok", 0, f"{bereich} {name}".strip()[:80])
        return JSONResponse({"wert": wert}, headers={"Cache-Control": "no-store"})

    @app.get("/api/dialog-bild/{name}")
    async def dialog_bild(name: str):
        import re
        if not re.fullmatch(r"[0-9a-f]{20}\.(jpg|png|gif|webp)", name):
            return JSONResponse({"error": "unbekannt"}, 404)
        datei = controller.cfg.data_dir / "dialog-bilder" / name
        if not datei.is_file():
            return JSONResponse({"error": "nicht mehr vorhanden"}, 404)
        return FileResponse(datei, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/leinwand/{lid}")
    async def leinwand_dokument(lid: str):
        """Leinwand des Geistes – immer isoliert (CSP sandbox, siehe controller/leinwand.py)."""
        info = controller.store.leinwand(lid, mit_html=True) if controller.store.LEINWAND_ID.match(lid) else None
        if info is None:
            return JSONResponse({"error": "unbekannt"}, 404)
        return HTMLResponse(leinwand.dokument(info["html"]), headers={
            "Content-Security-Policy": leinwand.csp(), "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"})

    @app.post(VERBUND_PFAD)
    async def verbund(request: Request):
        """Anfrage einer anderen Installation – geprüft wird die Signatur, nicht die Anmeldung."""
        inhalt = b""
        async for teil in request.stream():
            inhalt += teil
            if len(inhalt) > VERBUND_BODY_MAX:
                return JSONResponse({"error": "Anfrage zu groß"}, 413)
        status, daten, kopf = await controller.verbund.eingang(request.headers, inhalt)
        roh = kopf.pop("_inhalt", None)
        if roh is None:
            return JSONResponse(daten, status, headers=kopf)
        return Response(roh, status, headers=kopf, media_type="application/json")

    @app.post("/api/rpc")
    async def rpc(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": {"code": protocol.PARSE_ERROR, "message": "Kein JSON"}}, 400)
        method = body.get("method") if isinstance(body, dict) else None
        params = body.get("params") or {} if isinstance(body, dict) else {}
        if not isinstance(method, str) or not isinstance(params, dict):
            return JSONResponse({"error": {"code": protocol.INVALID_REQUEST,
                                           "message": "method (Text) und params (Objekt) erwartet"}}, 400)
        gast = rolle(request) == GAST
        if gast and not gast_darf(method, params):
            return nur_lesen(method)
        if method in NUR_ADMIN_SOCKET:
            return JSONResponse({"error": {"code": protocol.METHOD_NOT_FOUND,
                                           "message": f"{method} nur über alsctl"}}, 404)
        try:
            ergebnis = await controller.call_admin(method, params)
            return {"result": fuer_gast(ergebnis) if gast else ergebnis}
        except RpcError as exc:
            status = 404 if exc.code == protocol.METHOD_NOT_FOUND else 400
            text = fuer_gast(exc.message) if gast else exc.message
            return JSONResponse({"error": {"code": exc.code, "message": text}}, status)

    @app.websocket("/api/live")
    async def live(ws: WebSocket):
        if not angemeldet(ws) or not _gleicher_ursprung(ws.headers):
            await ws.close(code=4401)
            return
        await ws.accept()
        if ws.query_params.get("stand") != app.state.stand:
            # Offene Seite von vor einer Aktualisierung: Auf 4401 lädt sie sich neu (auch jede ältere Fassung). Live: Nach dem
            # Update lief im offenen Tab die alte Oberfläche weiter – samt altem Mikrofonknopf.
            await ws.close(code=4401)
            return
        gast = rolle(ws) == GAST
        if not gast and (zone := ws.query_params.get("zone", "")):
            controller.zeitzone_merken(zone[:64])
        wecker, uhr = asyncio.Event(), asyncio.get_running_loop().time
        controller.live_wecker.add(wecker)
        naechster, gesendet = 0.0, controller.dialog_nr

        async def senden(daten: dict):
            await ws.send_json(fuer_gast(daten) if gast else daten)
        try:
            while True:
                if controller.beendet:            # Controller beendet sich: vor dem Schließen der Datenbanken gehen
                    await ws.close(code=1012)     # „Dienst startet neu“ – die Seite verbindet sich von selbst wieder
                    break
                if controller.dialog_nr != gesendet:
                    gesendet = controller.dialog_nr
                    await senden({"dialog": controller.live_dialog()})
                if uhr() >= naechster:
                    await senden(await controller.admin_methods["controller.status"](None, {}))
                    naechster = uhr() + LIVE_INTERVAL
                try:
                    await asyncio.wait_for(wecker.wait(), max(0.0, naechster - uhr()))
                except asyncio.TimeoutError:
                    pass
                wecker.clear()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            controller.live_wecker.discard(wecker)

    @app.websocket("/api/geraet")
    async def geraet(ws: WebSocket):
        """Erste Nachricht ``{"typ": "hallo", "geraete": [...], "name": ..., "gespraech": bool}`` (mit ``leitung`` und
        ``wiedergabe`` erkennt der Controller nach einem Abriss denselben Browser wieder), danach Binärrahmen
        (Ton, Bilder), ``{"typ": "fertig", "id": n}`` nach einer Wiedergabe und ``{"typ": "gespraech", "an": bool}``."""
        if not angemeldet(ws) or not _gleicher_ursprung(ws.headers):
            await ws.close(code=4401)
            return
        if rolle(ws) == GAST:                      # Kamera/Mikrofon des Gastes speisten Daten ins System ein
            await ws.close(code=4403)
            return
        await ws.accept()
        browser = controller.hardware.browser
        verbindung, absicht = _WsVerbindung(ws), False
        try:
            hallo = await asyncio.wait_for(ws.receive_json(), HALLO_TIMEOUT_S)
            if not isinstance(hallo, dict) or hallo.get("typ") != "hallo" or not isinstance(hallo.get("geraete"), list):
                await ws.close(code=4400)
                return
            await browser.verbinden(verbindung, [str(g) for g in hallo["geraete"]], str(hallo.get("name") or ""),
                                    hallo.get("gespraech") is True, str(hallo.get("leitung") or ""), hallo.get("wiedergabe"))
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    # Nur 1000 schickt der Browser beim Ausschalten. 1001: Seite lädt neu; 1005/1006: Netz weg
                    # (uvicorn meldet auch einen harten Abriss ohne Abschied als 1005)
                    absicht = m.get("code") == 1000
                    break
                if m.get("bytes"):
                    browser.empfangen(verbindung, m["bytes"])
                elif m.get("text"):
                    try:
                        daten = json.loads(m["text"])
                    except ValueError:
                        continue
                    if isinstance(daten, dict) and daten.get("typ") == "gespraech":
                        await browser.gespraech_setzen(verbindung, daten.get("an") is True)
                    elif isinstance(daten, dict):
                        browser.nachricht(verbindung, daten)
        except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError, ValueError, HardwareError):
            pass
        finally:
            await browser.trennen(verbindung, absicht)

    return app


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
