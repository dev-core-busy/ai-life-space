"""ai-life-space Controller."""

import sys
from pathlib import Path

import os

# ROOT: wo der Code liegt (Image oder aktualisierter Stand unter data/update/code/<commit>).
# HOME: wo Konfiguration, Daten und life-space liegen – bleibt bei Aktualisierungen gleich.
ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("LIFESPACE_HOME") or ROOT).resolve()
# Das Protokoll liegt im SDK und wird von beiden Seiten genutzt.
_sdk = str(ROOT / "sdk")
if _sdk not in sys.path:
    sys.path.insert(0, _sdk)

__version__ = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else "0.0.0"
