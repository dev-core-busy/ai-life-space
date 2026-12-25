"""Meilenstein 0.2: Manifest, Neustartregeln, Autostart, Git (manuell), Rollback, Netzlaufwerk, Weboberfläche."""

import os
import socket
import time
import tomllib
import uuid

import httpx
import pytest

from conftest import needs_bwrap
from controller import settings
from controller.config import WebConfig
from controller.manifest import ManifestError, load as load_manifest
from controller.mount import MountConfig, mount_info
from lifespace.client import Client, LifespaceError


def write_script(cfg, name, body, manifest=None, ext="sh"):
    d = cfg.life_space_dir / name
    d.mkdir(parents=True, exist_ok=True)
    (d / f"main.{ext}").write_text(body)
    if manifest is not None:
        (d / "skript.yaml").write_text(manifest)
    return d


def admin(cfg):
    return Client(str(cfg.admin_socket))


def wait_for(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    raise TimeoutError


def script_state(a, name):
    return {x["name"]: x for x in a.call("script.list")}[name]


# --------------------------------------------------------------------------- Manifest
def test_manifest_defaults_and_validation(tmp_path):
    d = tmp_path / "s1"
    d.mkdir()
    (d / "main.py").write_text("")
    m = load_manifest(d)
    assert (m.einstiegspunkt, m.autostart, m.neustart, m.hat_manifest) == ("main.py", False, "nie", False)

    (d / "lauf.sh").write_text("")
    (d / "skript.yaml").write_text("einstiegspunkt: lauf.sh\nautostart: true\nneustart: immer\nziel: Test\n")
    m = load_manifest(d)
    assert (m.einstiegspunkt, m.autostart, m.neustart, m.ziel, m.hat_manifest) == ("lauf.sh", True, "immer", "Test", True)

    for bad in ("einstiegspunkt: ../x.py", "neustart: manchmal", "autostart: vielleicht",
                "einstiegspunkt: fehlt.py", "unbekannt: 1", "- liste"):
        (d / "skript.yaml").write_text(bad)
        with pytest.raises(ManifestError):
            load_manifest(d)


# --------------------------------------------------------------------------- Neustart / Autostart
@needs_bwrap
def test_restart_on_failure_until_limit(make_config, controller_factory):
    cfg = make_config()
    write_script(cfg, "kaputt", "echo lauf; exit 3\n", "neustart: bei_fehler\nmax_neustarts: 2\n")
    rc = controller_factory(cfg)
    rc.controller.sandbox.restart_delay_base = 0.05
    a = admin(cfg)
    try:
        a.call("script.start", {"name": "kaputt"})
        wait_for(lambda: script_state(a, "kaputt")["neustart_abgebrochen"])
        st = script_state(a, "kaputt")
        assert st["neustarts"] == 2 and not st["running"] and st["returncode"] == 3
        log = a.call("script.logs", {"name": "kaputt"})["log"]
        assert log.count("echo") == 0 and log.count("lauf") == 3   # 1 Start + 2 Neustarts
        assert "Neustart abgebrochen" in log
    finally:
        a.close()


@needs_bwrap
def test_no_restart_after_manual_stop_and_success(make_config, controller_factory):
    cfg = make_config()
    write_script(cfg, "immer", "sleep 30\n", "neustart: immer\n")
    write_script(cfg, "gut", "exit 0\n", "neustart: bei_fehler\n")
    rc = controller_factory(cfg)
    rc.controller.sandbox.restart_delay_base = 0.05
    a = admin(cfg)
    try:
        a.call("script.start", {"name": "immer"})
        a.call("script.stop", {"name": "immer"})
        a.call("script.start", {"name": "gut"})
        wait_for(lambda: script_state(a, "gut")["returncode"] == 0)
        time.sleep(0.4)
        assert not script_state(a, "immer")["running"] and script_state(a, "immer")["neustarts"] == 0
        assert script_state(a, "gut")["neustarts"] == 0
    finally:
        a.close()


@needs_bwrap
def test_autostart(make_config, controller_factory):
    cfg = make_config()
    write_script(cfg, "auto", "sleep 30\n", "autostart: true\n")
    write_script(cfg, "manuell", "sleep 30\n")
    controller_factory(cfg)
    a = admin(cfg)
    try:
        assert script_state(a, "auto")["running"]
        assert not script_state(a, "manuell")["running"]
    finally:
        a.close()


# --------------------------------------------------------------------------- Git
def test_git_manual_commit_diff_rollback(make_config, controller_factory):
    cfg = make_config()
    d = write_script(cfg, "s", "echo v1\n")
    controller_factory(cfg)
    a = admin(cfg)
    try:
        assert not (cfg.life_space_dir / ".git").exists()        # Git liegt außerhalb
        assert (cfg.git_dir / "HEAD").exists()
        assert a.call("git.log") == []                            # keine automatischen Commits
        c1 = a.call("git.commit", {"nachricht": "Version 1"})["commit"]
        assert a.call("git.commit", {"nachricht": "leer"})["commit"] is None

        (d / "main.sh").write_text("echo v2\n")
        (d / "neu.txt").write_text("neu")
        assert {f["pfad"] for f in a.call("git.status")} == {"s/main.sh", "s/neu.txt"}
        assert "+echo v2" in a.call("git.diff")["diff"]
        c2 = a.call("git.commit", {"nachricht": "Version 2"})["commit"]
        assert [e["nachricht"] for e in a.call("git.log")] == ["Version 2", "Version 1"]
        assert "+echo v2" in a.call("git.diff", {"commit": c2})["diff"]

        (d / "ungesichert.txt").write_text("x")
        with pytest.raises(LifespaceError, match="nicht committete"):
            a.call("git.rollback", {"commit": c1})
        a.call("git.rollback", {"commit": c1[:8], "verwerfen": True})
        assert (d / "main.sh").read_text() == "echo v1\n"
        assert not (d / "neu.txt").exists() and not (d / "ungesichert.txt").exists()
        # Historie bleibt, Rollback committet nicht selbst
        assert len(a.call("git.log")) == 2 and a.call("git.status")
        with pytest.raises(LifespaceError):
            a.call("git.rollback", {"commit": "nicht-hex"})
    finally:
        a.close()


def test_git_lernstand_commit_und_rollback(make_config, controller_factory):
    """Zum Commit wird das Gedächtnis (Lernstand) gesichert; Rollback stellt es nur auf Wunsch her.
    data/ (Git, SQLite) teilen sich die Tests eines Workers – daher eindeutige Inhalte und Schlüssel."""
    cfg = make_config()
    eigen = uuid.uuid4().hex
    write_script(cfg, "s", f"echo {eigen}\n")
    store = controller_factory(cfg).controller.store
    a = admin(cfg)
    # Schlüssel ohne die Präfixe des Geistes (einsicht:, ziel: …) – andere Tests zählen diese
    k_modell, k_einsicht = f"test-lernstand:modell-{eigen}", f"test-lernstand:gelernt-{eigen}"
    try:
        store.mem_set("_geteilt", k_modell, {"gewoehnung": {"wahrnehmung": 0.5}})
        c1 = a.call("git.commit", {"nachricht": "mit Lernstand"})
        n1 = c1["gedaechtnis"]["eintraege"]
        assert n1 == store.mem_kennung()["eintraege"]

        # Nur der Lernstand ändert sich: trotzdem ein Commit, ohne Dateiänderung
        store.mem_set("_geteilt", k_modell, {"gewoehnung": {"wahrnehmung": 0.9}})
        store.mem_set("_geteilt", k_einsicht, "gelernt")
        c2 = a.call("git.commit", {"nachricht": "nur gelernt"})
        assert c2["commit"] and not c2["dateien_geaendert"] and c2["gedaechtnis"]["eintraege"] == n1 + 1
        assert a.call("git.commit", {"nachricht": "nichts"})["commit"] is None     # unverändert
        ohne = a.call("git.commit", {"nachricht": "x", "gedaechtnis": False})
        assert ohne["commit"] is None and "gedaechtnis" not in ohne
        assert [e["gedaechtnis"] for e in a.call("git.log", {"limit": 2})] == [True, True]

        # Rollback ohne Wunsch lässt das Gelernte stehen
        a.call("git.rollback", {"commit": c1["commit"]})
        assert store.mem_get("_geteilt", k_einsicht) == "gelernt"
        # mit Wunsch: Gedächtnis auf Stand c1, aktueller Stand vorher gesichert
        r = a.call("git.rollback", {"commit": c1["commit"], "gedaechtnis": True})
        assert r["gedaechtnis"]["eintraege"] == n1
        assert store.mem_get("_geteilt", k_einsicht) is None
        assert store.mem_get("_geteilt", k_modell) == {"gewoehnung": {"wahrnehmung": 0.5}}
        assert (cfg.data_dir / "lernstaende" / r["gedaechtnis"]["vorher_gesichert"]).is_file()
        # und zurück auf c2
        a.call("git.rollback", {"commit": c2["commit"], "gedaechtnis": True})
        assert store.mem_get("_geteilt", k_einsicht) == "gelernt"
    finally:
        a.close()


def test_git_rollback_ohne_lernstand_abgelehnt(make_config, controller_factory):
    cfg = make_config()
    write_script(cfg, "s", f"echo {uuid.uuid4().hex}\n")
    controller_factory(cfg)
    a = admin(cfg)
    try:
        c = a.call("git.commit", {"nachricht": "ohne", "gedaechtnis": False})["commit"]
        assert c and a.call("git.log", {"limit": 1})[0]["gedaechtnis"] is False
        with pytest.raises(LifespaceError, match="keinen gesicherten Lernstand"):
            a.call("git.rollback", {"commit": c, "gedaechtnis": True})
    finally:
        a.close()


def test_lernstaende_nach_30_tagen_geloescht(tmp_path):
    from controller.lernstand import AUFBEWAHRUNG_S, Lernstaende
    from controller.store import Store

    store = Store(tmp_path / "db.sqlite")
    try:
        ls = Lernstaende(store, tmp_path / "lernstaende")
        tmp, kennung = ls.vorbereiten()
        ls.festlegen(tmp, kennung, "a" * 40)
        tmp, kennung = ls.vorbereiten()
        ls.festlegen(tmp, kennung, "b" * 40)
        alt = time.time() - AUFBEWAHRUNG_S - 60
        os.utime(ls.pfad("a" * 40), (alt, alt))
        vorher = ls.verzeichnis / "vor-rollback-alt.sqlite"
        vorher.write_bytes(b"")
        os.utime(vorher, (alt, alt))
        assert sorted(ls.aufraeumen()) == ["a" * 40 + ".sqlite", "vor-rollback-alt.sqlite"]
        assert not ls.hat("a" * 40) and ls.hat("b" * 40)
        assert (ls.verzeichnis / "letzter.json").exists()
    finally:
        store.close()


@needs_bwrap
def test_rollback_refused_while_running(make_config, controller_factory):
    cfg = make_config()
    write_script(cfg, "s", "sleep 30\n")
    controller_factory(cfg)
    a = admin(cfg)
    try:
        c = a.call("git.commit", {"nachricht": "x"})["commit"]
        a.call("script.start", {"name": "s"})
        with pytest.raises(LifespaceError, match="kein Skript"):
            a.call("git.rollback", {"commit": c})
    finally:
        a.close()


# --------------------------------------------------------------------------- Netzlaufwerk
def test_mountinfo_parsing():
    info = ("36 35 98:0 / /mnt/a\\040b rw - nfs4 server:/export rw\n"
            "37 35 98:0 / /x/life-space rw shared:1 - cifs //nas/frei rw\n")
    assert mount_info("/mnt/a b", info) == {"typ": "nfs4", "quelle": "server:/export"}
    assert mount_info("/x/life-space", info) == {"typ": "cifs", "quelle": "//nas/frei"}
    assert mount_info("/anders", info) is None


def test_unmounted_network_drive_blocks_scripts(make_config, controller_factory, tmp_path):
    cfg = make_config()
    helper = tmp_path / "helfer.sh"
    helper.write_text("#!/bin/sh\necho 'Einhängen nicht möglich' >&2\nexit 1\n")
    helper.chmod(0o755)
    cfg.netzlaufwerk = MountConfig(aktiv=True, typ="nfs", quelle="server:/x", helfer=str(helper))
    write_script(cfg, "s", "exit 0\n", "autostart: true\n")
    rc = controller_factory(cfg)
    a = admin(cfg)
    try:
        st = a.call("controller.status")
        assert st["skripte_gesperrt"] and not st["netzlaufwerk"]["eingehaengt"]
        assert not script_state(a, "s")["running"]                 # Autostart blockiert
        with pytest.raises(LifespaceError, match="nicht eingehängt"):
            a.call("script.start", {"name": "s"})
        with pytest.raises(LifespaceError):
            a.call("git.status")
        assert rc.controller.mount.status()["aktiv"]
    finally:
        a.close()


# --------------------------------------------------------------------------- Konfiguration
def test_settings_save_keeps_secrets_out_of_config(make_config, tmp_path):
    cfg = make_config()
    cfg.config_path = tmp_path / "controller.toml"
    cfg.secrets_path = tmp_path / "secrets.toml"
    new_llm, new_fb, new_nl, *_ = settings.save(cfg, {
        "llm": {"provider": "openai", "model": "m1", "api_url": "http://x/v1", "api_key": "geheim-123",
                "temperature": "0,3", "reasoning_effort": "low", "limits": {"tokens_per_day": 1000}},
        "netzlaufwerk": {"aktiv": True, "typ": "cifs", "quelle": "//nas/f", "benutzer": "u", "passwort": "pw"},
    })
    conf = cfg.config_path.read_text()
    assert "geheim-123" not in conf and "pw" not in conf.split("passwort")[0]
    sec = tomllib.loads(cfg.secrets_path.read_text())
    assert sec["llm"]["api_key"] == "geheim-123" and sec["netzlaufwerk"]["passwort"] == "pw"
    assert (cfg.secrets_path.stat().st_mode & 0o777) == 0o600
    assert new_llm.provider == "openai_compatible" and new_llm.temperature == 0.3
    assert new_llm.limits.tokens_per_day == 1000 and new_nl.typ == "cifs" and new_nl.passwort == "pw"
    assert new_fb is None

    # Fallback anlegen: eigener Key in secrets.toml, nicht in controller.toml
    _, fb, *_ = settings.save(cfg, {"llm_fallback": {"provider": "openai", "model": "f", "api_key": "fb-key",
                                                    "api_url": "http://fb/v1", "aktiv": True}})
    assert fb.model == "f" and fb.api_key == "fb-key" and "fb-key" not in cfg.config_path.read_text()
    assert tomllib.loads(cfg.secrets_path.read_text())["llm_fallback"]["api_key"] == "fb-key"

    assert fb.bei_kontingent and fb.limits.tokens_per_hour == 0
    _, fb, *_ = settings.save(cfg, {"llm_fallback": {"bei_kontingent": False, "limits": {"tokens_per_hour": 5000}}})
    assert fb.model == "f" and not fb.bei_kontingent and fb.limits.tokens_per_hour == 5000
    assert settings.current(cfg)["llm"]["limits"]["tokens_per_day"] == 0        # (cfg selbst ändert erst der Controller)

    # Leerer Key = unverändert
    settings.save(cfg, {"llm": {"api_key": "", "model": "m2"}})
    assert tomllib.loads(cfg.secrets_path.read_text())["llm"]["api_key"] == "geheim-123"
    with pytest.raises(ValueError):
        settings.save(cfg, {"llm": {"provider": "gibtsnicht"}})
    assert tomllib.loads(cfg.config_path.read_text())["llm"]["model"] == "m2"   # nichts geschrieben


# --------------------------------------------------------------------------- Weboberfläche
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_web_ui_and_api(make_config, controller_factory, tmp_path):
    from conftest import RunningController

    cfg = make_config()
    cfg.config_path = tmp_path / "controller.toml"
    cfg.secrets_path = tmp_path / "secrets.toml"
    cfg.web = WebConfig(host="127.0.0.1", port=free_port())
    write_script(cfg, "s", "exit 0\n")

    from controller.app import Controller
    rc = RunningController.__new__(RunningController)
    import asyncio, threading
    rc.cfg, rc.loop = cfg, asyncio.new_event_loop()
    rc.controller = Controller(cfg, web=True)
    rc.thread = threading.Thread(target=rc.loop.run_forever, daemon=True)
    rc.thread.start()
    rc.run(rc.controller.start())
    try:
        base = f"http://127.0.0.1:{cfg.web.port}"
        wait_for(lambda: httpx.get(base + "/", timeout=1).status_code == 200, 10)
        assert httpx.post(base + "/api/rpc", json={"method": "controller.status"}).status_code == 401
        rc.controller.anmeldung.setze_passwort("geheim-123")
        web = httpx.Client(base_url=base, timeout=30)
        assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 200
        assert 'id="abmelden"' in web.get("/").text
        r = web.post("/api/rpc", json={"method": "controller.status"}).json()["result"]
        assert r["llm"]["provider"] == "fake" and r["scripts"][0]["name"] == "s"
        r = web.post("/api/rpc", json={"method": "llm.test", "params": {"prompt": "hi"}}).json()
        assert r["result"]["antwort"] == "Echo: hi"
        r = web.post("/api/rpc", json={"method": "gibts.nicht"})
        assert r.status_code == 404
        r = web.post("/api/rpc", json={"method": "llm.test", "params": {"rolle": "default"}}).json()
        assert r["result"]["llm"] == "default" and r["result"]["antwort"]
        r = web.post("/api/rpc", json={"method": "llm.test", "params": {"rolle": "fallback"}}).json()
        assert "noch nicht eingerichtet" in r["error"]["message"]
        r = web.post("/api/rpc", json={"method": "config.set",
                                       "params": {"llm": {"provider": "fake", "api_key": "k"}}}).json()
        assert r["result"]["llm"]["api_key_gesetzt"] is True and "api_key" not in r["result"]["llm"]
        r = web.post("/api/rpc", json={"method": "git.commit", "params": {"nachricht": "web"}}).json()
        assert r["result"]["commit"]
        from websockets.sync.client import connect
        from controller.web import oberflaeche
        import json as _json
        cookie = f"als_sitzung={web.cookies['als_sitzung']}"
        with connect(f"ws://127.0.0.1:{cfg.web.port}/api/live?stand={oberflaeche()[1]}", open_timeout=5,
                     additional_headers={"Cookie": cookie}) as ws:
            live = _json.loads(ws.recv(timeout=5))
        assert live["version"] and live["scripts"][0]["name"] == "s"
        web.close()
    finally:
        rc.close()
