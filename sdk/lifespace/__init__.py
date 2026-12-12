"""lifespace – SDK für Skripte in der ai-life-space-Sandbox.

Alle Zugriffe nach außen laufen über den Controller::

    import lifespace
    lifespace.ping()
    antwort = lifespace.llm.ask("Wie spät ist es auf dem Mars?")
    for text in lifespace.llm.stream([{"role": "user", "content": "Erzähl was"}]):
        print(text, end="")
    lifespace.packages.install("numpy")
"""

from . import llm, packages
from .client import Client, LifespaceError, default_client

__all__ = ["Client", "LifespaceError", "default_client", "llm", "packages", "ping", "whoami"]


def ping() -> dict:
    """Prüft die Verbindung zum Controller."""
    return default_client().call("ping")


def whoami() -> str:
    """Name dieses Skripts, wie der Controller es kennt."""
    return default_client().call("whoami")["script"]
