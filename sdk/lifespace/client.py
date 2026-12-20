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


class LifespaceTimeout(LifespaceError, TimeoutError):
    """Keine Antwort innerhalb der Wartezeit – ist zugleich ein ``LifespaceError``, damit übliche
    ``except lifespace.LifespaceError``-Schleifen in Skripten sie abfangen."""

    def __init__(self, message: str = "Keine Antwort vom Controller"):
        super().__init__(protocol.CONTROLLER_ERROR, message)


class PendingCall:
    def __init__(self, on_notify: Callable[[dict], None] | None, abbrechen: Callable[[], None] | None = None):
        self.on_notify = on_notify
        self.nr: int | None = None           # Kennung der Anfrage (zum Abbrechen im Controller)
        self._abbrechen = abbrechen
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
            if self._abbrechen:
                self._abbrechen()            # späte Antwort wird verworfen, kein verwaister Eintrag
            raise LifespaceTimeout()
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
        except Exception as exc:  # noqa: BLE001 – auch kaputte Frames beenden die Verbindung sauber
            if not isinstance(exc, (ConnectionError, OSError, protocol.ProtocolError)):
                print(f"[lifespace] Verbindung wegen fehlerhafter Nachricht beendet: {exc!r}", flush=True)
        finally:
            self._closed = True
            try:                              # Socket schließen, damit der Controller die Trennung bemerkt
                self._sock.close()
            except OSError:
                pass
            with self._lock:
                pending, self._pending = self._pending, {}
            for call in pending.values():
                call._finish(error=error)

    def _dispatch(self, msg: dict):
        if not isinstance(msg, dict):
            raise protocol.ProtocolError("JSON-Nachricht ist kein Objekt")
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

    def _send(self, obj: dict | bytes):
        frame = obj if isinstance(obj, bytes) else protocol.encode_json(obj)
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
        try:                                   # erst codieren, dann registrieren: kein verwaister Eintrag
            frame = protocol.encode_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        except (TypeError, ValueError, protocol.ProtocolError) as exc:
            raise LifespaceError(protocol.INVALID_PARAMS, f"Parameter nicht übertragbar: {exc}") from exc

        def abbrechen():
            with self._lock:
                self._pending.pop(rid, None)
        call = PendingCall(on_notify, abbrechen)
        call.nr = rid
        with self._lock:
            self._pending[rid] = call
        try:
            self._send(frame)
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
_default_lock = threading.RLock()
# Wird nach einem Neuverbinden aufgerufen (z. B. von lifespace.events: Abos erneuern) –
# sonst bekämen Dauerläufer, die nur beim Start abonnieren, still keine Ereignisse mehr.
nach_neuverbindung: list[Callable[[Client], None]] = []


def default_client() -> Client:
    """Gemeinsame Verbindung für die Modul-Funktionen (lifespace.llm usw.)."""
    global _default
    with _default_lock:
        if _default is None or _default._closed:
            neu = _default is not None
            _default = Client()
            if neu:
                for f in list(nach_neuverbindung):
                    try:
                        f(_default)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[lifespace] Erneuern nach Neuverbindung fehlgeschlagen: {exc!r}", flush=True)
        return _default
