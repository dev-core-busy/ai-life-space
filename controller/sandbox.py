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
import logging
import os
import shutil
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import manifest as manifest_mod
from .config import Config
from .manifest import Manifest, ManifestError

log = logging.getLogger(__name__)

SANDBOX_LIFE_SPACE = "/life-space"
SANDBOX_SDK = "/opt/lifespace-sdk"
SANDBOX_VENV = "/opt/venv"
SANDBOX_RUN = "/run/ai-life-space"
_ETC_FILES = ("ld.so.cache", "localtime", "passwd", "group", "nsswitch.conf")
RESTART_WINDOW = 600          # Sekunden, in denen max_neustarts gezählt werden
RESTART_DELAY_MAX = 60.0


class SandboxError(Exception):
    pass


@dataclass
class ScriptRun:
    name: str
    proc: asyncio.subprocess.Process
    started: float = field(default_factory=time.time)
    ended: float | None = None
    returncode: int | None = None
    stopped_manually: bool = False

    @property
    def running(self) -> bool:
        return self.returncode is None


@dataclass
class ScriptState:
    """Was über die Läufe eines Skripts hinweg erhalten bleibt."""
    restarts: list[float] = field(default_factory=list)
    gave_up: bool = False
    restart_pending: asyncio.Task | None = None


