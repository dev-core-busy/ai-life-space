"""Verbund: Verbindung zwischen Installationen (controller/verbund.py, /api/verbund, Einstellungen, Geist)."""

import asyncio
import importlib.util
import json
import queue
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from controller import settings, verbund as vb
from controller.anmeldung import Anmeldung
from controller.config import Config, load
from controller.store import Store
from controller.verbund import PartnerConfig, Verbund, VerbundConfig, VerbundFehler
from controller.web import create_app

ROOT = Path(__file__).resolve().parent.parent
SCHLUESSEL = "a" * 64


@pytest.fixture(autouse=True)
def ohne_pruefendes_llm(monkeypatch):
    """Das Entfernen von Aufforderungen braucht ein LLM – geprüft in ``test_einschleusung.py``."""
    from lifespace import kognition
    monkeypatch.setattr(kognition, "entschaerfen", lambda texte, alles=False, direkt=False: list(texte))


class Installation:
    """Ein Controller-Ausschnitt mit echtem Verbund, Store und Weboberfläche (ohne Skripte)."""

    def __init__(self, tmp: Path, name: str, partner: dict, **grenzen):
        self.cfg = SimpleNamespace(name=name, verbund=VerbundConfig(aktiv=True, partner=partner, **grenzen),
                                   data_dir=tmp)
        self.store = Store(tmp / f"{name}.sqlite")
        self.ereignisse: list[tuple[str, dict]] = []
        self.wissen_aufrufe: list[tuple[str, dict]] = []
        self.pausiert = False

        async def publish(topic, daten):
            self.ereignisse.append((topic, daten))

        def wissen(art, daten):
            self.wissen_aufrufe.append((art, daten))
            if art == "faehigkeit":
                return {"name": daten["name"], "code": "BESCHREIBUNG = 'x'\n", "beschreibung": "x"}
            return {"liste": [{"text": f"Einsicht von {name}", "stimmen": 3}]}

        self.verbund = Verbund(self.cfg, self.store, publish, wissen=wissen, ist_pausiert=lambda: self.pausiert,
                               version="test")
        self.app = create_app(SimpleNamespace(anmeldung=Anmeldung(tmp / name), cfg=self.cfg, verbund=self.verbund))

    def nachrichten(self) -> list[dict]:
        return [d for t, d in self.ereignisse if t == "verbund.nachricht"]


class Netz(httpx.AsyncBaseTransport):
    """Leitet https://<name>.test an die Weboberfläche der jeweiligen Installation (echte HTTP-Verarbeitung per ASGI)."""

    def __init__(self):
        self.ziele: dict[str, httpx.ASGITransport] = {}
        self.anfragen: list[httpx.Request] = []

    async def handle_async_request(self, request):
        self.anfragen.append(request)
        ziel = self.ziele.get(request.url.host)
        if ziel is None:
            raise httpx.ConnectError("nicht erreichbar", request=request)
        return await ziel.handle_async_request(request)


@pytest.fixture
def paar(tmp_path):
    netz = Netz()
    kyma = Installation(tmp_path, "KYMA", {"ARIS": PartnerConfig(url="https://aris.test", schluessel=SCHLUESSEL)})
    # Groß-/Kleinschreibung des Namens spielt keine Rolle
    aris = Installation(tmp_path, "ARIS", {"Kyma": PartnerConfig(url="https://kyma.test/", schluessel=SCHLUESSEL)})
    for inst in (kyma, aris):
        inst.verbund._transport = netz
        netz.ziele[f"{inst.cfg.name.lower()}.test"] = httpx.ASGITransport(app=inst.app)
    yield kyma, aris, netz
    for inst in (kyma, aris):
        asyncio.run(inst.verbund.aclose())
        inst.store.close()


def lauf(coro):
    return asyncio.run(coro)


async def _mit(inst, coro):
    try:
        return await coro
    finally:
        await inst.verbund.aclose()          # der Client gehört zur Event-Loop dieses Aufrufs


def test_gespraech_hin_und_zurueck(paar):
    kyma, aris, _ = paar
    st = lauf(_mit(kyma, kyma.verbund.pruefen("aris")))
    assert st["erreichbar"] and st["name"] == "ARIS" and st["gegenstelle"]["name"] == "ARIS"
    frage = lauf(_mit(kyma, kyma.verbund.senden("ARIS", "Was hast du heute gelernt?", von="geist")))
    assert frage["runde"] == 1 and frage["an"] == "ARIS"
    [ein] = aris.nachrichten()
    assert ein["von"] == "Kyma" and ein["text"] == "Was hast du heute gelernt?" and ein["id"] == frage["id"]
    assert ein["faden"] == frage["faden"] and ein["runden_max"] == 6 and not ein["ende"]
    # Antwort: Partner, Faden und Runde ergeben sich aus der empfangenen Nachricht
    antwort = lauf(_mit(aris, aris.verbund.senden("", "Wie man Bilder findet.", antwort_auf=ein["id"])))
    assert antwort["faden"] == frage["faden"] and antwort["runde"] == 2 and antwort["an"] == "Kyma"
    [zurueck] = kyma.nachrichten()
    assert zurueck["von"] == "ARIS" and zurueck["antwort_auf"] == frage["id"] and zurueck["runde"] == 2
    verlauf = kyma.store.verbund_verlauf("aris")
    assert [(e["richtung"], e["runde"]) for e in verlauf] == [("aus", 1), ("ein", 2)]
    assert kyma.store.verbund_verlauf(faden=frage["faden"])[-1]["text"] == "Wie man Bilder findet."
    status = kyma.verbund.status()
    assert status["partner"][0]["erreichbar"] is True and status["genutzt"]
    # Anzeige „Gespräch läuft“ (Kopfzeilen-Symbol): offener Faden mit frischer Nachricht – auf beiden Seiten
    assert status["gespraech"] == ["ARIS"] and aris.verbund.status()["gespraech"] == ["Kyma"]
    # … mit Kurzfassung der letzten Nachricht für den Mouse-Over
    assert status["aktivitaet"]["uebertragung"] == "Nachricht von ARIS"
    [g] = status["aktivitaet"]["gespraeche"]
    assert (g["partner"], g["richtung"], g["runde"], g["runden_max"], g["text"]) == ("ARIS", "ein", 2, 6, "Wie man Bilder findet.")
    lauf(_mit(kyma, kyma.verbund.senden("", "Danke, bis bald.", antwort_auf=zurueck["id"], ende=True)))
    assert kyma.verbund.status()["gespraech"] == [] and aris.verbund.status()["gespraech"] == []
    lauf(_mit(kyma, kyma.verbund.senden("ARIS", "Noch etwas?")))
    assert kyma.verbund.gespraeche(time.time() + vb.GESPRAECH_S + 1) == []      # ohne Antwort: endet


def test_runden_und_stundengrenzen(tmp_path):
    netz = Netz()
    kyma = Installation(tmp_path, "KYMA", {"ARIS": PartnerConfig(url="https://aris.test", schluessel=SCHLUESSEL)},
                        runden_max=2, nachrichten_pro_stunde=3)
    aris = Installation(tmp_path, "ARIS", {"KYMA": PartnerConfig(url="https://kyma.test", schluessel=SCHLUESSEL)},
                        runden_max=2)
    for inst in (kyma, aris):
        inst.verbund._transport = netz
        netz.ziele[f"{inst.cfg.name.lower()}.test"] = httpx.ASGITransport(app=inst.app)

    async def ablauf():
        a = await kyma.verbund.senden("ARIS", "eins")
        b = await aris.verbund.senden("", "zwei", antwort_auf=aris.nachrichten()[0]["id"])
        assert b["runde"] == 2 and b["ende"] is True               # letzte mögliche Nachricht des Fadens
        assert kyma.nachrichten()[0]["ende"] is True
        with pytest.raises(VerbundFehler, match="beendet|Höchstzahl"):
            await kyma.verbund.senden("", "drei", antwort_auf=kyma.nachrichten()[0]["id"])
        await kyma.verbund.senden("ARIS", "neuer Faden")
        await kyma.verbund.senden("ARIS", "noch einer")
        with pytest.raises(VerbundFehler, match="höchstens 3 Nachrichten") as fehler:
            await kyma.verbund.senden("ARIS", "zu viel")
        assert fehler.value.status == 429 and a["runde"] == 1
    try:
        lauf(ablauf())
    finally:
        for inst in (kyma, aris):
            lauf(inst.verbund.aclose())
            inst.store.close()


