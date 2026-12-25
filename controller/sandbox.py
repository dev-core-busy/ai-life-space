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
from typing import Awaitable, Callable

from . import manifest as manifest_mod, zeitzone
from .config import Config
from .manifest import Manifest, ManifestError

log = logging.getLogger(__name__)

SANDBOX_LIFE_SPACE = "/life-space"
SANDBOX_SDK = "/opt/lifespace-sdk"
SANDBOX_VENV = "/opt/venv"
SANDBOX_RUN = "/run/ai-life-space"
_ETC_FILES = ("ld.so.cache", "localtime", "passwd", "group", "nsswitch.conf")


# --disable-userns: in einem eigenen Benutzer-Namensraum hätte ein Skript wieder Rechte und käme an fehleranfällige Teile
# des Kernels (Mounts, Netzfilter) heran – der übliche erste Schritt eines Ausbruchs.
ABSCHOTTUNG = ("--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session")


def laufzeit_mounts() -> list[str]:
    """Runtimes read-only; Debian nutzt merged-/usr (bin, lib … sind Symlinks)."""
    cmd = ["--ro-bind", "/usr", "/usr"]
    for top in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        p = Path("/") / top
        if p.is_symlink():
            cmd += ["--symlink", os.readlink(p), f"/{top}"]
        elif p.is_dir():
            cmd += ["--ro-bind", str(p), f"/{top}"]
    for f in _ETC_FILES:
        cmd += ["--ro-bind-try", f"/etc/{f}", f"/etc/{f}"]
    return cmd + ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]


RESTART_WINDOW = 600          # Sekunden, in denen max_neustarts gezählt werden
RESTART_DELAY_MAX = 60.0
# Ein „Dauerläufer“, der sich nach jedem Start gleich wieder regulär beendet, ist keiner: Er wird nicht alle 5 Minuten aufs
# Neue belebt (live: sechs Skripte, zwei davon mit leerer main.py, 1020-mal derselbe Eintrag im Gedächtnis)
LEERLAUF_S = 60
LEERLAUF_MAX = 3
LEERLAUF_PAUSE_S = 24 * 3600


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
    paused: bool = False

    @property
    def running(self) -> bool:
        return self.returncode is None


@dataclass
class ScriptState:
    """Was über die Läufe eines Skripts hinweg erhalten bleibt."""
    restarts: list[float] = field(default_factory=list)
    gave_up: bool = False
    gave_up_at: float = 0.0
    manually_stopped: bool = False
    restart_pending: asyncio.Task | None = None
    leerlaeufe: int = 0                  # so oft in Folge gleich wieder regulär beendet


