"""Ressourcen-Limits (Spezifikation 4.5) und eigener Skript-Benutzer (2.1)."""

import json
import os
import shutil
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

from conftest import needs_bwrap
from controller.config import SandboxConfig
from controller.manifest import ManifestError, load as load_manifest
from lifespace.client import Client

PROBE = textwrap.dedent("""
    import json, os, resource
    r = {"uid": os.getuid(), "gruppen": sorted(os.getgroups()), "nice": os.nice(0),
         "ram": resource.getrlimit(resource.RLIMIT_AS)[0], "fsize": resource.getrlimit(resource.RLIMIT_FSIZE)[0],
         "nproc": resource.getrlimit(resource.RLIMIT_NPROC)[0]}
    open("limits.json", "w").write(json.dumps(r))
""")


def wait_for(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if (r := pred()):
            return r
        time.sleep(0.1)
    raise TimeoutError


def start_and_wait(cfg, name):
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": name})
        st = wait_for(lambda: next((s for s in admin.call("script.list") if s["name"] == name
                                    and not s["running"] and s["returncode"] is not None), None))
        st["log"] = admin.call("script.logs", {"name": name})["log"]
        return st
    finally:
        admin.close()


def test_manifest_limits_validation(tmp_path):
    (tmp_path / "main.py").write_text("")
    (tmp_path / "skript.yaml").write_text("limits: {ram_mb: 256, nice: 15}\n")
    assert load_manifest(tmp_path).limits == {"ram_mb": 256, "nice": 15}
    for bad in ("limits: {ram: 1}", "limits: {ram_mb: -1}", "limits: {ram_mb: 1.5}", "limits: 5"):
        (tmp_path / "skript.yaml").write_text(bad + "\n")
        with pytest.raises(ManifestError):
            load_manifest(tmp_path)


def test_effective_limits_only_stricter(make_config, controller_factory):
    cfg = make_config()
    cfg.sandbox = SandboxConfig(ram_mb=1024, cpu_s=0, nice=5)
    rc = controller_factory(cfg)
    from controller.manifest import Manifest
    sb = rc.controller.sandbox
    assert sb.effective_limits(Manifest("x", "main.py", limits={"ram_mb": 4096, "nice": 1})) == \
        {"ram_mb": 1024, "cpu_s": 0, "prozesse": 256, "dateigroesse_mb": 1024, "nice": 5}
    assert sb.effective_limits(Manifest("x", "main.py", limits={"ram_mb": 256, "cpu_s": 3, "nice": 12})) == \
        {"ram_mb": 256, "cpu_s": 3, "prozesse": 256, "dateigroesse_mb": 1024, "nice": 12}


def test_limits_in_der_oberflaeche(make_config, controller_factory, tmp_path):
    """Konfiguration → System → Skript-Limits: config.set {sandbox} prüft, speichert, gilt ab dem nächsten Start;
    Skript-Benutzer und Hilfsskripte bleiben unberührt, die Höchstzahl selbst entwickelter Skripte greift sofort."""
    from types import SimpleNamespace

    from controller.ipc import RpcError
    cfg = make_config()
    cfg.config_path, cfg.secrets_path = tmp_path / "controller.toml", tmp_path / "secrets.toml"
    cfg.config_path.write_text('[llm]\nprovider = "fake"\n\n[sandbox]\nbenutzer = "skript"\nnice = 10\n')
    cfg.sandbox = SandboxConfig(benutzer="skript", nice=10)
    rc = controller_factory(cfg)
    ctrl = rc.controller
    admin = Client(str(cfg.admin_socket))
    try:
        assert admin.call("config.get")["sandbox"] == {"ram_mb": 2048, "cpu_s": 0, "prozesse": 256,
                                                       "dateigroesse_mb": 1024, "nice": 10, "selbst_max": 100}
        neu = admin.call("config.set", {"sandbox": {"ram_mb": 512, "nice": 30, "selbst_max": 1, "unbekannt": 5}})
        assert neu["sandbox"]["ram_mb"] == 512 and neu["sandbox"]["nice"] == 19 and neu["sandbox"]["selbst_max"] == 1
        assert ctrl.cfg.sandbox.benutzer == "skript" and ctrl.sandbox.cfg.sandbox.ram_mb == 512
        from controller.manifest import Manifest
        assert ctrl.sandbox.effective_limits(Manifest("x", "main.py"))["ram_mb"] == 512
        text = cfg.config_path.read_text()
        assert 'benutzer = "skript"' in text and "ram_mb = 512" in text and "unbekannt" not in text
        for falsch in ({"ram_mb": "viel"}, {"cpu_s": 1.5}, {"nice": True}):
            with pytest.raises(Exception, match="ganze Zahl"):
                admin.call("config.set", {"sandbox": falsch})
        assert "ram_mb = 512" in cfg.config_path.read_text()
    finally:
        admin.close()

    (cfg.life_space_dir / "lim_alt").mkdir(exist_ok=True)
    ctrl.store.herkunft_setzen("lim_alt", "selbst", "geist")
    with pytest.raises(RpcError, match="Höchstens 1 selbst"):
        rc.run(ctrl._proc_spawn(SimpleNamespace(script="geist"), {"name": "lim_neu", "dateien": {"main.py": "print(1)"}}))
    ctrl.cfg.sandbox.selbst_max = 0                   # 0 = keine Grenze
    with pytest.raises(RpcError) as fehler:
        rc.run(ctrl._proc_spawn(SimpleNamespace(script="geist"), {"name": "lim_neu"}))
    assert "Höchstens" not in str(fehler.value)


@needs_bwrap
@pytest.mark.skipif(shutil.which("prlimit") is None, reason="prlimit fehlt")
def test_limits_applied(make_config, controller_factory):
    cfg = make_config()
    d = cfg.life_space_dir / "begrenzt"
    d.mkdir()
    (d / "main.py").write_text(PROBE)
    (d / "skript.yaml").write_text("limits: {ram_mb: 300, dateigroesse_mb: 5}\n")
    e = cfg.life_space_dir / "schleife"
    e.mkdir()
    (e / "main.py").write_text("while True:\n    pass\n")
    (e / "skript.yaml").write_text("limits: {cpu_s: 1}\n")
    controller_factory(cfg)
    assert start_and_wait(cfg, "begrenzt")["returncode"] == 0
    r = json.loads((d / "limits.json").read_text())
    assert r["ram"] == 300 * 1024 * 1024 and r["fsize"] == 5 * 1024 * 1024
    # nice zählt auf die eigene Priorität drauf: Die Selbstaktualisierung startet die Tests selbst schon mit nice 10
    assert r["nice"] == min(os.nice(0) + 10, 19)
    st = start_and_wait(cfg, "schleife")                     # CPU-Limit beendet die Endlosschleife
    assert st["returncode"] != 0


def _user_mode_available() -> bool:
    cfg = SandboxConfig(benutzer="skript")
    return Path(cfg.helfer_start).exists() and subprocess.run(
        ["sudo", "-n", "-l", cfg.helfer_start], capture_output=True).returncode == 0


@needs_bwrap
@pytest.mark.skipif(not _user_mode_available(), reason="Skript-Benutzer nur im Container eingerichtet")
def test_own_user_without_device_groups(make_config, controller_factory, shared_data_dir):
    cfg = make_config()
    cfg.sandbox = SandboxConfig(benutzer="skript", ram_mb=512)
    for p in (cfg.life_space_dir.parent, shared_data_dir):     # Testverzeichnisse für die Gruppe öffnen
        os.chmod(p, 0o2775)
    d = cfg.life_space_dir / "fremd"
    d.mkdir()
    (d / "main.py").write_text(PROBE)
    z = cfg.life_space_dir / "zaehler"
    z.mkdir()
    (z / "main.sh").write_text("i=0; while true; do i=$((i+1)); echo $i > n.txt; sleep 0.05; done\n")
    controller_factory(cfg)
    st = start_and_wait(cfg, "fremd")
    assert st["returncode"] == 0, st["log"]
    r = json.loads((d / "limits.json").read_text())
    import grp
    assert r["uid"] != os.getuid()
    assert grp.getgrnam("audio").gr_gid not in r["gruppen"] and grp.getgrnam("video").gr_gid not in r["gruppen"]
    assert r["ram"] == 512 * 1024 * 1024 and r["nproc"] == 256
    (d / "main.py").write_text("print('vom Controller geändert')\n")   # Gruppe: Controller darf schreiben
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "zaehler"})
        wait_for(lambda: (z / "n.txt").exists() and (z / "n.txt").read_text().strip())
        admin.call("script.pause", {"name": "zaehler"})
        time.sleep(0.3)
        n1 = (z / "n.txt").read_text()
        time.sleep(0.5)
        assert (z / "n.txt").read_text() == n1
        admin.call("script.resume", {"name": "zaehler"})
        wait_for(lambda: (z / "n.txt").read_text() != n1, 5)
        assert admin.call("script.stop", {"name": "zaehler"})["returncode"] is not None
    finally:
        admin.close()