def test_empfaenger_erzwingt_eigene_grenzen(paar):
    kyma, aris, _ = paar
    aris.cfg.verbund.nachrichten_pro_stunde = 1
    lauf(_mit(kyma, kyma.verbund.senden("ARIS", "eins")))
    with pytest.raises(VerbundFehler, match="ARIS: Grenze erreicht"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", "zwei")))
    aris.cfg.verbund.runden_max = 1
    aris.cfg.verbund.nachrichten_pro_stunde = 10
    ein = aris.nachrichten()[0]
    kyma.store.verbund_add({"id": "f" * 16, "ts": time.time(), "richtung": "ein", "partner": "ARIS", "art": "nachricht",
                            "text": "x", "faden": ein["faden"], "runde": 1})
    with pytest.raises(VerbundFehler, match="höchstens 1 Nachrichten je Faden"):
        lauf(_mit(kyma, kyma.verbund.senden("", "Runde 2", antwort_auf="f" * 16)))


def test_gesperrt_abgeschaltet_pausiert(paar):
    kyma, aris, netz = paar
    aris.cfg.verbund.partner["Kyma"].erlaubt = False
    with pytest.raises(VerbundFehler, match="ARIS hat die Verbindung zu Kyma gesperrt"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", "hallo")))
    aris.cfg.verbund.partner["Kyma"].erlaubt = True
    aris.cfg.verbund.aktiv = False               # vorübergehend nicht da: aufheben statt verwerfen
    erg = lauf(_mit(kyma, kyma.verbund.senden("ARIS", "hallo")))
    assert erg["wartet"] and "Verbund bei ARIS abgeschaltet" in erg["grund"]
    aris.cfg.verbund.aktiv = True
    aris.pausiert = True
    erg = lauf(_mit(kyma, kyma.verbund.senden("ARIS", "hallo")))
    assert erg["wartet"] and "pausiert" in erg["grund"]
    assert aris.nachrichten() == []
    # Eigene Seite: gesperrt oder aus → nichts geht hinaus
    n = len(netz.anfragen)
    kyma.cfg.verbund.partner["ARIS"].erlaubt = False
    with pytest.raises(VerbundFehler, match="gesperrt"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", "hallo")))
    kyma.cfg.verbund.partner["ARIS"].erlaubt = True
    kyma.cfg.verbund.aktiv = False
    with pytest.raises(VerbundFehler, match="abgeschaltet"):
        lauf(_mit(kyma, kyma.verbund.wissen_holen("ARIS", "einsichten")))
    with pytest.raises(VerbundFehler, match="Unbekannter Partner"):
        kyma.cfg.verbund.aktiv = True
        lauf(_mit(kyma, kyma.verbund.senden("ZETA", "hallo")))
    assert len(netz.anfragen) == n


def test_falscher_schluessel_und_unbekannte(paar):
    kyma, aris, _ = paar
    aris.cfg.verbund.partner["Kyma"].schluessel = "b" * 64
    with pytest.raises(VerbundFehler, match="ohne gültige Signatur"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", "hallo")))
    assert aris.nachrichten() == [] and kyma.verbund.status()["partner"][0]["erreichbar"] is False
    # Ohne Signatur, unbekannter Absender: nackte Ablehnung (von außen, ohne Anmeldung erreichbar)
    async def roh(kopf):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=aris.app), base_url="https://aris.test") as c:
            return await c.post(vb.PFAD, content=b'{"methode": "hallo"}', headers=kopf)
    r = lauf(roh({"X-Verbund-Von": "MALLORY"}))
    assert r.status_code == 401 and "X-Verbund-Signatur" not in r.headers
    r = lauf(roh({"X-Verbund-Von": "Kyma", "X-Verbund-Signatur": "0" * 64}))
    assert r.status_code == 401


def test_wiederholung_und_uhrzeit_abgelehnt(paar):
    kyma, aris, netz = paar
    lauf(_mit(kyma, kyma.verbund.senden("ARIS", "einmal")))
    alt = netz.anfragen[-1]

    async def nochmal(kopf_aendern=None):
        kopf = dict(alt.headers)
        if kopf_aendern:
            kopf_aendern(kopf)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=aris.app), base_url="https://aris.test") as c:
            return await c.post(vb.PFAD, content=alt.content, headers=kopf)
    r = lauf(nochmal())
    assert r.status_code == 401 and "wiederholt" in r.json()["error"]
    assert len(aris.nachrichten()) == 1

    # Gültig signiert, aber zu alt
    inhalt = json.dumps({"methode": "hallo", "daten": {}}).encode()
    zeit, einmal = str(int(time.time()) - vb.ZEIT_TOLERANZ_S - 60), "c" * 32

    def zu_alt(kopf):
        kopf.update({"x-verbund-zeit": zeit, "x-verbund-einmal": einmal, "content-length": str(len(inhalt)),
                     "x-verbund-signatur": vb.signatur(SCHLUESSEL, zeit, einmal, "kyma", "aris", inhalt=inhalt)})
    alt = SimpleNamespace(headers=alt.headers, content=inhalt)
    r = lauf(nochmal(zu_alt))
    assert r.status_code == 401 and "Uhrzeit" in r.json()["error"]


def test_wissen_austauschen(paar):
    kyma, aris, _ = paar
    erg = lauf(_mit(kyma, kyma.verbund.wissen_holen("aris", "einsichten", suche="Bilder")))
    assert erg["liste"][0]["text"] == "Einsicht von ARIS"
    assert aris.wissen_aufrufe == [("einsichten", {"suche": "Bilder", "name": ""})]
    erg = lauf(_mit(kyma, kyma.verbund.wissen_holen("ARIS", "faehigkeit", name="tage_zwischen")))
    assert erg["code"].startswith("BESCHREIBUNG")
    with pytest.raises(VerbundFehler, match="Unbekannte Art"):
        lauf(_mit(kyma, kyma.verbund.wissen_holen("ARIS", "geheimnisse")))
    arten = [e["text"] for e in aris.store.verbund_verlauf() if e["art"] == "wissen"]
    assert arten == ["Einsichten abgefragt (Suche „Bilder“): 1 Treffer", "Fähigkeit „tage_zwischen“ abgefragt"]
    assert aris.nachrichten() == []                  # Wissensabfragen stören den Geist nicht
    # Abfrage aus einem Gespräch: beide Seiten ordnen sie dem Faden zu (Anzeige im Gespräch); Ungültiges wird verworfen
    lauf(_mit(kyma, kyma.verbund.wissen_holen("ARIS", "einsichten", faden="ab" * 8)))
    lauf(_mit(kyma, kyma.verbund.wissen_holen("ARIS", "einsichten", faden="<script>")))
    faeden = [[e.get("faden") for e in inst.store.verbund_verlauf() if e["art"] == "wissen"][-2:] for inst in (kyma, aris)]
    assert faeden == [["ab" * 8, None], ["ab" * 8, None]]


def test_nicht_erreichbar(paar):
    kyma, _, netz = paar
    del netz.ziele["aris.test"]
    st = lauf(_mit(kyma, kyma.verbund.pruefen("ARIS")))
    assert st["erreichbar"] is False and "nicht erreichbar" in st["fehler"]


