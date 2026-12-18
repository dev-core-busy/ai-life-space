"""Weboberfläche des Controllers: eine HTML-Seite plus JSON-API.

* ``GET /``            – die Oberfläche (controller/static/index.html)
* ``POST /api/rpc``    – ``{"method": ..., "params": {...}}`` → dieselben Methoden wie der Admin-Socket
* ``WS /api/live``     – schickt alle 2 s den Controller-Status (Live-Monitoring)
* ``WS /api/geraet``   – dieser Browser als Kamera, Mikrofon, Lautsprecher (``hardware.BrowserGeraete``)
* ``GET /api/leinwand/<id>`` – vom Geist gezeichnete Leinwand, isoliert (``controller/leinwand.py``)
* ``POST /api/verbund`` – andere Installationen (Partner); ohne Sitzung, aber jede Anfrage signiert
  (``controller/verbund.py``)

Alles außer der Anmeldeseite und ``/api/anmeldung*`` verlangt eine Sitzung (``controller/anmeldung.py``).
Ohne Sitzung liefert ``GET /`` die Anmeldeseite (Status 200 – die Supervisor-Prüfung bleibt gültig).
Der Benutzer ``gast`` darf nur die Methoden aus ``LESEN`` aufrufen (Positivliste: neue Methoden sind für ihn
gesperrt, bis sie hier stehen), kein Passwort ändern und diesen Browser nicht als Gerät anmelden.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from lifespace import protocol

from . import leinwand, netz
from .anmeldung import BENUTZER, GAST, SITZUNG_S
from .hardware import HardwareError
from .ipc import RpcError
from .verbund import BODY_MAX as VERBUND_BODY_MAX, PFAD as VERBUND_PFAD

STATIC = Path(__file__).parent / "static"
LIVE_INTERVAL = 2.0
COOKIE = "als_sitzung"
OFFEN = {"/", "/api/anmeldung", "/api/anmelden", "/api/abmelden", "/api/einrichten", VERBUND_PFAD}
# Darf nur lokal (alsctl) bzw. über /api/passwort mit altem Passwort geändert werden:
NUR_ADMIN_SOCKET = {"anmeldung.passwort_setzen", "anmeldung.status"}
FEHLER_PAUSE_S = 1.0
# Was der Gast aufrufen darf – nur Ansehen. Wert: Parameter, mit denen dieselbe Methode etwas auslöst (gesperrt).
# Bewusst NICHT dabei, obwohl es nach Lesen klingt: llm.test (kostet Tokens), internet.pruefen (ruft Seiten ab),
# update.pruefen, verbund.pruefen, mikrofon.*/lautsprecher.* (Geräte), geist.entwicklung_pruefen,
# leinwand.zustand/leinwand.fehler (schreiben), events.publish (Chat), anmeldung.* (Zugang).
LESEN: dict[str, frozenset] = {m: frozenset(p) for m, p in {
    "controller.status": (), "update.status": (), "dashboard.daten": (), "hardware.status": (), "llm.status": (),
    "llm.models": (), "mount.status": (), "config.get": (), "internet.status": (), "verbund.status": (),
    "script.list": (), "script.manifest": (), "script.logs": (), "optimierung.list": (), "packages.list": (),
    "git.status": (), "git.log": (), "git.diff": (),
    "events.recent": (), "audit.tail": (), "freigabe.offen": (), "freigabe.liste": (),
    "internet.verlauf": (), "internet.urteile": (), "verbund.verlauf": (),
    "geist.zustand": (), "geist.vorgaben": (), "geist.einbettung": (), "memory.overview": (), "personen.liste": (),
    "geist.innensicht": ("art",), "geist.erziehung": ("starten",), "schule.liste": (), "oberstufe.liste": (),
    "dialog.verlauf": (), "leinwand.laden": (), "leinwand.nachrichten": (),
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


def create_app(controller) -> FastAPI:
    app = FastAPI(title="ai-life-space Controller", docs_url=None, redoc_url=None, openapi_url=None)
    anm = controller.anmeldung

    def rolle(conn) -> str | None:
        return anm.rolle(conn.cookies.get(COOKIE))

    def angemeldet(conn) -> bool:
        return rolle(conn) is not None

    def nur_lesen(text: str) -> JSONResponse:
        return JSONResponse({"error": {"code": 403, "message": f"Nur lesen: {text} ist für den Gast gesperrt"}}, 403)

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
        seite = "index.html" if angemeldet(request) else "anmeldung.html"
        return FileResponse(STATIC / seite, headers={"Cache-Control": "no-store"})

    @app.get("/api/anmeldung")
    async def anmeldung_status(request: Request):
        wer = rolle(request)
        return {"eingerichtet": anm.eingerichtet, "angemeldet": wer is not None, "rolle": wer,
                **({"gast_eingerichtet": anm.gast_eingerichtet} if wer == BENUTZER else {})}

    @app.post("/api/anmelden")
    async def anmelden(request: Request):
        warten = anm.gesperrt_s()
        if warten:
            return JSONResponse({"error": f"Zu viele Fehlversuche – in {warten} s wieder möglich"}, 429)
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
    async def abmelden():
        antwort = JSONResponse({"ok": True})
        antwort.delete_cookie(COOKIE, path="/")
        return antwort

    @app.post("/api/passwort")
    async def passwort_aendern(request: Request):
        if rolle(request) != BENUTZER:
            return nur_lesen("Passwort ändern")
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
        if rolle(request) == GAST and not gast_darf(method, params):
            return nur_lesen(method)
        if method in NUR_ADMIN_SOCKET:
            return JSONResponse({"error": {"code": protocol.METHOD_NOT_FOUND,
                                           "message": f"{method} nur über alsctl"}}, 404)
        try:
            return {"result": await controller.call_admin(method, params)}
        except RpcError as exc:
            status = 404 if exc.code == protocol.METHOD_NOT_FOUND else 400
            return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status)

    @app.websocket("/api/live")
    async def live(ws: WebSocket):
        if not angemeldet(ws) or not _gleicher_ursprung(ws.headers):
            await ws.close(code=4401)
            return
        await ws.accept()
        try:
            while True:
                status = await controller.admin_methods["controller.status"](None, {})
                await ws.send_json(status)
                await asyncio.sleep(LIVE_INTERVAL)
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.websocket("/api/geraet")
    async def geraet(ws: WebSocket):
        """Erste Nachricht ``{"typ": "hallo", "geraete": [...], "name": ...}``, danach Binärrahmen (Ton,
        Bilder) und ``{"typ": "fertig", "id": n}`` nach einer Wiedergabe."""
        if not angemeldet(ws) or not _gleicher_ursprung(ws.headers):
            await ws.close(code=4401)
            return
        if rolle(ws) == GAST:                      # Kamera/Mikrofon des Gastes speisten Daten ins System ein
            await ws.close(code=4403)
            return
        await ws.accept()
        browser = controller.hardware.browser
        verbindung = _WsVerbindung(ws)
        try:
            hallo = await asyncio.wait_for(ws.receive_json(), HALLO_TIMEOUT_S)
            if not isinstance(hallo, dict) or hallo.get("typ") != "hallo" or not isinstance(hallo.get("geraete"), list):
                await ws.close(code=4400)
                return
            await browser.verbinden(verbindung, [str(g) for g in hallo["geraete"]], str(hallo.get("name") or ""))
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    break
                if m.get("bytes"):
                    browser.empfangen(verbindung, m["bytes"])
                elif m.get("text"):
                    try:
                        daten = json.loads(m["text"])
                    except ValueError:
                        continue
                    if isinstance(daten, dict):
                        browser.nachricht(verbindung, daten)
        except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError, ValueError, HardwareError):
            pass
        finally:
            await browser.trennen(verbindung)

    return app


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
