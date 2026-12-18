"""Netzfilter des Containers (scripts/netz-start.py, 0.11.50): Auswertung der Einstellungen und Regelwerk."""

import asyncio
import importlib.util
import ipaddress
import json
import shutil
import subprocess

import pytest
import yaml

from controller import ROOT, netz

_spec = importlib.util.spec_from_file_location("netz_start", ROOT / "scripts" / "netz-start.py")
ns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ns)
N = ipaddress.ip_network


@pytest.mark.parametrize("text, erwartet", [
    ("LLM.example.lan:443", ("llm.example.lan", 443)), ("nas", ("nas", None)), ("10.0.0.5:8000", (N("10.0.0.5/32"), 8000)),
    ("10.1.2.3/16", (N("10.1.0.0/16"), None)), ("[fd00::1]:443", (N("fd00::1/128"), 443)), ("[fd00::/8]", (N("fd00::/8"), None)),
    ("fd00::1", (N("fd00::1/128"), None))])
def test_ziel(text, erwartet):
    assert ns.ziel(text) == erwartet


@pytest.mark.parametrize("text", ["https://x.example/v1", "x:0", "x:99999", "300.1.1.1", "a b", "-x", "x;drop", "[fd00::1]:x"])
def test_unbrauchbare_ziele(text):
    with pytest.raises(ValueError):
        ns.ziel(text)


def test_dns_server_nur_wenn_der_container_selbst_fragt():
    docker = "nameserver 127.0.0.11\n# ExtServers: [host(192.168.65.7)]\n"
    assert ns.dns_server(docker) == []
    assert [str(i) for i in ns.dns_server("nameserver 127.0.0.11\n# ExtServers: [10.0.0.1 host(127.0.0.53) fd00::53]\n")] \
        == ["10.0.0.1", "fd00::53"]
    assert [str(i) for i in ns.dns_server("nameserver 10.9.9.9\n")] == ["10.9.9.9"]


def test_regelwerk_sperrt_dasselbe_wie_der_proxy():
    gesperrt = [N(n) for n in ns.GESPERRT]
    for ip in ("10.1.2.3", "172.18.0.2", "192.168.65.254", "100.67.1.2", "169.254.169.254", "224.0.0.1", "fd00::1", "fe80::1",
               "::ffff:10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::", "8.8.8.8", "140.82.121.4", "2606:4700:4700::1111"):
        a = ipaddress.ip_address(ip)
        assert any(a.version == n.version and a in n for n in gesperrt) is netz.ist_intern(ip), ip
    text = ns.regelwerk(gesperrt, ns.dns_server("nameserver 10.9.9.9\n"))
    raus = text.split("chain raus")[1].split("chain rein")[0]
    assert raus.index("10.9.9.9") < raus.index("@zielport4") < raus.index("@gesperrt4")
    assert "policy drop" in text.split("chain rein")[1]


def test_freigaben_ohne_ueberschneidung():
    adr = [(N("10.0.0.5/32"), 443), (N("10.0.0.0/24"), 443), (N("10.0.0.5/32"), None), (N("fd00::1/128"), 80)]
    ohne = ns.ohne_doppelte(adr)
    assert (N("10.0.0.5/32"), 443) not in ohne and len(ohne) == 3
    text = ns.freigabe(ohne)
    assert "zielport4 { 10.0.0.0/24 . 443 }" in text and "ziel4 { 10.0.0.5/32 }" in text
    assert text.count("flush set") == 4 and "add element inet lifespace ziel6" not in text


@pytest.mark.skipif(shutil.which("nft", path="/usr/sbin:/usr/bin") is None, reason="nft fehlt")
def test_nft_versteht_das_regelwerk():
    text = ns.regelwerk([N(n) for n in ns.GESPERRT] + [N("198.51.100.0/24")], ns.dns_server("nameserver 10.9.9.9\nnameserver fd00::53\n"))
    text += ns.freigabe(ns.ohne_doppelte([(N("10.0.0.0/24"), 443), (N("fd00::1/128"), None)]))
    r = subprocess.run(["unshare", "-rn", "/usr/sbin/nft", "-c", "-f", "-"], input=text, text=True, capture_output=True)
    if "unshare" in r.stderr:
        pytest.skip("keine Namensräume")
    assert r.returncode == 0, r.stderr


def test_controller_behaelt_das_netzrecht_nicht():
    quelle = (ROOT / "scripts" / "netz-start.py").read_text()
    assert "--bounding-set=-net_admin" in quelle and quelle.startswith("#!/usr/bin/python3 -I")
    docker = (ROOT / "Dockerfile").read_text()
    assert "USER lifespace" in docker and 'CMD ["sudo", "-n", "/usr/local/sbin/ai-life-space-start"]' in docker
    dienst = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]["ai-life-space"]
    assert "NET_ADMIN" in dienst["cap_add"] and "LIFESPACE_NETZFILTER=${LIFESPACE_NETZFILTER:-an}" in dienst["environment"]