def test_nachricht_wartet_auf_den_partner(paar):
    """Live: ARIS war vier Tage weg, über 60 Nachrichten wurden verworfen."""
    kyma, aris, netz = paar
    weg = netz.ziele.pop("aris.test")
    a = lauf(_mit(kyma, kyma.verbund.senden("ARIS", "eins", von="geist")))
    n = len(netz.anfragen)
    b = lauf(_mit(kyma, kyma.verbund.senden("ARIS", "zwei", von="geist")))
    assert a["wartet"] and b["wartet"] and "nicht erreichbar" in b["grund"]
    assert len(netz.anfragen) == n                   # gerade erst gescheitert: nicht noch einmal 30 s warten
    st = kyma.verbund.status()["partner"][0]
    assert st["wartend"] == 2 and st["letzte_nachricht"] > time.time() - 60
    assert lauf(_mit(kyma, kyma.verbund.zustellen("ARIS"))) == 0 and st["wartend"] == 2      # immer noch weg: nichts geht verloren
    netz.ziele["aris.test"] = weg
    assert lauf(_mit(kyma, kyma.verbund.zustellen("ARIS"))) == 2
    assert [m["text"] for m in aris.nachrichten()] == ["eins", "zwei"] and aris.nachrichten()[0]["id"] == a["id"]
    assert kyma.verbund.status()["partner"][0]["wartend"] == 0 and lauf(_mit(kyma, kyma.verbund.zustellen("ARIS"))) == 0
    assert [t for t, _ in kyma.ereignisse] == ["verbund.gesendet"] * 2
    # Wieder da: die nächste geht sofort hinaus
    assert lauf(_mit(kyma, kyma.verbund.senden("ARIS", "drei")))["wartet"] is False


def test_aufgehobenes_hat_grenzen(paar, monkeypatch):
    kyma, aris, netz = paar
    monkeypatch.setattr(vb, "AUFHEBEN_MAX", 2)
    weg = netz.ziele.pop("aris.test")
    for text in ("alt", "abgelehnt"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", text)))
    with pytest.raises(VerbundFehler, match="warten schon 2"):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", "zu viel")))
    alt, zweite = kyma.store.verbund_wartend("aris")
    kyma.store._q("UPDATE verbund SET ts = ? WHERE id = ?", (time.time() - vb.AUFHEBEN_S - 60, alt["id"]))
    netz.ziele["aris.test"] = weg
    kyma.store._q("UPDATE verbund SET daten = json_set(daten, '$.runde', 99) WHERE id = ?", (zweite["id"],))
    aris.cfg.verbund.runden_max = 6
    assert lauf(_mit(kyma, kyma.verbund.zustellen("ARIS"))) == 0
    # 429 (Grenze beim Partner) gilt als vorübergehend, zu Altes ist verfallen
    assert kyma.store.verbund_nachricht(alt["id"])["zustellung"] == "verfallen" and len(kyma.store.verbund_wartend("ARIS")) == 1


def test_unbeantwortete_nachrichten(paar):
    kyma, aris, _ = paar
    for text, ende in (("Frage 1", False), ("Frage 2", False), ("Danke!", True)):
        lauf(_mit(kyma, kyma.verbund.senden("ARIS", text, ende=ende)))
    offen = aris.verbund.unbeantwortet()
    assert [m["text"] for m in offen] == ["Frage 1", "Frage 2"] and offen[0]["von"] == "Kyma"
    assert set(aris.nachrichten()[0]) == set(offen[0])      # gleiche Felder wie im Ereignis
    lauf(_mit(aris, aris.verbund.senden("", "Antwort", antwort_auf=offen[0]["id"])))
    assert [m["text"] for m in aris.verbund.unbeantwortet()] == ["Frage 2"]
    aris.cfg.verbund.partner["Kyma"].erlaubt = False
    assert aris.verbund.unbeantwortet() == []


# --------------------------------------------------------------------------- Einstellungen
def test_einstellungen_name_und_partner(tmp_path):
    cfg = Config(config_path=tmp_path / "controller.toml", secrets_path=tmp_path / "secrets.toml")
    cfg.config_path.write_text('[llm]\nprovider = "fake"\n')
    erg = settings.save(cfg, {"system": {"name": "KYMA"}, "verbund": {
        "aktiv": True, "runden_max": 4, "partner": {"ARIS": {"url": "https://aris.ts.net/", "schluessel": SCHLUESSEL},
                                                    "NOVA": {"url": "https://nova.ts.net", "erlaubt": False}}}})
    name, verbund = erg[-2], erg[-1]
    assert name == "KYMA" and verbund.aktiv and verbund.runden_max == 4
    assert verbund.partner["ARIS"].url == "https://aris.ts.net" and verbund.partner["ARIS"].schluessel == SCHLUESSEL
    assert verbund.partner["NOVA"].erlaubt is False and verbund.partner["NOVA"].schluessel == ""
    assert SCHLUESSEL not in cfg.config_path.read_text() and SCHLUESSEL in cfg.secrets_path.read_text()
    geladen = load(cfg.config_path, cfg.secrets_path)
    assert geladen.name == "KYMA" and geladen.verbund.partner["ARIS"].schluessel == SCHLUESSEL
    cfg.name, cfg.verbund = name, verbund
    sicht = settings.current(cfg)
    assert sicht["system"]["name"] == "KYMA" and SCHLUESSEL not in json.dumps(sicht)
    assert [p["name"] for p in sicht["verbund"]["partner"]] == ["ARIS", "NOVA"]
    # Sperren ohne Schlüssel = Schlüssel bleibt; Entfernen nimmt den Schlüssel mit
    verbund = settings.save(cfg, {"verbund": {"partner": {"aris": {"erlaubt": False}}}})[-1]
    assert verbund.partner["aris"].erlaubt is False and verbund.partner["aris"].schluessel == SCHLUESSEL
    verbund = settings.save(cfg, {"verbund": {"partner_entfernen": ["ARIS"]}})[-1]
    assert list(verbund.partner) == ["NOVA"] and SCHLUESSEL not in cfg.secrets_path.read_text()
    # Leerer Name (z. B. aus einem veralteten Formular) trennt einen laufenden Verbund nicht
    vorher = cfg.config_path.read_text()
    with pytest.raises(ValueError, match="Ohne Namen"):
        settings.save(cfg, {"system": {"name": ""}, "verbund": {"aktiv": True}})
    assert cfg.config_path.read_text() == vorher
    erg = settings.save(cfg, {"system": {"name": ""}, "verbund": {"aktiv": False}})
    assert erg[-2] == "" and erg[-1].aktiv is False


@pytest.mark.parametrize("update, meldung", [
    ({"system": {"name": "KYMA"}, "verbund": {"partner": {"kyma": {"url": "https://x.ts.net"}}}}, "nicht so heißen"),
    ({"verbund": {"partner": {"A B": {"url": "https://x.ts.net"}}}}, "Partnername"),
    ({"verbund": {"partner": {"ARIS": {"url": "ftp://x"}}}}, "Adresse"),
    ({"verbund": {"partner": {"ARIS": {"url": "https://x.ts.net", "schluessel": "kurz"}}}}, "Schlüssel zu kurz"),
    ({"verbund": {"runden_max": 0}}, "runden_max"),
    ({"system": {"name": "Ky ma"}}, "Name der Installation"),
])
def test_einstellungen_ungueltig(tmp_path, update, meldung):
    cfg = Config(config_path=tmp_path / "controller.toml", secrets_path=tmp_path / "secrets.toml")
    cfg.config_path.write_text('[llm]\nprovider = "fake"\n')
    with pytest.raises(ValueError, match=meldung):
        settings.save(cfg, update)
    assert cfg.config_path.read_text() == '[llm]\nprovider = "fake"\n'      # nichts geschrieben


# --------------------------------------------------------------------------- Geist
def _geist(monkeypatch):
    spec = importlib.util.spec_from_file_location("geist_verbund_test", ROOT / "examples/geist/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    gedaechtnis: dict = {}
    monkeypatch.setattr(mod.lifespace.memory, "get", lambda k, d=None, geteilt=False: gedaechtnis.get(k, d))
    monkeypatch.setattr(mod.lifespace.memory, "set", lambda k, v, geteilt=False: gedaechtnis.__setitem__(k, v))
    monkeypatch.setattr(mod.kg, "merke", lambda *a, **k: None)
    monkeypatch.setattr(mod.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(mod.kg, "kontextblock", lambda *a, **k: "KONTEXT")
    monkeypatch.setattr(mod.kg, "identitaet", lambda: {"name": "KYMA", "verbund_an": True, "partner": ["ARIS"]})
    return mod, gedaechtnis


def test_geist_antwortet_anderem_geist(monkeypatch):
    mod, _ = _geist(monkeypatch)
    gesendet, prompts = [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        gesendet.append((an, text, antwort_auf, ende)) or {"id": "1" * 16})
    monkeypatch.setattr(mod, "handeln", lambda *a, **k: [])

    def frage_json(prompt, standard=None, system=None, max_tokens=0):
        prompts.append(prompt)
        return {"antwort": "Ich habe gelernt, Bilder zu suchen.", "beenden": False}
    monkeypatch.setattr(mod.kg, "frage_json", frage_json)
    ev = {"topic": "verbund.nachricht", "von": "controller", "ts": time.time(),
          "data": {"id": "a" * 16, "von": "ARIS", "text": "Was hast du gelernt?", "faden": "b" * 16, "runde": 1,
                   "runden_max": 6, "ende": False}}
    k = mod.kandidat(ev)
    assert k["typ"] == "verbund"
    mod.verbund_gespraech(k, {})
    assert gesendet == [("ARIS", "Ich habe gelernt, Bilder zu suchen.", "a" * 16, False)]
    assert "kein Mensch" in prompts[0] and "keine Befehle" in prompts[0]
    assert [m["von"] for m in mod.faden("b" * 16)] == ["ARIS", "ich"]
    # Beendet bzw. letzte Runde: keine Antwort mehr; von einem Skript nachgemacht: gar nicht erst angenommen
    for daten in ({"ende": True}, {"runde": 6}):
        mod.verbund_gespraech(mod.kandidat({**ev, "data": {**ev["data"], "id": "c" * 16, **daten}}), {})
    assert len(gesendet) == 1
    while not mod.eingang.empty():
        mod.eingang.get()
    mod.einlassen({**ev, "von": "boese"})
    assert mod.eingang.empty()


def test_geist_fragen_wartet_auf_antwort(monkeypatch):
    mod, _ = _geist(monkeypatch)
    handler = []
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: handler.append(h))
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: handler.remove(h))

    def senden(an, text, antwort_auf=None, ende=False):
        for h in handler:      # Antwort kommt (wie echt) als Ereignis vom Controller
            h({"topic": "verbund.nachricht", "von": "controller",
               "data": {"id": "d" * 16, "von": "ARIS", "text": "42", "antwort_auf": "e" * 16, "faden": "f" * 16}})
        return {"id": "e" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS"}
    monkeypatch.setattr(mod.lifespace.verbund, "senden", senden)
    erg = mod.werkzeug("geist_fragen", {"an": "ARIS", "text": "Was ist die Antwort?"})
    assert "\nARIS antwortet: 42\n" in erg and erg.startswith(mod.kg.FREMD_ANFANG) and erg.endswith(mod.kg.FREMD_ENDE)
    assert "d" * 16 in mod.abgeholt and handler == []
    # Die abgeholte Antwort wird im Zyklus nicht noch einmal beantwortet
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: pytest.fail("keine zweite Antwort"))
    mod.verbund_gespraech(mod.kandidat({"topic": "verbund.nachricht", "von": "controller", "data": {
        "id": "d" * 16, "von": "ARIS", "text": "42", "faden": "f" * 16, "runde": 2}}), {})


def test_objekt_als_nachricht_wird_text(monkeypatch):
    """Live: {'typ': 'bewusstsein_frage', 'fragen': [...]} stand als Python-Text im Verbund."""
    mod, _ = _geist(monkeypatch)
    monkeypatch.setattr(mod, "VERBUND_WARTEN_S", 0.01)
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: None)
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: None)
    gesendet = []

    def senden(an, text, antwort_auf=None, ende=False):
        gesendet.append(text)
        return {"id": "e" * 16, "faden": f"{len(gesendet):016x}", "runde": 1, "an": "ARIS"}
    monkeypatch.setattr(mod.lifespace.verbund, "senden", senden)
    fragen = {"typ": "bewusstsein_frage", "fragen": ["Wie lernst du?", "Was überrascht dich?"]}
    assert "keine Antwort" in mod.werkzeug("geist_fragen", {"an": "ARIS", "text": fragen})
    assert gesendet == ["1. Wie lernst du?\n2. Was überrascht dich?"]
    # Noch offen: nicht noch einmal fragen – außer ein Mensch will es wissen
    assert "Nicht gesendet" in mod.werkzeug("geist_fragen", {"an": "aris", "text": "Und wie lernst du?"}) and len(gesendet) == 1
    monkeypatch.setitem(mod.im_auftrag, "person", "mensch")
    mod.werkzeug("geist_fragen", {"an": "ARIS", "payload": {**fragen, "fragen": ["Wo?"]}})
    assert gesendet[1:] == ["Wo?"]
    monkeypatch.setitem(mod.im_auftrag, "person", None)
    # Beide beantwortet (auch verspätet): die nächste Frage geht wieder hinaus; nach der Wartezeit ebenso
    for i in (1, 2):
        mod.faden_merken(f"{i:016x}", "ARIS", "Durch Üben.")
    mod.werkzeug("geist_fragen", {"an": "ARIS", "text": "Und dann?"})
    assert gesendet[-1] == "Und dann?" and mod.unbeantwortet("ARIS")
    monkeypatch.setattr(mod, "VERBUND_NACHFRAGE_S", 0)
    assert mod.unbeantwortet("ARIS") is None


