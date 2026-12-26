"""Ereignisbus: Skripte und Controller veröffentlichen Ereignisse, Skripte abonnieren sie.

Themen sind Punkt-getrennte Namen (``sensor.temperatur``); Abos dürfen Platzhalter nutzen
(``sensor.*``, ``*``). Ereignisse des Controllers: ``skript.gestartet``, ``skript.beendet``,
``selbstoptimierung.<status>``.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import re
import time
from collections import deque
from typing import Awaitable, Callable

TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9_\-.*?#]+$")   # „#“ wie bei MQTT/AMQP: steht für beliebig viel (= „*“)
MAX_DATA = 256 * 1024


class EventError(ValueError):
    pass


# Wer im Dialog sprechen darf: Er ist das Gespräch zwischen dem Menschen und dem Geist. Live stellte ein selbst entwickeltes Skript dort jede
# Stunde „Passt das?“ hinein, mit Knöpfen, auf deren Klick niemand hörte. ``dialog.eingabe`` ist die Stimme des Menschen – von den Skripten
# stellt nur der Prüfstand Fragen (in der Oberfläche ausgeblendet).
DIALOG_ABSENDER = {"dialog.antwort": "geist", "dialog.eingabe": "pruefstand"}


def dialog_pruefen(script: str | None, topic):
    """Lehnt Nachrichten anderer Skripte an den Dialog ab – als Fehler, damit das Skript und sein Entwickler es bemerken."""
    darf = DIALOG_ABSENDER.get(topic) if isinstance(topic, str) else None
    if darf and script not in (darf, f"{darf}@probe"):
        raise EventError("Der Dialog ist das Gespräch zwischen dem Menschen und dem Geist – Skripte und Fähigkeiten schreiben dort nichts "
                         "hinein. Lege das Ergebnis im Gedächtnis ab oder melde es mit einem eigenen Ereignis; davon erzählt der Geist, wenn "
                         "der Mensch danach fragt.")


def check_topic(topic) -> str:
    if not isinstance(topic, str) or not TOPIC_RE.match(topic) or len(topic) > 200:
        raise EventError(f"Ungültiges Thema: {topic!r} (erlaubt: a-z, 0-9, _, -, Punkte)")
    return topic


def check_pattern(pattern) -> str:
    if not isinstance(pattern, str) or not PATTERN_RE.match(pattern) or len(pattern) > 200:
        raise EventError(f"Ungültiges Abo-Muster: {pattern!r} (erlaubt: a-z, 0-9, _, -, Punkte und die Platzhalter "
                         "* ? #, z. B. „sensor.*“)")
    return pattern


def matches(pattern: str, topic: str) -> bool:
    # „a.#“ (MQTT/AMQP) schließt wie dort auch „a“ selbst ein; selbst geschriebene Skripte nutzen diese Schreibweise
    # (live: 228 Abstürze eines Skripts mit „sentiment.#“, als das Muster noch ungültig war)
    if pattern.endswith(".#") and topic == pattern[:-2]:
        return True
    return fnmatch.fnmatchcase(topic, pattern.replace("#", "*"))


class EventBus:
    def __init__(self, on_publish: Callable[[dict], Awaitable[None]] | None = None, keep: int = 500):
        self._subs: dict[object, set[str]] = {}
        self.recent: deque[dict] = deque(maxlen=keep)
        # Dialog getrennt vorhalten: im allgemeinen Puffer verdrängen ihn die vielen Geist-Ereignisse
        self.on_publish = on_publish
        self._zustellungen: set[asyncio.Task] = set()

    def subscribe(self, conn, pattern: str):
        check_pattern(pattern)
        if getattr(conn, "closed", False):          # Verbindung schon getrennt – nicht für immer festhalten
            return
        self._subs.setdefault(conn, set()).add(pattern)

    def unsubscribe(self, conn, pattern: str | None = None):
        if pattern is None:
            self._subs.pop(conn, None)
        else:
            self._subs.get(conn, set()).discard(pattern)

    def hoert(self, script: str, topic: str) -> bool:
        """Hat dieses Skript gerade eine offene Verbindung, die das Thema abonniert hat?"""
        return any(getattr(conn, "script", None) == script and not getattr(conn, "closed", False)
                   and any(matches(p, topic) for p in patterns) for conn, patterns in self._subs.items())

    def zustellen(self, conn, event: dict):
        """Nicht auf langsame Empfänger warten: Zustellung als eigene Aufgabe (die Reihenfolge je Verbindung bleibt
        durch deren Sperre erhalten)."""
        t = asyncio.create_task(conn.notify("event", event))
        self._zustellungen.add(t)
        t.add_done_callback(self._zustellungen.discard)

    async def publish(self, topic: str, data=None, von: str | None = None, sender=None) -> dict:
        check_topic(topic)
        if len(json.dumps(data, ensure_ascii=False, default=str)) > MAX_DATA:
            raise EventError("Ereignisdaten zu groß (max. 256 KiB)")
        event = {"topic": topic, "data": data, "von": von, "ts": time.time()}
        self.recent.append(event)
        zugestellt = 0
        for conn, patterns in list(self._subs.items()):
            if getattr(conn, "closed", False):
                self._subs.pop(conn, None)
                continue
            if conn is sender:
                continue
            if any(matches(p, topic) for p in patterns):
                self.zustellen(conn, event)
                zugestellt += 1
        if self.on_publish:
            await self.on_publish(event)
        return {**event, "zugestellt": zugestellt}
