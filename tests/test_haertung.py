"""Härtung des Containers und der Sandbox (0.11.49)."""

import ctypes
import json
import socket
import textwrap
from pathlib import Path

import pytest
import yaml

from conftest import needs_bwrap
from controller import ROOT
from test_milestone_07 import start_and_wait


def _filter_aktiv() -> bool:
    return "Seccomp:\t2" in Path("/proc/self/status").read_text() and Path("/.dockerenv").exists()


def test_compose_gibt_nur_noetige_rechte():
    dienste = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    haupt = dienste["ai-life-space"]
    assert "seccomp=deploy/seccomp.json" in haupt["security_opt"] and "privileged" not in haupt
    assert not set(haupt["cap_add"]) & {"SYS_ADMIN", "NET_RAW", "SYS_PTRACE", "SYS_MODULE", "DAC_OVERRIDE"}
    for d in dienste.values():
        assert d["cap_drop"] == ["ALL"] and d["pids_limit"] and d["mem_limit"]
        assert not any("docker.sock" in str(v) for v in d.get("volumes", []))


def test_einhaengerecht_nur_in_der_zusatzdatei():
    class Lader(yaml.SafeLoader):
        pass
    Lader.add_constructor("!override", lambda lader, knoten: lader.construct_sequence(knoten))
    dienst = yaml.load((ROOT / "docker-compose.netzlaufwerk.yml").read_text(), Lader)["services"]["ai-life-space"]
    assert "SYS_ADMIN" in dienst["cap_add"] and not any("life-space:" in v for v in dienst["volumes"])
    assert "nosuid,nodev" in (ROOT / "scripts" / "mount-helper.sh").read_text()


def test_seccomp_profil_laesst_bubblewrap_arbeiten():
    regeln = json.loads((ROOT / "deploy" / "seccomp.json").read_text())["syscalls"]
    ganz = {n for r in regeln if not r.get("args") for n in r["names"]}
    assert {"bpf", "ptrace", "keyctl", "kexec_load", "init_module", "open_by_handle_at", "io_uring_setup"} <= ganz
    assert not ganz & {"mount", "umount2", "pivot_root", "unshare", "clone", "clone3", "socket", "prctl", "seccomp"}


@pytest.mark.skipif(not _filter_aktiv(), reason="nur im Container mit seccomp-Profil")
def test_filter_wirkt_im_container():
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.ptrace(0, 0, 0, 0) == -1 and ctypes.get_errno() == 1
    for familie in (40, 38, 17):                          # VM-Sockets, Kernel-Krypto, rohe Pakete
        with pytest.raises(OSError):
            socket.socket(familie, socket.SOCK_STREAM if familie == 40 else socket.SOCK_RAW)


@needs_bwrap
def test_skripte_bekommen_keinen_eigenen_namensraum(make_config, controller_factory):
    cfg = make_config()
    ordner = cfg.life_space_dir / "ausbruch"
    ordner.mkdir(parents=True)
    (ordner / "main.py").write_text(textwrap.dedent("""
        import json, os
        def v(f):
            try: f(); return "offen"
            except OSError: return "zu"
        json.dump({"user": v(lambda: os.unshare(os.CLONE_NEWUSER)), "netz": v(lambda: os.unshare(os.CLONE_NEWNET))},
                  open("ergebnis.json", "w"))
    """))
    controller_factory(cfg)
    start_and_wait(cfg, "ausbruch")
    assert json.loads((ordner / "ergebnis.json").read_text()) == {"user": "zu", "netz": "zu"}
