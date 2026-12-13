"""Ereignisse veröffentlichen und abonnieren.

    lifespace.events.publish("sensor.temperatur", {"wert": 21.5})
    lifespace.events.subscribe("sensor.*", lambda ev: print(ev["topic"], ev["data"]))
    ev = lifespace.events.wait("befehl.*", timeout=60)

Ein Ereignis ist ``{"topic", "data", "von", "ts"}``. Handler laufen nacheinander in einem eigenen
Zustell-Thread und dürfen das SDK benutzen; lange Arbeit trotzdem besser in eine Queue legen. Vom Controller kommen u. a.
``skript.gestartet``, ``skript.beendet`` und ``selbstoptimierung.*``.

Wurde das Skript durch ein Ereignis (Manifest ``ausloeser``) gestartet, liefert
``trigger()`` dieses Ereignis.
"""

from __future__ import annotations

import fnmatch
import json
import os
import queue
import threading
from typing import Callable

from . import client as _client
from .client import default_client

_registered_on: object | None = None
_handlers: list[tuple[str, Callable[[dict], None]]] = []
_lock = threading.RLock()


def _dispatch(event: dict):
    for pattern, handler in list(_handlers):
        if fnmatch.fnmatchcase(event.get("topic", ""), pattern):
            try:
                handler(event)
            except Exception as exc:  # noqa: BLE001 – ein fehlerhafter Handler darf den Empfang nicht stoppen
                print(f"[lifespace.events] Handler für {pattern!r} fehlgeschlagen: {exc!r}", flush=True)


def publish(topic: str, data=None) -> int:
    """Veröffentlicht ein Ereignis; Rückgabe: Anzahl der Empfänger (ohne den Absender)."""
    return default_client().call("events.publish", {"topic": topic, "data": data})["zugestellt"]


def _registrieren(client) -> None:
    global _registered_on
    with _lock:
        if _registered_on is not client:
            client.on_event("event", _dispatch)
            _registered_on = client


def _abos_erneuern(client) -> None:
    """Nach einem Neuverbinden: Zustellung und alle bisherigen Abos auf der neuen Verbindung."""
    _registrieren(client)
    with _lock:
        muster = sorted({p for p, _ in _handlers})
    for p in muster:
        client.call("events.subscribe", {"pattern": p})


_client.nach_neuverbindung.append(_abos_erneuern)


def subscribe(pattern: str, handler: Callable[[dict], None]) -> None:
    client = default_client()
    _registrieren(client)
    with _lock:
        _handlers.append((pattern, handler))
    client.call("events.subscribe", {"pattern": pattern})


def unsubscribe(pattern: str) -> None:
    with _lock:
        _handlers[:] = [(p, h) for p, h in _handlers if p != pattern]
        noch = any(p == pattern for p, _ in _handlers)
    if not noch:
        default_client().call("events.unsubscribe", {"pattern": pattern})


def remove_handler(handler: Callable[[dict], None]) -> None:
    """Einen einzelnen Handler entfernen (das Abo beim Controller bleibt für andere Handler bestehen)."""
    with _lock:
        _handlers[:] = [(p, h) for p, h in _handlers if h is not handler]


def wait(pattern: str, timeout: float | None = None) -> dict | None:
    """Wartet auf das nächste passende Ereignis (None bei Zeitüberschreitung).
    Nicht aus einem Ereignis-Handler aufrufen: der Zustell-Thread würde auf sich selbst warten."""
    c = default_client()
    if c._event_thread is not None and threading.current_thread() is c._event_thread:
        raise RuntimeError("events.wait() ist in einem Ereignis-Handler nicht möglich (würde die Zustellung "
                           "blockieren) – stattdessen subscribe() mit eigenem Handler verwenden")
    q: queue.Queue = queue.Queue()
    handler = q.put
    subscribe(pattern, handler)
    try:
        return q.get(timeout=timeout)
    except queue.Empty:
        return None
    finally:
        with _lock:
            _handlers[:] = [(p, h) for p, h in _handlers if h is not handler]


def trigger() -> dict | None:
    """Das Ereignis, durch das dieses Skript gestartet wurde (oder None)."""
    raw = os.environ.get("LIFESPACE_EVENT")
    return json.loads(raw) if raw else None


def anlass() -> str:
    """Warum das Skript läuft: "" (manuell/Autostart), "zeitplan", "ereignis", "spawn:<skript>" …"""
    return os.environ.get("LIFESPACE_ANLASS", "")
