"""Weboberfläche des Controllers: eine HTML-Seite plus JSON-API.

* ``GET /``            – die Oberfläche (controller/static/index.html)
* ``POST /api/rpc``    – ``{"method": ..., "params": {...}}`` → dieselben Methoden wie der Admin-Socket
* ``WS /api/live``     – schickt alle 2 s den Controller-Status (Live-Monitoring)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from lifespace import protocol

from .ipc import RpcError

STATIC = Path(__file__).parent / "static"
LIVE_INTERVAL = 2.0


def create_app(controller) -> FastAPI:
    app = FastAPI(title="ai-life-space Controller", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/dialog-bild/{name}")
    async def dialog_bild(name: str):
        import re
        if not re.fullmatch(r"[0-9a-f]{20}\.(jpg|png|gif|webp)", name):
            return JSONResponse({"error": "unbekannt"}, 404)
        datei = controller.cfg.data_dir / "dialog-bilder" / name
        if not datei.is_file():
            return JSONResponse({"error": "nicht mehr vorhanden"}, 404)
        return FileResponse(datei, headers={"Cache-Control": "private, max-age=86400"})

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
        try:
            return {"result": await controller.call_admin(method, params)}
        except RpcError as exc:
            status = 404 if exc.code == protocol.METHOD_NOT_FOUND else 400
            return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status)

    @app.websocket("/api/live")
    async def live(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                status = await controller.admin_methods["controller.status"](None, {})
                await ws.send_json(status)
                await asyncio.sleep(LIVE_INTERVAL)
        except (WebSocketDisconnect, RuntimeError):
            pass

    return app