def test_hinweis_nur_bei_gesperrtem_ziel(tmp_path, monkeypatch):
    def hinweis(url):
        return asyncio.run(netz.filter_hinweis(url))
    monkeypatch.setattr(netz, "STATUS", tmp_path / "status.json")
    assert hinweis("http://10.0.0.5:8000/v1") == "" and netz.filter_stand() == {"filter": "aus"}
    (tmp_path / "status.json").write_text(json.dumps({"filter": "an", "adressen": [["10.0.0.5/32", 8000], ["10.2.0.0/16", 0]]}))
    for frei in ("http://10.0.0.5:8000/v1", "https://10.2.3.4/", "https://8.8.8.8/", "http://127.0.0.1:1/"):
        assert hinweis(frei) == ""
    assert "10.0.0.5:443" in hinweis("https://10.0.0.5/v1") and "LIFESPACE_NETZ_ERLAUBT" in hinweis("wss://10.0.0.6/stt")
    (tmp_path / "status.json").write_text(json.dumps({"filter": "an", "adressen": [], "aenderbar": True}))
    assert "Interne Ziele" in hinweis("https://10.0.0.5/v1")


# --- Änderungen aus der Oberfläche (0.11.52) ---------------------------------------------------------------------------
@pytest.fixture
def ablage(tmp_path, monkeypatch):
    for name, datei in (("ABLAGE", "ziele.json"), ("SOCKEL", "aendern.sock"), ("ANMELDUNG", "web-anmeldung.json")):
        monkeypatch.setattr(ns, name, str(tmp_path / datei))
    monkeypatch.setenv("LIFESPACE_NETZ_ERLAUBT", "llm.example.lan:443,10.1.0.0/16")
    ns.ablage_schreiben({"passwort": ns.passwort_eintrag("geheim-123")})
    return tmp_path


def _setzen(ziele, passwort="geheim-123"):
    return ns.bearbeiten({"aktion": "ziele", "ziele": ziele, "passwort": passwort})


def test_ziele_aus_der_oberflaeche(ablage, monkeypatch):
    assert ns.eigene_ziele(ns.ablage_lesen()) == (["llm.example.lan:443", "10.1.0.0/16"], "env")
    neu = ["10.1.0.0/16", "stt.example.lan:8000", "[fd00::1]:443"]          # Vorhandenes Netz darf bleiben
    assert _setzen([" stt.example.lan:8000 " if z.startswith("stt") else z for z in neu]) == {"ok": True, "ziele": neu}
    assert ns.eigene_ziele(ns.ablage_lesen()) == (neu, "oberflaeche")
    assert (ablage / "ziele.json").stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("LIFESPACE_NETZ_ERLAUBT", "nas.example.lan:445")      # .env später geändert: sie gilt wieder
    assert ns.eigene_ziele(ns.ablage_lesen()) == (["nas.example.lan:445"], "env")


@pytest.mark.parametrize("ziel", ["10.2.0.0/16:443", "10.2.0.0/16", "nas.example.lan", "127.0.0.1:22", "169.254.169.254:80",
                                  "https://x.example/", "0.0.0.0/0", 7])
def test_oberflaeche_gibt_keine_netze_frei(ablage, ziel):
    with pytest.raises(ValueError):
        _setzen([ziel])
    assert ns.eigene_ziele(ns.ablage_lesen())[1] == "env"


def test_ohne_passwort_keine_aenderung_und_bremse_uebersteht_neustart(ablage):
    for falsch in ("falsch-123", "", None, 5):
        with pytest.raises(PermissionError, match="falsch"):
            _setzen(["a.example:1"], falsch)
    with pytest.raises(PermissionError):                                     # auch das Passwort ersetzen geht nur mit dem alten
        ns.bearbeiten({"aktion": "passwort", "neu": "angreifer-1"})
    for _ in range(ns.FEHLER_MAX - 5):
        with pytest.raises(PermissionError):
            _setzen([], "falsch-123")
    with pytest.raises(PermissionError, match="Zu viele"):                   # der Stand liegt in der Datei, nicht im Prozess
        _setzen([])
    d = ns.ablage_lesen()
    ns.ablage_schreiben({**d, "fehler": [t - ns.FEHLER_FENSTER_S for t in d["fehler"]]})
    assert _setzen([])["ziele"] == [] and ns.ablage_lesen()["fehler"] == []
    with pytest.raises(ValueError):
        ns.bearbeiten({"aktion": "sonstwas"})


