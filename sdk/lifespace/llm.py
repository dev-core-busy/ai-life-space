"""Zugriff auf das eine, im Controller konfigurierte LLM.

Nachrichtenformat (anbieterneutral)::

    {"role": "system" | "user" | "assistant" | "tool", "content": "..."}
    # Assistent mit Tool-Aufrufen:
    {"role": "assistant", "content": "...", "tool_calls": [{"id": ..., "name": ..., "arguments": {...}}]}
    # Tool-Ergebnis:
    {"role": "tool", "tool_call_id": "...", "content": "..."}

Tools::

    {"name": "...", "description": "...", "parameters": {<JSON-Schema>}}

Antwort::

    {"content": str, "tool_calls": [...], "stop_reason": str,
     "usage": {"input_tokens": int, "output_tokens": int}}
"""

from __future__ import annotations

import contextlib
import functools
import queue
import threading
from typing import Iterator

from .client import LifespaceError, default_client

_lokal = threading.local()


@contextlib.contextmanager
def vorrang(sofort: bool = False):
    """Alle LLM-Aufrufe in diesem Block (in diesem Thread) dienen einer Antwort an einen wartenden Menschen: Sie
    dürfen die für Gespräche reservierten Limits nutzen. ``sofort``: Er wartet genau jetzt – andere LLM-Aufrufe
    treten solange zurück (nicht für Arbeit, die nach der Antwort nebenher läuft). Der Controller gewährt das nur, solange ein Mensch in
    Reichweite ist (Chat, Sprache oder Kamera)."""
    alt = getattr(_lokal, "an", False)
    _lokal.an = "sofort" if sofort else True
    try:
        yield
    finally:
        _lokal.an = alt


def mit_vorrang(f):
    """``f`` mit Vorrang ausführen – für Arbeit, die in einem anderen Thread weiterläuft (Thread-Pools)."""
    @functools.wraps(f)
    def huelle(*a, **k):
        with vorrang():
            return f(*a, **k)
    return huelle


@contextlib.contextmanager
def _merken(**felder):
    alt = {k: getattr(_lokal, k, None) for k in felder}
    for k, v in felder.items():
        setattr(_lokal, k, v)
    try:
        yield
    finally:
        for k, v in alt.items():
            setattr(_lokal, k, v)


def aufgabe(key: str | None):
    """``with llm.aufgabe("ziel:…"):`` – diese LLM-Aufrufe (in diesem Thread) dienen einer Aufgabe der Prioritätenliste. Ist das
    Kontingent erschöpft, warten sie in der Reihenfolge dieser Liste."""
    return _merken(aufgabe=key)


def zweck(name: str):
    """``with llm.zweck("gespraech"):`` – worauf jemand wartet: ``gespraech`` (Erzieher, Schule, Vertretung …), ``verbund``."""
    return _merken(zweck=name)


def geduld(sekunden: float):
    """So lange warten LLM-Aufrufe in diesem Block höchstens auf freies Kontingent (Standard: der Controller, 30 Minuten). Danach
    ``LifespaceError`` mit ``RATE_LIMITED``; ``data["frei_in_s"]`` sagt, wann es sich wieder lohnt."""
    return _merken(geduld=float(sekunden))


def _params(messages, tools, max_tokens, stream, denken=None, genau=False, timeout=None):
    params: dict = {"messages": messages, "stream": stream}
    geduld_s = getattr(_lokal, "geduld", None)
    if timeout is not None:                      # wer selbst nur kurz wartet, darf nicht ewig in der Schlange stehen
        geduld_s = min(timeout / 2, geduld_s if geduld_s is not None else timeout / 2)
    if geduld_s is not None:
        params["warten_s"] = geduld_s
    for feld in ("aufgabe", "zweck"):
        if getattr(_lokal, feld, None):
            params[feld] = getattr(_lokal, feld)
    if getattr(_lokal, "an", False):
        params["vorrang"] = True
        if _lokal.an == "sofort":
            params["sofort"] = True
    if tools:
        params["tools"] = tools
    if max_tokens:
        params["max_tokens"] = max_tokens
    if denken is not None:
        params["denken"] = bool(denken)
    if genau:
        params["genau"] = True
    return params


