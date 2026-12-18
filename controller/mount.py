"""Optionales Netzlaufwerk für life-space/ (NFS oder SMB/CIFS).

Das Ein-/Aushängen braucht Root. Der Controller ruft dafür ausschließlich das fest
installierte Hilfsskript ``/usr/local/sbin/ai-life-space-mount`` über ``sudo -n`` auf
(Einrichtung: ``sudo scripts/install-mount-helper.sh``). Er selbst läuft ohne Root.

Solange das Netzlaufwerk aktiviert, aber nicht eingehängt ist, startet kein Skript,
und laufende Skripte werden gestoppt – damit nichts im leeren lokalen Verzeichnis landet.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path

TYPES = ("nfs", "nfs4", "cifs")
DEFAULT_HELPER = "/usr/local/sbin/ai-life-space-mount"


class MountError(Exception):
    pass


@dataclass
class MountConfig:
    aktiv: bool = False
    typ: str = "nfs"
    quelle: str = ""          # nfs: "server:/export"  cifs: "//server/freigabe"
    optionen: str = ""
    helfer: str = DEFAULT_HELPER
    benutzer: str = ""        # cifs, aus secrets.toml
    passwort: str = ""        # cifs, aus secrets.toml
    domain: str = ""          # cifs, aus secrets.toml

    def __post_init__(self):
        self.typ = (self.typ or "nfs").strip().lower()
        if self.typ not in TYPES:
            raise ValueError(f"netzlaufwerk.typ muss {', '.join(TYPES)} sein, nicht {self.typ!r}")


def _unescape(field: str) -> str:
    # /proc/self/mountinfo kodiert Leerzeichen usw. oktal (\040).
    out, i = [], 0
    while i < len(field):
        if field[i] == "\\" and i + 3 < len(field) and field[i + 1:i + 4].isdigit():
            out.append(chr(int(field[i + 1:i + 4], 8)))
            i += 4
        else:
            out.append(field[i])
            i += 1
    return "".join(out)


def mount_info(path: Path, mountinfo: str | None = None) -> dict | None:
    """Mount-Eintrag genau für ``path`` (oder None)."""
    target = str(Path(path).resolve()) if Path(path).exists() else str(path)
    text = mountinfo if mountinfo is not None else Path("/proc/self/mountinfo").read_text()
    found = None
    for line in text.splitlines():
        parts = line.split(" - ", 1)
        left = parts[0].split()
        if len(left) < 5 or _unescape(left[4]) != target:
            continue
        right = parts[1].split() if len(parts) > 1 else []
        found = {"typ": right[0] if right else "", "quelle": _unescape(right[1]) if len(right) > 1 else ""}
    return found  # bei Übereinander-Mounts zählt der letzte


class NetworkMount:
    def __init__(self, cfg: MountConfig, target: Path, data_dir: Path):
        self.cfg = cfg
        self.target = target
        self.data_dir = data_dir
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return self.cfg.aktiv

    def is_mounted(self) -> bool:
        info = mount_info(self.target)
        return bool(info and info["typ"].startswith(self.cfg.typ[:3]))

    def start_block_reason(self) -> str | None:
        if self.enabled and not self.is_mounted():
            return (f"Netzlaufwerk für {self.target} ist nicht eingehängt"
                    + (f" ({self.last_error})" if self.last_error else ""))
        return None

    def status(self) -> dict:
        info = mount_info(self.target)
        return {"aktiv": self.enabled, "typ": self.cfg.typ, "quelle": self.cfg.quelle,
                "ziel": str(self.target), "eingehaengt": self.is_mounted() if self.enabled else bool(info),
                "eintrag": info, "letzter_fehler": self.last_error}

    def _options(self) -> str:
        opts = [o for o in self.cfg.optionen.split(",") if o.strip()]
        if self.cfg.typ == "cifs":
            keys = {o.split("=", 1)[0] for o in opts}
            if "uid" not in keys:
                opts.append(f"uid={os.getuid()}")
            if "gid" not in keys:
                opts.append(f"gid={os.getgid()}")
            if self.cfg.benutzer and "credentials" not in keys:
                opts.append(f"credentials={self._credentials_file()}")
        return ",".join(opts)

    def _credentials_file(self) -> Path:
        path = self.data_dir / "netzlaufwerk.credentials"
        lines = [f"username={self.cfg.benutzer}", f"password={self.cfg.passwort}"]
        if self.cfg.domain:
            lines.append(f"domain={self.cfg.domain}")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        return path

    async def _helper(self, *args: str) -> str:
        cmd = ["sudo", "-n", self.cfg.helfer, *args]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        text = out.decode(errors="replace").strip()
        if proc.returncode != 0:
            if Path("/.dockerenv").exists() and re.search(r"permission denied|not permitted|must be superuser", text, re.I):
                text += " – dem Container fehlt vermutlich das Recht zum Einhängen, siehe docker-compose.netzlaufwerk.yml"
            raise MountError(text or f"Hilfsskript endete mit {proc.returncode}")
        return text

    async def mount(self) -> dict:
        if not self.enabled:
            raise MountError("Netzlaufwerk ist in der Konfiguration nicht aktiviert")
        if not self.cfg.quelle:
            raise MountError("netzlaufwerk.quelle ist leer")
        if self.is_mounted():
            return self.status()
        self.target.mkdir(parents=True, exist_ok=True)
        if any(self.target.iterdir()):
            raise MountError(f"{self.target} ist nicht leer – Einhängen würde lokale Dateien verdecken")
        try:
            await self._helper("mount", self.cfg.typ, self.cfg.quelle, str(self.target), self._options())
        except MountError as exc:
            self.last_error = str(exc)
            raise
        if not self.is_mounted():
            self.last_error = "Einhängen gemeldet, aber kein Mount-Eintrag gefunden"
            raise MountError(self.last_error)
        self.last_error = ""
        return self.status()

    async def umount(self) -> dict:
        if not self.is_mounted():
            return self.status()
        await self._helper("umount", str(self.target))
        return self.status()
