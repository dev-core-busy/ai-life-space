"""Automatische Aktualisierung vom GitHub-Stand – nur mit gültiger Commit-Signatur.

Ablauf (``Updater.check_and_install``):
1. ``git fetch`` des Zweigs in ein eigenes Repo unter ``data/update/repo.git`` – öffentlich über
   HTTPS, oder per SSH (``git@…``) mit Read-only-Deploy-Key und GitHub-Hostschlüssel aus
   ``config/github_known_hosts``. Vertrauen kommt in beiden Fällen nur aus der Signaturprüfung.
2. Ist der Zweig-Stand neu: Signatur prüfen – gegen ``deploy/allowed_signers`` der GERADE
   LAUFENDEN Version (ein neuer Stand kann sich so nicht selbst vertrauenswürdig machen).
3. Stand nach ``data/update/code/<commit>`` auspacken; geänderte Abhängigkeiten bekommen eine
   eigene venv; optional die Tests des neuen Stands ausführen.
4. ``data/update/aktiv`` auf den neuen Stand zeigen lassen (``vorher`` = bisheriger) und den
   Controller beenden (Exit-Code 75) – der Supervisor startet ihn aus dem neuen Stand.
5. Läuft der neue Stand nicht stabil, springt der Supervisor auf ``vorher`` zurück und sperrt ihn.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import tarfile
import io
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

RESTART_EXIT_CODE = 75


@dataclass
class AktualisierungConfig:
    aktiv: bool = False
    repo: str = "https://github.com/dev-core-busy/ai-life-space.git"   # git@… = SSH mit Deploy-Key
    zweig: str = "main"
    intervall_min: int = 15
    schluessel: str = "config/update_deploy.key"
    known_hosts: str = "config/github_known_hosts"
    tests: bool = True                    # Tests des neuen Stands vor dem Umschalten
    test_timeout_s: int = 900

    def __post_init__(self):
        self.intervall_min = max(1, int(self.intervall_min))


class UpdateError(Exception):
    pass


def update_dir(home: Path) -> Path:
    return home / "data" / "update"


def read_state(home: Path) -> dict:
    f = update_dir(home) / "status.json"
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return {}


def write_state(home: Path, state: dict):
    d = update_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "status.json.tmp"
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False))
    tmp.replace(d / "status.json")


def _version(code: Path) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in (code / "VERSION").read_text().strip().split("."))
    except (OSError, ValueError):
        return ()


def code_commit(code: Path) -> str:
    """Commit eines Code-Stands aus der Datei COMMIT (Image: Build-Argument, Update: beim Auspacken)."""
    try:
        c = (code / "COMMIT").read_text().strip()
    except OSError:
        return ""
    return c if len(c) == 40 and all(ch in "0123456789abcdef" for ch in c) else ""


def active_code_dir(home: Path, fallback: Path) -> Path:
    """Verzeichnis, aus dem der Controller starten soll (Supervisor). Ein neu gebautes Image mit
    höherer Version als der aktualisierte Stand hat Vorrang (sonst liefe es nie)."""
    link = update_dir(home) / "aktiv"
    try:
        target = link.resolve(strict=True)
    except OSError:
        return fallback
    if not (target / "controller" / "__init__.py").is_file():
        return fallback
    if _version(fallback) > _version(target):
        return fallback
    return target


def switch_link(home: Path, target: Path | None):
    """``aktiv`` atomar umsetzen (None = zurück auf das Image)."""
    d = update_dir(home)
    link = d / "aktiv"
    if target is None:
        link.unlink(missing_ok=True)
        return
    tmp = d / "aktiv.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(link)


# Abschnitte einer Installation mit ihrem geschätzten Anteil an der Gesamtdauer (für den Fortschrittsbalken)
PHASEN = {"abrufen": ("Neuen Stand abrufen", 0.08), "signatur": ("Signatur prüfen", 0.04),
          "vorbereiten": ("Entpacken und Abhängigkeiten", 0.13), "tests": ("Tests des neuen Stands", 0.70),
          "umschalten": ("Umschalten", 0.05)}
# Die Tests laufen neben dem System: mit geringem Vorrang, und wird der Speicher knapp, trifft es sie statt den Controller.
SCHONEND = ("sh", "-c", 'echo 1000 > /proc/self/oom_score_adj 2>/dev/null; exec nice -n 10 "$@"', "tests")
ABGEBROCHEN_PAUSE_S = 6 * 3600.0        # endete der Controller während der Tests, denselben Stand erst dann wieder versuchen
PYTEST_PROZENT = re.compile(r"\[\s*(\d{1,3})%\]\s*$")


class Updater:
    def __init__(self, cfg: AktualisierungConfig, home: Path, code_root: Path, publish=None):
        self.cfg = cfg
        self.home = home
        self.code_root = code_root            # gerade laufender Code
        self.publish = publish
        self.dir = update_dir(home)
        self.repo = self.dir / "repo.git"
        self.letzte_pruefung: float | None = None
        self.letzter_fehler = ""
        self.restart_requested = asyncio.Event()
        self.ist_pausiert = lambda: False          # vom Controller gesetzt
        self._lock = asyncio.Lock()
        self.fortschritt: dict = {"aktiv": False}

    # -- Fortschritt (Oberfläche: Balken unter „Jetzt installieren“) ------------
    def _phasen(self) -> list[str]:
        return [k for k in PHASEN if k != "tests" or self.cfg.tests]

    def _phase(self, name: str, teil: float = 0.0, detail: str = ""):
        """Abschnitt ``name`` ist zu ``teil`` (0–1) erledigt; Gesamtanteil nach den Gewichten in PHASEN."""
        phasen = self._phasen()
        summe = sum(PHASEN[k][1] for k in phasen)
        vorher = sum(PHASEN[k][1] for k in phasen[:phasen.index(name)])
        teil = max(0.0, min(1.0, teil))
        self.fortschritt = {**self.fortschritt, "aktiv": True, "phase": name, "text": PHASEN[name][0],
                            "detail": detail, "schritt": phasen.index(name) + 1, "schritte": len(phasen),
                            "anteil": round((vorher + PHASEN[name][1] * teil) / summe, 3)}

    def _ende(self, text: str, **mehr):
        self.fortschritt = {**self.fortschritt, "aktiv": False, "text": text, "detail": "", "ende": time.time(), **mehr}

    def _path(self, p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else self.home / q

    # -- git ------------------------------------------------------------------
    async def _git(self, *args: str, check: bool = True, timeout: float = 120) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        if self.cfg.repo.startswith(("git@", "ssh://")):
            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {self._path(self.cfg.schluessel)} -o IdentitiesOnly=yes -o BatchMode=yes "
                f"-o UserKnownHostsFile={self._path(self.cfg.known_hosts)} -o StrictHostKeyChecking=yes")
        proc = await asyncio.create_subprocess_exec(
            "git", "--git-dir", str(self.repo), *args, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise UpdateError(f"git {args[0]}: Zeitüberschreitung") from exc
        if check and proc.returncode != 0:
            raise UpdateError(f"git {args[0]}: {(err or out).decode(errors='replace').strip()[:400]}")
        return out.decode(errors="replace")

    async def _ensure_repo(self):
        if (self.repo / "HEAD").exists():
            await self._git("remote", "set-url", "origin", self.cfg.repo)
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec("git", "init", "-q", "--bare", str(self.repo))
        await proc.wait()
        await self._git("remote", "add", "origin", self.cfg.repo)

    async def fetch(self) -> str:
        await self._ensure_repo()
        ref = f"refs/remotes/origin/{self.cfg.zweig}"
        await self._git("fetch", "-q", "--no-tags", "origin", f"+refs/heads/{self.cfg.zweig}:{ref}", timeout=300)
        return (await self._git("rev-parse", ref)).strip()

    async def verify(self, commit: str) -> str:
        """Signatur gegen die allowed_signers des LAUFENDEN Codes prüfen; Rückgabe: Prüfausgabe."""
        signers = self.code_root / "deploy" / "allowed_signers"
        if not signers.is_file():
            raise UpdateError("deploy/allowed_signers fehlt im laufenden Stand – keine Prüfung möglich")
        env_args = ["-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={signers}"]
        proc = await asyncio.create_subprocess_exec(
            "git", "--git-dir", str(self.repo), *env_args, "verify-commit", "--raw", commit,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"})
        out, err = await proc.communicate()
        text = (err or out).decode(errors="replace").strip()
        if proc.returncode != 0:
            raise UpdateError(f"Signatur ungültig oder fehlt für {commit[:10]}: {text[:300] or 'unsigniert'}")
        return text

    async def prepare(self, commit: str) -> Path:
        target = self.dir / "code" / commit
        if (target / "controller" / "__init__.py").is_file():
            return target
        tmp = self.dir / "code" / f".{commit}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        proc = await asyncio.create_subprocess_exec(
            "git", "--git-dir", str(self.repo), "archive", "--format=tar", commit,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        data, err = await proc.communicate()
        if proc.returncode != 0:
            raise UpdateError(f"git archive: {err.decode(errors='replace')[:300]}")
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(tmp, filter="data")
        (tmp / "COMMIT").write_text(commit + "\n")
        # Abhängigkeiten: gleiche requirements → venv des laufenden Stands weiterverwenden
        req_new = (tmp / "requirements-dev.txt").read_bytes() + (tmp / "requirements.txt").read_bytes()
        req_cur = b"".join((self.code_root / f).read_bytes() for f in ("requirements-dev.txt", "requirements.txt")
                           if (self.code_root / f).exists())
        if req_new == req_cur and (self.code_root / ".venv").exists():
            # Gleiche Abhängigkeiten wie der laufende Stand, der eine eigene venv hat: dieselbe nutzen –
            # sonst startete der Supervisor den neuen Stand mit der Image-venv (ohne die neuen Pakete).
            (tmp / ".venv").symlink_to((self.code_root / ".venv").resolve(), target_is_directory=True)
        elif req_new != req_cur:
            self._phase("vorbereiten", 0.3, "Abhängigkeiten installieren")
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "venv", str(tmp / ".venv"))
            await proc.wait()
            proc = await asyncio.create_subprocess_exec(
                str(tmp / ".venv" / "bin" / "pip"), "install", "-q", "--disable-pip-version-check",
                "-r", str(tmp / "requirements-dev.txt"), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            out, _ = await proc.communicate()
            if proc.returncode != 0:
                raise UpdateError(f"Abhängigkeiten nicht installierbar: {out.decode(errors='replace')[-400:]}")
        tmp.replace(target)
        return target

    def python_for(self, code: Path) -> str:
        venv = code / ".venv" / "bin" / "python"
        return str(venv) if venv.exists() else sys.executable

    def _im_test(self, commit: str | None):
        st = read_state(self.home)
        if commit or "im_test" in st:
            st["im_test"] = {"commit": commit, "ts": time.time()} if commit else None
            write_state(self.home, st)

    async def run_tests(self, code: Path) -> str:
        proc = await asyncio.create_subprocess_exec(
            *SCHONEND, self.python_for(code), "-m", "pytest", "-q", "-x", cwd=str(code),
            # schmale Zeilen: pytest -q meldet den Prozentstand am Zeilenende – so öfter (Fortschrittsbalken)
            env={**os.environ, "LIFESPACE_HOME": "", "COLUMNS": "40"}, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        teile: list[bytes] = []

        async def lesen():
            rest = b""
            while chunk := await proc.stdout.read(4096):
                teile.append(chunk)
                *zeilen, rest = (rest + chunk).split(b"\n")
                for z in zeilen:                        # pytest -q: „....   [ 42%]“ am Zeilenende
                    m = PYTEST_PROZENT.search(z.decode(errors="replace"))
                    if m:
                        self._phase("tests", int(m.group(1)) / 100, f"{int(m.group(1))} % der Tests")
            await proc.wait()
        try:
            await asyncio.wait_for(lesen(), self.cfg.test_timeout_s)
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise UpdateError("Tests des neuen Stands: Zeitüberschreitung") from exc
        text = b"".join(teile).decode(errors="replace")
        if proc.returncode != 0:
            raise UpdateError(f"Tests des neuen Stands fehlgeschlagen:\n{text[-1500:]}")
        zeilen = [z for z in text.strip().splitlines() if " passed" in z or " failed" in z]
        return zeilen[-1].strip() if zeilen else (text.strip().splitlines() or [""])[-1]

    # -- Gesamtablauf -----------------------------------------------------------
    def status(self) -> dict:
        st = read_state(self.home)
        return {"aktiv": self.cfg.aktiv, "zweig": self.cfg.zweig, "intervall_min": self.cfg.intervall_min,
                "laufend": code_commit(self.code_root) or st.get("installiert") or "Image",
                "code": str(self.code_root),
                "verfuegbar": st.get("verfuegbar"), "gesperrt": st.get("gesperrt", []),
                "letzte_pruefung": self.letzte_pruefung, "letzter_fehler": self.letzter_fehler,
                "verlauf": st.get("verlauf", [])[-10:], "fortschritt": self.fortschritt}

    async def check(self, signatur: bool = True) -> dict:
        """Nur nachsehen: neuer, signierter Stand verfügbar? (``signatur=False``: Prüfung macht der Aufrufer)"""
        commit = await self.fetch()
        st = read_state(self.home)
        st["verfuegbar"] = commit
        write_state(self.home, st)
        self.letzte_pruefung = time.time()
        # Neu ist nur, was weder läuft (Commit im Image/Stand) noch zuletzt installiert wurde.
        neu = (commit not in (st.get("installiert"), code_commit(self.code_root))
               and commit not in st.get("gesperrt", []))
        info = {"commit": commit, "neu": neu}
        if neu and signatur:
            info["signatur"] = await self.verify(commit)
        return info

    async def check_and_install(self, force: bool = False, von_hand: bool = False) -> dict:
        """``von_hand``: Der Mensch will es jetzt – die Pause nach einem Abbruch während der Tests gilt dann nicht. Signatur, Tests und
        gesperrte Stände bleiben. ``force``: zusätzlich auch einen gesperrten oder schon laufenden Stand."""
        async with self._lock:
            self.fortschritt = {"aktiv": True, "start": time.time()}
            self._phase("abrufen")
            try:
                info = await self.check(signatur=False)
                if not info["neu"] and not force:
                    self.letzter_fehler = ""
                    self._ende("Bereits aktuell", anteil=1.0)
                    return {**info, "installiert": False}
                commit = info["commit"]
                alt = read_state(self.home).get("im_test") or {}
                if not (force or von_hand) and alt.get("commit") == commit and 0 <= time.time() - alt.get("ts", 0) < ABGEBROCHEN_PAUSE_S:
                    raise UpdateError(f"Der Controller ist während der Tests von {commit[:10]} abgebrochen worden (vermutlich zu "
                                      "wenig Speicher) – nächster Versuch nach 6 Stunden oder mit „Jetzt installieren“")
                self._phase("signatur")
                if not info.get("signatur"):
                    info["signatur"] = await self.verify(commit)
                self._phase("vorbereiten", detail=commit[:10])
                code = await self.prepare(commit)
                if self.cfg.tests:
                    self._phase("tests")
                    self._im_test(commit)
                try:
                    tests = await self.run_tests(code) if self.cfg.tests else "übersprungen"
                finally:                              # bleibt nur stehen, wenn der Controller selbst abgeschossen wird
                    self._im_test(None)
                self._phase("umschalten")
                st = read_state(self.home)
                vorher = st.get("installiert")
                switch_link(self.home, code)
                vlink = self.dir / "vorher"
                vlink.unlink(missing_ok=True)
                if vorher and (self.dir / "code" / vorher).is_dir():
                    vlink.symlink_to(self.dir / "code" / vorher)
                st.update({"installiert": commit, "vorher": vorher, "umgeschaltet": time.time()})
                st.setdefault("verlauf", []).append({"ts": time.time(), "commit": commit, "vorher": vorher,
                                                     "tests": tests})
                write_state(self.home, st)
                self.letzter_fehler = ""
                log.info("Aktualisierung auf %s installiert (Tests: %s) – Neustart", commit[:10], tests)
                if self.publish:
                    await self.publish("aktualisierung.installiert", {"commit": commit, "vorher": vorher})
                self._ende("Installiert – Controller startet neu", anteil=1.0, neustart=True, commit=commit)
                self.restart_requested.set()
                return {**info, "installiert": True, "tests": tests}
            except UpdateError as exc:
                self.letzter_fehler = str(exc)[:1500]
                log.warning("Aktualisierung: %s", exc)
                self._ende(f"Fehlgeschlagen bei „{self.fortschritt.get('text') or '?'}“", fehler=True)
                raise
            except BaseException:
                self._ende(f"Abgebrochen bei „{self.fortschritt.get('text') or '?'}“", fehler=True)
                raise

    async def loop(self):
        while True:
            if self.cfg.aktiv and not self.ist_pausiert():
                try:
                    await self.check_and_install()
                except UpdateError:
                    pass
                except Exception:  # noqa: BLE001
                    log.exception("Aktualisierung")
            await asyncio.sleep(self.cfg.intervall_min * 60)
