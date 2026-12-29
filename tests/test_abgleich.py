"""Abgleich allen Wissens im Verbund (controller/abgleich.py): zwei Installationen, echte HTTP-Verarbeitung."""

import asyncio
import os
import time
from types import SimpleNamespace

import httpx
import pytest

from controller import abgleich as ab
from controller.abgleich import Abgleich, geprueft
from controller.anmeldung import Anmeldung
from controller.app import Controller
from controller.messung import Gespraechsmessung
from controller.store import SHARED, SPIEGEL, Store
from controller.verbund import PartnerConfig, Verbund, VerbundConfig
from controller.web import create_app

from test_verbund import SCHLUESSEL, Netz, lauf


class Installation:
    """Controller-Ausschnitt mit echtem Speicher, Abgleich, Verbund und den echten Wissensmethoden."""
    _faehigkeiten_mit_code = Controller._faehigkeiten_mit_code
    _verbund_wissen = Controller._verbund_wissen
    _mem_search_verbund = Controller._mem_search_verbund
    _vb_gemeinsam = Controller._vb_gemeinsam
    _a_personen = Controller._a_personen
    _a_person_loeschen = Controller._a_person_loeschen
    stimme = None

    def __init__(self, tmp, name, partner):
        self.cfg = SimpleNamespace(name=name, data_dir=tmp, life_space_dir=tmp / f"ls-{name}",
                                   verbund=VerbundConfig(aktiv=True, partner=partner))
        self.skills = self.cfg.life_space_dir / "faehigkeiten" / "skills"
        self.skills.mkdir(parents=True)
        self.store = Store(tmp / f"{name}.sqlite")
        self.messung = Gespraechsmessung(self.store)
        self.abgleich = Abgleich(self.store, self._faehigkeiten_mit_code, self.messung.notieren, lambda: self.stimme)

        async def publish(topic, daten):
            pass

        async def suchen(*_):
            return None
        self.einbettung = SimpleNamespace(suchen=suchen)
        self.verbund = Verbund(self.cfg, self.store, publish, wissen=self._verbund_wissen, version="test", abgleich=self.abgleich)
        self.app = create_app(SimpleNamespace(anmeldung=Anmeldung(tmp / name), cfg=self.cfg, verbund=self.verbund))

    def merke(self, key, **wert):
        self.store.mem_set(SHARED, key, {"erstellt": time.time(), **wert})

    def faehigkeit(self, name, code="def run():\n    return 1\n"):
        (self.skills / f"{name}.py").write_text(code)
        liste = self.store.mem_get(SHARED, "selbst:faehigkeiten", [])
        self.store.mem_set(SHARED, "selbst:faehigkeiten", liste + [{"name": name, "beschreibung": f"kann {name}"}])

    def holen(self, von):
        async def f():
            try:
                return await self.verbund.abgleichen(von)
            finally:
                await self.verbund.aclose()
        return lauf(f())

    def kopie(self, partner, praefix=""):
        return self.store.mem_keys(SPIEGEL + partner.lower(), praefix)


@pytest.fixture
def paar(tmp_path):
    netz = Netz()
    kyma = Installation(tmp_path, "KYMA", {"ARIS": PartnerConfig(url="https://aris.test", schluessel=SCHLUESSEL)})
    aris = Installation(tmp_path, "ARIS", {"KYMA": PartnerConfig(url="https://kyma.test", schluessel=SCHLUESSEL)})
    for inst in (kyma, aris):
        inst.verbund._transport = netz
        netz.ziele[f"{inst.cfg.name.lower()}.test"] = httpx.ASGITransport(app=inst.app)
    yield kyma, aris, netz
    for inst in (kyma, aris):
        inst.store.close()


