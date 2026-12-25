"""Automatische Aktualisierung mit Signaturprüfung und Rücksprung."""

import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from controller import updater as updater_mod
from controller.sandbox import SandboxManager
from controller.supervisor import Supervisor
from controller.updater import (AktualisierungConfig, UpdateError, Updater, active_code_dir, read_state,
                                switch_link, update_dir, write_state)

needs_tools = pytest.mark.skipif(not (shutil.which("git") and shutil.which("ssh-keygen")),
                                 reason="git und ssh-keygen nötig")
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.org"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout


def keypair(path: Path) -> Path:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return path


def commit(repo: Path, msg: str, key: Path | None):
    (repo / "datei.txt").write_text(msg)
    git(repo, "add", "-A")
    args = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={key}.pub", "commit", "-q", "-S", "-m", msg] if key \
        else ["commit", "-q", "--no-gpg-sign", "-m", msg]
    git(repo, *args)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def setup(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "controller").mkdir()
    (origin / "controller" / "__init__.py").write_text("")
    (origin / "requirements.txt").write_text("x\n")
    (origin / "requirements-dev.txt").write_text("y\n")
    gut, fremd = keypair(tmp_path / "gut"), keypair(tmp_path / "fremd")
    laufend = tmp_path / "laufend"                    # gerade laufender Code mit vertrauenswürdiger Liste
    (laufend / "deploy").mkdir(parents=True)
    (laufend / "deploy" / "allowed_signers").write_text(
        f"t@example.org namespaces=\"git\" {' '.join((tmp_path / 'gut.pub').read_text().split()[:2])}\n")
    (laufend / "requirements.txt").write_text("x\n")
    (laufend / "requirements-dev.txt").write_text("y\n")
    home = tmp_path / "home"
    home.mkdir()
    up = Updater(AktualisierungConfig(aktiv=True, repo=str(origin), tests=False), home, laufend)
    return origin, gut, fremd, up, home


@needs_tools
def test_signed_update_installed(setup):
    origin, gut, _, up, home = setup
    sha = commit(origin, "v1", gut)
    r = asyncio.run(up.check_and_install())
    assert r["installiert"] and r["commit"] == sha and "Good" in r["signatur"]
    assert active_code_dir(home, Path("/image")) == update_dir(home) / "code" / sha
    assert read_state(home)["installiert"] == sha and up.restart_requested.is_set()
    # gleicher Stand: nichts zu tun
    up.restart_requested.clear()
    assert asyncio.run(up.check_and_install())["installiert"] is False

    assert (update_dir(home) / "code" / sha / "COMMIT").read_text().strip() == sha


@needs_tools
def test_fortschritt_der_installation(setup):
    origin, gut, _, up, home = setup
    sha = commit(origin, "v1", gut)
    phasen = []
    original = up._phase
    up._phase = lambda name, teil=0.0, detail="": (phasen.append(name), original(name, teil, detail))[1]
    asyncio.run(up.check_and_install())
    assert phasen == ["abrufen", "signatur", "vorbereiten", "umschalten"]          # Tests aus: kein Testabschnitt
    f = up.status()["fortschritt"]
    assert f["aktiv"] is False and f["anteil"] == 1.0 and f["neustart"] and f["commit"] == sha
    up.restart_requested.clear()
    asyncio.run(up.check_and_install())
    assert up.fortschritt["text"] == "Bereits aktuell" and not up.fortschritt.get("neustart")
    commit(origin, "unsigniert", None)
    with pytest.raises(UpdateError):
        asyncio.run(up.check_and_install())
    assert up.fortschritt["fehler"] and up.fortschritt["aktiv"] is False
    assert up.fortschritt["text"] == "Fehlgeschlagen bei „Signatur prüfen“"


def test_fortschritt_gewichte_und_testprozente(tmp_path):
    up = Updater(AktualisierungConfig(tests=True), tmp_path, tmp_path)
    up._phase("abrufen")
    assert up.fortschritt["anteil"] == 0 and up.fortschritt["schritt"] == 1 and up.fortschritt["schritte"] == 5
    up._phase("tests", 0.5)
    assert 0.5 < up.fortschritt["anteil"] < 0.7
    up._phase("umschalten", 1.0)
    assert up.fortschritt["anteil"] == 1.0
    # Prozentangaben aus der pytest-Ausgabe des neuen Stands landen im Fortschritt
    code = tmp_path / "code"
    code.mkdir()
    (code / "test_viele.py").write_text("import pytest\n\n@pytest.mark.parametrize('i', range(120))\n"
                                         "def test_ok(i):\n    pass\n")
    gesehen = []
    up._phase = lambda name, teil=0.0, detail="": gesehen.append((name, teil))
    assert "120 passed" in asyncio.run(up.run_tests(code))
    anteile = [t for n, t in gesehen if n == "tests"]
    assert len(anteile) >= 3 and anteile == sorted(anteile) and anteile[0] < 0.5 and anteile[-1] == 1.0


