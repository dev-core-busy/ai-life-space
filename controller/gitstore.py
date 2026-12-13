"""Versionierung von life-space/ – ausschließlich durch den Controller und vorerst nur manuell.

Das Git-Verzeichnis liegt in ``data/life-space.git`` (außerhalb der Sandbox); das
Arbeitsverzeichnis ist ``life-space/``. Skripte sehen kein ``.git`` und können die
Historie nicht verändern.

Rollback setzt Arbeitsverzeichnis und Index auf den Stand eines Commits, OHNE die
Historie umzuschreiben und OHNE selbst zu committen: Danach zeigt ``status`` die
Änderungen gegenüber dem letzten Commit, und der Benutzer committet sie manuell.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
AUTHOR_NAME = "ai-life-space controller"
AUTHOR_EMAIL = "controller@ai-life-space.local"
EXCLUDES = ("__pycache__/", "*.pyc", ".git/")


class GitError(Exception):
    pass


class LifeSpaceGit:
    def __init__(self, git_dir: Path, work_tree: Path):
        self.git_dir = git_dir
        self.work_tree = work_tree
        self._lock = asyncio.Lock()

    async def _git(self, *args: str, check: bool = True) -> str:
        env = {**os.environ, "GIT_DIR": str(self.git_dir), "GIT_WORK_TREE": str(self.work_tree),
               "GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
               "GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
               "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        # Benutzer-/Systemkonfiguration (z. B. commit.gpgsign) gilt hier nicht.
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        proc = await asyncio.create_subprocess_exec(
            "git", "-c", "core.quotepath=off", *args, cwd=str(self.work_tree), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if check and proc.returncode != 0:
            raise GitError(f"git {args[0]}: {(err or out).decode(errors='replace').strip()}")
        return out.decode(errors="replace")

    async def init(self):
        self.work_tree.mkdir(parents=True, exist_ok=True)
        if (self.git_dir / "HEAD").exists():
            return
        self.git_dir.parent.mkdir(parents=True, exist_ok=True)
        await self._git("init", "-q", "-b", "main")
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text("\n".join(EXCLUDES) + "\n")

    async def _has_head(self) -> bool:
        return bool((await self._git("rev-parse", "-q", "--verify", "HEAD", check=False)).strip())

    async def status(self) -> list[dict]:
        out = await self._git("status", "--porcelain=v1", "-uall")
        return [{"status": line[:2].strip(), "pfad": line[3:]} for line in out.splitlines() if line]

    async def commit(self, message: str, leer_erlaubt: bool = False) -> dict:
        """``leer_erlaubt``: auch ohne Dateiänderung committen (z. B. wenn sich nur der Lernstand
        geändert hat, der neben dem Commit gesichert wird)."""
        message = (message or "").strip()
        if not message:
            raise GitError("Commit-Nachricht fehlt")
        async with self._lock:
            await self._git("add", "-A")
            dateien = bool((await self._git("status", "--porcelain=v1")).strip())
            if not dateien and not leer_erlaubt:
                return {"commit": None, "hinweis": "Keine Änderungen – nichts zu committen"}
            await self._git("commit", "-q", "--no-verify", "--allow-empty", "-m", message)
            h = (await self._git("rev-parse", "HEAD")).strip()
        return {"commit": h, "nachricht": message, "dateien_geaendert": dateien}

    async def log(self, limit: int = 20) -> list[dict]:
        if not await self._has_head():
            return []
        fmt = "%H%x1f%h%x1f%ad%x1f%s"
        out = await self._git("log", f"-n{int(limit)}", f"--format={fmt}", "--date=iso-strict", "--shortstat")
        entries, cur = [], None
        for line in out.splitlines():
            if "\x1f" in line:
                h, short, date, subject = line.split("\x1f", 3)
                cur = {"commit": h, "kurz": short, "datum": date, "nachricht": subject, "statistik": ""}
                entries.append(cur)
            elif line.strip() and cur is not None:
                cur["statistik"] = line.strip()
        return entries

    async def resolve(self, commit: str) -> str:
        if not _COMMIT_RE.match(commit or ""):
            raise GitError(f"Ungültige Commit-Kennung: {commit!r}")
        out = await self._git("rev-parse", "-q", "--verify", f"{commit}^{{commit}}", check=False)
        if not out.strip():
            raise GitError(f"Commit {commit} gibt es nicht")
        return out.strip()

    async def diff(self, commit: str | None = None) -> str:
        """Ohne Commit: offene Änderungen gegenüber dem letzten Commit. Mit Commit: dessen Änderungen."""
        if commit:
            h = await self.resolve(commit)
            return await self._git("show", "--stat", "--patch", "--format=%H%n%ad%n%n    %s%n", h)
        async with self._lock:                   # ändert den Index – nicht gleichzeitig mit Commit/Rollback
            await self._git("add", "-A", "--intent-to-add")
            if await self._has_head():
                return await self._git("diff", "HEAD", "--stat", "--patch")
            return await self._git("diff", "--stat", "--patch")

    async def rollback(self, commit: str, verwerfen: bool = False) -> dict:
        h = await self.resolve(commit)
        async with self._lock:
            offen = await self.status()
            if offen and not verwerfen:
                raise GitError(f"{len(offen)} nicht committete Änderung(en) würden verloren gehen – "
                               "erst committen oder mit 'verwerfen' bestätigen")
            await self._git("read-tree", "-u", "--reset", h)
            # Dateien, die im Ziel-Commit nicht vorkommen (bisher nie committet), entfernen.
            await self._git("clean", "-fdq")
            danach = await self.status()
        return {"commit": h, "geaenderte_dateien": len(danach),
                "hinweis": "Stand wiederhergestellt; zum Festhalten manuell committen"}