def test_passwort_kommt_einmal_aus_der_anmeldung(ablage, monkeypatch):
    from controller.anmeldung import SCRYPT, Anmeldung
    assert ns.SCRYPT == SCRYPT
    euid = []
    monkeypatch.setattr(ns.os, "seteuid", euid.append)
    monkeypatch.setattr(ns.pwd, "getpwnam", lambda n: type("P", (), {"pw_uid": 1000}))
    Anmeldung(ablage).setze_passwort("ausgetauscht-1")
    assert not ns.passwort_uebernehmen()                                     # ein ausgetauschter Hash zählt nicht
    assert _setzen([])["ok"]
    assert ns.passwort_uebernehmen(ersetzen=True) and euid == [1000, 0]      # nur auf Befehl vom Rechner aus
    assert _setzen([], "ausgetauscht-1")["ok"]
    with pytest.raises(PermissionError):
        _setzen([])
    (ablage / "ziele.json").unlink()
    assert ns.passwort_uebernehmen() and _setzen([], "ausgetauscht-1")["ok"]
    (ablage / "web-anmeldung.json").write_text('{"hash": "x", "salz": 3, "n": 2}')
    assert not ns.passwort_uebernehmen(ersetzen=True)


def _rufen(horcher, uid, anfrage, monkeypatch, tmp_path):
    """Anfrage des Controllers über den echten Socket; der Root-Prozess nimmt genau eine Verbindung an."""
    import threading
    monkeypatch.setattr(netz, "STATUS", tmp_path / "status.json")
    monkeypatch.setattr(netz, "SOCKEL", tmp_path / "aendern.sock")
    (tmp_path / "status.json").write_text(json.dumps({"filter": "an", "aenderbar": True}))
    ergebnis = []
    t = threading.Thread(target=lambda: ergebnis.append(ns.annehmen(horcher, uid)))
    t.start()
    try:
        return asyncio.run(netz.filter_aendern(anfrage)), ergebnis
    finally:
        t.join(10)


def test_controller_reicht_nur_weiter(ablage, monkeypatch):
    import os
    horcher = ns.horchen()
    try:
        anfrage = {"aktion": "ziele", "ziele": ["llm.example.lan:8443"], "passwort": "geheim-123"}
        antwort, geaendert = _rufen(horcher, os.getuid(), anfrage, monkeypatch, ablage)
        assert antwort["ziele"] == ["llm.example.lan:8443"] and geaendert == [True]
        with pytest.raises(netz.FilterFehler, match="Passwort falsch"):
            _rufen(horcher, os.getuid(), {**anfrage, "passwort": "falsch-123"}, monkeypatch, ablage)
        with pytest.raises(netz.FilterFehler, match="antwortet nicht"):      # fremder Benutzer, etwa ein Skript
            _rufen(horcher, os.getuid() + 1, anfrage, monkeypatch, ablage)
    finally:
        horcher.close()


def test_alter_container_und_abgeschalteter_filter(tmp_path, monkeypatch):
    monkeypatch.setattr(netz, "STATUS", tmp_path / "status.json")
    with pytest.raises(netz.FilterFehler, match="abgeschaltet"):
        asyncio.run(netz.filter_aendern({}))
    (tmp_path / "status.json").write_text('{"filter": "an"}')
    with pytest.raises(netz.FilterFehler, match="--build"):
        asyncio.run(netz.filter_aendern({}))


def test_bedarf_aus_der_konfiguration(make_config, tmp_path, monkeypatch):
    from controller.verbund import PartnerConfig
    monkeypatch.setattr(netz, "STATUS", tmp_path / "status.json")
    (tmp_path / "status.json").write_text(json.dumps({"filter": "an", "adressen": [["10.0.0.5/32", 8000]]}))
    cfg = make_config()
    cfg.llm.api_url, cfg.hardware.stt.anbieter, cfg.hardware.stt.url = "http://10.0.0.5:8000/v1", "fern", "wss://10.0.0.6/ws"
    cfg.verbund.partner = {"B": PartnerConfig(url="https://[fd00::1]")}
    assert asyncio.run(netz.bedarf(cfg)) == [
        {"ziel": "10.0.0.5:8000", "zweck": "LLM", "gesperrt": False},
        {"ziel": "10.0.0.6:443", "zweck": "Spracherkennung", "gesperrt": True},
        {"ziel": "[fd00::1]:443", "zweck": "Verbund: B", "gesperrt": True}]


def test_ablage_ist_fuer_den_controller_unerreichbar():
    docker = (ROOT / "Dockerfile").read_text()
    assert "install -d -m 0700 /var/lib/ai-life-space-netz" in docker
    assert 'ai-life-space-start \\"\\"' in docker                              # sudo: keine Argumente, also kein passwort-uebernehmen
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert "netzfilter:/var/lib/ai-life-space-netz" in compose["services"]["ai-life-space"]["volumes"] and "netzfilter" in compose["volumes"]
    assert "netzfilter:/var/lib/ai-life-space-netz" in (ROOT / "docker-compose.netzlaufwerk.yml").read_text()