@needs_tools
def test_abgeschossen_waehrend_der_tests_wird_nicht_gleich_wiederholt(setup, monkeypatch):
    """Live: zu wenig Speicher → Controller weg → Neustart → dieselben Tests von vorn, 17-mal."""
    origin, gut, _, up, home = setup
    up.cfg.tests, laeufe = True, []
    sha = commit(origin, "v1", gut)

    async def tests(code):
        laeufe.append(read_state(home)["im_test"]["commit"])
        return "ok"
    monkeypatch.setattr(up, "run_tests", tests)
    st = {"im_test": {"commit": sha, "ts": time.time() - 60}}            # so steht es nach dem Abschuss da
    updater_mod.write_state(home, st)
    with pytest.raises(UpdateError, match="abgebrochen worden"):
        asyncio.run(up.check_and_install())
    assert not laeufe
    # Die Meldung verweist auf „Jetzt installieren“: Von Hand gilt die Pause nicht, Tests und Sperren schon (live scheiterte der Knopf daran)
    updater_mod.write_state(home, {**st, "gesperrt": [sha]})
    assert not asyncio.run(up.check_and_install(von_hand=True))["installiert"] and not laeufe
    updater_mod.write_state(home, st)
    from types import SimpleNamespace
    from controller.app import Controller
    r = asyncio.run(Controller._a_upd_install(SimpleNamespace(updater=up), None, {}))      # so ruft es der Knopf auf
    assert r["installiert"] and laeufe == [sha]
    laeufe.clear()
    updater_mod.write_state(home, {"im_test": {"commit": sha, "ts": time.time() - updater_mod.ABGEBROCHEN_PAUSE_S - 1}})
    assert asyncio.run(up.check_and_install())["installiert"] and laeufe == [sha]
    assert not read_state(home)["im_test"]                               # ordentlich zu Ende: nichts bleibt stehen
    neu = commit(origin, "v2", gut)                                      # ein anderer Stand wartet nicht
    updater_mod.write_state(home, {**read_state(home), "im_test": {"commit": sha, "ts": time.time()}})
    assert asyncio.run(up.check_and_install())["installiert"] and laeufe[-1] == neu


def test_tests_des_neuen_stands_treten_zurueck(tmp_path):
    (tmp_path / "test_x.py").write_text("import os\n\ndef test_x():\n    assert os.nice(0) >= 10\n"
                                        "    assert open('/proc/self/oom_score_adj').read().strip() == '1000'\n")
    assert "1 passed" in asyncio.run(Updater(AktualisierungConfig(tests=True), tmp_path, tmp_path).run_tests(tmp_path))


def test_arbeiterzahl_richtet_sich_nach_dem_speicher(monkeypatch):
    import builtins
    import io

    import conftest
    monkeypatch.setattr("os.sched_getaffinity", lambda pid: set(range(12)))
    echt = builtins.open
    for frei_mb, soll in ((1237, 4), (700, 1), (100, 1), (60000, 12)):
        monkeypatch.setattr(builtins, "open", lambda p, *a, _f=frei_mb, **k: io.StringIO(f"MemTotal: 1 kB\nMemAvailable: {_f * 1024} kB\n")
                            if p == "/proc/meminfo" else echt(p, *a, **k))
        assert conftest.pytest_xdist_auto_num_workers(None) == soll