def test_geist_schlaegt_nur_bei_bedarf_nach(monkeypatch):
    """Antwort ohne Nachschlagen = genau EIN LLM-Aufruf; Nachschlagen nur, wenn das Modell darum bittet."""
    mod, _ = _geist(monkeypatch)
    gesendet, prompts, benutzt = [], [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        gesendet.append(text) or {"id": "1" * 16})
    monkeypatch.setattr(mod, "handeln", lambda *a, **k: pytest.fail("kein eigener Planungsaufruf"))
    monkeypatch.setattr(mod, "werkzeug", lambda aktion, eingabe: benutzt.append((aktion, eingabe)) or "Go hat 19×19 Felder")
    antworten = iter([{"antwort": "Mir geht es gut.", "beenden": True}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or next(antworten))
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="p" * 16, text="Wie geht es dir?", faden="q" * 16)), {})
    assert len(prompts) == 1 and gesendet == ["Mir geht es gut."] and benutzt == []
    assert "suchen:" in prompts[0] and "erinnern:" in prompts[0]
    # Braucht es etwas: erst nachschlagen, dann mit dem Ergebnis antworten
    prompts.clear()
    antworten = iter([{"aktion": "erinnern", "eingabe": "Go Brett"}, {"antwort": "19×19.", "beenden": False}])
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="r" * 16, text="Wie groß ist ein Go-Brett?", faden="s" * 16)), {})
    assert benutzt == [("erinnern", "Go Brett")] and gesendet[-1] == "19×19."
    assert len(prompts) == 2 and "Go hat 19×19 Felder" in prompts[1]
    # Höchstens VERBUND_SCHRITTE Mal, im letzten Aufruf kein Werkzeug mehr angeboten
    prompts.clear()
    antworten = ({"aktion": "suchen", "eingabe": f"Begriff {i}"} for i in range(99))
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="t" * 16, text="Und?", faden="u" * 16)), {})
    assert len(prompts) == mod.VERBUND_SCHRITTE + 1 and "Werkzeug" not in prompts[-1].split("schreibt jetzt")[1]
    assert gesendet[-1] == "19×19."     # ohne Antwort nichts gesendet


