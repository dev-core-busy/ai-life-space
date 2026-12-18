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
