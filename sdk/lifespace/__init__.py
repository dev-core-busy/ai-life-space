"""lifespace – SDK für Skripte in der ai-life-space-Sandbox.

Alle Zugriffe nach außen laufen über den Controller::

    import lifespace
    lifespace.ping()
    antwort = lifespace.llm.ask("Wie spät ist es auf dem Mars?")
    for text in lifespace.llm.stream([{"role": "user", "content": "Erzähl was"}]):
        print(text, end="")
    lifespace.packages.install("numpy")
    lifespace.memory.set("zaehler", 1)
    lifespace.events.publish("sensor.temperatur", {"wert": 21.5})
    lifespace.self.propose_change({"main.py": neuer_code}, beschreibung="…")
    lifespace.process.spawn("helfer", {"main.py": "print('hallo')"})
    lifespace.programmierer.arbeite("Schreibe …", abgabe=["main.py"])     # schreiben, ausführen, berichtigen
    lifespace.verbund.senden("ARIS", "Hallo!")     # anderer Geist (verbundene Installation)
"""

from . import dialog, events, kamera, lautsprecher, leinwand, llm, memory, mikrofon, packages, process, programmierer, stt, verbund, vision, web, werkstatt
from . import self as self  # noqa: PLW0127 – Modul heißt bewusst "self" (lifespace.self.propose_change)
from .client import Client, LifespaceError, default_client

__all__ = ["Client", "LifespaceError", "default_client", "dialog", "events", "llm", "memory", "packages",
           "process", "self", "web", "leinwand", "verbund", "kamera", "mikrofon", "lautsprecher", "stt", "vision", "programmierer",
           "werkstatt", "ping", "whoami"]


def ping() -> dict:
    """Prüft die Verbindung zum Controller."""
    return default_client().call("ping")


def whoami() -> str:
    """Name dieses Skripts, wie der Controller es kennt."""
    return default_client().call("whoami")["script"]
