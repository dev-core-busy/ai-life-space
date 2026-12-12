"""ai-life-space Controller."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Das Protokoll liegt im SDK und wird von beiden Seiten genutzt.
_sdk = str(ROOT / "sdk")
if _sdk not in sys.path:
    sys.path.insert(0, _sdk)

__version__ = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else "0.0.0"