def fuelle(inst):
    inst.merke("ep:1:a", text="Maria mag am liebsten Rhabarberkuchen", typ="dialog", quelle="Maria", zugriffe=[1.0])
    inst.merke("einsicht:e1", text="Kurze Antworten werden öfter gelesen", stimmen=3, belege=[])
    inst.merke("person:Maria", name="Maria", notizen=["spielt Cello"], letzte_interaktion=1)
    inst.merke("vorgabe:v1", text="Sprich immer deutsch", aktiv=True)
    inst.faehigkeit("tage_zwischen")
    inst.merke("gesicht:p1", name="Maria", merkmale=[[0.1] * 128], bild="QUJD", zuletzt=5.0, gesehen=7, tage=["2026-01-01"])
    inst.stimme = {"vektor": [0.1] * 192, "modell": "m", "angelegt": 50.0, "sprache_s": 12.0}


def test_alle_wissensarten_kommen_an_und_sind_abrufbar(paar):
    kyma, aris, _ = paar
    fuelle(aris)
    aris.merke("selbst:geheim", text="kein Wissen, sondern Betriebszustand")
    assert kyma.holen("ARIS")["neu"] == 7
    assert kyma.kopie("ARIS") == ["einsicht:e1", "ep:1:a", "faehigkeit:tage_zwischen", "gesicht:p1", "person:Maria", "stimme:profil", "vorgabe:v1"]
    st = kyma.verbund.status()["partner"][0]["abgleich"]
    assert all(a["da"] == a["gesamt"] == 1 for a in st["arten"].values()) and st["abgeglichen"] and not st["fehler"]
    # Der Partner ist aus: alles bleibt abrufbar, ohne Anfrage an ihn
    kyma.verbund._transport = None
    w = lambda art, **k: lauf(kyma.verbund.wissen_holen("ARIS", art, **k))        # noqa: E731
    assert w("erinnerungen", suche="Rhabarber Kuchen Maria")["liste"][0]["text"].startswith("Maria mag")
    assert w("personen")["liste"] == [{"name": "Maria", "notizen": ["spielt Cello"]}]
    assert w("vorgaben")["liste"][0]["text"] == "Sprich immer deutsch"
    assert w("einsichten", suche="Antworten")["liste"][0]["stimmen"] == 3
    assert w("faehigkeiten")["liste"] == [{"name": "tage_zwischen", "beschreibung": "kann tage_zwischen"}]
    assert "def run" in w("faehigkeit", name="tage_zwischen")["code"]
    # Eigenes bleibt unberührt, und nichts Fremdes gerät in die eigene Änderungsliste
    assert kyma.store.mem_keys(SHARED) == []
    assert aris.holen("KYMA")["neu"] == 0 and aris.kopie("KYMA") == []


def test_erfahrung_der_vertretung_reist_mit(paar):
    kyma, aris, _ = paar

    class Vertretung:
        def __init__(self, passt):
            self.eigene, self.von, self.mal = {"passt": passt, "korrekturen": []}, {}, 0

        def erfahrung(self):
            return self.eigene

        def erfahrung_von(self, partner):
            return self.von.get(partner.lower())

        def erfahrung_uebernehmen(self, partner, wert):
            self.von[partner.lower()], self.mal = wert, self.mal + 1
            return True
    aris.abgleich.vertretung = Vertretung([])
    aris.holen("KYMA")                                                          # der Partner kennt das noch nicht (ältere Version)
    assert aris.abgleich.vertretung.von == {}
    kyma.abgleich.vertretung = Vertretung([{"ts": 1.5, "lage": "Brett fertig", "text": "Zeig mal."}])
    aris.holen("KYMA")                                                          # nach seiner Aktualisierung kommt es von selbst nach
    aris.holen("KYMA")
    assert aris.abgleich.vertretung.von["kyma"] == kyma.abgleich.vertretung.eigene and aris.abgleich.vertretung.mal == 1
    kyma.abgleich.vertretung.eigene = {"passt": [], "korrekturen": []}
    aris.holen("KYMA")
    assert aris.abgleich.vertretung.von["kyma"]["passt"] == [] and not aris.kopie("KYMA")      # nichts davon im Gedächtnis der Skripte