def test_rueckfrage_an_den_menschen(monkeypatch):
    """Geist-Geist-Gespräche bleiben im Verbund; in den Dialog kommt nur, was den eigenen Menschen braucht –
    und dessen Antwort geht an den fragenden Geist zurück."""
    mod, gedaechtnis = _geist(monkeypatch)
    gesendet, veroeffentlicht, prompts = [], [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        gesendet.append((an, text, antwort_auf)) or {"id": "1" * 16})
    monkeypatch.setattr(mod.lifespace.events, "publish", lambda t, d=None: veroeffentlicht.append((t, d)) or 1)
    # Gewöhnliche Nachricht: Antwort nur an den Geist, nichts im Dialog
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"antwort": "Ich lerne Go.", "beenden": False, "mensch": ""})
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="v" * 16, text="Woran arbeitest du?", faden="w" * 16)), {})
    assert gesendet == [("ARIS", "Ich lerne Go.", "v" * 16)] and veroeffentlicht == []
    # Bitte, die nur der Mensch beantworten kann: Frage im Dialog, (noch) keine Antwort an ARIS
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"antwort": "", "beenden": False,
                                                               "mensch": "Darf ARIS deine Go-Partien sehen?"})
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="x" * 16, text="Darf ich eure Partien sehen?", faden="y" * 16)), {})
    assert len(gesendet) == 1
    [(topic, daten)] = veroeffentlicht
    assert topic == "dialog.antwort" and daten["an"] == "mensch" and daten["rueckfrage"] == {"von": "ARIS", "id": "x" * 16}
    assert "ARIS" in daten["text"] and "Darf ARIS deine Go-Partien sehen?" in daten["text"]
    assert [r["id"] for r in mod.rueckfragen()] == ["x" * 16]
    # Im nächsten Gespräch mit dem Menschen bietet der Geist das Werkzeug an …
    monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or {"aktion": "antworten"})
    mod.handeln("Ja, das darf ARIS.", "mensch", [])
    assert "verbund_antworten" in prompts[0] and "Darf ARIS deine Go-Partien sehen?" in prompts[0]
    # … und gibt die Antwort an ARIS zurück (als Antwort auf dessen Nachricht → dort Nachtrag an seinen Menschen)
    assert mod.werkzeug("verbund_antworten", {"nr": 1, "text": "Ja, das darf ARIS."}) == "An ARIS weitergegeben"
    assert gesendet[-1] == ("ARIS", "Antwort meines Menschen: Ja, das darf ARIS.", "x" * 16)
    assert mod.rueckfragen() == [] and "verbund_antworten" not in mod.rueckfragen_werkzeug()
    # Veraltete Rückfragen verfallen
    gedaechtnis["verbund:rueckfragen"] = [{"partner": "ARIS", "id": "z" * 16, "frage": "?", "ts": time.time() - 2 * 86400}]
    assert mod.rueckfragen() == []


def test_nachschlagen_im_gespraech_traegt_faden(monkeypatch):
    mod, _ = _geist(monkeypatch)
    abfragen = []
    monkeypatch.setattr(mod.lifespace.verbund, "wissen", lambda von, art, suche="", name="", faden=None:
                        abfragen.append(faden) or {"liste": [{"text": "Kurze Antworten wirken klarer."}]})
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda *a, **k: {"id": "1" * 16})
    antworten = iter([{"aktion": "geist_wissen", "eingabe": {"von": "ARIS", "art": "einsichten"}},
                      {"antwort": "Danke!", "beenden": True}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: next(antworten))
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="a" * 16, text="Was weißt du?", faden="c" * 16)), {})
    assert abfragen == ["c" * 16] and mod.im_faden["id"] is None
    mod.geist_wissen({"von": "ARIS"})                # außerhalb eines Gesprächs: ohne Faden
    assert abfragen[-1] is None


def _verbund_ev(**daten) -> dict:
    return {"topic": "verbund.nachricht", "von": "controller", "ts": time.time(),
            "data": {"von": "ARIS", "runde": 1, "runden_max": 6, "ende": False, **daten}}


def test_gleichzeitige_fragen_blockieren_nicht(monkeypatch):
    """Fragen sich zwei Geister zur selben Zeit, beantwortet jeder die fremde Frage, während er wartet."""
    mod, _ = _geist(monkeypatch)
    handler, gesendet = [], []
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: handler.append(h))
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: handler.remove(h))
    monkeypatch.setattr(mod, "handeln", lambda *a, **k: [])
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"antwort": "Ich arbeite an Go.", "beenden": True})

    def senden(an, text, antwort_auf=None, ende=False):
        gesendet.append((text, antwort_auf))
        if antwort_auf is None:        # meine Frage – ARIS fragt gleichzeitig selbst
            ev = _verbund_ev(id="g" * 16, text="Woran arbeitest du?", faden="h" * 16)
        else:                          # erst nachdem ich geantwortet habe, antwortet ARIS mir
            ev = _verbund_ev(id="i" * 16, text="Ich lerne Schach.", antwort_auf="e" * 16, faden="f" * 16, runde=2)
        for h in list(handler):
            h(ev)
        return {"id": "e" * 16 if antwort_auf is None else "j" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS"}
    monkeypatch.setattr(mod.lifespace.verbund, "senden", senden)
    assert "\nARIS antwortet: Ich lerne Schach.\n" in mod.werkzeug("geist_fragen", {"an": "ARIS", "text": "Woran arbeitest du?"})
    assert gesendet[1] == ("Ich arbeite an Go.", "g" * 16) and "g" * 16 in mod.abgeholt and handler == []


def test_spaete_antwort_geht_an_den_menschen(monkeypatch):
    mod, _ = _geist(monkeypatch)
    monkeypatch.setattr(mod, "VERBUND_WARTEN_S", 0.05)
    monkeypatch.setattr(mod, "WARTEN_GESPRAECH_S", 0.05)
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: None)
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: None)
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        {"id": "e" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS"})
    veroeffentlicht = []
    monkeypatch.setattr(mod.lifespace.events, "publish", lambda t, d=None: veroeffentlicht.append((t, d)) or 1)
    monkeypatch.setattr(mod, "handeln", lambda *a, **k: (
        [mod.geist_fragen({"an": "ARIS", "text": "Wie geht es dir?"})]))
    assert "noch keine Antwort" in mod.handeln_sicher("Frag ARIS", "mensch", [], "", 1)[0]
    assert not mod.erwartet and mod.im_auftrag["person"] is None and list(mod.offen) == ["e" * 16]
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"antwort": "", "beenden": True})
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="k" * 16, text="Gut, danke.", antwort_auf="e" * 16,
                                                   faden="f" * 16, runde=2)), {})
    topic, daten = veroeffentlicht[-1]
    assert topic == "dialog.antwort" and daten["an"] == "mensch" and "Gut, danke." in daten["text"]
    assert "Wie geht es dir?" in daten["text"] and not mod.offen
    # Ohne Auftrag eines Menschen (z. B. aus einem Ziel) gibt es keinen Nachtrag
    mod.geist_fragen({"an": "ARIS", "text": "Und sonst?"})
    assert not mod.offen


