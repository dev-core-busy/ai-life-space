"""Kamera – geöffnet und verteilt vom Controller.

    jpg = lifespace.kamera.foto()                         # bytes (JPEG)
    beschreibung = lifespace.llm.see(jpg, "Was ist zu sehen?")
    for jpg in lifespace.kamera.bilder(anzahl=10, fps=2): ...

Bewegung vor der Kamera kommt als Ereignis ``kamera.bewegung`` (Manifest ``ausloeser``).
"""

from __future__ import annotations

import base64
import queue
from typing import Iterator

from .client import default_client


def foto(timeout: float | None = 30) -> bytes:
    r = default_client().call("kamera.foto", {}, timeout)
    return base64.b64decode(r["jpeg_base64"])


def bilder(anzahl: int = 10, fps: float = 2) -> Iterator[bytes]:
    """Liefert ``anzahl`` Bilder (JPEG) mit höchstens ``fps`` Bildern pro Sekunde."""
    q: queue.Queue = queue.Queue()

    def on_notify(note):
        if note.get("method") == "binary":
            q.put(note["data"])

    call = default_client().start("kamera.stream", {"anzahl": anzahl, "fps": fps}, on_notify=on_notify)
    call.on_done = lambda: q.put(None)
    if call.done:
        q.put(None)
    while (item := q.get()) is not None:
        yield item
    call.wait()
