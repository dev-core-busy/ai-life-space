"""Paket-venv unter data/venv: Installation nur über den Controller."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import time
from pathlib import Path

from lifespace.packages import AUFGEGEBEN

# Anforderungs-String ohne pip-Optionen (keine führenden "-", keine Pfade/URLs).
_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*(\[[A-Za-z0-9._,\-]+\])?\s*([<>=!~]=?\s*[A-Za-z0-9.*+!\-]+\s*,?\s*)*$")


VERSUCHE_MAX = 2               # so oft darf dieselbe Installation scheitern …
SPERRE_S = 24 * 3600           # … dann lehnt der Controller sie für Skripte so lange ab (Neustart hebt es auf)
# Netzstörungen gehen vorbei und zählen nicht als Scheitern des Pakets
_NETZ = re.compile(r"name resolution|NewConnectionError|ConnectionError|ConnectionReset|timed out|ReadTimeout|"
                   r"Network is unreachable|HTTP error 5\d\d", re.IGNORECASE)


class PackageError(Exception):
    pass


def fehlergrund(text: str) -> str:
    """Der Grund in einem Satz – die pip-Ausgabe beginnt mit seitenlangen Build-Meldungen, der Grund steht am Ende."""
    bau = sorted(set(re.findall(r"Failed building wheel for ([\w.\-]+)", text)))
    if bau:
        compiler = shutil.which("c++") or shutil.which("g++")
        return (f"{', '.join(bau)} gibt es nicht fertig gebaut, und das Kompilieren "
                + ("ist gescheitert" if compiler else "geht hier nicht (kein C++-Compiler vorhanden)"))
    fehler = [z.strip()[6:].strip() for z in text.splitlines() if z.strip().startswith("ERROR:")]
    return (fehler[-1] if fehler else "unbekannter Fehler")[:300]


class Packages:
    def __init__(self, venv_dir: Path):
        self.venv_dir = venv_dir
        self._lock = asyncio.Lock()
        self._gescheitert: dict[str, tuple[int, float, str]] = {}    # Paketangabe → Anzahl, Zeitpunkt, Grund

    @staticmethod
    def _schluessel(spec: str) -> str:
        return re.sub(r"[-_.]+", "-", re.sub(r"\s+", "", spec)).lower()

    def _aufgegeben(self, spec: str) -> str | None:
        """Meldung, wenn diese Installation schon ``VERSUCHE_MAX``-mal am selben Paket gescheitert ist."""
        anzahl, ts, grund = self._gescheitert.get(self._schluessel(spec), (0, 0.0, ""))
        if anzahl < VERSUCHE_MAX or time.time() - ts > SPERRE_S:
            return None
        return (f"{spec} ist {anzahl}-mal gescheitert: {grund}. {AUFGEGEBEN} – nutze, was schon da ist, ein anderes "
                "Paket oder einen anderen Weg.")

    @property
    def python(self) -> Path:
        return self.venv_dir / "bin" / "python"

    async def ensure_venv(self):
        if self.python.exists():
            return
        self.venv_dir.parent.mkdir(parents=True, exist_ok=True)
        # Basis-Interpreter aus /usr verwenden: der ist in der Sandbox read-only verfügbar.
        base = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        proc = await asyncio.create_subprocess_exec(
            base, "-m", "venv", str(self.venv_dir),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        if proc.returncode != 0:
            raise PackageError(f"venv konnte nicht angelegt werden: {out.decode(errors='replace')}")

    @staticmethod
    def validate(spec: str) -> str:
        spec = (spec or "").strip()
        if not spec or not _SPEC.match(spec):
            raise PackageError(f"Ungültige Paketangabe: {spec!r}")
        return spec

    async def install(self, spec: str, von_hand: bool = False) -> dict:
        """``von_hand``: der Mensch darf es jederzeit wieder versuchen, Skripte nach ``VERSUCHE_MAX`` nicht mehr."""
        spec = self.validate(spec)
        async with self._lock:
            if not von_hand and (meldung := self._aufgegeben(spec)):
                raise PackageError(meldung)
            await self.ensure_venv()
            proc = await asyncio.create_subprocess_exec(
                str(self.python), "-m", "pip", "install", "--disable-pip-version-check", spec,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await proc.communicate()
        text = out.decode(errors="replace")
        key = self._schluessel(spec)
        if proc.returncode != 0:
            grund = fehlergrund(text)
            if not _NETZ.search(text):
                anzahl, ts, _ = self._gescheitert.get(key, (0, 0.0, ""))
                self._gescheitert[key] = (anzahl + 1 if time.time() - ts <= SPERRE_S else 1, time.time(), grund)
            kopf = self._aufgegeben(spec) or f"pip install {spec} fehlgeschlagen: {grund}"
            raise PackageError(f"{kopf}\n{text[-4000:]}")
        self._gescheitert.pop(key, None)
        return {"spec": spec, "output": text[-4000:]}

    async def list(self) -> list[dict]:
        await self.ensure_venv()
        proc = await asyncio.create_subprocess_exec(
            str(self.python), "-m", "pip", "list", "--format", "json", "--disable-pip-version-check",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        return json.loads(out or b"[]")