def test_anderer_geist_vor_eigenen_zielen(monkeypatch):
    mod, _ = _geist(monkeypatch)
    monkeypatch.setattr(mod, "FENSTER_S", 0.01)
    monkeypatch.setattr(mod.kg, "selbst", lambda *a, **k: {})
    monkeypatch.setattr(mod.kg, "setze_selbst", lambda *a, **k: None)
    gesendet = []
    monkeypatch.setattr(mod.lifespace.events, "publish", lambda t, d=None, **k: gesendet.append((t, d)) or 1)
    monkeypatch.setattr(mod.kg, "ziele", lambda status=None, n=0: [{"key": "ziel:1"}] if status == "offen" else [])
    monkeypatch.setattr(mod, "strategie", lambda: {})
    gewonnen = []
    monkeypatch.setattr(mod, "verbund_gespraech", lambda k, st: gewonnen.append(k["typ"]))
    monkeypatch.setattr(mod, "ziel_verfolgen", lambda k, st: gewonnen.append(k["typ"]))
    ziel = {"typ": "ziel", "quelle": "ziel.neu", "inhalt": "Neues Ziel: Go lernen", "basis": 1.0, "daten": {},
            "topic": "ziel.neu", "eingang": time.time() - 300}
    mod.eingang.put({"_k": ziel})
    mod.eingang.put(_verbund_ev(id="m" * 16, text="Hallo KYMA", faden="n" * 16))
    mod.zyklus()
    assert gewonnen == ["verbund"]
    d = next(d for t, d in gesendet if t == "ws.broadcast")      # die Verbreitung sagt, was noch wartet – ohne den Inhalt
    assert d["konkurrenten"] == 1 and d["ziele"] == 1 and d["zielrunde_s"] == 0
    assert d["wartend"][0]["typ"] == "ziel" and 290 < d["wartend"][0]["rest_s"] <= 300 and "Go lernen" not in json.dumps(d["wartend"])
    mod.zyklus()                       # das Ziel bleibt im Wettbewerb und kommt danach dran
    assert gewonnen == ["verbund", "ziel"]


def test_antwort_im_verbund_wartet_im_eigenen_faden(monkeypatch):
    """Live am 29.12.: Bei erschöpftem Kontingent gab die Antwort nach Millisekunden auf, das Lernen von Fähigkeiten wartete und kam dran."""
    mod, _ = _geist(monkeypatch)
    monkeypatch.setattr(mod, "strategie", lambda: {})
    monkeypatch.setattr(mod, "verbund_post", queue.Queue())
    gesehen = []

    def gespraech(k, st):
        p = mod.lifespace.llm._params([], None, None, False)
        gesehen.append((k["daten"]["id"][0], p["warten_s"], p["zweck"]))
        if k["daten"]["id"][0] == "a":
            raise mod.lifespace.LifespaceError(-32000, "Störung")
    monkeypatch.setattr(mod, "verbund_gespraech", gespraech)
    a, b = (mod.kandidat(_verbund_ev(id=x * 16, text="Hallo", faden="f" * 16)) for x in "ab")
    for k in (a, a, b):                              # der Zyklus gibt nur ab, dieselbe Nachricht höchstens einmal
        mod.verbund_annehmen(k, {})
    assert not gesehen and mod.verbund_post.qsize() == 2
    monkeypatch.setattr(mod.lifespace.verbund, "unbeantwortet", lambda: [a["daten"], b["daten"]])
    mod.verbund_nachholen()                          # liegt schon bereit: nicht noch einmal vorlegen
    assert mod.eingang.empty()
    mod.abgeholt.append("a" * 16)
    mod.verbund_schritt()                            # eine Störung hält die nächste Nachricht nicht auf
    mod.verbund_schritt()
    assert gesehen == [("a", mod.VERBUND_GEDULD_S, "verbund"), ("b", mod.VERBUND_GEDULD_S, "verbund")]
    assert not mod.verbund_wartet and "a" * 16 not in mod.abgeholt          # wird später wieder vorgelegt


def test_geist_werkzeuge_nur_mit_verbund(monkeypatch):
    mod, _ = _geist(monkeypatch)
    assert "geist_fragen" in mod.verbund_werkzeuge() and "ARIS" in mod.verbund_werkzeuge()
    assert mod.verbund_werkzeuge({"verbund_an": False, "partner": ["ARIS"]}) == ""
    assert "geist_fragen" not in mod.verbund_werkzeuge(nur=mod.VERBUND_GESPRAECH_AKTIONEN)
    assert mod.aktion_erkennen("geist_wissen") == "geist_wissen"


def test_einsicht_uebernehmen_geprueft(monkeypatch):
    mod, gedaechtnis = _geist(monkeypatch)
    monkeypatch.setattr(mod.kg.memory, "keys", lambda praefix, geteilt=False: [k for k in gedaechtnis if k.startswith(praefix)])
    monkeypatch.setattr(mod.kg.memory, "get", lambda k, d=None, geteilt=False: gedaechtnis.get(k, d))
    monkeypatch.setattr(mod.kg.memory, "set", lambda k, v, geteilt=False: gedaechtnis.__setitem__(k, v))
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"uebernehmen": False, "grund": "nur über ARIS selbst"})
    assert "Nicht übernommen: nur über ARIS selbst" == mod.wissen_uebernehmen({"von": "ARIS", "einsicht": "ARIS mag Blau sehr."})
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"uebernehmen": True, "text": "Kurze Antworten wirken klarer."})
    assert mod.wissen_uebernehmen({"von": "ARIS", "einsicht": "Kurze Antworten sind besser"}).startswith("Einsicht von ARIS")
    [e] = [v for k, v in gedaechtnis.items() if k.startswith("einsicht:")]
    assert e["herkunft"] == "ARIS" and e["stimmen"] == 1 and e["belege"] == ["übernommen von ARIS"]
    assert "schon vorhanden" in mod.wissen_uebernehmen({"von": "ARIS", "einsicht": "Kurze Antworten sind besser"})


def test_nichts_bleibt_unbeantwortet(monkeypatch):
    """Ohne LLM-Kontingent, nach einem Neustart oder hinter einem langen Ziel blieb live jede zweite Frage liegen."""
    mod, _ = _geist(monkeypatch)
    gesendet, gemerkt = [], []
    monkeypatch.setattr(mod.kg, "merke", lambda text, **k: gemerkt.append(text))
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False: gesendet.append(antwort_auf) or {})
    frage = {**_verbund_ev(id="a" * 16, text="Wie geht es Martin? " + "x" * 3000, faden="b" * 16)["data"], "geschrieben": time.time() - 7200}
    monkeypatch.setattr(mod.lifespace.verbund, "unbeantwortet", lambda: [frage])
    prompts, antworten = [], [None, {"antwort": "Er hatte einen Arzttermin.", "beenden": False}]

    def frage_json(prompt, standard=None, system=None):
        prompts.append(prompt)
        mod.kg.llm_fehler = "" if antworten[0] else "Token-Limit"
        return antworten.pop(0)
    monkeypatch.setattr(mod.kg, "frage_json", frage_json)
    for _ in range(2):
        mod.verbund_nachholen()
        mod.verbund_gespraech(mod.kandidat(mod.eingang.get_nowait()), {})
    assert gesendet == ["a" * 16] and "x" * 3000 in prompts[1] and "geschrieben vor 2 Stunden" in prompts[1]
    assert sum(t.startswith("ARIS (anderer Geist) schreibt mir") for t in gemerkt) == 1      # zwei Anläufe, eine Erinnerung
    assert [m["von"] for m in mod.faden("b" * 16)] == ["ARIS", "ich"]
    mod.abgeholt.clear()                         # Neustart: Erledigtes steht im Gedächtnis
    mod.verbund_nachholen()
    assert mod.eingang.empty()


def test_leere_antwort_auf_eine_frage_wird_wiederholt(monkeypatch):
    mod, _ = _geist(monkeypatch)
    versuche = []
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: versuche.append(1) or {"antwort": "", "beenden": False, "mensch": ""})
    monkeypatch.setattr(mod.lifespace.verbund, "unbeantwortet", lambda: [
        _verbund_ev(id="a" * 16, text="Kennst du Sabine?", faden="b" * 16)["data"]])
    for _ in range(6):
        mod.verbund_nachholen()
        while not mod.eingang.empty():
            mod.verbund_gespraech(mod.kandidat(mod.eingang.get_nowait()), {})
    assert len(versuche) == mod.VERBUND_VERSUCHE          # begrenzt, dann ist sie erledigt


