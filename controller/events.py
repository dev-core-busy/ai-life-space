"""Ereignisbus: Skripte und Controller veröffentlichen Ereignisse, Skripte abonnieren sie.

Themen sind Punkt-getrennte Namen (``sensor.temperatur``); Abos dürfen Platzhalter nutzen
(``sensor.*``, ``*``). Ereignisse des Controllers: ``skript.gestartet``, ``skript.beendet``,
``selbstoptimierung.<status>``.
"""

from __future__ import annotations

import fnmatch
import json
import re
import time
from collections import deque
from typing import Awaitable, Callable

TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9_\-.*?]+$")
MAX_DATA = 256 * 1024


class EventError(ValueError):
    pass


def check_topic(topic) -> str:
    if not isinstance(topic, str) or not TOPIC_RE.match(topic) or len(topic) > 200:
        raise EventError(f"Ungültiges Thema: {topic!r} (erlaubt: a-z, 0-9, _, -, Punkte)")
    return topic


def check_pattern(pattern) -> str:
    if not isinstance(pattern, str) or not PATTERN_RE.match(pattern) or len(pattern) > 200:
        raise EventError(f"Ungültiges Abo-Muster: {pattern!r}")
    return pattern


def matches(pattern: str, topic: str) -> bool:
    return fnmatch.fnmatchcase(topic, pattern)


class EventBus:
    def __init__(self, on_publish: Callable[[dict], Awaitable[None]] | None = None, keep: int = 500):
        self._subs: dict[object, set[str]] = {}
        self.recent: deque[dict] = deque(maxlen=keep)
        self.on_publish = on_publish

    def subscribe(self, conn, pattern: str):
        self._subs.setdefault(conn, set()).add(check_pattern(pattern))

    def unsubscribe(self, conn, pattern: str | None = None):
        if pattern is None:
            self._subs.pop(conn, None)
        else:
            self._subs.get(conn, set()).discard(pattern)

    async def publish(self, topic: str, data=None, von: str | None = None, sender=None) -> dict:
        check_topic(topic)
        if len(json.dumps(data, ensure_ascii=False, default=str)) > MAX_DATA:
            raise EventError("Ereignisdaten zu groß (max. 256 KiB)")
        event = {"topic": topic, "data": data, "von": von, "ts": time.time()}
        self.recent.append(event)
        zugestellt = 0
        for conn, patterns in list(self._subs.items()):
            if conn is sender or getattr(conn, "closed", False):
                continue
            if any(matches(p, topic) for p in patterns):
                await conn.notify("event", event)
                zugestellt += 1
        if self.on_publish:
            await self.on_publish(event)
        return {**event, "zugestellt": zugestellt}
