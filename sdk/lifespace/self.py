"""Selbstoptimierung: Änderungen am eigenen Skript vorschlagen.

    erg = lifespace.self.propose_change(
        {"main.py": neuer_code},
        beschreibung="Schnellere Suche",
    )
    if erg["status"].startswith("angenommen"): ...

Der Controller sichert den alten Stand, prüft die neue Version in einer Test-Sandbox
(Manifest ``test``; letzte Ausgabezeile ``{"messwert": <Zahl>}``) und übernimmt sie nur,
wenn der Test besteht und der Messwert besser ist. Wirksam wird sie beim nächsten Start;
``restart()`` startet sofort neu. Stürzt das Skript danach mehrfach ab, nimmt der Controller
die Änderung zurück.

Rückgabe: ``{"id", "status", "grund", "messwert_vorher", "messwert_nachher", "dateien", …}``
mit Status ``angenommen``, ``angenommen_ungeprueft`` (kein Test im Manifest) oder ``abgelehnt``.
"""

from __future__ import annotations

import os

from .client import default_client


def propose_change(dateien: dict[str, str] | None = None, loeschen: list[str] | None = None,
                   beschreibung: str = "", timeout: float | None = None) -> dict:
    """Pfade sind relativ zum eigenen Skriptverzeichnis."""
    return default_client().call("self.propose_change", {"dateien": dateien or {}, "loeschen": loeschen or [],
                                                         "beschreibung": beschreibung}, timeout)


def retire(pfade: list[str], grund: str = "", timeout: float | None = None) -> dict:
    """Eigene Dateien abschalten (z. B. eine kaputte Fähigkeit): der Controller sichert sie, verschiebt sie
    nach ``abgeschaltet/`` und trägt das in die Liste der Selbständerungen ein (dort zurücknehmbar).
    Einstiegspunkt, Manifest und Testdatei sind ausgenommen. Rückgabe ``{"id", "status", "verschoben", …}``."""
    return default_client().call("self.retire", {"pfade": list(pfade), "grund": grund}, timeout)


def restart() -> None:
    """Lässt den Controller dieses Skript neu starten (nach dieser Antwort)."""
    default_client().call("self.restart")


def name() -> str:
    return os.environ.get("LIFESPACE_SCRIPT", "")


def probe() -> bool:
    """True, wenn dieser Lauf ein Test in der Probe-Sandbox ist."""
    return os.environ.get("LIFESPACE_PROBE") == "1"
