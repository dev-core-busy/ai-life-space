"""JSON-RPC-Server über Unix Domain Socket (für Skripte und für die Verwaltung)."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from lifespace import protocol

log = logging.getLogger(__name__)


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


# Liest ein Skript nicht mehr (eingefroren, hängt), darf das den Controller nicht blockieren:
# nach dieser Wartezeit wird die Verbindung getrennt (das SDK verbindet sich neu und erneuert Abos).
SEND_TIMEOUT_S = 30.0


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, script: str | None):
        self.reader, self.writer, self.script = reader, writer, script
        self._lock = asyncio.Lock()
        self.closed = False

    async def _write(self, frame: bytes):
        if self.closed:
            return
        async with self._lock:
            if self.closed:
                return
            try:
                self.writer.write(frame)
                await asyncio.wait_for(self.writer.drain(), SEND_TIMEOUT_S)
            except asyncio.TimeoutError:
                log.warning("Skript %s liest nicht mehr – Verbindung getrennt", self.script)
                self.closed = True
                self.writer.close()
            except (ConnectionError, RuntimeError):
                self.closed = True

    async def send(self, obj: dict):
        await self._write(protocol.encode_json(obj))

    async def send_binary(self, header: dict, data: bytes):
        await self._write(protocol.encode_binary(header, data))

    async def notify(self, method: str, params: dict):
        await self.send({"jsonrpc": "2.0", "method": method, "params": params})


@dataclass
class CallContext:
    conn: Connection
    request_id: Any

    @property
    def script(self) -> str | None:
        return self.conn.script

    async def notify(self, method: str, params: dict):
        await self.conn.notify(method, {"request_id": self.request_id, **params})


Handler = Callable[[CallContext, dict], Awaitable[Any]]


def peer_pid(writer: asyncio.StreamWriter) -> int | None:
    sock = writer.get_extra_info("socket")
    if sock is None:
        return None
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, _uid, _gid = struct.unpack("3i", creds)
    return pid


class RpcServer:
    def __init__(self, path: Path, methods: dict[str, Handler], *, mode: int,
                 identify: Callable[[int], str | None] | None = None,
                 allow_unidentified: bool = False,
                 audit: Callable[..., None] | None = None,
                 on_disconnect: Callable[[Connection], None] | None = None):
        self.path = path
        self.methods = methods
        self.mode = mode
        self.identify = identify
        self.allow_unidentified = allow_unidentified
        self.audit = audit
        self.on_disconnect = on_disconnect
        self._server: asyncio.base_events.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() or self.path.is_socket():
            self.path.unlink()
        self._server = await asyncio.start_unix_server(self._handle, path=str(self.path))
        os.chmod(self.path, self.mode)

    async def close(self):
        if self._server:
            self._server.close()
            for t in list(self._tasks):
                t.cancel()
            # Seit Python 3.12 wartet wait_closed() auf alle Verbindungen – offene Clients schließen.
            for w in list(self._writers):
                w.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 5)
            except asyncio.TimeoutError:
                log.warning("Socket %s: Verbindungen schließen nicht rechtzeitig", self.path)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    async def _handle(self, reader, writer):
        self._writers.add(writer)
        script = None
        if self.identify:
            pid = peer_pid(writer)
            script = self.identify(pid) if pid else None
            if script is None and not self.allow_unidentified:
                conn = Connection(reader, writer, None)
                await conn.send({"jsonrpc": "2.0", "id": None, "error": {
                    "code": protocol.NOT_IDENTIFIED,
                    "message": "Verbindung keinem vom Controller gestarteten Skript zuordenbar"}})
                writer.close()
                self._writers.discard(writer)
                return
            script = script or "extern"
        conn = Connection(reader, writer, script)
        try:
            while True:
                try:
                    frame = await protocol.read_frame_async(reader)
                except (asyncio.IncompleteReadError, ConnectionError):
                    break
                except protocol.ProtocolError as exc:
                    await conn.send({"jsonrpc": "2.0", "id": None,
                                     "error": {"code": protocol.PARSE_ERROR, "message": str(exc)}})
                    break
                if frame[0] != "json":
                    continue  # binäre Frames von Skripten sind für spätere Schnittstellen reserviert
                task = asyncio.create_task(self._dispatch(conn, frame[1]))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        finally:
            conn.closed = True
            if self.on_disconnect:
                self.on_disconnect(conn)
            writer.close()
            self._writers.discard(writer)

    async def _dispatch(self, conn: Connection, msg: Any):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            await conn.send({"jsonrpc": "2.0", "id": None, "error": {
                "code": protocol.INVALID_REQUEST, "message": "Ungültige JSON-RPC-Anfrage"}})
            return
        rid, method = msg.get("id"), msg["method"]
        params = msg.get("params") or {}
        started = time.monotonic()
        status, detail = "ok", None
        try:
            handler = self.methods.get(method)
            if handler is None:
                raise RpcError(protocol.METHOD_NOT_FOUND, f"Unbekannte Methode: {method}")
            if not isinstance(params, dict):
                raise RpcError(protocol.INVALID_PARAMS, "params muss ein Objekt sein")
            result = await handler(CallContext(conn, rid), params)
            response = {"jsonrpc": "2.0", "id": rid, "result": result}
        except RpcError as exc:
            status, detail = "error", exc.message
            response = {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": exc.code, "message": exc.message, "data": exc.data}}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 – jeder Fehler geht als Antwort zurück
            log.exception("Fehler in %s", method)
            status, detail = "error", f"{type(exc).__name__}: {exc}"
            response = {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": protocol.INTERNAL_ERROR, "message": detail}}
        if self.audit:
            self.audit(conn.script, method, status, int((time.monotonic() - started) * 1000), detail)
        if rid is not None:
            await conn.send(response)
