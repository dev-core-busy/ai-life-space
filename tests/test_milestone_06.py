"""Meilenstein 0.6: Human-in-the-Loop (Freigaben) und Pausieren/Fortsetzen."""

import asyncio
import json
import textwrap
import threading
import time
from pathlib import Path

import pytest

from conftest import needs_bwrap
from controller.approvals import ApprovalDenied, ApprovalManager, FreigabeConfig
from controller.internet import InternetConfig, InternetProxy
from lifespace.client import Client, LifespaceError


def run(coro):
    return asyncio.run(coro)


def wait_for(pred, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if (r := pred()):
            return r
        time.sleep(0.1)
    raise TimeoutError


# --------------------------------------------------------------------------- Freigabe-Verwaltung
def test_approval_flow():
    async def go():
        am = ApprovalManager(FreigabeConfig(aktiv=True, timeout_s=5))
        assert am.required("selbstaenderung") and am.required("neue_domain")
        task = asyncio.create_task(am.request("neue_domain", "s", "Erster Aufruf", {"domain": "x.example"}))
        await asyncio.sleep(0.05)
        pending = am.pending()
        assert len(pending) == 1 and pending[0]["status"] == "offen"
        await am.decide(pending[0]["id"], True, "passt")
        assert await task == "passt" and am.pending() == []
        with pytest.raises(ValueError):
            await am.decide(pending[0]["id"], False)                 # schon entschieden
        task = asyncio.create_task(am.request("neue_domain", "s", "t", {}))
        await asyncio.sleep(0.05)
        await am.decide(am.pending()[0]["id"], False, "nein")
        with pytest.raises(ApprovalDenied, match="nein"):
            await task
        am.cfg.timeout_s = 0.1
        with pytest.raises(ApprovalDenied, match="Keine Freigabe"):
            await am.request("neue_domain", "s", "t", {})
        assert am.recent()[0]["status"] == "abgelaufen"
        am.cfg.aktiv = False
        assert not am.required("selbstaenderung")
    run(go())


def test_alte_einstellung_ohne_ablauf_wird_ignoriert(make_config, tmp_path):
    """Früher gab es zusätzlich ``selbstaenderung_ohne_ablauf`` – doppelt zur Freigabepflicht. Alte
    Konfigurationen laden weiter, beim Speichern verschwindet der Schlüssel."""
    from controller import settings
    cfg = make_config()
    cfg.config_path = tmp_path / "controller.toml"
    cfg.secrets_path = tmp_path / "secrets.toml"
    cfg.config_path.write_text("[freigabe]\naktiv = true\nselbstaenderung_ohne_ablauf = false\n")
    fg = FreigabeConfig.aus_raw({"aktiv": True, "selbstaenderung_ohne_ablauf": False})
    am = ApprovalManager(fg)
    assert am.ohne_ablauf("selbstaenderung") and not am.ohne_ablauf("neue_domain")
    *_, new_fg, _, _ = settings.save(cfg, {"freigabe": {"timeout_s": 120}})
    assert new_fg.aktiv and new_fg.timeout_s == 120
    assert "ohne_ablauf" not in cfg.config_path.read_text()
    assert "selbstaenderung_ohne_ablauf" not in settings.current(cfg)["freigabe"]


def test_new_domain_needs_approval(tmp_path):
    async def go():
        am = ApprovalManager(FreigabeConfig(aktiv=True, timeout_s=5))
        px = InternetProxy(InternetConfig(blocklisten=[], ki_bewertung=False), tmp_path, approvals=am)

        async def approve_soon(erlaubt):
            while not am.pending():
                await asyncio.sleep(0.01)
            await am.decide(am.pending()[0]["id"], erlaubt)

        asyncio.create_task(approve_soon(True))
        r = await px.check("neu.example", "s", "https://neu.example/")
        assert (r["urteil"], r["quelle"]) == ("erlaubt", "manuell")
        assert (await px.check("neu.example"))["quelle"] == "manuell"    # kein zweites Mal fragen
        asyncio.create_task(approve_soon(False))
        r = await px.check("boese.example", "s")
        assert r["urteil"] == "blockiert"
        assert px.verdict_get("boese.example")["urteil"] == "blockiert"  # Ablehnung wird gemerkt
        px.blocked = {"liste.example"}
        assert (await px.check("liste.example"))["quelle"] == "blockliste"  # Blockliste ohne Rückfrage
        assert am.pending() == []
    run(go())


# --------------------------------------------------------------------------- Selbständerung mit Freigabe
@needs_bwrap
def test_self_change_waits_for_approval(make_config, controller_factory):
    from controller.approvals import FreigabeConfig as FC

    cfg = make_config()
    cfg.freigabe = FC(aktiv=True, timeout_s=60)
    d = cfg.life_space_dir / "frager"
    d.mkdir()
    (d / "wert.txt").write_text("1")
    (d / "main.py").write_text(textwrap.dedent("""
        import json, lifespace
        a = lifespace.self.propose_change({"wert.txt": "2"}, beschreibung="erhöhen")
        b = lifespace.self.propose_change({"wert.txt": "3"}, beschreibung="noch höher")
        open("ergebnis.json", "w").write(json.dumps([a["status"], a["grund"], b["status"], b["grund"]]))
    """))
    controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "frager"})
        first = wait_for(lambda: admin.call("freigabe.offen"))[0]
        assert first["art"] == "selbstaenderung" and "+2" in first["details"]["diff"]
        assert (d / "wert.txt").read_text() == "1"                     # noch nichts übernommen
        admin.call("freigabe.entscheiden", {"id": first["id"], "erlaubt": True, "notiz": "ok"})
        second = wait_for(lambda: [f for f in admin.call("freigabe.offen") if f["id"] != first["id"]])[0]
        admin.call("freigabe.entscheiden", {"id": second["id"], "erlaubt": False, "notiz": "zu viel"})
        res = json.loads(wait_for(lambda: (d / "ergebnis.json").exists() and (d / "ergebnis.json").read_text()))
        assert res[0].startswith("angenommen") and "von Hand freigegeben (ok)" in res[1]
        assert res[2] == "abgelehnt" and "zu viel" in res[3]
        assert (d / "wert.txt").read_text() == "2"
        assert admin.call("controller.status")["freigabe_aktiv"] is True
    finally:
        admin.close()


