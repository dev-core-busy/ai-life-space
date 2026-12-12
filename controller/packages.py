"""Paket-venv unter data/venv: Installation nur über den Controller."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

# Anforderungs-String ohne pip-Optionen (keine führenden "-", keine Pfade/URLs).
_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*(\[[A-Za-z0-9._,\-]+\])?\s*([<>=!~]=?\s*[A-Za-z0-9.*+!\-]+\s*,?\s*)*$")


class PackageError(Exception):
    pass


class Packages:
    def __init__(self, venv_dir: Path):
        self.venv_dir = venv_dir
        self._lock = asyncio.Lock()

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

    async def install(self, spec: str) -> dict:
        spec = self.validate(spec)
        async with self._lock:
            await self.ensure_venv()
            proc = await asyncio.create_subprocess_exec(
                str(self.python), "-m", "pip", "install", "--disable-pip-version-check", spec,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await proc.communicate()
        text = out.decode(errors="replace")
        if proc.returncode != 0:
            raise PackageError(f"pip install {spec} fehlgeschlagen:\n{text[-4000:]}")
        return {"spec": spec, "output": text[-4000:]}

    async def list(self) -> list[dict]:
        await self.ensure_venv()
        proc = await asyncio.create_subprocess_exec(
            str(self.python), "-m", "pip", "list", "--format", "json", "--disable-pip-version-check",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate()
        return json.loads(out or b"[]")
