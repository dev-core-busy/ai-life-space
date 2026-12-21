"""Geordnetes Beenden: Weboberfläche samt Live-Verbindungen und Hintergrundaufgaben enden, BEVOR die Datenbanken schließen.
Vorher las eine offene ``WS /api/live`` noch den Status, als die Datenbank schon zu war („Cannot operate on a closed database“)."""

import asyncio
import socket
import threading
import time

import httpx

from controller.config import WebConfig


def _freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_erst_web_und_aufgaben_dann_datenbanken(make_config, tmp_path):
    from websockets.sync.client import connect

    from conftest import RunningController
    from controller.app import Controller
    from controller.web import oberflaeche

    cfg = make_config()
    cfg.config_path, cfg.secrets_path = tmp_path / "controller.toml", tmp_path / "secrets.toml"
    cfg.web = WebConfig(host="127.0.0.1", port=_freier_port())
    rc = RunningController.__new__(RunningController)
    rc.cfg, rc.loop = cfg, asyncio.new_event_loop()
    rc.controller = c = Controller(cfg, web=True)
    rc.thread = threading.Thread(target=rc.loop.run_forever, daemon=True)
    rc.thread.start()
    rc.run(c.start())
    beim_schliessen, aufgabe = {}, {}
    try:
        base = f"http://127.0.0.1:{cfg.web.port}"
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                if httpx.get(base + "/", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        c.anmeldung.setze_passwort("geheim-123")
        web = httpx.Client(base_url=base, timeout=30)
        assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 200
        keks = f"als_sitzung={web.cookies['als_sitzung']}"

        async def schreibt_beim_abbruch():       # wie eine Schleife, die im ``finally`` noch etwas festhält
            try:
                await asyncio.sleep(3600)
            finally:
                await asyncio.sleep(0.2)
                c.store.mem_set("controller", "test:beenden", {"ok": True})
                aufgabe["geschrieben"] = True
        rc.run(_anhaengen(c, schreibt_beim_abbruch))

        zu = c.store.close

        def close():
            beim_schliessen.update(live=len(c.live_wecker), web=c._web_task.done(),
                                   aufgaben=[t.get_name() for t in c._tasks if not t.done()])
            zu()
        c.store.close = close
        with connect(f"ws://127.0.0.1:{cfg.web.port}/api/live?stand={oberflaeche()[1]}", open_timeout=5,
                     additional_headers={"Cookie": keks}) as ws:
            ws.recv(timeout=5)
            beginn = time.monotonic()
            fertig = asyncio.run_coroutine_threadsafe(c.stop(), rc.loop)
            while time.monotonic() - beginn < 15:     # die Live-Verbindung endet mit 1012 („Dienst startet neu“)
                try:
                    ws.recv(timeout=1)
                except TimeoutError:
                    continue
                except Exception:  # noqa: BLE001 – ConnectionClosed
                    break
            assert ws.close_code == 1012
            fertig.result(30)
        assert time.monotonic() - beginn < 5     # nicht erst nach Ablauf der Fristen
        web.close()
    finally:
        rc.loop.call_soon_threadsafe(rc.loop.stop)
        rc.thread.join(5)
    assert beim_schliessen == {"live": 0, "web": True, "aufgaben": []}
    assert aufgabe.get("geschrieben")


async def _anhaengen(c, fabrik):
    c._tasks.append(asyncio.create_task(fabrik(), name="test-schreibt"))
