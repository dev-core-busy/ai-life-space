"""Internet – ausschließlich über den Proxy des Controllers.

    seite = lifespace.web.fetch("https://de.wikipedia.org/wiki/Linux")      # Text der Seite
    print(seite["titel"], seite["text"][:500])
    roh = lifespace.web.fetch("https://example.org/daten.json", mode="raw")  # Rohinhalt
    treffer = lifespace.web.search("bubblewrap sandbox")                     # [{"titel","url","auszug"}]

Jede Domain wird geprüft (Blocklisten, KI-Bewertung). Blockierte Abrufe lösen
``BlockedError`` aus (Unterklasse von ``LifespaceError``).

Antwort von ``fetch``: ``{"url", "final_url", "status", "content_type", "headers", "bytes",
"titel", "text"}`` – bei Binärdaten statt ``text`` das Feld ``data_base64``.
"""

from __future__ import annotations

from .client import LifespaceError, default_client


class BlockedError(LifespaceError):
    pass


def fetch(url: str, mode: str = "text", method: str = "GET", headers: dict | None = None,
          data: str | None = None, json=None, timeout: float | None = None) -> dict:
    """mode: "text" (HTML wird zu lesbarem Text) oder "raw" (Inhalt unverändert)."""
    try:
        return default_client().call("web.fetch", {"url": url, "mode": mode, "method": method,
                                                   "headers": headers, "data": data, "json": json}, timeout)
    except LifespaceError as exc:
        if isinstance(exc.data, dict) and exc.data.get("blockiert"):
            raise BlockedError(exc.code, exc.message, exc.data) from None
        raise


def search(query: str, anzahl: int = 10) -> list[dict]:
    return default_client().call("web.search", {"query": query, "anzahl": anzahl})
