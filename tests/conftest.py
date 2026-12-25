import asyncio
import shutil
import time
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sdk"))

from controller.config import Config, GeistConfig, LLMConfig, LLMLimits  # noqa: E402
from controller.internet import InternetConfig  # noqa: E402


ARBEITER_MB, RESERVE_MB = 200, 400


def pytest_xdist_auto_num_workers(config):
    """„-n auto“ zählt nur Kerne. Die Selbstaktualisierung lässt diese Tests aber NEBEN dem laufenden System laufen: zwölf
    Arbeiter in 2 GB haben dort am 20.12. den Controller 17-mal in Folge abgeschossen. Deshalb zählt auch der freie Speicher."""
    import os
    kerne = len(os.sched_getaffinity(0))
    try:
        frei = next(int(z.split()[1]) // 1024 for z in open("/proc/meminfo") if z.startswith("MemAvailable"))
    except (OSError, StopIteration, ValueError):
        return kerne
    return max(1, min(kerne, (frei - RESERVE_MB) // ARBEITER_MB))


def _bwrap_works() -> bool:
    if shutil.which("bwrap") is None:
        return False
    r = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"], capture_output=True)
    return r.returncode == 0


BWRAP_OK = _bwrap_works()
needs_bwrap = pytest.mark.skipif(not BWRAP_OK, reason="bubblewrap fehlt oder User-Namespaces sind gesperrt")


@pytest.fixture(scope="session")
def shared_data_dir():
    # Kurzer Pfad (Unix-Socket-Pfade sind auf 108 Zeichen begrenzt); venv wird einmal angelegt.
    d = Path(tempfile.mkdtemp(prefix="als-data-"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(autouse=True)
def toene_gelten_als_stimme(monkeypatch):
    """Die Tests „sprechen“ mit Sinustönen – die echte Stimmprüfung (tests/test_stimme.py) ließe sie nicht durch."""
    monkeypatch.setattr("controller.hardware.nur_stimme", lambda pcm: pcm)


@pytest.fixture(autouse=True)
def keine_einbettungsschleife(monkeypatch):
    """Tests laden nie Modelle: die Hintergrundschleife der semantischen Suche läuft nicht (auch nicht, wenn ein
    Test die Geist-Einstellungen speichert und ``semantische_suche`` dabei auf den Standard „an“ fällt)."""
    async def ruhe(self):
        import asyncio
        await asyncio.Event().wait()
    monkeypatch.setattr("controller.einbettung.Einbettung.schleife", ruhe)
    # ebenso der Innensicht-Kern (würde sonst eine torch-Umgebung einrichten und ~1 GB Modell laden)
    monkeypatch.setattr("controller.innensicht.Innensicht.schleife", ruhe)
    # Möglichkeiten und Entwicklung schreiben beim Start ins geteilte Gedächtnis – das änderte zwischen zwei Commits
    # eines Git-Tests den Lernstand (Tests teilen SQLite und Git je Worker). Tests rufen sie gezielt auf.
    monkeypatch.setattr("controller.app.Controller._selbstkenntnis", ruhe)
    monkeypatch.setattr("controller.entwicklung.Entwicklung.schleife", ruhe)
    monkeypatch.setattr("controller.erziehung.Erziehung.schleife", ruhe)     # Tests starten Sitzungen gezielt
    monkeypatch.setattr("controller.schule.Schule.schleife", ruhe)
    monkeypatch.setattr("controller.vertretung.Vertretung.schleife", ruhe)
    monkeypatch.setattr("controller.oberstufe.Oberstufe.schleife", ruhe)
    monkeypatch.setattr("controller.verbundpruefung.Verbundpruefung.schleife", ruhe)
    monkeypatch.setattr("controller.sicherung.Sicherung.schleife", ruhe)


@pytest.fixture(autouse=True)
def sammelabruf_aus_der_attrappe(monkeypatch):
    """Viele Tests ersetzen ``memory.keys``/``memory.get`` durch ein dict: ``memory.eintraege`` liest dann aus denselben."""
    from lifespace import memory
    echt, keys, get = memory.eintraege, memory.keys, memory.get

    def eintraege(prefix, letzte=None, *, geteilt=False):
        if memory.keys is keys and memory.get is get:
            return echt(prefix, letzte, geteilt=geteilt)
        alle = sorted(k for k in memory.keys(prefix, geteilt=geteilt) if k.startswith(prefix))
        return [(k, memory.get(k, None, geteilt=geteilt)) for k in (alle if letzte is None else alle[max(0, len(alle) - letzte):])]
    monkeypatch.setattr(memory, "eintraege", eintraege)


@pytest.fixture
def make_config(shared_data_dir):
    made = []

    def _make(**llm_overrides):
        base = Path(tempfile.mkdtemp(prefix="als-"))
        made.append(base)
        limits = llm_overrides.pop("limits", LLMLimits())
        allow = llm_overrides.pop("allow_unidentified", False)
        cfg = Config(
            life_space_dir=base / "life-space",
            data_dir=shared_data_dir,
            runtime_dir=base / "run",
            examples_dir=base / "keine-beispiele",
            allow_unidentified=allow,
            llm=LLMConfig(provider="fake", limits=limits, **llm_overrides),
            # Tests laden keine Blocklisten aus dem Netz und fragen kein LLM nach Domains
            internet=InternetConfig(blocklisten=[], ki_bewertung=False, interne_ausnahmen=["127.0.0.1"]),
            geist=GeistConfig(semantische_suche=False),          # Tests laden kein Einbettungsmodell
        )
        cfg.life_space_dir.mkdir(parents=True)
        return cfg

    yield _make
    for b in made:
        shutil.rmtree(b, ignore_errors=True)


class RunningController:
    """Controller in eigenem Thread mit eigener Event-Loop."""

    def __init__(self, cfg):
        from controller.app import Controller

        self.cfg = cfg
        self.loop = asyncio.new_event_loop()
        self.controller = Controller(cfg)
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.run(self.controller.start())

    def run(self, coro, timeout=120):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        if not self.loop.is_running():
            return
        self.run(self.controller.stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        while self.loop.is_running():
            time.sleep(0.01)


@pytest.fixture
def controller_factory():
    running = []

    def _start(cfg):
        rc = RunningController(cfg)
        running.append(rc)
        return rc

    yield _start
    for rc in running:
        rc.close()


def pytest_runtest_logreport(report):
    """Jeden Fehlschlag mit vollständigem Bericht festhalten – auch seltene Ausreißer."""
    if report.failed:
        log = Path(__file__).parent / ".fehlschlaege.log"
        with log.open("a") as fh:
            fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {report.nodeid} ({report.when})\n")
            fh.write(str(report.longrepr)[-6000:] + "\n")