class SandboxManager:
    def __init__(self, cfg: Config, start_guard: Callable[[], str | None] | None = None):
        self.cfg = cfg
        self._starting: set[str] = set()
        self.runs: dict[str, ScriptRun] = {}
        self.states: dict[str, ScriptState] = {}
        self.probes: dict[int, str] = {}          # bwrap-PID -> Kennung "<name>@probe"
        self.start_guard = start_guard
        # Rückmeldungen an den Controller: (name) bzw. (name, returncode, manuell_gestoppt)
        self.on_start: Callable[[str], Awaitable[None]] | None = None
        self.on_exit: Callable[[str, int, bool], Awaitable[None]] | None = None
        self.restart_delay_base = 1.0
        self._tasks: set[asyncio.Task] = set()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # -- Verzeichnis ------------------------------------------------------
    def prepare_permissions(self):
        """Mit eigenem Skript-Benutzer: gemeinsame Gruppe, Gruppenschreibrecht, setgid auf Verzeichnissen."""
        if not self.cfg.sandbox.benutzer:
            return
        os.umask(0o002)
        for root in (self.cfg.life_space_dir, self.cfg.data_dir / "proben"):
            root.mkdir(parents=True, exist_ok=True)
            for dirpath, dirnames, filenames in os.walk(root):
                for d in [dirpath]:
                    try:
                        os.chmod(d, os.stat(d).st_mode | 0o2070)
                    except PermissionError:
                        pass
                for f in filenames:
                    p = os.path.join(dirpath, f)
                    try:
                        os.chmod(p, os.stat(p).st_mode | 0o060)
                    except (PermissionError, FileNotFoundError):
                        pass

    @staticmethod
    def _hashes(folder: Path) -> dict[str, str]:
        import hashlib
        out = {}
        if folder.is_dir():
            for f in sorted(folder.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    out[str(f.relative_to(folder))] = hashlib.sha256(f.read_bytes()).hexdigest()
        return out

    def init_life_space(self, baseline: Path | None = None) -> list[str]:
        """Legt life-space/ an und hält die Beispiele aus examples/ aktuell.

        * Neue Beispiele werden einmalig installiert; vom Benutzer gelöschte nie wieder angelegt.
        * Bei neuen Versionen wird je Datei zusammengeführt: Datei unverändert seit der letzten
          Installation → neuer Werksstand; vom System selbst verändert (Selbstoptimierung, Evolution)
          → bleibt; neu im Werksstand → wird ergänzt; im Werksstand entfallen und unverändert → entfernt.
        * ``data/beispiele.json`` hält je Beispiel die installierten Datei-Hashes. Altes Format
          (reine Namensliste): Bezugsstand ist ``baseline`` (examples/ der vorherigen Code-Version).
        """
        import json as _json
        ls = self.cfg.life_space_dir
        ls.mkdir(parents=True, exist_ok=True)
        if not self.cfg.examples_dir.is_dir():
            return []
        liste = self.cfg.data_dir / "beispiele.json"
        try:
            stand = _json.loads(liste.read_text())
        except (OSError, ValueError):
            stand = {d.name: None for d in ls.iterdir() if d.is_dir()}       # Bestand vor dieser Regel
        if isinstance(stand, list):                                         # altes Format
            stand = {n: None for n in stand}
        if baseline is None:
            vorher = self.cfg.data_dir / "update" / "vorher" / "examples"
            baseline = vorher if vorher.is_dir() else None
        geaendert = []
        # Aus dem Werksstand entfernte Beispiele archivieren (nie löschen – das System kann dort
        # eigene Dateien angelegt haben).
        vorhanden = {d.name for d in self.cfg.examples_dir.iterdir() if d.is_dir()}
        for name in [n for n in stand if n not in vorhanden]:
            ziel = ls / name
            if ziel.is_dir() and not (self.runs.get(name) and self.runs[name].running):
                archiv = self.cfg.data_dir / "archiv" / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
                archiv.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(ziel), str(archiv))
                geaendert.append(f"{name} (archiviert nach {archiv})")
            if not ziel.exists():
                stand.pop(name, None)
        for example in sorted(self.cfg.examples_dir.iterdir()):
            if not example.is_dir():
                continue
            name, ziel = example.name, ls / example.name
            neu = self._hashes(example)
            if name not in stand:
                if not ziel.exists():
                    shutil.copytree(example, ziel)
                    geaendert.append(f"{name} (neu)")
                stand[name] = neu
                continue
            if not ziel.exists():                                           # vom Benutzer gelöscht
                continue
            alt = stand[name]
            if alt is None:                                                 # altes Format: Bezugsstand
                alt = self._hashes(baseline / name) if baseline and (baseline / name).is_dir() else {}
            aktuell = self._hashes(ziel)
            erg = dict(alt)
            for rel, h_neu in neu.items():
                h_akt, h_alt = aktuell.get(rel), alt.get(rel)
                if h_akt == h_neu:
                    erg[rel] = h_neu
                elif (h_akt is None and h_alt is None) or (h_akt is not None and h_akt == h_alt):
                    (ziel / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(example / rel, ziel / rel)
                    erg[rel] = h_neu
                    geaendert.append(f"{name}/{rel}")
                else:
                    log.info("Beispiel %s/%s vom System verändert – bleibt", name, rel)
            for rel, h_alt in alt.items():
                if rel not in neu and aktuell.get(rel) == h_alt:
                    (ziel / rel).unlink(missing_ok=True)
                    erg.pop(rel, None)
                    geaendert.append(f"{name}/{rel} (entfernt)")
            stand[name] = erg
        liste.parent.mkdir(parents=True, exist_ok=True)
        liste.write_text(_json.dumps(stand, indent=1))
        if geaendert:
            log.info("Beispiele aktualisiert: %s", ", ".join(geaendert))
        return geaendert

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
        except (OSError, ValueError) as exc:     # z. B. skript.yaml nicht in UTF-8 – ein Skript darf nie den Controller stören
            raise SandboxError(f"skript.yaml von {name!r} nicht lesbar: {exc}") from exc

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
    def effective_limits(self, mf: Manifest) -> dict[str, int]:
        """Globale Limits, vom Manifest nur verschärfbar (0 = unbegrenzt)."""
        sb = self.cfg.sandbox
        out = {}
        for k in ("ram_mb", "cpu_s", "prozesse", "dateigroesse_mb"):
            g, m = getattr(sb, k), int(mf.limits.get(k, 0) or 0)
            out[k] = min(x for x in (g, m) if x) if (g or m) else 0
        out["nice"] = max(sb.nice, min(int(mf.limits.get("nice", 0) or 0), 19))
        return out

    def _prefix(self, mf: Manifest) -> list[str]:
        """Limits und Benutzerwechsel vor bwrap."""
        lim = self.effective_limits(mf)
        if self.cfg.sandbox.benutzer:
            return ["sudo", "-n", self.cfg.sandbox.helfer_start, str(lim["ram_mb"]), str(lim["cpu_s"]),
                    str(lim["prozesse"]), str(lim["dateigroesse_mb"]), str(lim["nice"]), "--"]
        if shutil.which("prlimit") is None:
            return []
        args = ["prlimit"]
        if lim["ram_mb"]:
            args.append(f"--as={lim['ram_mb'] * 1024 * 1024}")
        if lim["cpu_s"]:
            args.append(f"--cpu={lim['cpu_s']}")
        if lim["dateigroesse_mb"]:
            args.append(f"--fsize={lim['dateigroesse_mb'] * 1024 * 1024}")
        # --nproc ohne eigenen Benutzer nicht: es zählte auch die Prozesse des Controllers
        return args + ["--", "nice", "-n", str(lim["nice"])]

    def build_command(self, name: str, mf: Manifest | None = None, *, life_space: Path | None = None,
                      entry: str | None = None, extra_env: dict[str, str] | None = None,
                      befehl: str | None = None) -> list[str]:
        mf = mf or self.manifest(name)
        entry = entry or mf.einstiegspunkt
        prefix = self._prefix(mf)
        # Im Benutzermodus setzt das Hilfsskript /usr/bin/bwrap selbst davor (es startet nur bwrap).
        cmd = prefix + ([] if self.cfg.sandbox.benutzer else ["bwrap"]) + [*ABSCHOTTUNG,
               "--hostname", "life-space", "--cap-drop", "ALL"]
        cmd += laufzeit_mounts()
        cmd += ["--bind", str(life_space or self.cfg.life_space_dir), SANDBOX_LIFE_SPACE]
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
            # Numerik-Bibliotheken starten sonst je Kern einen Thread – live riss OpenBLAS (12 Threads) beim Import
            # von numpy das Prozesslimit aller Skripte (RLIMIT_NPROC 256) und damit „faehigkeiten“ mit (0.11.39)
            **{k: "2" for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")},
            **zeitzone.umgebung(),          # Ortszeit des Menschen (der Container läuft in UTC)
            **(extra_env or {}),
        }
        for k, v in env.items():
            cmd += ["--setenv", k, v]
        if befehl is not None:
            cmd += ["--", "/bin/bash", "-c", befehl]
        elif entry.endswith(".py"):
            cmd += ["--", f"{SANDBOX_VENV}/bin/python", entry]
        else:
            cmd += ["--", "/bin/bash", entry]
        return cmd

    # -- Prozesse -----------------------------------------------------------
    def log_path(self, name: str) -> Path:
        return self.cfg.log_dir / f"{name}.log"

    LOG_MAX, LOG_REST = 20 * 1024 * 1024, 2 * 1024 * 1024

    def logs_kuerzen(self) -> list[str]:
        """Zu groß gewordene Skript-Logs auf ihr Ende kürzen (live: 403 MB). Der Rest geht nach ``<name>.log.1``. Die Skripte schreiben mit
        O_APPEND weiter, ohne dass ihre Datei neu geöffnet werden müsste."""
        gekuerzt = []
        for p in self.cfg.log_dir.glob("*.log"):
            try:
                if p.is_symlink() or p.stat().st_size <= self.LOG_MAX:
                    continue
                with open(p, "r+b") as fh:
                    fh.seek(-self.LOG_REST, os.SEEK_END)
                    p.with_suffix(".log.1").write_bytes(fh.read())
                    fh.truncate(0)
                gekuerzt.append(p.stem)
            except OSError as exc:
                log.warning("Log %s: %s", p.name, exc)
        return gekuerzt

    def _log(self, name: str, text: str):
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path(name), "ab") as fh:
            fh.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} {text} ===\n".encode())

    def state(self, name: str) -> ScriptState:
        return self.states.setdefault(name, ScriptState())

    async def start(self, name: str, *, _restart: bool = False, env: dict[str, str] | None = None) -> ScriptRun:
        # Zwischen Prüfung und Eintrag in runs liegt ein await – zwei gleichzeitige Starts
        # (Zeitplan + Ereignis, zwei Ereignisse …) dürfen nicht beide durchkommen.
        if (name in self.runs and self.runs[name].running) or name in self._starting:
            raise SandboxError(f"Skript {name!r} läuft bereits")
        self._starting.add(name)
        try:
            return await self._start(name, _restart=_restart, env=env)
        finally:
            self._starting.discard(name)

    async def _start(self, name: str, *, _restart: bool, env: dict[str, str] | None) -> ScriptRun:
        if self.start_guard and (grund := self.start_guard()):
            raise SandboxError(grund)
        if shutil.which("bwrap") is None:
            raise SandboxError("bubblewrap (bwrap) ist nicht installiert")
        mf = self.manifest(name)
        cmd = self.build_command(name, mf, extra_env=env)
        st = self.state(name)
        if not _restart:          # manueller Start setzt die Neustart-Zählung zurück
            st.restarts.clear()
            st.gave_up = False
        st.manually_stopped = False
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
        if self.on_start:
            self._spawn(self.on_start(name))
        return run

    async def _wait(self, run: ScriptRun, mf: Manifest):
        run.returncode = await run.proc.wait()
        run.ended = time.time()
        self._log(run.name, f"Ende, Exit-Code {run.returncode}")
        if self.on_exit:
            try:
                await self.on_exit(run.name, run.returncode, run.stopped_manually)
            except Exception:  # noqa: BLE001 – Rückmeldung darf die Neustartlogik nicht stören
                log.exception("on_exit für %s", run.name)
        if run.stopped_manually:
            return
        self._leerlauf_zaehlen(run, mf)
        if mf.neustart == "immer" or (mf.neustart == "bei_fehler" and run.returncode != 0):
            self._schedule_restart(run.name, mf)

    def _leerlauf_zaehlen(self, run: ScriptRun, mf: Manifest):
        st = self.state(run.name)
        if not (mf.autostart and run.returncode == 0 and run.ended - run.started < LEERLAUF_S):
            st.leerlaeufe = 0
            return
        st.leerlaeufe += 1
        if st.leerlaeufe == LEERLAUF_MAX:
            self._log(run.name, f"{LEERLAUF_MAX}-mal gleich wieder beendet – wird nicht mehr laufend neu gestartet. Als Dauerläufer "
                                "muss es weiterlaufen; sonst gehört ein ausloeser (Ereignis) oder zeitplan ins Manifest")
            log.warning("Skript %s beendet sich nach jedem Start gleich wieder – keine Wiederbelebung", run.name)

    def leerlauf(self, name: str) -> bool:
        """Beendet sich nach jedem Start gleich wieder – und wurde seither nicht geändert."""
        st, run = self.states.get(name), self.runs.get(name)
        if not st or not run or st.leerlaeufe < LEERLAUF_MAX:
            return False
        try:
            geaendert = max(p.stat().st_mtime for p in (self.cfg.life_space_dir / name).iterdir()
                            if p.suffix in (".py", ".sh", ".yaml"))
        except (OSError, ValueError):
            return True
        return geaendert <= run.started

    def _schedule_restart(self, name: str, mf: Manifest):
        st = self.state(name)
        now = time.time()
        st.restarts = [t for t in st.restarts if now - t <= RESTART_WINDOW]
        if len(st.restarts) >= mf.max_neustarts:
            st.gave_up = True
            st.gave_up_at = time.time()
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

    @staticmethod
    def _descendants(root: int) -> list[int]:
        children: dict[int, list[int]] = {}
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            children.setdefault(ppid, []).append(int(d.name))
        out, todo = [], [root]
        while todo:
            pid = todo.pop()
            out.append(pid)
            todo.extend(children.get(pid, []))
        return out

    def _signal_tree(self, run: ScriptRun, sig: int):
        self._signal_pids(run.proc.pid, sig)

    def _signal_pids(self, root_pid: int, sig: int):
        pids = self._descendants(root_pid)
        if self.cfg.sandbox.benutzer:
            # Prozesse des Skript-Benutzers darf nur das Root-Hilfsskript signalisieren
            import subprocess
            name = {signal.SIGSTOP: "STOP", signal.SIGCONT: "CONT", signal.SIGKILL: "KILL"}[sig]
            subprocess.run(["sudo", "-n", self.cfg.sandbox.helfer_signal, name, *map(str, pids)],
                           check=False, capture_output=True, timeout=10)
        for pid in pids:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def waisen_beenden(self) -> int:
        """Skripte eines abgeschossenen Controllers beenden. ``--die-with-parent`` greift mit eigenem Skript-Benutzer nicht:
        Dazwischen steht sudo, und das überlebt (live: 17 Neustarts, jedes Mal ein weiterer Satz Skripte im Speicher)."""
        waisen = []
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                befehl = (p / "cmdline").read_bytes().split(b"\0")
                eltern = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            if eltern == 1 and self.cfg.sandbox.helfer_start.encode() in befehl[:4]:
                waisen.append(int(p.name))
        for pid in waisen:
            self._signal_pids(pid, signal.SIGKILL)
        if waisen:
            log.warning("%d Skripte eines früheren Controllers beendet", len(waisen))
        return len(waisen)

    def pause(self, name: str) -> ScriptRun:
        run = self.runs.get(name)
        if run is None or not run.running:
            raise SandboxError(f"Skript {name!r} läuft nicht")
        if not run.paused:
            self._signal_tree(run, signal.SIGSTOP)
            run.paused = True
            self._log(name, "Pausiert")
        return run

    def resume(self, name: str) -> ScriptRun:
        run = self.runs.get(name)
        if run is None or not run.running:
            raise SandboxError(f"Skript {name!r} läuft nicht")
        if run.paused:
            self._signal_tree(run, signal.SIGCONT)
            run.paused = False
            self._log(name, "Fortgesetzt")
        return run

    async def stop(self, name: str, manuell: bool = True) -> ScriptRun:
        """Beenden. ``manuell`` = vom Menschen gestoppt: dann belebt der Dauerbetrieb es nicht wieder.
        Interne Stopps (Netzlaufwerk weg, Neustart nach Selbständerung, Rücknahme) setzen das nicht."""
        run = self.runs.get(name)
        st = self.state(name)
        neustart_abgebrochen = False
        if st.restart_pending and not st.restart_pending.done():
            st.restart_pending.cancel()
            neustart_abgebrochen = True
        if manuell:
            st.manually_stopped = True
        if run is None or not run.running:
            if neustart_abgebrochen and run is not None:
                return run                       # wartete auf Neustart – der ist jetzt abgebrochen
            raise SandboxError(f"Skript {name!r} läuft nicht")
        run.stopped_manually = True
        # SIGKILL an bwrap (bzw. sudo); --die-with-parent beendet alles in der Sandbox.
        if run.paused:
            self._signal_tree(run, signal.SIGCONT)
        try:
            os.killpg(run.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if self.cfg.sandbox.benutzer:
            self._signal_tree(run, signal.SIGKILL)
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
                await self.stop(name, manuell=False)

    def any_running(self) -> bool:
        return any(r.running for r in self.runs.values())

    async def revive(self, pause_s: float = 1800) -> list[str]:
        """Dauerbetrieb: Autostart-Skripte, die nicht laufen und nicht von Hand gestoppt wurden,
        wieder starten – nach ausgeschöpften Neustarts erst nach ``pause_s``."""
        out = []
        for name in self.discover():
            run, st = self.runs.get(name), self.states.get(name)
            if (run and run.running) or (st and (st.manually_stopped or
                                                  (st.restart_pending and not st.restart_pending.done()))):
                continue
            if st and st.gave_up and time.time() - st.gave_up_at < pause_s:
                continue
            if self.leerlauf(name) and time.time() - run.ended < LEERLAUF_PAUSE_S:
                continue
            try:
                if not self.manifest(name).autostart:
                    continue
                await self.start(name)
                out.append(name)
                self._log(name, "Wiederbelebt (Dauerbetrieb)")
            except SandboxError as exc:
                log.warning("Wiederbelebung von %s: %s", name, exc)
        return out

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

    async def run_probe(self, name: str, life_space: Path, entry: str, timeout: float,
                        mf: Manifest, *, befehl: str | None = None, kennung: str = "") -> tuple[int | None, str]:
        """Führt ``entry`` in einer Test-Sandbox aus, deren life-space nur ``life_space`` ist.

        ``befehl`` statt ``entry``: Shell-Befehl (Werkstatt); ``kennung``: als wer die Sandbox am Controller gilt.
        Rückgabe: (Exit-Code oder None bei Zeitüberschreitung, Ausgabe)."""
        if shutil.which("bwrap") is None:
            raise SandboxError("bubblewrap (bwrap) ist nicht installiert")
        # Werkstatt: Dateien ändern sich im Sekundentakt – eine .pyc mit gleicher Größe und Sekunde wäre veraltet
        extra = {"LIFESPACE_PROBE": "1", **({"PYTHONDONTWRITEBYTECODE": "1"} if befehl is not None else {})}
        cmd = self.build_command(name, mf, life_space=life_space, entry=entry, extra_env=extra, befehl=befehl)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        self.probes[proc.pid] = kennung or f"{name}@probe"
        chunks: list[bytes] = []
        size = 0

        async def read():
            nonlocal size
            while chunk := await proc.stdout.read(65536):
                if size < 256 * 1024:
                    chunks.append(chunk)
                    size += len(chunk)

        try:
            await asyncio.wait_for(asyncio.gather(read(), proc.wait()), timeout)
            rc: int | None = proc.returncode
        except asyncio.TimeoutError:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            if self.cfg.sandbox.benutzer:          # Prozesse des Skript-Benutzers: über das Root-Hilfsskript
                self._signal_pids(proc.pid, signal.SIGKILL)
            await proc.wait()
            rc = None
        finally:
            self.probes.pop(proc.pid, None)
        return rc, b"".join(chunks).decode(errors="replace")

    def identify(self, pid: int) -> str | None:
        """Ordnet eine Prozess-ID (aus SO_PEERCRED) dem gestarteten Skript zu."""
        roots = {run.proc.pid: name for name, run in self.runs.items() if run.running}
        roots.update(self.probes)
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
                "pausiert": bool(run and run.running and run.paused),
                "benutzer": self.cfg.sandbox.benutzer or None,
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