def chat(messages: list[dict], tools: list[dict] | None = None,
         max_tokens: int | None = None, timeout: float | None = None, denken: bool | None = None,
         genau: bool = False) -> dict:
    """Schickt eine Unterhaltung an das LLM und liefert die vollständige Antwort.

    ``denken=False``: Das Modell antwortet sofort, ohne vorher still nachzudenken – viel schneller und sparsamer,
    für schwierige Aufgaben aber schlechter. Ist das Kontingent erschöpft, wartet der Aufruf, bis er an der Reihe ist (``geduld``). ``None`` = Einstellung des Controllers. ``genau``: Temperatur 0 – für
    Urteile und Zuordnungen, die bei gleichem Text gleich ausfallen sollen."""
    return default_client().call("llm.chat", _params(messages, tools, max_tokens, False, denken, genau, timeout), timeout)


def ask(prompt: str, timeout: float | None = None) -> str:
    """Kurzform: eine Frage, eine Text-Antwort."""
    return chat([{"role": "user", "content": prompt}], timeout=timeout)["content"]


def see(bild: bytes, prompt: str, media_type: str = "image/jpeg", timeout: float | None = None,
        denken: bool | None = None) -> str:
    """Schickt ein Bild (z. B. ``lifespace.kamera.foto()``) mit einer Frage an das LLM.

    Das konfigurierte LLM muss Bilder verstehen (multimodal)."""
    import base64
    content = [{"type": "text", "text": prompt},
               {"type": "image", "media_type": media_type, "data": base64.b64encode(bild).decode()}]
    return chat([{"role": "user", "content": content}], timeout=timeout, denken=denken)["content"]


def verbrauch() -> dict:
    """LLM-Verbrauch je Minute/Stunde/Tag und gesetzte Limits (Interozeption)."""
    return default_client().call("llm.verbrauch")


class Stream:
    """Iteriert über Text-Stücke; danach steht die vollständige Antwort in ``result`` (None nach ``abbrechen``)."""

    def __init__(self, messages, tools, max_tokens, denken=None):
        self._abgebrochen = False
        self._queue: queue.Queue = queue.Queue()
        self._call = default_client().start(
            "llm.chat", _params(messages, tools, max_tokens, True, denken), on_notify=self._on_notify
        )
        self._call.on_done = lambda: self._queue.put(None)
        if self._call.done:
            self._queue.put(None)
        self.result: dict | None = None

    def abbrechen(self):
        """Beendet die Antwort (auch aus einem anderen Thread): Der Controller stellt den LLM-Aufruf ein, das Iterieren
        endet sofort. Verbraucht keine weiteren Tokens."""
        if self._abgebrochen or self._call.done:
            return
        self._abgebrochen = True
        self._queue.put(None)
        try:
            default_client().start("llm.abbrechen", {"anfrage": self._call.nr})
        except LifespaceError:
            pass                                 # Verbindung weg: dann läuft der Aufruf ohnehin ins Leere

    def _on_notify(self, note: dict):
        if note.get("method") == "llm.delta":
            self._queue.put(note.get("text", ""))

    def __iter__(self) -> Iterator[str]:
        while (item := self._queue.get()) is not None and not self._abgebrochen:
            yield item
        if not self._abgebrochen:
            self.result = self._call.wait()


def stream(messages: list[dict], tools: list[dict] | None = None,
           max_tokens: int | None = None, denken: bool | None = None) -> Stream:
    """Streamt die Antwort: ``for text in llm.stream(msgs): ...`` (``denken`` wie bei ``chat``)"""
    return Stream(messages, tools, max_tokens, denken)