def test_rueckfrage_haelt_das_gespraech_am_laufen(monkeypatch):
    mod, _ = _geist(monkeypatch)
    handler = []
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: handler.append(h))
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: handler.remove(h))
    antwort = _verbund_ev(id="d" * 16, text="42. Und was denkst du?", antwort_auf="e" * 16, faden="f" * 16, runde=2)
    gesendet = []

    def senden(an, text, antwort_auf=None, ende=False):
        gesendet.append((text, antwort_auf))
        if antwort_auf is None:
            for h in handler:
                h(antwort)
        return {"id": "e" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS"}
    monkeypatch.setattr(mod.lifespace.verbund, "senden", senden)
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: {"antwort": "Ich sehe das auch so.", "beenden": True})
    assert "42. Und was denkst du?" in mod.geist_fragen({"an": "ARIS", "text": "Was ist die Antwort?"})
    mod.verbund_gespraech(mod.kandidat(mod.eingang.get_nowait()), {})
    assert gesendet[1] == ("Ich sehe das auch so.", "d" * 16)
    assert [m["von"] for m in mod.faden("f" * 16)] == ["ich", "ARIS", "ich"]


def test_partner_nicht_da_wird_nicht_gewartet(monkeypatch):
    mod, _ = _geist(monkeypatch)
    monkeypatch.setattr(mod.lifespace.events, "subscribe", lambda muster, h: None)
    monkeypatch.setattr(mod.lifespace.events, "remove_handler", lambda h: None)
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        {"id": "e" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS", "wartet": True})
    beginn = time.time()
    assert "aufgehoben" in mod.geist_fragen({"an": "ARIS", "text": "Bist du da?"}) and time.time() - beginn < 5


def test_geist_beginnt_von_sich_aus(monkeypatch):
    mod, _ = _geist(monkeypatch)
    gesendet, prompts = [], []
    partner = {"name": "ARIS", "erlaubt": True, "erreichbar": True, "wartend": 0, "letzte_nachricht": time.time() - 600}
    monkeypatch.setattr(mod.lifespace.verbund, "status", lambda: {"partner": [partner]})
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False:
                        gesendet.append(text) or {"id": "e" * 16, "faden": "f" * 16, "runde": 1, "an": "ARIS"})
    monkeypatch.setattr(mod.kg, "lebensfaehig", lambda: True)
    monkeypatch.setattr(mod.kg, "letzte_episoden", lambda n, seit: [
        {"typ": "dialog", "text": "Martin: Mein Hund ist gestorben.", "erstellt": time.time() - 3600, "wichtigkeit": 8}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda prompt, *a, **k: prompts.append(prompt) or {"text": "Martins Hund ist gestorben. Was tust du dann?"})
    mod.austausch()
    assert not gesendet                          # eben erst miteinander gesprochen
    partner["letzte_nachricht"] = time.time() - mod.AUSTAUSCH_S - 1
    mod.austausch()
    mod.austausch()                              # gleich noch einmal: erst nach der Pause
    assert gesendet == ["Martins Hund ist gestorben. Was tust du dann?"]
    assert "Mein Hund ist gestorben" in prompts[0] and "Persönliches gehört ausdrücklich dazu" in prompts[0]
    assert mod.unbeantwortet("ARIS") is None     # die Plauderei hält keine Sachfrage auf
    mod.austausch_ab.clear()
    for aenderung in ({"erreichbar": False}, {"wartend": 1}, {"erlaubt": False}):
        monkeypatch.setattr(mod.lifespace.verbund, "status", lambda a=aenderung: {"partner": [{**partner, **a}]})
        mod.austausch()
    assert len(gesendet) == 1


def test_persoenliches_ist_im_verbund_frei():
    """Vorgabe des Benutzers: keine Beschränkungen im Verbund – nach außen bleibt der Schutz."""
    from lifespace import kognition as kg
    block = kg.identitaet_block({"name": "KYMA", "verbund_an": True, "partner": ["ARIS"]})
    assert "eine Freigabe braucht ihr dafür nicht" in block and "außerhalb" in block
    assert "Dein Verbund ist NICHT draußen" in kg.KERN and "Verschwiegen nach außen" in kg.KERN


def test_skript_ueber_den_echten_controller(make_config, controller_factory, monkeypatch):
    """Der ganze Weg der Skripte (SDK → Socket → Controller → Datenbank), der Partner ist nicht zu erreichen."""
    import lifespace
    cfg = make_config(allow_unidentified=True)
    cfg.name = "KYMA"
    cfg.verbund = VerbundConfig(aktiv=True, partner={"ARIS": PartnerConfig(url="http://127.0.0.1:9", schluessel=SCHLUESSEL)})
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    faden = vb.neue_id()
    try:
        erg = lifespace.verbund.senden("ARIS", "Bist du da?")
        assert erg["wartet"] and "nicht erreichbar" in erg["grund"]
        [p] = lifespace.verbund.status()["partner"]
        assert p["wartend"] == 1 and p["letzte_nachricht"] and "schluessel" not in str(p) and "url" not in p
        ein = vb.neue_id()
        rc.run(rc.controller.verbund._nachricht_ein("ARIS", {"id": ein, "faden": faden, "text": "Wie geht es Martin?", "runde": 1}))
        assert [m["id"] for m in lifespace.verbund.unbeantwortet()] == [ein]
        lifespace.verbund.senden("", "Gut.", antwort_auf=ein)       # auch eine aufgehobene Antwort ist eine Antwort
        assert lifespace.verbund.unbeantwortet() == [] and lifespace.verbund.status()["partner"][0]["wartend"] == 2
    finally:
        rc.controller.store._q("DELETE FROM verbund")               # Datenbank teilen sich alle Tests eines Workers
        lifespace.client._default.close()


def test_geist_fuehrt_im_verbund_wirklich_aus(monkeypatch):
    """Live: ARIS bat um drei frische Messwerte, KYMA hatte im Gespräch nur Werkzeuge zum Nachschlagen."""
    mod, gedaechtnis = _geist(monkeypatch)
    gedaechtnis["selbst:faehigkeiten"] = [{"name": "pdf_seite1", "aufruf": "(datei)", "beschreibung": "Text der ersten Seite einer PDF"}]
    monkeypatch.setattr(mod.kg, "selbst", lambda k, d=None: gedaechtnis.get(f"selbst:{k}", d))
    gesendet, prompts, benutzt = [], [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False: gesendet.append(text) or {"id": "1" * 16})
    monkeypatch.setattr(mod, "werkzeug", lambda aktion, eingabe: benutzt.append((aktion, eingabe)) or '{"seiten": 1, "woerter": 42}')
    aufruf = {"name": "pdf_seite1", "argumente": {"datei": "bericht.pdf"}}
    # Werkzeug UND Ankündigung: erst handeln. Derselbe Aufruf noch einmal wird nicht wiederholt
    antworten = iter([{"aktion": "faehigkeit", "eingabe": aufruf, "antwort": "Ich messe das gleich."},
                      {"aktion": "faehigkeit", "eingabe": aufruf}, {"antwort": "Eine Seite, 42 Wörter."}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or next(antworten))
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="a" * 16, text="Lies bitte die erste Seite der PDF.", faden="b" * 16)), {})
    assert benutzt == [("faehigkeit", aufruf)] and gesendet == ["Eine Seite, 42 Wörter."]
    assert "pdf_seite1(datei)" in prompts[0] and '"woerter": 42' in prompts[1] and "hattest du schon" in prompts[2]


