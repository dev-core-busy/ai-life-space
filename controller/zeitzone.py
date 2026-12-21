"""Ortszeit für den ganzen Prozess.

Der Container läuft in UTC; die Zeitzone des Menschen meldet sein Browser (``data/zeitzone``, siehe
``Controller.zeitzone_merken``). Vorher galt sie nur für die ausgeschriebene Uhrzeit im Gespräch – Logs, Zeitangaben in
Prompts, Stundenregeln (Erzieher, Schule, Innensicht) und Tageszähler liefen eine Stunde hinterher. Deshalb setzt der
Controller ``TZ`` für sich selbst (``time.tzset``) und gibt sie an jede Sandbox weiter.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from zoneinfo import ZoneInfo

DATEI = "zeitzone"


def gueltig(zone) -> bool:
    if not isinstance(zone, str) or not zone or len(zone) > 64 or zone.startswith(("/", ".")) or ".." in zone:
        return False
    try:
        ZoneInfo(zone)
    except (ValueError, KeyError, OSError):
        return False
    return True


def gespeichert(data_dir: Path) -> str | None:
    try:
        zone = (Path(data_dir) / DATEI).read_text().strip()
    except OSError:
        return None
    return zone if gueltig(zone) else None


def anwenden(zone: str | None) -> bool:
    """Setzt ``TZ`` für diesen Prozess (und alles, was er danach startet). True, wenn sich etwas geändert hat."""
    if not gueltig(zone) or os.environ.get("TZ") == zone:
        return False
    os.environ["TZ"] = zone
    time.tzset()
    return True


def umgebung() -> dict[str, str]:
    """``TZ`` für die Sandbox (dort ist ``/etc/localtime`` die UTC-Datei des Containers)."""
    zone = os.environ.get("TZ", "")
    return {"TZ": zone} if gueltig(zone) else {}
