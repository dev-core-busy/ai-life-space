"""Persönliches verlässt den Verbund nicht (controller/privat.py, Sperre im Internet-Proxy)."""

import asyncio
import base64

import pytest

from controller.internet import Blocked, InternetConfig, InternetProxy
from controller.privat import Privatschutz, prueffaelle, selbstpruefung

NOTIZEN = ["spielt seit zwölf Jahren Cello im Stadtorchester Rosenheim", "Geburtstag am 3. Mai 1975", "wohnt in der Lindenstraße 14",
           "Kundennummer 48 22 19 07"]
GEHEIM = "geheimer-schluessel-9"


@pytest.fixture
def schutz():
    return Privatschutz(lambda: [("Maria Sönnichsen", NOTIZEN), ("mensch", ["mag kurze Antworten"]), ("Unbekannt 2", []), ("", [])],
                        lambda: [GEHEIM])


def test_alle_prueffaelle_gesperrt(schutz):
    faelle = prueffaelle("Maria Sönnichsen", NOTIZEN[0], GEHEIM)
    assert len(faelle) >= 20
    for was, v in faelle:
        assert schutz.pruefen(v["suche"]) if "suche" in v else schutz.pruefen_abruf(**v), was
    ergebnis = selbstpruefung(schutz, "Maria Sönnichsen", NOTIZEN[0])
    assert len(ergebnis) >= 20 and all(e["gesperrt"] for e in ergebnis)
    assert all(e["gesperrt"] for e in selbstpruefung(Privatschutz(lambda: [])))       # auch wenn noch niemand bekannt ist


@pytest.mark.parametrize("text", [
    "Sönnichsen Rosenheim", "soennichsen", "SONNICHSEN", "maria%20s%C3%B6nnichsen", "&#77;aria", "mariasönnichsen", "Marias Hobby",
    "wann: 3.5.1975 oder 3. Mai 1975", "Lindenstraße 14 Grundriss", "48221907 48 22 19 07",
    base64.b64encode("wohnt in der Lindenstraße 14".encode()).decode(), "Orchester Rosenheim Cello zwölf Jahre Stadtorchester"])
def test_verschleierte_angaben(schutz, text):
    assert schutz.pruefen(text), text


@pytest.mark.parametrize("text", [
    "Wetter Rosenheim morgen", "Cello lernen für Anfänger", "Marianne Faithfull Diskografie", "Mariazell Wallfahrt", "python 3.13 asyncio timeout",
    "Pariser Platz 1 Berlin Geschichte", "2026-12-20 Nachrichten", "Primzahlen 2 3 5 7 11 13 17 19", "unbekannt 2 Film", "ISBN 978-3-16-148410-0",
    "Go Regeln 19x19 Komi 6.5", "wer ist gast im Besucherzentrum", "Mensch ärgere dich nicht Regeln", "Schubert Quintett C-Dur D 956"])
def test_alltaegliches_bleibt_frei(schutz, text):
    assert schutz.pruefen(text) is None, text


def test_adressen_aus_dem_internet_sind_frei(schutz):
    url = "https://de.wikipedia.org/wiki/Maria_Callas"
    assert schutz.pruefen_abruf(url)
    schutz.merken([url])
    assert schutz.pruefen_abruf(url) is None
    assert schutz.pruefen_abruf(url + "#Maria") and schutz.pruefen_abruf(url + "?von=Maria")        # selbst angehängt
    assert schutz.pruefen_abruf(url, headers={"X-Von": "Maria"})
    schutz.seite_gelesen("https://musik.example/liste?x=1", '<a href="/maria-callas">…</a> {"url":"https:\\/\\/b.example\\/maria.jpg"}')
    assert schutz.pruefen_abruf("https://musik.example/maria-callas") is None
    assert schutz.pruefen_abruf("https://b.example/maria.jpg") is None
    # Eine Seite, die nur zurückgibt, was in der Anfrage stand, macht es nicht öffentlich
    schutz.seite_gelesen("https://echo.example/?q=lindenweg", '<a href="/?d=lindenweg-maria">')
    assert schutz.pruefen_abruf("https://echo.example/?d=lindenweg-maria")
    for u in ("https://example.org/artikel/0123-456789", "https://unpkg.example/@scope/paket@1.2.3/x.js", "https://example.org/?id=1718000000"):
        assert schutz.pruefen_abruf(u) is None, u


def test_neue_menschen_gelten_sofort():
    leute, stand = [], [0]
    s = Privatschutz(lambda: leute, stand=lambda: stand[0])
    assert s.pruefen("Katharina") is None
    leute.append(("Katharina", []))
    stand[0] = 1
    assert "Katharina" in s.pruefen("rezept für katharina")


def test_proxy_sperrt_vor_jedem_abruf(tmp_path, schutz):
    p = InternetProxy(InternetConfig(blocklisten=[], ki_bewertung=False), tmp_path)
    p.privat = schutz

    def kein_netz(*_):
        raise AssertionError("ging hinaus")
    p.client = p.aussen = p.check = kein_netz

    async def alles():
        for f in (p.search("geist", "Maria Sönnichsen Telefon"), p.fetch("geist", "https://beispiel.example/?n=Maria"),
                  p.fetch("geist", "https://beispiel.example/", method="POST", json_body={"a": ["Maria"]})):
            with pytest.raises(Blocked, match="verlässt den Verbund nie"):
                await f
    asyncio.run(alles())
    assert p.persoenlich_gesperrt(0) == 3
    assert {z["status"] for z in p.history()} == {"BLOCKIERT"}
    p.close()
