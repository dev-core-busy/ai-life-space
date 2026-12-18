"""Meilenstein 0.4: Internet-Proxy (Blocklisten, KI-Bewertung, Abruf, Suche, Verlauf)."""

import asyncio
import json
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import needs_bwrap
from controller.internet import (Blocked, InternetConfig, InternetError, InternetProxy, html_to_text,
                                 parse_blocklist)
from lifespace.client import Client, LifespaceError

HTML = ("<html><head><title>Testseite</title><style>p{}</style></head><body><h1>Überschrift</h1>"
        "<p>Erster   Absatz</p><script>alert(1)</script><p>Zweiter&nbsp;Absatz</p></body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path
        if p == "/seite":
            self._send(200, HTML.encode())
        elif p == "/daten.json":
            self._send(200, b'{"a": 1}', "application/json")
        elif p == "/bild":
            self._send(200, bytes(range(256)), "image/png")
        elif p == "/gross":
            self._send(200, b"x" * 5000, "text/plain")
        elif p == "/weiter":
            self._send(302, b"", extra={"Location": "/seite"})
        elif p == "/zu-boese":
            self._send(302, b"", extra={"Location": "http://boese.example/falle"})
        elif p.startswith("/search"):
            self._send(200, json.dumps({"results": [{"title": "Treffer 1", "url": "https://a.example/1",
                                                     "content": "Auszug"}]}).encode(), "application/json")
        else:
            self._send(404, b"nicht da")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self._send(200, self.rfile.read(n), "application/json")


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def proxy(tmp_path, **cfg) -> InternetProxy:
    opts = dict(blocklisten=[], ki_bewertung=False, max_bytes=1000, interne_ausnahmen=["127.0.0.1"])
    opts.update(cfg)
    return InternetProxy(InternetConfig(**opts), tmp_path)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- Hilfsfunktionen
def test_parse_blocklist_formats():
    text = textwrap.dedent("""
        # Kommentar
        boese.example
        0.0.0.0 tracker.example   # Hosts-Format
        127.0.0.1 localhost
        ||werbung.example^
        ! Adblock-Kommentar
        kein_domain
    """)
    assert parse_blocklist(text) == {"boese.example", "tracker.example", "werbung.example"}


def test_html_to_text():
    title, text = html_to_text(HTML)
    assert title == "Testseite" and "alert" not in text and "p{}" not in text
    assert text.splitlines()[0] == "Überschrift" and "Erster Absatz" in text and "Zweiter Absatz" in text


# --------------------------------------------------------------------------- Prüfung
def test_check_order(tmp_path):
    px = proxy(tmp_path, ki_bewertung=True)
    px.blocked = {"boese.example"}
    calls = []

    async def judge(domain):
        calls.append(domain)
        return ("blockiert", "zwielichtig") if "dubios" in domain else ("erlaubt", "seriös")
    px.judge = judge

    async def go():
        assert (await px.check("sub.boese.example"))["quelle"] == "blockliste"   # Elterndomain gelistet
        r = await px.check("docs.python.org")
        assert (r["urteil"], r["quelle"]) == ("erlaubt", "ki")
        assert (await px.check("docs.python.org"))["quelle"] == "ki-cache"
        assert (await px.check("dubios-gewinn.example"))["urteil"] == "blockiert"
        px.verdict_set("boese.example", "erlaubt", "manuell", "Ausnahme")       # manuell schlägt Blockliste
        assert (await px.check("boese.example"))["urteil"] == "erlaubt"
        px.verdict_set("firma.example", "blockiert", "manuell", "nein")         # gilt auch für Subdomains
        assert (await px.check("www.firma.example"))["quelle"] == "manuell"
        # gleichzeitige Anfragen: nur eine Bewertung
        await asyncio.gather(*[px.check("neu.example") for _ in range(5)])
    run(go())
    assert calls.count("docs.python.org") == 1 and calls.count("neu.example") == 1


def test_judge_failure_policy(tmp_path):
    async def kaputt(domain):
        raise InternetError("LLM weg")
    for policy, expected in (("blockieren", "blockiert"), ("erlauben", "erlaubt")):
        px = proxy(tmp_path / policy, ki_bewertung=True, bei_bewertungsfehler=policy)
        px.judge = kaputt
        r = run(px.check("x.example"))
        assert (r["urteil"], r["quelle"]) == (expected, "ki-fehler")
        assert px.verdict_get("x.example") is None          # Fehler werden nicht zwischengespeichert


# --------------------------------------------------------------------------- Abruf
def test_fetch_modes_redirects_limits(tmp_path, server):
    px = proxy(tmp_path)
    px.blocked = {"boese.example"}

    async def go():
        r = await px.fetch("s1", server + "/seite")
        assert r["status"] == 200 and r["titel"] == "Testseite" and "Erster Absatz" in r["text"]
        assert "<p>" in (await px.fetch("s1", server + "/seite", mode="raw"))["text"]
        assert (await px.fetch("s1", server + "/weiter"))["final_url"].endswith("/seite")
        assert (await px.fetch("s1", server + "/bild"))["data_base64"]
        assert json.loads((await px.fetch("s1", server + "/x", method="POST", json_body={"b": 2}))["text"]) == {"b": 2}
        with pytest.raises(Blocked):                               # Weiterleitung wird erneut geprüft
            await px.fetch("s1", server + "/zu-boese")
        with pytest.raises(InternetError, match="größer"):
            await px.fetch("s1", server + "/gross")
        with pytest.raises(InternetError, match="http"):
            await px.fetch("s1", "file:///etc/passwd")
        await px.aclose()
    run(go())
    hist = px.history()
    assert {h["status"] for h in hist} >= {"ERLAUBT", "BLOCKIERT", "FEHLER"}
    assert px.history(status="BLOCKIERT")[0]["domain"] == "boese.example"


def test_search_searxng(tmp_path, server):
    px = proxy(tmp_path, suche_anbieter="searxng", suche_url=server)
    r = run(px.search("s1", "test"))
    assert r == [{"titel": "Treffer 1", "url": "https://a.example/1", "auszug": "Auszug"}]


# --------------------------------------------------------------------------- aus der Sandbox
@needs_bwrap
def test_web_from_sandbox(make_config, controller_factory, server):
    cfg = make_config()
    d = cfg.life_space_dir / "surfer"
    d.mkdir()
    (d / "main.py").write_text(textwrap.dedent(f"""
        import json, lifespace
        erg = {{"titel": lifespace.web.fetch("{server}/seite")["titel"]}}
        try:
            lifespace.web.fetch("http://boese.example/")
        except lifespace.web.BlockedError as exc:
            erg["blockiert"] = exc.data["quelle"]
        open("ergebnis.json", "w").write(json.dumps(erg))
    """))
    rc = controller_factory(cfg)
    rc.controller.internet.blocked = {"boese.example"}
    admin = Client(str(cfg.admin_socket))
    try:
        admin.call("script.start", {"name": "surfer"})
        end = time.time() + 30
        while not (d / "ergebnis.json").exists() and time.time() < end:
            time.sleep(0.1)
        assert json.loads((d / "ergebnis.json").read_text()) == {"titel": "Testseite", "blockiert": "blockliste"}
        hist = admin.call("internet.verlauf", {"skript": "surfer"})
        assert [h["status"] for h in hist][::-1] == ["ERLAUBT", "BLOCKIERT"]
        admin.call("internet.urteil_setzen", {"domain": "boese.example", "urteil": "erlaubt"})
        assert admin.call("internet.pruefen", {"url": "http://boese.example/"})["urteil"] == "erlaubt"
        with pytest.raises(LifespaceError):
            admin.call("internet.urteil_setzen", {"domain": "x.example", "urteil": "vielleicht"})
    finally:
        admin.close()


def test_abgeschaltetes_internet_sperrt_abruf_und_suche(tmp_path, server):
    px = InternetProxy(InternetConfig(aktiv=False, blocklisten=[], ki_bewertung=False, suche_url=server), tmp_path)
    for aufruf in (lambda: px.fetch("s1", server + "/seite"), lambda: px.search("s1", "test")):
        with pytest.raises(InternetError, match="abgeschaltet"):
            run(aufruf())
    ruhe = {"anzahl": 0, "laufend": [], "zuletzt": None}
    assert px.kurzstatus() == {"aktiv": False, "genutzt": False, "aktivitaet": ruhe, "gestoert": False}
    px.cfg.aktiv = True
    assert run(px.search("s1", "test")) and px.kurzstatus()["genutzt"] and px.nutzung.anzahl == 0
    assert px.kurzstatus()["aktivitaet"]["zuletzt"] == {"wer": "s1", "was": "sucht „test“", "dauer_s": 0}


def test_verbindungsfehler_in_folge_gelten_als_stoerung(tmp_path, server):
    async def go():
        px = proxy(tmp_path, max_bytes=100000)
        for i in range(3):
            assert not px.kurzstatus()["gestoert"]
            with pytest.raises(InternetError):
                await px.fetch("s1", "http://127.0.0.1:9/zu")        # dort lauscht nichts
        assert px.kurzstatus()["gestoert"] and px.nutzung.anzahl == 0
        assert px.kurzstatus()["aktivitaet"]["zuletzt"]["was"] == "liest 127.0.0.1"      # ohne Pfad
        await px.fetch("s1", server + "/seite")
        assert not px.kurzstatus()["gestoert"]
    run(go())


def test_listen_werden_nur_bei_bedarf_und_neben_dem_betrieb_geladen(tmp_path, monkeypatch):
    async def go():
        px = InternetProxy(InternetConfig(blocklisten=["http://127.0.0.1:9/liste"], ki_bewertung=False), tmp_path)
        px.dir.mkdir(parents=True, exist_ok=True)
        px._file(px.cfg.blocklisten[0]).write_text("boese.example\n")
        faeden, laden = [], px.load_lists
        monkeypatch.setattr(px, "load_lists", lambda: (faeden.append(threading.current_thread()), laden()))
        assert (await px.update_lists())["eintraege"] == 1            # noch nicht geladen
        await px.update_lists()                                         # unverändert und aktuell: nichts zu tun
        assert len(faeden) == 1 and faeden[0] is not threading.main_thread()
    run(go())


def test_search_wikipedia(tmp_path, monkeypatch):
    """Wikipedia-Such-API: Treffer mit Titel, URL und bereinigtem Auszug."""
    import httpx
    px = proxy(tmp_path, suche_anbieter="wikipedia")
    seen = {}

    def antwort(request):
        seen["ua"] = request.headers["user-agent"]
        return httpx.Response(200, json={"query": {"search": [
            {"title": "Fedora (Linux-Distribution)", "snippet": 'durch <span class="searchmatch">Bubblewrap</span> &amp; mehr'}]}})
    px._http = httpx.AsyncClient(transport=httpx.MockTransport(antwort), headers={"User-Agent": px.cfg.user_agent})
    r = run(px.search("s1", "Bubblewrap", 3))
    assert r == [{"titel": "Fedora (Linux-Distribution)", "url": "https://de.wikipedia.org/wiki/Fedora_%28Linux-Distribution%29",
                  "auszug": "durch Bubblewrap & mehr"}]
    assert "Mozilla" not in seen["ua"] and "ai-life-space" in seen["ua"]


def test_searxng_falls_back_to_wikipedia(tmp_path):
    """Eigene SearXNG-Instanz nicht erreichbar → Wikipedia-API als Ersatz, im Verlauf vermerkt."""
    import httpx
    px = proxy(tmp_path, suche_anbieter="searxng", suche_url="http://searxng.invalid:8080")

    def antwort(request):
        if "searxng" in request.url.host:
            raise httpx.ConnectError("nicht erreichbar", request=request)
        return httpx.Response(200, json={"query": {"search": [{"title": "Linux", "snippet": "Betriebssystem"}]}})
    px._http = httpx.AsyncClient(transport=httpx.MockTransport(antwort))
    assert run(px.search("s1", "Linux"))[0]["titel"] == "Linux"
    assert any("Ersatz: Wikipedia" in (h["begruendung"] or "") for h in px.history())


def _mit_antworten(px, antwort):
    import httpx
    px._http = httpx.AsyncClient(transport=httpx.MockTransport(antwort), headers={"User-Agent": px.cfg.user_agent})
    px._aussen = httpx.AsyncClient(transport=httpx.MockTransport(antwort), headers={"User-Agent": px.cfg.user_agent})

    async def oeffentlich(host, port):
        return ["93.184.215.14"]
    px.waechter.adressen = oeffentlich


def test_alle_suchmaschinen_weisen_ab(tmp_path):
    """Abgewiesen ist nicht dasselbe wie nichts gefunden: dann sucht Wikipedia, und der Verlauf nennt den Grund."""
    import httpx
    abgewiesen, wikipedia = [["eine", "CAPTCHA"]], [200]

    def antwort(request):
        if "wikipedia" in request.url.host:
            return httpx.Response(wikipedia[0], json={"query": {"search": [{"title": "Welle", "snippet": ""}]}})
        return httpx.Response(200, json={"results": [], "unresponsive_engines": abgewiesen})
    px = proxy(tmp_path)
    _mit_antworten(px, antwort)
    assert run(px.search("s1", "Wellen"))[0]["titel"] == "Welle"
    assert any("eine: CAPTCHA" in (h["begruendung"] or "") for h in px.history())
    wikipedia[0] = 403
    with pytest.raises(InternetError, match="Kontaktangabe"):
        run(px.search("s1", "Wellen"))
    abgewiesen.clear()
    assert run(px.search("s1", "Wellen")) == []               # wirklich nichts gefunden


def test_kontakt_geht_nur_an_wikipedia(tmp_path):
    import httpx
    gesehen = {}

    def antwort(request):
        gesehen[str(request.url.copy_with(query=None))] = request.headers.get_list("user-agent")
        if request.url.path == "/weiter":
            return httpx.Response(302, headers={"location": "https://andere.example/ziel"})
        return httpx.Response(200, json={"query": {"search": []}})
    px = proxy(tmp_path, suche_anbieter="wikipedia", wikipedia_kontakt="https://projekt.example/x")
    _mit_antworten(px, antwort)
    run(px.search("s1", "Wellen"))
    for url in ("https://de.wikipedia.org/weiter", "http://de.wikipedia.org/offen", "https://wikipedia.org.boese.example/a"):
        run(px.fetch("s1", url))
    mit = {u for u, ua in gesehen.items() if "projekt.example" in ua[0]}
    assert mit == {"https://de.wikipedia.org/w/api.php", "https://de.wikipedia.org/weiter"}
    assert len(gesehen) == 5 and all(len(ua) == 1 for ua in gesehen.values())
    run(px.fetch("s1", "https://de.wikipedia.org/eigene", headers={"user-agent": "eigen"}))
    assert gesehen["https://de.wikipedia.org/eigene"] == ["eigen"]


@pytest.mark.parametrize("wert", ["kein kontakt", "https://x.example/\r\nX-Boese: 1", "a@b.example) (", "ftp://x"])
def test_unbrauchbarer_kontakt(wert):
    with pytest.raises(ValueError, match="wikipedia_kontakt"):
        InternetConfig(wikipedia_kontakt=wert)
    assert InternetConfig(wikipedia_kontakt=" mail@x.example ").wikipedia_kontakt == "mail@x.example"
