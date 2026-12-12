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

import queue
from typing import Iterator

from .client import default_client


def _params(messages, tools, max_tokens, stream):
    params: dict = {"messages": messages, "stream": stream}
    if tools:
        params["tools"] = tools
    if max_tokens:
        params["max_tokens"] = max_tokens
    return params


def chat(messages: list[dict], tools: list[dict] | None = None,
         max_tokens: int | None = None, timeout: float | None = None) -> dict:
    """Schickt eine Unterhaltung an das LLM und liefert die vollständige Antwort."""
    return default_client().call("llm.chat", _params(messages, tools, max_tokens, False), timeout)


def ask(prompt: str, timeout: float | None = None) -> str:
    """Kurzform: eine Frage, eine Text-Antwort."""
    return chat([{"role": "user", "content": prompt}], timeout=timeout)["content"]


def see(bild: bytes, prompt: str, media_type: str = "image/jpeg", timeout: float | None = None) -> str:
    """Schickt ein Bild (z. B. ``lifespace.kamera.foto()``) mit einer Frage an das LLM.

    Das konfigurierte LLM muss Bilder verstehen (multimodal)."""
    import base64
    content = [{"type": "text", "text": prompt},
               {"type": "image", "media_type": media_type, "data": base64.b64encode(bild).decode()}]
    return chat([{"role": "user", "content": content}], timeout=timeout)["content"]


def verbrauch() -> dict:
    """LLM-Verbrauch je Minute/Stunde/Tag und gesetzte Limits (Interozeption)."""
    return default_client().call("llm.verbrauch")


class Stream:
    """Iteriert über Text-Stücke; danach steht die vollständige Antwort in ``result``."""

    def __init__(self, messages, tools, max_tokens):
        self._queue: queue.Queue = queue.Queue()
        self._call = default_client().start(
            "llm.chat", _params(messages, tools, max_tokens, True), on_notify=self._on_notify
        )
        self._call.on_done = lambda: self._queue.put(None)
        if self._call.done:
            self._queue.put(None)
        self.result: dict | None = None

    def _on_notify(self, note: dict):
        if note.get("method") == "llm.delta":
            self._queue.put(note.get("text", ""))

    def __iter__(self) -> Iterator[str]:
        while (item := self._queue.get()) is not None:
            yield item
        self.result = self._call.wait()


def stream(messages: list[dict], tools: list[dict] | None = None,
           max_tokens: int | None = None) -> Stream:
    """Streamt die Antwort: ``for text in llm.stream(msgs): ...``"""
    return Stream(messages, tools, max_tokens)