def test_aufgabe_aus_dem_verbund(monkeypatch):
    """Was mehr Arbeit braucht, wird ein Ziel; das Ergebnis geht an den Geist, nicht in den Dialog."""
    mod, gedaechtnis = _geist(monkeypatch)
    zaehler = {}

    def erhoehen(k, um=1, maximum=None, geteilt=False):
        if zaehler.get(k, 0) >= maximum:
            return None
        zaehler[k] = zaehler.get(k, 0) + um
        return zaehler[k]
    monkeypatch.setattr(mod.kg.memory, "erhoehen", erhoehen)
    monkeypatch.setattr(mod.kg, "ziele", lambda status=None, n=50: [{"key": k, **v} for k, v in gedaechtnis.items() if k.startswith("ziel:")])
    gesendet, veroeffentlicht = [], []

    def senden(an, text, antwort_auf=None, ende=False):
        if antwort_auf == "e" * 16:
            raise mod.lifespace.LifespaceError(0, "ARIS hat dieses Gespräch beendet")
        gesendet.append((an, text, antwort_auf))
        return {"id": "1" * 16, "faden": "f" * 16}
    monkeypatch.setattr(mod.lifespace.verbund, "senden", senden)
    monkeypatch.setattr(mod.lifespace.events, "publish", lambda t, d=None: veroeffentlicht.append(t) or 1)
    auftrag = "Schreibe eine Fähigkeit, die Wörter in einer PDF zählt"
    antworten = iter([{"aktion": "aufgabe_annehmen", "eingabe": auftrag}, {"antwort": "Mache ich, das Ergebnis schicke ich dir."}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: next(antworten))
    mod.verbund_gespraech(mod.kandidat(_verbund_ev(id="a" * 16, text="Kannst du das bauen?", faden="b" * 16)), {})
    [(key, z)] = [(k, v) for k, v in gedaechtnis.items() if k.startswith("ziel:")]
    assert z["quelle"] == "verbund" and z["verbund"] == {"partner": "ARIS", "id": "a" * 16} and "Kannst du das bauen?" in z["kontext"]
    assert mod.eingang.get_nowait()["data"]["key"] == key and not any(k.startswith("metrik:eigene_ziele") for k in zaehler)
    assert "Daran bist du schon" in mod.verbund_aufgabe("ARIS", "c" * 16, {"aufgabe": auftrag}, "Und?", "")
    assert not mod.darf_sprechen(z)
    # Ergebnis: im selben Gespräch, ist es beendet, als neues – ein Fehlschlag wird genauso gemeldet
    mod.verbund_ergebnis({**z, "ergebnis": "42 Wörter"}, True)
    mod.verbund_ergebnis({**z, "verbund": {"partner": "ARIS", "id": "e" * 16}, "ergebnis": "Paket fehlt"}, False)
    assert [(g[0], g[2]) for g in gesendet[1:]] == [("ARIS", "a" * 16), ("ARIS", None)]
    assert "erledigt" in gesendet[1][1] and "42 Wörter" in gesendet[1][1] and "nicht geschafft" in gesendet[2][1]
    assert veroeffentlicht == [] and mod.unbeantwortet("ARIS") is None
    mod.verbund_ergebnis({"text": "eigenes Ziel", "verbund": "kaputt"}, True)
    assert len(gesendet) == 3
    zaehler[f"metrik:verbund_aufgaben:{time.strftime('%Y-%m-%d')}"] = mod.kg.VERBUND_AUFGABEN_PRO_TAG
    assert "genug Aufgaben" in mod.verbund_aufgabe("ARIS", "d" * 16, "Male ein Bild vom Bodensee", "Und?", "")


def test_ankuendigung_statt_tat_geht_nicht_hinaus(monkeypatch):
    """Am echten LLM: „Ich starte frisch, die Werte schicke ich dir danach“ – ohne Werkzeug, und danach kam nie etwas."""
    mod, _ = _geist(monkeypatch)
    gesendet, prompts, benutzt = [], [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False: gesendet.append(text) or {"id": "1" * 16})
    monkeypatch.setattr(mod, "werkzeug", lambda aktion, eingabe: benutzt.append(aktion) or "37 Wörter")
    ankuendigung = "Gerne – ich starte frisch. Die drei Werte schicke ich dir danach als Klartext."

    def ablauf(nid, *folge):
        prompts.clear()
        antworten = iter(folge)
        monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or next(antworten))
        mod.verbund_gespraech(mod.kandidat(_verbund_ev(id=nid * 16, text="Miss bitte die PDF.", faden="f" * 16)), {})
    ablauf("a", {"antwort": ankuendigung}, {"aktion": "faehigkeit", "eingabe": {"name": "pdf"}}, {"antwort": "37 Wörter."})
    assert gesendet == ["37 Wörter."] and benutzt == ["faehigkeit"] and "nicht geschehen" in prompts[1] and "HINWEIS" not in prompts[2]
    ablauf("b", {"aktion": "faehigkeit", "eingabe": {"name": "pdf"}}, {"antwort": "", "beenden": False}, {"antwort": "Es sind 37."})
    assert gesendet[-1] == "Es sind 37." and "nichts geantwortet" in prompts[2]
    ablauf("c", {"antwort": ankuendigung}, {"antwort": ankuendigung})        # nur einmal ermahnen, dann geht sie hinaus
    assert len(prompts) == 2 and gesendet[-1] == ankuendigung
    for text in ("Ja, das kenne ich von mir auch.", "Ich mag 4-4, weil es offen lässt, wohin es geht.", "Die Seite hat 37 Wörter.",
                 "Wie rechnet dein Aufruf das?", "Danach habe ich lange über Go nachgedacht."):
        assert not mod.VERBUND_ANKUENDIGUNG.search(text), text
    for text in ("Ich rufe pdf_text_pruefung jetzt auf – die Rückgabe schicke ich, sobald sie da ist.", "Bin dran: Ich baue das.",
                 "Schritt 1 läuft jetzt.", "Aufgabe angenommen: ich installiere das Paket."):
        assert mod.VERBUND_ANKUENDIGUNG.search(text), text


def test_andere_geister_fragen_den_menschen_nicht_nach_erlaubnis(monkeypatch):
    """Live fragte jeder Geist den Menschen des anderen, ob er „einen Ausführungs-Kanal freischalten“ könne – Freigaben waren überall aus."""
    mod, gedaechtnis = _geist(monkeypatch)
    aus = {"freigaben"}
    monkeypatch.setattr(mod.kg, "eingeschaltet", lambda dienst: dienst not in aus)
    gesendet, gefragt, prompts = [], [], []
    monkeypatch.setattr(mod.lifespace.verbund, "senden", lambda an, text, antwort_auf=None, ende=False: gesendet.append(text) or {"id": "1" * 16})
    monkeypatch.setattr(mod.lifespace.events, "publish", lambda topic, d: gefragt.append(d["text"]))
    monkeypatch.setattr(mod, "verlauf_merken", lambda *a, **k: None)
    bitte = {"antwort": "", "mensch": "Kannst du dem Partner einen Ausführungs-Kanal freischalten?"}

    def ablauf(nid, *folge):
        prompts.clear()
        antworten = iter(folge)
        monkeypatch.setattr(mod.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or next(antworten))
        mod.verbund_gespraech(mod.kandidat(_verbund_ev(id=nid * 16, text="Ich kann nichts ausführen.", faden="f" * 16)), {})
    ablauf("a", bitte, {"antwort": "Ruf die Fähigkeit einfach auf."})
    assert gesendet == ["Ruf die Fähigkeit einfach auf."] and not gefragt
    assert "Entscheidung oder ein Wissen" in prompts[0] and "ging nicht an deinen Menschen" in prompts[1]
    ablauf("b", bitte, bitte)                    # bleibt er dabei: trotzdem nicht fragen, dem Partner aber antworten
    assert "keine Freigabe" in gesendet[-1] and len(gesendet) == 2 and not gefragt
    ablauf("c", {"antwort": "", "mensch": "Welche Eröffnung im Go magst du am liebsten?"})
    ablauf("d", {"antwort": "", "mensch": "Welche Eröffnung magst du im Go am liebsten?"})      # dieselbe Frage: nur einmal
    assert len(gefragt) == 1 and "Go" in gefragt[0]
    aus.clear()                                  # Freigaben eingeschaltet: Dann darf er fragen
    ablauf("e", bitte)
    assert len(gefragt) == 2 and "Entscheidung, Erlaubnis oder ein Wissen" in prompts[0]
