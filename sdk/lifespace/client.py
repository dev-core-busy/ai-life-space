"""Synchroner IPC-Client für den Controller (läuft in der Sandbox)."""

from __future__ import annotations

import itertools
import os
import queue
import socket
import threading
from typing import Any, Callable

from . import protocol

DEFAULT_SOCKET = "/run/ai-life-space/ipc.sock"


class LifespaceError(Exception):
    """Fehlerantwort des Controllers."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data


class PendingCall:
    def __init__(self, on_notify: Callable[[dict], None] | None):
        self.on_notify = on_notify
        self.on_done: Callable[[], None] | None = None
        self._event = threading.Event()
        self._result: Any = None
        self._error: LifespaceError | None = None

    def _finish(self, result=None, error=None):
        self._result, self._error = result, error
        self._event.set()
        if self.on_done:
            self.on_done()

    @property
    def done(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> Any:
        if not self._event.wait(timeout):
            raise TimeoutError("Keine Antwort vom Controller")
        if self._error:
            raise self._error
        return self._result


class Client:
    """Verbindung zum Controller. Thread-sicher; ein Lese-Thread verteilt Antworten."""

    def __init__(self, path: str | None = None):
        self.path = path or os.environ.get("LIFESPACE_SOCKET", DEFAULT_SOCKET)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.connect(self.path)
        self._send_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._pending: dict[int, PendingCall] = {}
        self._lock = threading.Lock()
        self._event_handlers: dict[str, list[Callable[[dict], None]]] = {}
        # Ereignisse werden in einem eigenen Thread zugestellt: Handler dürfen so selbst das SDK
        # benutzen (publish, memory, …), ohne den Lese-Thread zu blockieren (sonst Deadlock).
        self._event_queue: queue.Queue = queue.Queue()
        self._event_thread: threading.Thread | None = None
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    # -- intern ---------------------------------------------------------
    def _read_loop(self):
        error = LifespaceError(protocol.CONTROLLER_ERROR, "Verbindung zum Controller getrennt")
        try:
            while True:
                frame = protocol.read_frame_sync(self._sock)
                if frame[0] == "json":
                    self._dispatch(frame[1])
                else:
                    self._dispatch_binary(frame[1], frame[2])
        except (ConnectionError, OSError, protocol.ProtocolError):
            pass
        finally:
            self._closed = True
            with self._lock:
                pending, self._pending = self._pending, {}
            for call in pending.values():
                call._finish(error=error)

    def _dispatch(self, msg: dict):
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._lock:
                call = self._pending.pop(msg["id"], None)
            if call is None:
                return
            if "error" in msg:
                err = msg["error"]
                call._finish(error=LifespaceError(err.get("code", 0), err.get("message", ""), err.get("data")))
            else:
                call._finish(result=msg.get("result"))
            return
        params = msg.get("params") or {}
        rid = params.get("request_id")
        if rid is not None:
            with self._lock:
                call = self._pending.get(rid)
            if call and call.on_notify:
                call.on_notify({"method": msg.get("method"), **params})
            return
        if self._event_handlers.get(msg.get("method", "")):
            if self._event_thread is None:
                self._event_thread = threading.Thread(target=self._event_loop, daemon=True)
                self._event_thread.start()
            self._event_queue.put((msg.get("method", ""), params))

    def _event_loop(self):
        while True:
            method, params = self._event_queue.get()
            for handler in list(self._event_handlers.get(method, [])):
                try:
                    handler(params)
                except Exception as exc:  # noqa: BLE001 – ein Handler darf die Zustellung nicht beenden
                    print(f"[lifespace] Ereignis-Handler fehlgeschlagen: {exc!r}", flush=True)

    def _dispatch_binary(self, header: dict, data: bytes):
        rid = header.get("request_id")
        with self._lock:
            call = self._pending.get(rid) if rid is not None else None
        if call and call.on_notify:
            call.on_notify({"method": "binary", "header": header, "data": data})

    def _send(self, obj: dict):
        frame = protocol.encode_json(obj)
        try:
            with self._send_lock:
                self._sock.sendall(frame)
        except OSError as exc:      # z. B. BrokenPipe, wenn der Controller die Verbindung schließt
            self._closed = True
            raise LifespaceError(protocol.CONTROLLER_ERROR, f"Verbindung zum Controller getrennt ({exc})") from exc

    # -- öffentlich -----------------------------------------------------
    def start(self, method: str, params: dict | None = None,
              on_notify: Callable[[dict], None] | None = None) -> PendingCall:
        if self._closed:
            raise LifespaceError(protocol.CONTROLLER_ERROR, "Verbindung zum Controller getrennt")
        rid = next(self._ids)
        call = PendingCall(on_notify)
        with self._lock:
            self._pending[rid] = call
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        except LifespaceError:
            with self._lock:
                self._pending.pop(rid, None)
            raise
        return call

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        return self.start(method, params).wait(timeout)

    def on_event(self, method: str, handler: Callable[[dict], None]):
        self._event_handlers.setdefault(method, []).append(handler)

    def close(self):
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()


_default: Client | None = None
_default_lock = threading.Lock()


def default_client() -> Client:
    """Gemeinsame Verbindung für die Modul-Funktionen (lifespace.llm usw.)."""
    global _default
    with _default_lock:
        if _default is None or _default._closed:
            _default = Client()
        return _default