# --------------------------------------------------------------------------- Pausieren
def proc_state(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]


@needs_bwrap
def test_pause_and_resume(make_config, controller_factory):
    cfg = make_config()
    d = cfg.life_space_dir / "zaehler"
    d.mkdir()
    (d / "main.sh").write_text("i=0; while true; do i=$((i+1)); echo $i > n.txt; sleep 0.05; done\n")
    rc = controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "zaehler"})
        wait_for(lambda: (d / "n.txt").exists() and (d / "n.txt").read_text().strip())
        admin.call("script.pause", {"name": "zaehler"})
        time.sleep(0.3)
        n1 = (d / "n.txt").read_text()
        time.sleep(0.5)
        assert (d / "n.txt").read_text() == n1                         # steht still
        run_ = rc.controller.sandbox.runs["zaehler"]
        tree = rc.controller.sandbox._descendants(run_.proc.pid)
        states = {p: (proc_state(p), Path(f"/proc/{p}/cmdline").read_bytes().replace(b"\0", b" ")[:60])
                  for p in tree if Path(f"/proc/{p}").exists()}
        # T = angehalten; Z = beendetes Kind, das die angehaltene Shell noch nicht eingesammelt hat
        assert all(st in ("T", "Z") for st, _ in states.values()), states
        assert [s for s in admin.call("script.list") if s["name"] == "zaehler"][0]["pausiert"] is True
        admin.call("script.resume", {"name": "zaehler"})
        wait_for(lambda: (d / "n.txt").read_text() != n1, 5)
        admin.call("script.stop", {"name": "zaehler"})
    finally:
        admin.close()


@needs_bwrap
def test_global_pause(make_config, controller_factory):
    cfg = make_config()
    z = cfg.life_space_dir / "zaehler"
    z.mkdir()
    (z / "main.sh").write_text("i=0; while true; do i=$((i+1)); echo $i > n.txt; sleep 0.05; done\n")
    (z / "skript.yaml").write_text("autostart: true\n")
    g = cfg.life_space_dir / "geplant"
    g.mkdir()
    (g / "main.sh").write_text("exit 0\n")
    (g / "skript.yaml").write_text("zeitplan: '30 9 * * *'\nausloeser: [tuer.*]\n")
    rc = controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    try:
        wait_for(lambda: (z / "n.txt").exists() and (z / "n.txt").read_text().strip())
        p = admin.call("system.pause", {"grund": "Test"})
        assert p["skripte"] == ["zaehler"] and admin.call("controller.status")["pause"]
        time.sleep(0.3)
        n1 = (z / "n.txt").read_text()
        time.sleep(0.5)
        assert (z / "n.txt").read_text() == n1                          # eingefroren
        with pytest.raises(LifespaceError, match="pausiert"):
            admin.call("script.start", {"name": "geplant"})
        assert admin.call("zeitplan.ausfuehren", {"zeit": "2026-12-14T09:30:00"})["gestartet"] == []
        admin.call("events.publish", {"topic": "tuer.offen"})
        time.sleep(0.5)
        assert not [s for s in admin.call("script.list") if s["name"] == "geplant"][0]["running"]
        assert rc.controller.updater.ist_pausiert()
        r = admin.call("system.fortsetzen")
        assert r["fortgesetzt"] == ["zaehler"] and admin.call("controller.status")["pause"] is None
        wait_for(lambda: (z / "n.txt").read_text() != n1, 5)            # läuft weiter
    finally:
        admin.close()


def test_pause_survives_restart(make_config, controller_factory):
    cfg = make_config()
    rc = controller_factory(cfg)
    admin = Client(str(cfg.admin_socket))
    admin.call("system.pause")
    admin.close()
    rc.close()
    controller_factory(cfg)                                             # Neustart des Controllers
    admin = Client(str(cfg.admin_socket))
    try:
        assert admin.call("controller.status")["pause"] is not None
        admin.call("system.fortsetzen")
        assert admin.call("controller.status")["pause"] is None
    finally:
        admin.close()
