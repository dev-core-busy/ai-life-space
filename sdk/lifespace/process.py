"""Andere Skripte anlegen und starten."""

from __future__ import annotations

from .client import default_client


def spawn(name: str, dateien: dict[str, str], manifest: dict | None = None, starten: bool = True) -> dict:
    """Legt ``life-space/<name>/`` mit den Dateien (und optional einem Manifest) an und startet es.

    Beispiel::

        lifespace.process.spawn("helfer", {"main.py": "print('hallo')"},
                                manifest={"ziel": "Hilft", "neustart": "bei_fehler"})
    """
    return default_client().call("process.spawn", {"name": name, "dateien": dateien,
                                                   "manifest": manifest, "starten": starten})


def start(name: str) -> dict:
    return default_client().call("process.start", {"name": name})


def list() -> list[dict]:  # noqa: A001
    return default_client().call("process.list")


def entscheiden(name: str, entscheidung: str, begruendung: str = "", dateien: dict[str, str] | None = None) -> dict:
    """Über ein selbst entwickeltes Skript entscheiden (nur sein Entwickler): ``"verbessern"`` mit neuen
    ``dateien`` (läuft über die Selbstoptimierung, Ergebnis als Ereignis ``skript.verbessert`` bzw.
    ``skript.verbesserung_abgelehnt``) oder ``"archivieren"`` (zurücknehmbar). Anlass ist meist ``skript.pruefung``."""
    return default_client().call("process.entscheiden", {"name": name, "entscheidung": entscheidung,
                                                         "begruendung": begruendung, "dateien": dateien})