def test_verwaiste_skripte_werden_beendet_laufende_nicht(tmp_path):
    """Waise = Startbefehl des Skript-Benutzers ohne lebenden Controller darüber."""
    helfer = tmp_path / "run-helfer"
    helfer.write_text("#!/bin/sh\nsleep 60 & echo $! > \"$1\"; wait\n")
    helfer.chmod(0o755)
    manager = SimpleNamespace(cfg=SimpleNamespace(sandbox=SimpleNamespace(helfer_start=str(helfer), benutzer="")),
                              _descendants=SandboxManager._descendants)
    manager._signal_pids = lambda pid, sig: SandboxManager._signal_pids(manager, pid, sig)

    def lebt(datei):
        try:
            return (Path("/proc") / datei.read_text().strip() / "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    waise, eigenes = tmp_path / "waise", tmp_path / "eigenes"
    subprocess.run(["sh", "-c", f"{helfer} {waise} >/dev/null 2>&1 &"], check=True)      # die Schale ist gleich weg
    proc = subprocess.Popen([str(helfer), str(eigenes)])
    ende = time.time() + 5
    while time.time() < ende and not (waise.exists() and waise.read_text() and eigenes.exists() and eigenes.read_text()):
        time.sleep(0.02)
    eltern = {int(p.name): int((p / "stat").read_text().rsplit(")", 1)[1].split()[1]) for p in Path("/proc").iterdir()
              if p.name.isdigit() and (p / "stat").exists()}
    try:
        if eltern.get(eltern[int(waise.read_text())]) != 1:
            pytest.skip("Verwaiste Prozesse übernimmt hier nicht Prozess 1")
        assert SandboxManager.waisen_beenden(manager) == 1
        while time.time() < ende and lebt(waise):
            time.sleep(0.02)
        assert not lebt(waise) and lebt(eigenes)
    finally:
        for d in (waise, eigenes):
            if lebt(d):
                os.kill(int(d.read_text()), 9)
        proc.wait(5)


@needs_tools
def test_image_commit_not_reinstalled(setup):
    """Ein frisch gebautes Image kennt seinen Commit – derselbe Stand wird nicht erneut installiert."""
    origin, gut, _, up, home = setup
    sha = commit(origin, "v1", gut)
    (up.code_root / "COMMIT").write_text(sha + "\n")
    r = asyncio.run(up.check_and_install())
    assert r["neu"] is False and r["installiert"] is False and up.status()["laufend"] == sha
    sha2 = commit(origin, "v2", gut)
    assert asyncio.run(up.check_and_install())["installiert"] and read_state(home)["installiert"] == sha2


@needs_tools
def test_unsigned_and_foreign_rejected(setup):
    origin, gut, fremd, up, home = setup
    commit(origin, "unsigniert", None)
    with pytest.raises(UpdateError, match="Signatur"):
        asyncio.run(up.check_and_install())
    commit(origin, "fremd signiert", fremd)
    with pytest.raises(UpdateError, match="Signatur"):
        asyncio.run(up.check_and_install())
    assert active_code_dir(home, Path("/image")) == Path("/image")      # nichts umgeschaltet
    assert "Signatur" in up.status()["letzter_fehler"]


@needs_tools
def test_new_version_cannot_trust_itself(setup):
    """Ein Stand, der sich selbst in allowed_signers einträgt, bleibt trotzdem abgelehnt."""
    origin, _, fremd, up, _ = setup
    (origin / "deploy").mkdir()
    (origin / "deploy" / "allowed_signers").write_text(
        f"t@example.org namespaces=\"git\" {' '.join(Path(str(fremd) + '.pub').read_text().split()[:2])}\n")
    commit(origin, "selbst vertraut", fremd)
    with pytest.raises(UpdateError, match="Signatur"):
        asyncio.run(up.check_and_install())


def test_supervisor_rollback(tmp_path):
    home = tmp_path / "home"
    code = update_dir(home) / "code"
    for name in ("alt", "neu"):
        (code / name / "controller").mkdir(parents=True)
        (code / name / "controller" / "__init__.py").write_text("")
    switch_link(home, code / "neu")
    import time
    write_state(home, {"installiert": "neu", "vorher": "alt", "umgeschaltet": time.time()})
    sup = Supervisor([], None)
    sup.home, sup.image_root = home, tmp_path / "image"
    assert sup.command()[1] == str(code / "neu")
    for _ in range(3):
        sup.rollback_if_unstable()
    st = read_state(home)
    assert st["installiert"] == "alt" and "neu" in st["gesperrt"]
    assert sup.command()[1] == str(code / "alt")


def test_active_code_dir_fallback(tmp_path):
    assert active_code_dir(tmp_path, Path("/image")) == Path("/image")
    (update_dir(tmp_path)).mkdir(parents=True)
    (update_dir(tmp_path) / "aktiv").symlink_to(tmp_path / "gibts-nicht")
    assert active_code_dir(tmp_path, Path("/image")) == Path("/image")
