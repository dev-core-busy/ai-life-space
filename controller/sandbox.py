"""Startet Skripte in einer bubblewrap-Sandbox ohne Netzwerk und ohne Geräte.

In der Sandbox sichtbar:
  /life-space            life-space/ (schreibbar)
  /opt/lifespace-sdk     sdk/ (read-only)
  /opt/venv              Paket-venv aus data/venv (read-only)
  /usr, /bin, /lib …     Runtimes des Hosts (read-only)
  /run/ai-life-space     nur der IPC-Socket des Controllers
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config

SANDBOX_LIFE_SPACE = "/life-space"
SANDBOX_SDK = "/opt/lifespace-sdk"
SANDBOX_VENV = "/opt/venv"
SANDBOX_RUN = "/run/ai-life-space"
ENTRYPOINTS = ("main.py", "main.sh")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_ETC_FILES = ("ld.so.cache", "localtime", "passwd", "group", "nsswitch.conf")


class SandboxError(Exception):
    pass


@dataclass
class ScriptRun:
    name: str
    proc: asyncio.subprocess.Process
    started: float = field(default_factory=time.time)
    ended: float | None = None
    returncode: int | None = None

    @property
    def running(self) -> bool:
        return self.returncode is None


class SandboxManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.runs: dict[str, ScriptRun] = {}
        self._waiters: set[asyncio.Task] = set()

    # -- Verzeichnis ------------------------------------------------------
    def init_life_space(self):
        """Legt life-space/ an und kopiert beim ersten Mal die Beispiele hinein."""
        ls = self.cfg.life_space_dir
        ls.mkdir(parents=True, exist_ok=True)
        if any(ls.iterdir()) or not self.cfg.examples_dir.is_dir():
            return
        for example in self.cfg.examples_dir.iterdir():
            if example.is_dir():
                shutil.copytree(example, ls / example.name)

    def entrypoint(self, name: str) -> Path:
        if not _NAME.match(name or ""):
            raise SandboxError(f"Ungültiger Skriptname: {name!r}")
        folder = self.cfg.life_space_dir / name
        for ep in ENTRYPOINTS:
            if (folder / ep).is_file():
                return folder / ep
        raise SandboxError(f"Skript {name!r} hat keinen Einstiegspunkt ({', '.join(ENTRYPOINTS)})")

    def discover(self) -> list[str]:
        ls = self.cfg.life_space_dir
        if not ls.is_dir():
            return []
        return sorted(d.name for d in ls.iterdir()
                      if d.is_dir() and _NAME.match(d.name) and any((d / e).is_file() for e in ENTRYPOINTS))

    # -- bwrap --------------------------------------------------------------
    def build_command(self, name: str) -> list[str]:
        ep = self.entrypoint(name)
        cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
               "--hostname", "life-space", "--cap-drop", "ALL"]
        # Runtimes read-only; Debian nutzt merged-/usr (bin, lib … sind Symlinks).
        cmd += ["--ro-bind", "/usr", "/usr"]
        for top in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
            p = Path("/") / top
            if p.is_symlink():
                cmd += ["--symlink", os.readlink(p), f"/{top}"]
            elif p.is_dir():
                cmd += ["--ro-bind", str(p), f"/{top}"]
        for f in _ETC_FILES:
            cmd += ["--ro-bind-try", f"/etc/{f}", f"/etc/{f}"]
        cmd += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        cmd += ["--bind", str(self.cfg.life_space_dir), SANDBOX_LIFE_SPACE]
        cmd += ["--ro-bind", str(self.cfg.sdk_dir), SANDBOX_SDK]
        cmd += ["--ro-bind", str(self.cfg.venv_dir), SANDBOX_VENV]
        cmd += ["--bind", str(self.cfg.ipc_dir), SANDBOX_RUN]
        workdir = f"{SANDBOX_LIFE_SPACE}/{name}"
        cmd += ["--chdir", workdir, "--clearenv"]
        env = {
            "PATH": f"{SANDBOX_VENV}/bin:/usr/bin:/bin",
            "PYTHONPATH": SANDBOX_SDK,
            "PYTHONUNBUFFERED": "1",
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "LIFESPACE_SOCKET": f"{SANDBOX_RUN}/{self.cfg.ipc_socket.name}",
            "LIFESPACE_SCRIPT": name,
            "LIFESPACE_DIR": workdir,
        }
        for k, v in env.items():
            cmd += ["--setenv", k, v]
        if ep.suffix == ".py":
            cmd += ["--", f"{SANDBOX_VENV}/bin/python", ep.name]
        else:
            cmd += ["--", "/bin/bash", ep.name]
        return cmd

    # -- Prozesse -----------------------------------------------------------
    def log_path(self, name: str) -> Path:
        return self.cfg.log_dir / f"{name}.log"

    async def start(self, name: str) -> ScriptRun:
        if name in self.runs and self.runs[name].running:
            raise SandboxError(f"Skript {name!r} läuft bereits")
        if shutil.which("bwrap") is None:
            raise SandboxError("bubblewrap (bwrap) ist nicht installiert")
        cmd = self.build_command(name)
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path(name), "ab") as log:
            log.write(f"\n=== Start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n".encode())
            log.flush()
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        run = ScriptRun(name=name, proc=proc)
        self.runs[name] = run
        task = asyncio.create_task(self._wait(run))
        self._waiters.add(task)
        task.add_done_callback(self._waiters.discard)
        return run

    async def _wait(self, run: ScriptRun):
        run.returncode = await run.proc.wait()
        run.ended = time.time()
        with open(self.log_path(run.name), "ab") as log:
            log.write(f"=== Ende, Exit-Code {run.returncode} ===\n".encode())

    async def stop(self, name: str) -> ScriptRun:
        run = self.runs.get(name)
        if run is None or not run.running:
            raise SandboxError(f"Skript {name!r} läuft nicht")
        # SIGKILL an bwrap; --die-with-parent beendet alles in der Sandbox.
        try:
            os.killpg(run.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await run.proc.wait()
        await asyncio.sleep(0)
        return run

    async def stop_all(self):
        for name, run in list(self.runs.items()):
            if run.running:
                await self.stop(name)

    async def wait(self, name: str, timeout: float | None = None) -> int:
        run = self.runs[name]
        await asyncio.wait_for(run.proc.wait(), timeout)
        while run.returncode is None:
            await asyncio.sleep(0.01)
        return run.returncode

    def identify(self, pid: int) -> str | None:
        """Ordnet eine Prozess-ID (aus SO_PEERCRED) dem gestarteten Skript zu."""
        roots = {run.proc.pid: name for name, run in self.runs.items() if run.running}
        seen = 0
        while pid > 1 and seen < 64:
            if pid in roots:
                return roots[pid]
            try:
                stat = Path(f"/proc/{pid}/stat").read_text()
            except OSError:
                return None
            pid = int(stat.rsplit(")", 1)[1].split()[1])
            seen += 1
        return None

    def status(self) -> list[dict]:
        out = []
        for name in sorted(set(self.discover()) | set(self.runs)):
            run = self.runs.get(name)
            out.append({
                "name": name,
                "running": bool(run and run.running),
                "pid": run.proc.pid if run else None,
                "started": run.started if run else None,
                "ended": run.ended if run else None,
                "returncode": run.returncode if run else None,
            })
        return out

    def tail_log(self, name: str, lines: int = 100) -> str:
        path = self.log_path(name)
        if not path.exists():
            return ""
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
