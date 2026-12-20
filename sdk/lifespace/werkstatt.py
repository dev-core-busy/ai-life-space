"""Werkstatt: Wegwerf-Sandbox zum Schreiben und Ausprobieren von Code (siehe ``controller/werkstatt.py``).

    with lifespace.werkstatt.Werkstatt({"main.py": code}) as w:
        erg = w.ausfuehren("python main.py")      # {"ausgabe", "exit", "zeit_abgelaufen", "trockenlauf", …}
        dateien = w.lesen(["*.py"])

Befehle sehen nur den eigenen Arbeitsordner; Ereignisse, Sprechen, Gedächtnis schreiben usw. bleiben Trockenlauf.
"""

from __future__ import annotations

from .client import LifespaceError, default_client


class Werkstatt:
    def __init__(self, dateien: dict[str, str] | None = None):
        self.id = default_client().call("werkstatt.oeffnen", {"dateien": dateien or {}})["id"]

    def ausfuehren(self, befehl: str, zeit_s: float | None = None, dateien: dict[str, str] | None = None) -> dict:
        return default_client().call("werkstatt.ausfuehren", {"id": self.id, "befehl": befehl, "zeit_s": zeit_s,
                                                              "dateien": dateien})

    def lesen(self, muster: list[str]) -> dict[str, str]:
        return default_client().call("werkstatt.lesen", {"id": self.id, "muster": muster})

    def manifest(self) -> dict:
        """``skript.yaml`` so prüfen und lesen, wie der Controller es beim Start täte; ``{"fehler": …}``, wenn es nicht geht."""
        return default_client().call("werkstatt.manifest", {"id": self.id})

    def schliessen(self) -> None:
        try:
            default_client().call("werkstatt.schliessen", {"id": self.id})
        except LifespaceError:
            pass                                  # schon abgelaufen

    def __enter__(self) -> "Werkstatt":
        return self

    def __exit__(self, *_):
        self.schliessen()
