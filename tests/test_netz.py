"""Interne Adressen sind für Skripte gesperrt – auch über Weiterleitungen und umgebogene Namen."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from controller import netz
from controller.internet import Blocked, InternetConfig, InternetError, InternetProxy


@pytest.mark.parametrize("ip, intern", [
    ("10.1.2.3", True), ("192.168.65.254", True), ("172.18.0.2", True), ("127.0.0.1", True), ("169.254.169.254", True),
    ("100.67.1.2", True), ("0.0.0.0", True), ("224.0.0.1", True), ("::1", True), ("fe80::1%eth0", True), ("fd00::1", True),
    ("::ffff:10.0.0.1", True), ("64:ff9b::a00:1", True), ("2002:a00:1::", True), ("198.51.100.7", True),
    ("8.8.8.8", False), ("2606:4700:4700::1111", False), ("9.9.9.9", True)])
def test_ist_intern(ip, intern):
    assert netz.ist_intern(ip, netz.netze(["9.9.9.0/24"])) is intern


def test_einstellungen_werden_geprueft(monkeypatch):
    with pytest.raises(ValueError, match="Ungültiges Netz"):
        InternetConfig(gesperrte_netze=["quatsch"])
    with pytest.raises(ValueError, match="Ungültige Ausnahme"):
        InternetConfig(interne_ausnahmen=["http://x/y"])
    monkeypatch.setenv("LIFESPACE_NETZ_GESPERRT", "9.9.9.0/24, 8.8.0.0/16")
    w = netz.Waechter(["1.1.1.0/24"], ["NAS.lan", "10.0.0.5"])
    for ip in ("9.9.9.9", "8.8.8.8", "1.1.1.1", "10.0.0.6"):
        with pytest.raises(netz.InternGesperrt):
            asyncio.run(w.adressen(ip, 80))
    assert asyncio.run(w.adressen("10.0.0.5", 80)) == ["10.0.0.5"] and "nas.lan" in w.namen


@pytest.fixture
def server():
    besuche = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            besuche.append(self.path)
            if self.path == "/weiter":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.2:{self.server.server_port}/innen")
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, besuche
    srv.shutdown()


def proxy(tmp_path, **cfg):
    return InternetProxy(InternetConfig(blocklisten=[], ki_bewertung=False, **cfg), tmp_path)


def test_interne_ziele_werden_gar_nicht_erst_verbunden(tmp_path, server):
    port, besuche = server

    async def go():
        px = proxy(tmp_path)
        px.verdict_set("localhost.localdomain", "erlaubt", "manuell", "")      # auch ein manuelles Ja hilft nicht
        px.verdict_set("127.0.0.1", "erlaubt", "manuell", "")
        for ziel in (f"http://127.0.0.1:{port}/", f"http://[::ffff:127.0.0.1]:{port}/", f"http://2130706433:{port}/",
                     f"http://0x7f.1:{port}/", f"http://localhost:{port}/"):
            with pytest.raises(InternetError):
                await px.fetch("s", ziel)
        assert px.history()[-1]["status"] == "BLOCKIERT" and px.history()[-1]["quelle"] == "intern"
        await px.aclose()
    asyncio.run(go())
    assert besuche == []


def test_neue_einstellung_gilt_sofort_auch_fuer_offene_verbindungen(tmp_path, server):
    port, besuche = server

    async def go():
        px = proxy(tmp_path, interne_ausnahmen=["127.0.0.1"])
        assert (await px.fetch("s", f"http://127.0.0.1:{port}/a"))["status"] == 200
        px.konfigurieren(InternetConfig(blocklisten=[], ki_bewertung=False))
        with pytest.raises(Blocked):
            await px.fetch("s", f"http://127.0.0.1:{port}/b")
        await px.aclose()
    asyncio.run(go())
    assert besuche == ["/a"]


def test_weiterleitung_ins_interne_netz(tmp_path, server):
    port, besuche = server

    async def go():
        px = proxy(tmp_path, interne_ausnahmen=["127.0.0.1"])
        with pytest.raises(Blocked, match="internen Netz"):
            await px.fetch("s", f"http://127.0.0.1:{port}/weiter")
        await px.aclose()
    asyncio.run(go())
    assert besuche == ["/weiter"]


def test_name_wechselt_nach_der_pruefung_auf_intern(tmp_path, server):
    """DNS-Rebinding: erste Auflösung öffentlich, beim Verbinden intern – verbunden wird nur zur geprüften Adresse."""
    port, besuche = server

    async def go():
        px = proxy(tmp_path)
        loop, antworten = asyncio.get_running_loop(), ["93.184.215.14", "127.0.0.1"]

        async def getaddrinfo(host, p, **kw):
            return [(2, 1, 6, "", (antworten.pop(0), p))]
        loop.getaddrinfo = getaddrinfo
        with pytest.raises(Blocked, match="internen Netz"):
            await px.fetch("s", f"http://wechsel.example:{port}/")
        assert antworten == []
        await px.aclose()
    asyncio.run(go())
    assert besuche == []