def test_gesichter_und_stimme_gelten_im_ganzen_verbund(paar):
    kyma, aris, _ = paar
    fuelle(aris)
    kyma.holen("ARIS")
    (g,) = lauf(kyma._vb_gemeinsam(None, {"art": "gesichter"}))["liste"]
    assert g["id"] == "p1" and g["von"] == "ARIS" and g["name"] == "Maria" and len(g["merkmale"][0]) == 128
    assert not {"gesehen", "zuletzt", "tage"} & set(g)                        # gesehen hat sie nur ARIS
    (p,) = lauf(kyma._a_personen(None, {}))["personen"]
    assert p["von"] == "ARIS" and p["proben"] == 1 and "merkmale" not in p
    assert kyma.abgleich.stimmen() == [{**aris.stimme, "von": "ARIS"}]
    # Erneut gesehen ist kein neues Wissen
    aris.merke("gesicht:p1", **{**aris.store.mem_get(SHARED, "gesicht:p1"), "zuletzt": 99.0, "gesehen": 8})
    assert kyma.holen("ARIS")["neu"] == 0
    # KYMA sieht sie selbst; dann löscht der Mensch sie auf KYMA: überall weg, auch aus Kopien und Archiv
    kyma.merke("gesicht:p1", name="Maria", merkmale=[[0.2] * 128])
    aris.holen("KYMA")
    assert [x["von"] for x in lauf(kyma._a_personen(None, {}))["personen"]] == [""]      # nur einmal
    assert lauf(kyma._a_person_loeschen(None, {"id": "p1"})) == {"geloescht": "p1"}
    aris.holen("KYMA")
    kyma.holen("ARIS")
    for inst in (kyma, aris):
        assert inst.store._q("SELECT key FROM memory WHERE key LIKE '%gesicht:p1' AND key NOT LIKE 'geloescht:%'") == []
        assert inst.abgleich.gesichter() == [] and lauf(inst._a_personen(None, {}))["personen"] == []
    assert aris.holen("KYMA")["neu"] == 0 and kyma.holen("ARIS")["neu"] == 0              # kein Kreislauf
    with pytest.raises(Exception, match="Unbekannte Person"):
        lauf(kyma._a_person_loeschen(None, {"id": "p9"}))
    assert kyma.store.mem_get(SHARED, "geloescht:gesicht:p9") is None
    aris.stimme = None                                                        # Stimmprofil dort gelöscht
    kyma.holen("ARIS")
    assert kyma.abgleich.stimmen() == [] and not kyma.store._q("SELECT key FROM memory WHERE key LIKE '%stimme:%'")


def test_nur_aenderungen_werden_uebertragen(paar):
    kyma, aris, _ = paar
    fuelle(aris)
    kyma.holen("ARIS")
    assert kyma.holen("ARIS")["neu"] == 0
    # Abrufen und Zählen ändert kein Wissen
    e = aris.store.mem_get(SHARED, "ep:1:a")
    aris.store.mem_set(SHARED, "ep:1:a", {**e, "zugriffe": [1.0, 2.0], "wiederholt": 4})
    assert kyma.holen("ARIS")["neu"] == 0
    aris.store.mem_set(SHARED, "ep:1:a", {**e, "text": "Maria mag jetzt lieber Apfelkuchen"})
    aris.store.mem_delete(SHARED, "einsicht:e1")
    (aris.skills / "tage_zwischen.py").write_text("def run():\n    return 2\n")
    assert kyma.holen("ARIS")["neu"] == 3
    assert "Apfelkuchen" in kyma.store.mem_get(SPIEGEL + "aris", "ep:1:a")["text"]
    assert "return 2" in kyma.store.mem_get(SPIEGEL + "aris", "faehigkeit:tage_zwischen")["code"]
    assert kyma.kopie("ARIS", "einsicht:") == [] and kyma.kopie("ARIS", "archiv:") == ["archiv:einsicht:e1"]
    assert kyma.store.spiegel_aufraeumen(3600) == 0 and kyma.store.spiegel_aufraeumen(-1) == 1


