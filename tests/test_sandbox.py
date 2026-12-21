import json
import textwrap
import time

import pytest

from conftest import ROOT, needs_bwrap
from lifespace.client import Client

PROBE = textwrap.dedent('''
    import json, os, socket
    from pathlib import Path
    import lifespace

    r = {}
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2)
        r["net"] = "offen"
    except OSError as exc:
        r["net"] = "blockiert"
    r["project_visible"] = Path("%(root)s").exists()
    r["home_visible"] = Path("/home").exists()
    r["video_dev"] = Path("/dev/video0").exists()
    r["snd_dev"] = Path("/dev/snd").exists()
    r["whoami"] = lifespace.whoami()
    r["llm"] = lifespace.llm.ask("Sandbox")
    r["cwd"] = os.getcwd()
    try:
        Path("/opt/lifespace-sdk/x").write_text("x")
        r["sdk_writable"] = True
    except OSError:
        r["sdk_writable"] = False
    Path("ergebnis.json").write_text(json.dumps(r))
''')


def _admin(cfg):
    return Client(str(cfg.admin_socket))


def _wait_stopped(admin, name, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        s = {x["name"]: x for x in admin.call("script.list")}[name]
        if not s["running"] and s["returncode"] is not None:
            return s
        time.sleep(0.2)
    raise TimeoutError(name)


@needs_bwrap
def test_script_runs_isolated(make_config, controller_factory):
    cfg = make_config()
    (cfg.life_space_dir / "probe").mkdir()
    (cfg.life_space_dir / "probe" / "main.py").write_text(PROBE % {"root": ROOT})
    controller_factory(cfg)
    admin = _admin(cfg)
    try:
        admin.call("script.start", {"name": "probe"})
        state = _wait_stopped(admin, "probe")
        log = admin.call("script.logs", {"name": "probe"})["log"]
    finally:
        admin.close()
    assert state["returncode"] == 0, log
    r = json.loads((cfg.life_space_dir / "probe" / "ergebnis.json").read_text())
    assert r == {
        "net": "blockiert",
        "project_visible": False,
        "home_visible": False,
        "video_dev": False,
        "snd_dev": False,
        "whoami": "probe",
        "llm": "Echo: Sandbox",
        "cwd": "/life-space/probe",
        "sdk_writable": False,
    }


@needs_bwrap
def test_stop_kills_script(make_config, controller_factory):
    cfg = make_config()
    (cfg.life_space_dir / "schlaf").mkdir()
    (cfg.life_space_dir / "schlaf" / "main.sh").write_text("sleep 600\n")
    controller_factory(cfg)
    admin = _admin(cfg)
    try:
        admin.call("script.start", {"name": "schlaf"})
        time.sleep(0.5)
        assert admin.call("script.stop", {"name": "schlaf"})["returncode"] is not None
        assert not {x["name"]: x for x in admin.call("script.list")}["schlaf"]["running"]
    finally:
        admin.close()


def test_invalid_script_name(make_config, controller_factory):
    from lifespace.client import LifespaceError

    cfg = make_config()
    controller_factory(cfg)
    admin = _admin(cfg)
    try:
        with pytest.raises(LifespaceError):
            admin.call("script.start", {"name": "../ausbruch"})
    finally:
        admin.close()


def test_numerik_threads_begrenzt(make_config, controller_factory, monkeypatch):
    """0.11.39: OpenBLAS & Co. starten in der Sandbox nicht je Kern einen Thread (live: Prozesslimit gerissen)."""
    from test_milestone_03 import write
    cfg = make_config()
    rc = controller_factory(cfg)
    write(cfg, "zaehler_threads", {"main.py": "print('x')"})
    sb = rc.controller.sandbox
    cmd = sb.build_command("zaehler_threads", sb.manifest("zaehler_threads"))
    env = {cmd[i + 1]: cmd[i + 2] for i, t in enumerate(cmd) if t == "--setenv"}
    assert env["OPENBLAS_NUM_THREADS"] == env["OMP_NUM_THREADS"] == "2"
    # Ortszeit des Menschen (der Container läuft in UTC, /etc/localtime in der Sandbox ist dessen Datei)
    monkeypatch.setenv("TZ", "Europe/Berlin")
    cmd = sb.build_command("zaehler_threads", sb.manifest("zaehler_threads"))
    assert {cmd[i + 1]: cmd[i + 2] for i, t in enumerate(cmd) if t == "--setenv"}["TZ"] == "Europe/Berlin"
