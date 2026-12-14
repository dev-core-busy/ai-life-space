"""Der Pre-commit-Hook hält Geheimnisse und lokale Adressen aus dem öffentlichen Repo – ohne Fehlalarm bei Gerätearten."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "git-hooks" / "pre-commit"
pytestmark = pytest.mark.skipif(not shutil.which("git") or not shutil.which("bash"), reason="git oder bash fehlt")

KONFIG = """
[llm]
api_url = "https://modell.beispiel-intern.test/v1"
[mikrofon]
quelle = "browser"
[kamera]
quelle = "geheime-kamera"
[lautsprecher]
quelle = "browser"
[netzlaufwerk]
quelle = "//ablage.test/freigabe"
"""


@pytest.fixture
def hook(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "controller.toml").write_text(KONFIG)
    (tmp_path / "config" / "secrets.toml").write_text('[stt]\ntoken = "streng-geheim-123"\n')

    def pruefen(inhalt, datei="code.txt"):
        (tmp_path / datei).write_text(inhalt)
        git("add", "-f", datei)
        return subprocess.run(["bash", str(HOOK)], cwd=tmp_path, env=env, capture_output=True, text=True)
    return pruefen


def test_geraeteart_ist_kein_geheimnis(hook):
    r = hook('self.browser.abspielen(pcm)  # quelle = "browser"\n')
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("inhalt", ["streng-geheim-123", "https://modell.beispiel-intern.test/v1", "modell.beispiel-intern.test",
                                    "//ablage.test/freigabe", "geheime-kamera"])
def test_lokale_werte_werden_gestoppt(hook, inhalt):
    r = hook(f"wert = '{inhalt}'\n")
    assert r.returncode == 1 and "BLOCKIERT" in r.stderr
    assert inhalt not in r.stderr                              # die Meldung verrät den Wert nicht


def test_konfigurationsdatei_wird_gestoppt(hook):
    assert hook("[web]\nport = 1\n", "config/secrets.toml").returncode == 1
