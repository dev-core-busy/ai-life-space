"""Python-Pakete über den Controller installieren (in der Sandbox gibt es kein Netz)."""

from __future__ import annotations

from .client import default_client

# Steht in der Fehlermeldung des Controllers, wenn dieselbe Installation zu oft gescheitert ist
AUFGEGEBEN = "Nicht noch einmal versuchen"


def install(spec: str, timeout: float | None = 600) -> dict:
    """Installiert ein Paket, z. B. ``install("numpy")`` oder ``install("requests>=2")``.

    Danach ist es sofort importierbar (die Paket-venv ist in die Sandbox gemountet).
    """
    result = default_client().call("packages.install", {"spec": spec}, timeout)
    import importlib
    importlib.invalidate_caches()
    return result


def list_installed() -> list[dict]:
    """Liste der installierten Pakete: ``[{"name": ..., "version": ...}, ...]``."""
    return default_client().call("packages.list")
