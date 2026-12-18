"""Paket-venv unter data/venv: Installation nur über den Controller.

Ein Paket ist fremder Code. Der Controller (mit Zugriff auf Schlüssel und Netz) führt deshalb nie etwas daraus aus (0.11.48):
  1. Auflösen und Laden mit dem pip des Controllers, nur fertig gebaute Pakete (``--only-binary``) – Quelltext-Pakete
     würden beim Bauen eigenen Code ausführen.
  2. Installieren mit dem Python der Paket-venv, aber in einer Sandbox ohne Netz, die nur die Paket-venv und die geladenen
     Dateien sieht: schon beim Start dieses Pythons kann ein früher installiertes Paket Code ausführen (``.pth``).
  3. Die Liste der Pakete kommt aus den Metadaten, ohne das Python der Paket-venv zu starten.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import tempfile
import time
from importlib import metadata
from pathlib import Path

from lifespace.packages import AUFGEGEBEN

from .sandbox import laufzeit_mounts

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
    fehlt = re.findall(r"No matching distribution found for ([^\s(]+)", text)
    if fehlt:
        return (f"{fehlt[-1]} gibt es nicht oder nicht fertig gebaut (Pakete, die erst kompiliert oder aus Quelltext "
                "gebaut werden müssten, werden nicht installiert)")
    if "ResolutionImpossible" in text:
        name = re.search(r"Cannot install ([A-Za-z0-9._\-]+)", text)
        return (f"keine Fassung von {name[1] if name else 'diesem Paket'} lässt sich mit fertig gebauten Abhängigkeiten "
                "installieren (Pakete, die erst gebaut werden müssten, werden nicht installiert)")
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
            ok, text = await self._installieren(spec)
        key = self._schluessel(spec)
        if not ok:
            grund = fehlergrund(text)
            if not _NETZ.search(text):
                anzahl, ts, _ = self._gescheitert.get(key, (0, 0.0, ""))
                self._gescheitert[key] = (anzahl + 1 if time.time() - ts <= SPERRE_S else 1, time.time(), grund)
            kopf = self._aufgegeben(spec) or f"pip install {spec} fehlgeschlagen: {grund}"
            raise PackageError(f"{kopf}\n{text[-4000:]}")
        self._gescheitert.pop(key, None)
        return {"spec": spec, "output": text[-4000:]}

    async def _lauf(self, *cmd: str) -> tuple[bool, str]:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        return proc.returncode == 0, out.decode(errors="replace")

    def _vorhanden(self) -> dict[str, tuple[str, str]]:
        """Normalisierter Name → (Name, Version), gelesen aus den Metadaten."""
        out = {}
        for d in metadata.distributions(path=[str(p) for p in self.venv_dir.glob("lib/python3*/site-packages")]):
            name = d.metadata["Name"] if d.metadata else None
            if name and d.version:
                out[self._schluessel(name)] = (name, d.version)
        return out

    def _erfuellt(self, spec: str, vorhanden: dict) -> bool:
        from pip._vendor.packaging.requirements import InvalidRequirement, Requirement
        try:
            r = Requirement(spec)
        except InvalidRequirement:
            return False
        da = vorhanden.get(self._schluessel(r.name))
        return bool(da) and not r.extras and r.specifier.contains(da[1], prereleases=True)

    async def _installieren(self, spec: str) -> tuple[bool, str]:
        vorhanden = self._vorhanden()
        if self._erfuellt(spec, vorhanden):
            return True, f"Requirement already satisfied: {spec}"
        pip = (sys.executable, "-m", "pip")
        nur_fertige = ("--disable-pip-version-check", "--no-input", "--only-binary", ":all:")
        with tempfile.TemporaryDirectory(prefix="pakete-") as tmp:
            stand, bericht, rad = Path(tmp) / "stand.txt", Path(tmp) / "bericht.json", Path(tmp) / "rad"
            stand.write_text("".join(f"{n}=={v}\n" for n, v in vorhanden.values()))
            rad.mkdir()
            plan = (*pip, "install", "--dry-run", "--ignore-installed", "-q", *nur_fertige, "--report", str(bericht), spec)
            # Zuerst passend zum Vorhandenen; geht das nicht auf, darf pip Vorhandenes durch andere Versionen ersetzen
            ok, text = await self._lauf(*plan, "-c", str(stand))
            if not ok:
                ok, text = await self._lauf(*plan)
            if not ok:
                return False, text
            neu = [(p["metadata"]["name"], p["metadata"]["version"])
                   for p in json.loads(bericht.read_text()).get("install", [])]
            neu = [f"{n}=={v}" for n, v in neu if vorhanden.get(self._schluessel(n), ("", ""))[1] != v]
            if not neu:
                return True, f"Requirement already satisfied: {spec}"
            ok, text = await self._lauf(*pip, "download", "--no-deps", *nur_fertige, "-d", str(rad), *neu)
            if not ok:
                return False, text
            return await self._lauf(*self._sandbox(rad), str(self.python), "-m", "pip", "install", "--no-index", "--no-deps",
                                    "--no-cache-dir", "--disable-pip-version-check", "--find-links", "/pakete", *neu)

    def _sandbox(self, rad: Path) -> list[str]:
        """Ohne Netz; sichtbar sind nur die Runtimes, die Paket-venv (schreibbar) und die geladenen Dateien."""
        venv = str(self.venv_dir)
        return ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL", *laufzeit_mounts(),
                "--ro-bind-try", "/etc/ssl/certs", "/etc/ssl/certs",         # pip liest sie schon beim Start
                "--bind", venv, venv, "--ro-bind", str(rad), "/pakete", "--chdir", "/tmp", "--clearenv",
                "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8", "--"]

    async def list(self) -> list[dict]:
        await self.ensure_venv()
        vorhanden = await asyncio.to_thread(self._vorhanden)
        return [{"name": n, "version": v} for _, (n, v) in sorted(vorhanden.items())]