class SandboxManager:
    def __init__(self, cfg: Config, start_guard: Callable[[], str | None] | None = None):
        self.cfg = cfg
        self.runs: dict[str, ScriptRun] = {}
        self.states: dict[str, ScriptState] = {}
        self.start_guard = start_guard
        self.restart_delay_base = 1.0
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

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

    def manifest(self, name: str) -> Manifest:
        if not manifest_mod.NAME_RE.match(name or ""):
            raise SandboxError(f"Ungültiger Skriptname: {name!r}")
        folder = self.cfg.life_space_dir / name
        if not folder.is_dir():
            raise SandboxError(f"Skript {name!r} gibt es nicht")
        try:
            return manifest_mod.load(folder)
        except ManifestError as exc:
            raise SandboxError(str(exc)) from exc

    def discover(self) -> list[str]:
        ls = self.cfg.life_space_dir
        if not ls.is_dir():
            return []
        out = []
        for d in ls.iterdir():
            if d.is_dir() and manifest_mod.NAME_RE.match(d.name) and (
                    (d / manifest_mod.MANIFEST_FILE).is_file()
                    or any((d / e).is_file() for e in manifest_mod.DEFAULT_ENTRYPOINTS)):
                out.append(d.name)
        return sorted(out)

    # -- bwrap --------------------------------------------------------------
    def build_command(self, name: str, mf: Manifest | None = None) -> list[str]:
        mf = mf or self.manifest(name)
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
        if mf.einstiegspunkt.endswith(".py"):
            cmd += ["--", f"{SANDBOX_VENV}/bin/python", mf.einstiegspunkt]
        else:
            cmd += ["--", "/bin/bash", mf.einstiegspunkt]
        return cmd

    # -- Prozesse -----------------------------------------------------------
    def log_path(self, name: str) -> Path:
        return self.cfg.log_dir / f"{name}.log"

    def _log(self, name: str, text: str):
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path(name), "ab") as fh:
            fh.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} {text} ===\n".encode())

    def state(self, name: str) -> ScriptState:
        return self.states.setdefault(name, ScriptState())

    async def start(self, name: str, *, _restart: bool = False) -> ScriptRun:
        if name in self.runs and self.runs[name].running:
            raise SandboxError(f"Skript {name!r} läuft bereits")
        if self.start_guard and (grund := self.start_guard()):
            raise SandboxError(grund)
        if shutil.which("bwrap") is None:
            raise SandboxError("bubblewrap (bwrap) ist nicht installiert")
        mf = self.manifest(name)
        cmd = self.build_command(name, mf)
        st = self.state(name)
        if not _restart:          # manueller Start setzt die Neustart-Zählung zurück
            st.restarts.clear()
            st.gave_up = False
        if st.restart_pending and not st.restart_pending.done() \
                and st.restart_pending is not asyncio.current_task():
            st.restart_pending.cancel()
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path(name), "ab") as fh:
            fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} Start"
                     f"{' (Neustart)' if _restart else ''} ===\n".encode())
            fh.flush()
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=fh, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        run = ScriptRun(name=name, proc=proc)
        self.runs[name] = run
        self._spawn(self._wait(run, mf))
        return run

    async def _wait(self, run: ScriptRun, mf: Manifest):
        run.returncode = await run.proc.wait()
        run.ended = time.time()
        self._log(run.name, f"Ende, Exit-Code {run.returncode}")
        if run.stopped_manually:
            return
        if mf.neustart == "immer" or (mf.neustart == "bei_fehler" and run.returncode != 0):
            self._schedule_restart(run.name, mf)

    def _schedule_restart(self, name: str, mf: Manifest):
        st = self.state(name)
        now = time.time()
        st.restarts = [t for t in st.restarts if now - t <= RESTART_WINDOW]
        if len(st.restarts) >= mf.max_neustarts:
            st.gave_up = True
            self._log(name, f"Neustart abgebrochen: {mf.max_neustarts} Neustarts in "
                            f"{RESTART_WINDOW // 60} Minuten erreicht")
            log.warning("Skript %s: Neustart-Limit erreicht", name)
            return
        st.restarts.append(now)
        delay = min(self.restart_delay_base * (2 ** (len(st.restarts) - 1)), RESTART_DELAY_MAX)

        async def later():
            await asyncio.sleep(delay)
            try:
                await self.start(name, _restart=True)
            except SandboxError as exc:
                self._log(name, f"Neustart fehlgeschlagen: {exc}")

        st.restart_pending = self._spawn(later())

    async def stop(self, name: str) -> ScriptRun:
        run = self.runs.get(name)
        st = self.state(name)
        if st.restart_pending and not st.restart_pending.done():
            st.restart_pending.cancel()
        if run is None or not run.running:
            raise SandboxError(f"Skript {name!r} läuft nicht")
        run.stopped_manually = True
        # SIGKILL an bwrap; --die-with-parent beendet alles in der Sandbox.
        try:
            os.killpg(run.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await run.proc.wait()
        while run.returncode is None:
            await asyncio.sleep(0.01)
        return run

    async def stop_all(self):
        for name, st in self.states.items():
            if st.restart_pending and not st.restart_pending.done():
                st.restart_pending.cancel()
        for name, run in list(self.runs.items()):
            if run.running:
                await self.stop(name)

    def any_running(self) -> bool:
        return any(r.running for r in self.runs.values())

    async def autostart(self) -> list[str]:
        started = []
        for name in self.discover():
            try:
                mf = self.manifest(name)
            except SandboxError as exc:
                log.warning("Autostart: %s", exc)
                continue
            if mf.autostart:
                try:
                    await self.start(name)
                    started.append(name)
                except SandboxError as exc:
                    log.warning("Autostart von %s fehlgeschlagen: %s", name, exc)
        return started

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
            st = self.states.get(name)
            entry = {
                "name": name,
                "running": bool(run and run.running),
                "pid": run.proc.pid if run else None,
                "started": run.started if run else None,
                "ended": run.ended if run else None,
                "returncode": run.returncode if run else None,
                "neustarts": len(st.restarts) if st else 0,
                "neustart_abgebrochen": bool(st and st.gave_up),
                "neustart_geplant": bool(st and st.restart_pending and not st.restart_pending.done()),
            }
            try:
                entry["manifest"] = self.manifest(name).as_dict()
            except SandboxError as exc:
                entry["manifest_fehler"] = str(exc)
            out.append(entry)
        return out

    def tail_log(self, name: str, lines: int = 100) -> str:
        if not manifest_mod.NAME_RE.match(name or ""):
            raise SandboxError(f"Ungültiger Skriptname: {name!r}")
        path = self.log_path(name)
        if not path.exists():
            return ""
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
