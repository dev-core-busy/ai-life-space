"""Gedächtnis: Schlüssel-Wert-Speicher im Controller, übersteht Neustarts und Selbständerungen.

Jedes Skript hat seinen eigenen Bereich; mit ``geteilt=True`` nutzen alle Skripte einen
gemeinsamen Bereich. Werte: alles, was sich als JSON speichern lässt (max. 1 MiB).
"""

from __future__ import annotations

from typing import Any

from .client import default_client


def get(key: str, default: Any = None, *, geteilt: bool = False) -> Any:
    return default_client().call("memory.get", {"key": key, "default": default, "geteilt": geteilt})


def set(key: str, value: Any, *, geteilt: bool = False) -> None:  # noqa: A001 – bewusst wie dict.set
    default_client().call("memory.set", {"key": key, "value": value, "geteilt": geteilt})


def erhoehen(key: str, n: int = 1, maximum: int | None = None, *, geteilt: bool = False) -> int | None:
    """Zähler atomar erhöhen (auch bei gleichzeitigen Skripten); None, wenn ``maximum`` überschritten
    würde – dann bleibt der Zähler unverändert."""
    return default_client().call("memory.erhoehen", {"key": key, "n": n, "maximum": maximum,
                                                    "geteilt": geteilt})["wert"]


def delete(key: str, *, geteilt: bool = False) -> bool:
    return default_client().call("memory.delete", {"key": key, "geteilt": geteilt})["geloescht"]


def keys(prefix: str = "", *, geteilt: bool = False) -> list[str]:
    return default_client().call("memory.keys", {"prefix": prefix, "geteilt": geteilt})


def eintraege(prefix: str, letzte: int | None = None, *, geteilt: bool = False) -> list[tuple[str, Any]]:
    """Alle ``(Schlüssel, Wert)`` mit diesem Anfang in einem Abruf, nach Schlüssel geordnet; ``letzte``: nur die letzten
    so vielen. Viel sparsamer als ``keys`` und dann je Schlüssel ``get``."""
    params = {"prefix": prefix, "geteilt": geteilt}
    if letzte is not None:
        params["letzte"] = letzte
    return [(k, v) for k, v in default_client().call("memory.eintraege", params)]


def search(query: str, limit: int = 10, *, geteilt: bool = False, praefix: str = "",
           semantisch: bool = False, verbund: bool = False) -> list[dict]:
    """Stichwortsuche über Schlüssel und Werte: ``[{"key", "value", "treffer"}, …]``, beste zuerst.
    ``praefix`` sucht nur in Schlüsseln mit diesem Anfang (z. B. ``"ep:"``). ``semantisch`` sucht im geteilten
    Gedächtnis (``ep:``, ``einsicht:``) zusätzlich nach Bedeutung – sonst bzw. ohne Modell nur nach Stichworten.
    ``verbund`` sucht dort auch im Wissen der verbundenen Geister; solche Treffer tragen ``von`` (dessen Name)."""
    return default_client().call("memory.search", {"query": query, "limit": limit, "geteilt": geteilt,
                                                   "praefix": praefix, "semantisch": semantisch, "verbund": verbund})