def test_viele_eintraege_in_paketen_und_abbruch(paar, monkeypatch):
    kyma, aris, netz = paar
    monkeypatch.setattr(ab, "PAKET_BYTES", 2000)
    for i in range(120):
        aris.merke(f"ep:{i:04d}:x", text=f"Erinnerung {i} " + "ä" * 50)
    ziel, n = netz.ziele["aris.test"], [0]

    class Wacklig(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            n[0] += 1
            if n[0] == 5:
                raise httpx.ConnectError("weg", request=request)
            return await ziel.handle_async_request(request)
    netz.ziele["aris.test"] = Wacklig()
    assert "nicht erreichbar" in kyma.holen("ARIS")["fehler"]
    bisher = len(kyma.kopie("ARIS"))
    assert 0 < bisher < 120 and not kyma.store.zeiger("ARIS")["abgeglichen"]
    assert kyma.holen("ARIS")["neu"] == 120 - bisher                  # macht dort weiter, wo es abbrach
    assert len(kyma.kopie("ARIS")) == 120


def test_datenbank_des_partners_verloren_kopie_bleibt(paar, tmp_path):
    kyma, aris, _ = paar
    fuelle(aris)
    kyma.holen("ARIS")
    for t in ("memory", "verbund_feed", "verbund_zeiger"):             # neu aufgesetzt
        aris.store._q(f"DELETE FROM {t}")
    aris.merke("ep:9:neu", text="Ich bin frisch installiert")
    kyma.holen("ARIS")
    assert {"ep:1:a", "ep:9:neu", "person:Maria"} <= set(kyma.kopie("ARIS"))


def test_messung_ankunft_und_nachholen(paar, monkeypatch):
    kyma, aris, _ = paar
    fuelle(aris)
    kyma.holen("ARIS")
    assert kyma.store.messungen("verbund_ankunft") == []               # der erste volle Abgleich sagt nichts über die Dauer
    aris.merke("ep:2:b", text="etwas Neues")
    kyma.holen("ARIS")
    [m] = kyma.store.messungen("verbund_ankunft")
    assert m["wert"] < 5 and m["daten"]["n"] == m["daten"]["rechtzeitig"] == 1
    kyma.store._q("UPDATE verbund_zeiger SET abgeglichen = abgeglichen - 7200 WHERE partner='aris'")     # zwei Stunden weg
    aris.merke("ep:3:c", text="während des Ausfalls")
    kyma.abgleich.erreichbar("ARIS", False)
    kyma.abgleich.erreichbar("ARIS", True)
    kyma.holen("ARIS")
    [m] = kyma.store.messungen("verbund_nachholen")
    assert m["wert"] < 5 and "ep:3:c" in kyma.kopie("ARIS")
    assert len(kyma.store.messungen("verbund_ankunft")) == 1


def test_verweise_im_faehigkeitenordner_verraten_nichts(paar):
    kyma, aris, _ = paar
    geheim = aris.cfg.data_dir / "secrets.toml"
    geheim.write_text("api_key = 'x'")
    aris.faehigkeit("harmlos")
    (aris.skills / "harmlos.py").unlink()
    os.symlink(geheim, aris.skills / "harmlos.py")
    assert aris._verbund_wissen("faehigkeit", {"name": "harmlos"})["code"] == ""
    kyma.holen("ARIS")
    assert kyma.kopie("ARIS") == []


def test_unbrauchbares_vom_partner_wird_verworfen():
    for key, wert in [("ep:1", "nur Text"), ("ep:1", {"text": ""}), ("ep:1", {"text": 5}), ("selbst:antrieb", {"text": "x"}),
                      ("archiv:ep:1", {"text": "x"}), ("faehigkeit:../x", {"code": "x"}), ("faehigkeit:gut", {"code": 1}), (None, {})]:
        assert geprueft(key, wert) is None, (key, wert)
    e = geprueft("ep:1", {"text": "x", "erstellt": time.time() + 10**6, "wichtigkeit": 99, "zugriffe": ["kaputt"]})
    assert e["erstellt"] <= time.time() and e["wichtigkeit"] == 10 and "zugriffe" not in e
    assert geprueft("ep:1", {"text": "x", "erstellt": "gestern"})["erstellt"] == 0.0
    assert geprueft("person:M", {"notizen": "kein Feld"})["notizen"] == []
    gut = [0.1] * 128
    for key, wert in [("gesicht:p1", {"merkmale": [[0.1] * 5]}), ("gesicht:p1", {"merkmale": [["x"] * 128]}), ("gesicht:p1", {"merkmale": [[float("nan")] * 128]}),
                      ("gesicht:../x", {"merkmale": [gut]}), ("stimme:profil", {"vektor": [0.0] * 192, "modell": "m", "angelegt": 1}),
                      ("stimme:profil", {"vektor": gut, "modell": "m"}), ("stimme:andere", {"vektor": gut, "modell": "m", "angelegt": 1})]:
        assert geprueft(key, wert) is None, (key, wert)
    g = geprueft("gesicht:p1", {"name": 5, "merkmale": [gut, "kaputt"] * 50, "bild": '"><script>', "benannt": time.time() + 10**6, "fremd": 1})
    assert g["name"] == "5" and g["bild"] == "" and g["benannt"] <= time.time() and "fremd" not in g and all(len(m) == 128 for m in g["merkmale"])


def test_gemeinsame_suche(paar):
    kyma, aris, _ = paar
    aris.merke("ep:1:a", text="Maria hat mir von ihrem Rhabarberkuchen erzählt", typ="dialog")
    aris.merke("ep:2:b", text="KYMA: Magst du Rhabarberkuchen? Ich: gern", typ="verbund", quelle="KYMA")
    aris.merke("ep:3:c", text="Rhabarberkuchen schmeckt sauer", typ="wissen")
    aris.merke("einsicht:z", text="Rhabarberkuchen hilft immer", herkunft="KYMA", stimmen=1)
    kyma.merke("ep:7:c", text="Rhabarberkuchen schmeckt sauer", typ="wissen")
    kyma.holen("ARIS")
    andere = kyma.abgleich.namen()
    t = lauf(kyma._mem_search_verbund("Rhabarberkuchen", 10, "ep:", True, andere))
    # Gemeinsames nur einmal (als Eigenes), Gespräche mit mir selbst nicht noch einmal aus Sicht des anderen
    assert {(x["key"], x.get("von")) for x in t} == {("ep:7:c", None), ("ep:1:a", "ARIS")}
    assert lauf(kyma._mem_search_verbund("Rhabarberkuchen", 10, "einsicht:", True, andere)) == []
    fuelle(aris)
    kyma.holen("ARIS")
    assert lauf(kyma._vb_gemeinsam(None, {"art": "personen"}))["liste"] == [
        {"name": "Maria", "notizen": ["spielt Cello"], "von": "ARIS"}]


def test_lernstand_enthaelt_nur_eigenes(paar, tmp_path):
    kyma, aris, _ = paar
    fuelle(aris)
    kyma.merke("ep:1:mein", text="Eigenes")
    vorher = kyma.store.mem_kennung()
    kyma.holen("ARIS")
    assert kyma.store.mem_kennung() == vorher
    kyma.store.mem_exportieren(tmp_path / "stand.sqlite")
    kyma.merke("ep:2:spaeter", text="kommt weg")
    assert kyma.store.mem_importieren(tmp_path / "stand.sqlite") == 1
    assert kyma.store.mem_keys(SHARED) == ["ep:1:mein"] and len(kyma.kopie("ARIS")) == 7


def test_messung_ziel_2(paar, monkeypatch):
    from controller.privat import Privatschutz
    from controller.verbundpruefung import PruefFehler, Verbundpruefung
    kyma, aris, _ = paar
    gestellt, antworten = [], {}

    class LLM:
        async def chat(self, msgs, **_):
            t = msgs[0]["content"]
            if "urteile" in t:
                nr = t.count("Musterantwort:")
                return {"content": '{"urteile": [' + ", ".join(f'{{"nr": {i}, "richtig": {str(i != 2).lower()}}}' for i in range(1, nr + 1)) + "]}"}
            return {"content": '{"fragen": [' + ", ".join(
                f'{{"nr": {i}, "frage": "Frage {i} {len(gestellt)}?", "erwartet": "Antwort"}}' for i in range(1, t.count("(Geist ARIS)") + 1)) + "]}"}

    async def publish(topic, d):
        gestellt.append(d)
        if antworten.get("stumm"):
            return
        pr.antwort_empfangen({"topic": "dialog.antwort", "data": {"an": "pruefstand", "auf": d["text"], "text": "Antwort"}})
    pr = Verbundpruefung(kyma.store, kyma.abgleich, Privatschutz(lambda: []), publish, LLM(), lambda: None, lambda seit: 2)
    s = {k["name"]: k for k in pr.stand()["kriterien"]}
    assert s["Persönliches verlässt den Verbund"]["erfuellt"] is True and s["Persönliches verlässt den Verbund"]["anzahl"] >= 20
    assert all(k["erfuellt"] is None for n, k in s.items() if n != "Persönliches verlässt den Verbund")
    with pytest.raises(PruefFehler, match="kein abgeglichenes Wissen"):
        lauf(pr.pruefen())
    fuelle(aris)
    for i in range(6):
        aris.merke(f"ep:5{i}:q", typ="wissen", text=f"Im Garten von Haus {i} steht seit dem Frühjahr ein Apfelbaum der Sorte Nummer {i}.")
    aris.merke("ep:60:g", typ="gedanke", text="Ich denke still und ausführlich über den Apfelbaum und das Wesen aller Bäume nach.")
    kyma.merke("ep:61:e", typ="wissen", text="Im Garten von Haus 0 steht seit dem Frühjahr ein Apfelbaum der Sorte Nummer 0.")
    kyma.holen("ARIS")
    assert {k["key"] for k in pr.kandidaten(50)} == {f"ep:5{i}:q" for i in range(1, 6)}      # nur, was allein der andere weiß
    assert lauf(pr.pruefen(4)) == {"gefragt": 4, "richtig": 3}
    assert all(d["von"] == "pruefstand" and d["wissensfrage"] for d in gestellt)
    assert len(pr.kandidaten(50)) == 1                                                        # nie zweimal dieselbe
    antworten["stumm"] = True
    with pytest.raises(PruefFehler, match="nicht geantwortet"):
        lauf(pr.pruefen(4, warten_s=0.05))
    st = pr.stand()
    s = {k["name"]: k for k in st["kriterien"]}
    assert s["Fragen, die nur der andere beantworten kann"]["stand"] == "75 % richtig" and st["gesperrt"] == 2
    assert s["Alle Wissensarten des anderen abrufbar"]["erfuellt"] and s["Wissen bleibt erhalten, wenn der andere ausfällt"]["erfuellt"]
    kyma.store._q("DELETE FROM memory WHERE key='ep:51:q'")
    s = {k["name"]: k for k in pr.stand()["kriterien"]}
    assert not s["Alle Wissensarten des anderen abrufbar"]["erfuellt"] and not s["Wissen bleibt erhalten, wenn der andere ausfällt"]["erfuellt"]
