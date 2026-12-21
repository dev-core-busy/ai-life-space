"""Sicherung auf ein anderes Gerät (controller/sicherung.py): zwei Installationen, echte signierte Anfragen über die Web-App."""

import asyncio
import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from controller import settings, sicherung as si
from controller.anmeldung import Anmeldung
from controller.config import Config, load
from controller.sicherung import Sicherung, SicherungConfig
from controller.store import SHARED, Store
from controller.verbund import PartnerConfig, Verbund, VerbundConfig, VerbundFehler
from controller.web import create_app
from test_verbund import Netz

SCHLUESSEL = "b" * 64


class Rechner:
    def __init__(self, tmp, name: str, partner: str, netz: Netz, **sicherung):
        self.ort, self.netz = tmp / name, netz
        for d in ("data", "life-space", "config"):
            (self.ort / d).mkdir(parents=True, exist_ok=True)
        self.cfg = Config(life_space_dir=self.ort / "life-space", data_dir=self.ort / "data", runtime_dir=self.ort / "run",
                          config_path=self.ort / "config/controller.toml", secrets_path=self.ort / "config/secrets.toml", name=name,
                          verbund=VerbundConfig(aktiv=True, partner={partner: PartnerConfig(url=f"https://{partner.lower()}.test",
                                                                                             schluessel=SCHLUESSEL)}),
                          sicherung=SicherungConfig(**sicherung))
        self.neustarts, self.pausiert = [], False
        self.oeffnen()

    def oeffnen(self):
        self.store = Store(self.cfg.data_dir / "lifespace.sqlite")

        async def publish(*_):
            pass
        self.verbund = Verbund(self.cfg, self.store, publish, version="0.11.66", transport=self.netz, ist_pausiert=lambda: self.pausiert,
                               sicherung=lambda p, d: self.sicherung.lager.bearbeiten(p, d))
        self.sicherung = Sicherung(self.cfg, self.verbund.anfrage, version="0.11.66", ist_pausiert=lambda: self.pausiert,
                                   neustart=lambda: self.neustarts.append(1))
        app = create_app(SimpleNamespace(anmeldung=Anmeldung(self.ort / "web"), cfg=self.cfg, verbund=self.verbund))
        self.netz.ziele[f"{self.cfg.name.lower()}.test"] = httpx.ASGITransport(app=app)

    def tu(self, coro):
        async def ablauf():
            try:
                return await coro
            finally:
                await self.verbund.aclose()
        return asyncio.run(ablauf())

    def im_hintergrund(self, was, **kw):
        async def ablauf():
            self.sicherung.starten(was, **kw)
            await self.sicherung._aufgabe
        self.tu(ablauf())


@pytest.fixture
def paar(tmp_path, monkeypatch):
    monkeypatch.setattr(si, "VERSUCH_PAUSE_S", 0.0)
    monkeypatch.setattr(si, "PLATTE_FREI", 0)
    netz = Netz()
    kyma = Rechner(tmp_path, "KYMA", "ARIS", netz, aktiv=True, ziel="ARIS")
    aris = Rechner(tmp_path, "ARIS", "KYMA", netz)
    _fuellen(kyma)
    yield kyma, aris
    kyma.store.close()
    aris.store.close()


def _fuellen(r: Rechner):
    for i in range(300):
        r.store.mem_set(SHARED, f"ep:{i}", {"text": f"Erinnerung {i} " + "x" * 300})
    r.store.mem_set("_verbund:aris", "ep:fremd", {"text": "Kopie des Partners"})
    d = r.cfg.data_dir
    (d / "stimmprofil.json").write_text('{"profil": 1}')
    (d / "stimmprofil.json").chmod(0o600)
    (d / "web-anmeldung.json").write_text('{"passwort": "hash"}')
    (d / "modelle").mkdir()
    (d / "modelle/gross.bin").write_bytes(b"m" * 1000)
    (d / "neuartig").mkdir()
    (d / "neuartig/wert.json").write_text("{}")
    (d / "dialog-bilder").mkdir()
    (d / "dialog-bilder/a.jpg").write_bytes(os.urandom(300_000))        # drei Blöcke, nicht packbar
    db = sqlite3.connect(r.cfg.db_path)
    db.executescript("CREATE TABLE ipc_log (id INTEGER PRIMARY KEY, ts REAL); CREATE TABLE llm_usage (id INTEGER PRIMARY KEY, ts REAL, n INT);"
                     "INSERT INTO ipc_log (ts) VALUES (1); INSERT INTO llm_usage (ts, n) VALUES (100, 7), (200, 8);")
    db.close()
    ls = r.cfg.life_space_dir
    (ls / "geist/leer").mkdir(parents=True)
    (ls / "geist/main.py").write_text("print('Grüße')\n")
    (ls / "geist/main.py").chmod(0o775)
    (ls / "geist/__pycache__").mkdir()
    (ls / "geist/__pycache__/x.pyc").write_bytes(b"x")
    r.cfg.config_path.write_text('[llm]\nprovider = "fake"\nmodel = "alt"\n[system]\nname = "KYMA"\n')
    r.cfg.secrets_path.write_text('[llm]\napi_key = "geheim-123"\n')
    (r.ort / "config/controller.example.toml").write_text("")
    (r.ort / "config/unterordner").mkdir()
    (r.ort / "config/unterordner/settings.yml").write_text("x")
    umgebung = {**os.environ, "GIT_DIR": str(r.cfg.git_dir), "GIT_WORK_TREE": str(ls), "GIT_CONFIG_GLOBAL": os.devnull}
    for befehl in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "eins"]):
        subprocess.run(["git", *befehl], env=umgebung, cwd=ls, check=True)


def _pfade(aris: Rechner) -> dict:
    lager = aris.sicherung.lager
    s = lager.liste("KYMA")[0]
    return {e["p"]: e for e in lager._verzeichnis(lager._ort("KYMA"), s["verzeichnis"])["eintraege"]}


def test_sichern_nur_geaendertes_und_ohne_fluechtiges(paar):
    kyma, aris = paar
    geheim = kyma.ort / "ausserhalb.txt"
    geheim.write_text("GEHEIM")
    (kyma.cfg.life_space_dir / "geist/verweis").symlink_to(geheim)
    (kyma.cfg.life_space_dir / "ordnerverweis").symlink_to(kyma.ort / "config")
    os.mkfifo(kyma.cfg.life_space_dir / "geist/rohr")
    erg = kyma.tu(kyma.sicherung.sichern())
    assert erg["erinnerungen"] == 300 and erg["uebertragen"] > 300_000 and erg["uebergangen_anzahl"] == 2
    p = _pfade(aris)
    for da in ("daten/lifespace.sqlite", "daten/verbrauch.sqlite", "daten/stimmprofil.json", "daten/web-anmeldung.json",
               "daten/neuartig/wert.json", "daten/life-space.git/HEAD", "daten/life-space.git/refs/tags", "life-space/geist/main.py",
               "life-space/geist/leer", "config/controller.toml", "config/secrets.toml"):
        assert da in p, da
    assert not [x for x in p if "modelle" in x or "pycache" in x or "unterordner" in x or "example" in x or "verweis" in x or "rohr" in x
                or x.startswith("daten/controller.sqlite") or x.startswith("daten/sicherung") or x.endswith(("-wal", "-shm"))]
    # Im Lager: nur für den Controller lesbar, nur der eigene Partner sieht es
    for d, _, namen in os.walk(aris.sicherung.lager.basis):
        assert all(os.stat(os.path.join(d, f)).st_mode & 0o077 == 0 for f in namen)
        assert os.stat(d).st_mode & 0o077 == 0, d
    with pytest.raises(VerbundFehler, match="gibt es nicht"):
        asyncio.run(aris.sicherung.lager.bearbeiten("NOVA", {"aktion": "holen", "id": erg["id"]}))
    # Zweites Mal: fast nichts
    time.sleep(1.05)
    kyma.store.mem_set(SHARED, "ep:neu", {"text": "neu"})
    zweite = kyma.tu(kyma.sicherung.sichern())
    assert zweite["uebertragen"] < erg["uebertragen"] / 3 and zweite["erinnerungen"] == 301
    st = kyma.sicherung.status()
    assert len(st["verlauf"]) == 2 and st["letzte"]["id"] == zweite["id"] and st["fehler"] == ""
    [fremd] = aris.sicherung.status()["fremde"]
    assert fremd["partner"] == "KYMA" and fremd["anzahl"] == 2 and fremd["erinnerungen"] == 301
    assert not (kyma.sicherung.basis / "aufnahme").exists()


def test_probe_besteht_und_meldet_schaden(paar):
    kyma, aris = paar
    kyma.im_hintergrund("sichern")
    kyma.im_hintergrund("proben")
    probe = kyma.sicherung.status()["probe"]
    assert probe["ok"], probe
    assert probe["erinnerungen"] == 300 and [s["was"] for s in probe["schritte"]] == [
        "Prüfsummen", "Datenbanken", "Gedächtnis", "Einstellungen", "Versionen der Skripte"]
    assert not (kyma.sicherung.basis / "probe").exists() and not (kyma.sicherung.basis / "bloecke").exists()
    assert not kyma.sicherung.probe_faellig()
    # Ein beschädigter Block beim Partner fällt auf und wird mit der nächsten Sicherung ersetzt
    lager = aris.sicherung.lager
    summe = _pfade(aris)["daten/dialog-bilder/a.jpg"]["b"][1]
    lager._block(lager._ort("KYMA"), summe).write_bytes(b"kaputt")
    kyma.im_hintergrund("proben")
    probe = kyma.sicherung.status()["probe"]
    assert not probe["ok"] and "beschädigt" in probe["fehler"] and kyma.sicherung.probe_faellig()
    time.sleep(1.05)
    kyma.im_hintergrund("sichern")
    kyma.im_hintergrund("proben")
    assert kyma.sicherung.status()["probe"]["ok"]


def test_fortschritt_fuer_den_balken(paar, monkeypatch):
    """Erste Sicherung ohne Schätzung (unbestimmt), danach steigende Anteile 0…1 – auch beim Zurückholen."""
    kyma, _ = paar
    werte: list = []
    original = kyma.sicherung._fortschritt

    def merken(text, anteil=None):
        original(text, anteil)
        werte.append((kyma.sicherung.laeuft["was"], kyma.sicherung.laeuft["anteil"]))
    monkeypatch.setattr(kyma.sicherung, "_fortschritt", merken)
    kyma.im_hintergrund("sichern")
    assert werte[0] == ("sichern", 0.01) and ("sichern", None) in werte
    for was in ("sichern", "proben"):
        werte.clear()
        time.sleep(1.05)                                          # neue Kennung für die zweite Sicherung
        kyma.im_hintergrund(was)
        anteile = [a for w, a in werte if w == was]
        assert None not in anteile and anteile == sorted(anteile) and 0 < anteile[-1] <= 1, (was, anteile)
        assert len(set(anteile)) >= 3, (was, anteile)             # der Balken bewegt sich wirklich
    assert kyma.sicherung.status()["probe"]["ok"] and kyma.sicherung.laeuft is None


def test_unvollstaendige_erinnerungen_fallen_auf(paar):
    kyma, _ = paar
    kyma.tu(kyma.sicherung.sichern())
    ordner = kyma.sicherung.basis / "probe"
    v = kyma.tu(kyma.sicherung._zurueckholen("ARIS", "", ordner))
    db = sqlite3.connect(ordner / "daten/lifespace.sqlite")
    db.execute("DELETE FROM memory WHERE key='ep:7'")
    db.commit()
    db.close()
    [schlecht] = [s for s in si.pruefen(ordner, v) if not s["ok"]]
    assert schlecht["was"] == "Gedächtnis" and "299 statt 300" in schlecht["text"]


def test_abriss_wird_fortgesetzt(paar, monkeypatch):
    kyma, aris = paar
    echt, n = kyma.verbund.anfrage, [0]

    async def wacklig(an, methode, daten):
        if daten["aktion"] == "bloecke":
            n[0] += 1
            if n[0] == 2 or n[0] > 4:
                raise VerbundFehler("ARIS nicht erreichbar", 502)
        return await echt(an, methode, daten)
    kyma.sicherung._anfrage = wacklig
    kyma.im_hintergrund("sichern")
    st = kyma.sicherung.status()
    assert "nicht erreichbar" in st["fehler"] and st["letzte"] is None and aris.sicherung.lager.liste("KYMA") == []
    schon_da = aris.sicherung.lager.belegt()
    assert schon_da > 100_000
    kyma.sicherung._anfrage = echt
    erg = kyma.tu(kyma.sicherung.sichern())
    assert erg["uebertragen"] <= aris.sicherung.lager.belegt() - schon_da and kyma.sicherung.status()["fehler"] == ""


def _wiederherstellen(r: Rechner, **kw) -> dict:
    kennung = r.tu(r.sicherung.liste())["sicherungen"][-1]["id"]
    r.im_hintergrund("wiederherstellen", id=kennung, **kw)
    r.store.close()
    assert r.neustarts, r.sicherung.status()["wiederherstellung"]
    assert si.anwenden(r.cfg) is True
    r.oeffnen()
    return r.sicherung.status()["wiederherstellung"]


def test_wiederherstellen_auf_leerem_rechner(paar, tmp_path):
    """Datenträger defekt: neue Installation mit Name, Partner und Schlüssel – danach ist alles wieder da."""
    kyma, aris = paar
    kyma.tu(kyma.sicherung.sichern())
    feed_alt = kyma.store.feed_kennung()
    (tmp_path / "ersatz").mkdir()
    neu = Rechner(tmp_path / "ersatz", "KYMA", "ARIS", aris.netz, ziel="ARIS")
    neu.store.mem_set(SHARED, "ep:leer", {"text": "frisch installiert"})
    db = sqlite3.connect(neu.cfg.db_path)
    db.executescript("CREATE TABLE llm_usage (id INTEGER PRIMARY KEY, ts REAL, n INT); INSERT INTO llm_usage (ts, n) VALUES (150, 1);")
    db.close()
    erg = _wiederherstellen(neu)
    try:
        assert erg["ok"] and erg["erinnerungen"] == 300 and erg["dauer_s"] < 60
        assert neu.store.mem_get(SHARED, "ep:7")["text"].startswith("Erinnerung 7") and neu.store.mem_get(SHARED, "ep:leer") is None
        assert neu.store.feed_kennung() != feed_alt                    # die Partner holen alles frisch
        main = neu.cfg.life_space_dir / "geist/main.py"
        assert main.read_text() == "print('Grüße')\n" and main.stat().st_mode & 0o777 == 0o775
        assert (neu.cfg.life_space_dir / "geist/leer").is_dir()
        assert (neu.cfg.data_dir / "stimmprofil.json").stat().st_mode & 0o777 == 0o600
        assert load(neu.cfg.config_path, neu.cfg.secrets_path).llm.api_key == "geheim-123"
        assert (neu.cfg.data_dir / "web-anmeldung.json").read_text() == '{"passwort": "hash"}'
        log = subprocess.run(["git", "--git-dir", str(neu.cfg.git_dir), "log", "--format=%s"], capture_output=True, text=True)
        assert log.stdout.strip() == "eins"
        assert sqlite3.connect(neu.cfg.db_path).execute("SELECT ts, n FROM llm_usage ORDER BY ts").fetchall() == [(100, 7), (150, 1)]
        # Aufgeräumt, der bisherige Stand liegt daneben, ein weiterer Start ändert nichts
        assert not (neu.sicherung.basis / "neu").exists() and not (neu.sicherung.basis / "auftrag.json").exists()
        alt = sqlite3.connect(neu.sicherung.basis / erg["vorher"] / "daten/lifespace.sqlite")
        assert alt.execute("SELECT COUNT(*) FROM memory WHERE key='ep:leer'").fetchone()[0] == 1
        assert si.anwenden(neu.cfg) is False
    finally:
        neu.store.close()


def test_wiederherstellen_ohne_einstellungen(paar):
    kyma, _ = paar
    kyma.tu(kyma.sicherung.sichern())
    kyma.cfg.config_path.write_text('[llm]\nprovider = "fake"\nmodel = "neu"\n')
    (kyma.cfg.data_dir / "web-anmeldung.json").write_text("neu")
    (kyma.cfg.life_space_dir / "spaeter").mkdir()
    kyma.store.mem_set(SHARED, "ep:spaeter", {"text": "x"})
    assert _wiederherstellen(kyma, konfiguration=False)["ok"]
    assert 'model = "neu"' in kyma.cfg.config_path.read_text() and (kyma.cfg.data_dir / "web-anmeldung.json").read_text() == "neu"
    assert kyma.store.mem_get(SHARED, "ep:spaeter") is None and not (kyma.cfg.life_space_dir / "spaeter").exists()
    assert (kyma.cfg.data_dir / "modelle/gross.bin").exists()         # Ausgelassenes bleibt unberührt


def test_misslungenes_einsetzen_bringt_den_alten_stand_zurueck(paar, monkeypatch):
    kyma, _ = paar
    kyma.tu(kyma.sicherung.sichern())
    kyma.store.mem_set(SHARED, "ep:spaeter", {"text": "x"})
    (kyma.cfg.life_space_dir / "geist/main.py").write_text("neuer")
    kyma.cfg.config_path.write_text('[llm]\nprovider = "fake"\nmodel = "neu"\n')

    def voll(*_):
        raise OSError("Datenträger voll")
    monkeypatch.setattr(si, "_verbrauch_ergaenzen", voll)               # fast am Ende
    erg = _wiederherstellen(kyma)
    assert not erg["ok"] and erg["fehler"] == "Datenträger voll"
    assert kyma.store.mem_get(SHARED, "ep:spaeter") == {"text": "x"} and kyma.store.mem_get(SHARED, "ep:7")
    assert (kyma.cfg.life_space_dir / "geist/main.py").read_text() == "neuer" and 'model = "neu"' in kyma.cfg.config_path.read_text()


def test_absturz_mitten_im_einsetzen(paar, monkeypatch):
    """Der Prozess stirbt, während ersetzt wird: Der nächste Start macht es fertig, der alte Stand bleibt vollständig."""
    kyma, _ = paar
    kyma.tu(kyma.sicherung.sichern())
    kyma.store.mem_set(SHARED, "ep:spaeter", {"text": "x"})
    kyma.im_hintergrund("wiederherstellen", id=kyma.sicherung.status()["letzte"]["id"])
    kyma.store.close()

    class Absturz(BaseException):
        pass

    def stirbt(*_):
        raise Absturz
    with monkeypatch.context() as m:
        m.setattr(si, "_verbrauch_ergaenzen", stirbt)
        with pytest.raises(Absturz):
            si.anwenden(kyma.cfg)
    assert si.anwenden(kyma.cfg) is True
    kyma.oeffnen()
    erg = kyma.sicherung.status()["wiederherstellung"]
    assert erg["ok"] and kyma.store.mem_get(SHARED, "ep:spaeter") is None and kyma.store.mem_get(SHARED, "ep:7")
    alt = sqlite3.connect(kyma.sicherung.basis / erg["vorher"] / "daten/lifespace.sqlite")
    assert alt.execute("SELECT COUNT(*) FROM memory WHERE key='ep:spaeter'").fetchone()[0] == 1


def test_neuere_version_und_unbekannte_kennung(paar):
    kyma, _ = paar
    kyma.sicherung.version = "0.12.0"
    kyma.tu(kyma.sicherung.sichern())
    kyma.sicherung.version = "0.11.66"
    kyma.im_hintergrund("wiederherstellen", id=kyma.sicherung.status()["letzte"]["id"])
    assert "erst aktualisieren" in kyma.sicherung.status()["wiederherstellung"]["fehler"] and not kyma.neustarts
    kyma.im_hintergrund("wiederherstellen", id="20200101-000000")
    assert "gibt es nicht" in kyma.sicherung.status()["wiederherstellung"]["fehler"] and not kyma.neustarts


def test_aufbewahrung(paar):
    kyma, aris = paar
    lager = aris.sicherung.lager
    kyma.tu(kyma.sicherung.sichern())
    ort = lager._ort("KYMA") / "sicherungen"
    vorlage = lager.liste("KYMA")[0]
    for tag in range(1, 7):                                             # sechs ältere mit einem Block, den nur sie brauchen
        kennung = f"202601{tag:02d}-030000"
        (ort / f"{kennung}.json").write_text(json.dumps({**vorlage, "id": kennung, "ts": time.time() - (50 - tag) * 86400}))
    uebrig = lager._block(lager._ort("KYMA"), "c" * 64)
    uebrig.parent.mkdir(exist_ok=True)
    uebrig.write_bytes(b"x")
    frisch = lager._block(lager._ort("KYMA"), "d" * 64)
    frisch.parent.mkdir(exist_ok=True)
    frisch.write_bytes(b"x")
    os.utime(uebrig, (1, 1))
    erg = asyncio.run(lager.bearbeiten("KYMA", {"aktion": "beginn", "behalten_tage": 30}))
    assert [s["id"] for s in erg["sicherungen"]] == [vorlage["id"], "20260106-030000", "20260105-030000"]     # nie weniger als drei
    assert not uebrig.exists() and frisch.exists()
    kyma.im_hintergrund("proben")
    assert kyma.sicherung.status()["probe"]["ok"]


@pytest.mark.parametrize("aenderung, meldung", [
    ({"annehmen": False}, "abgeschaltet"), ({"annehmen_max_gb": 0}, "Grenze"), (None, "pausiert"), ("aus", "Verbund")])
def test_partner_lehnt_ab(paar, aenderung, meldung):
    kyma, aris = paar
    if aenderung is None:
        aris.pausiert = True
    elif aenderung == "aus":
        kyma.cfg.verbund.aktiv = False
    else:
        for k, v in aenderung.items():
            setattr(aris.cfg.sicherung, k, v)
    kyma.im_hintergrund("sichern")
    st = kyma.sicherung.status()
    assert meldung in st["fehler"] and st["letzte"] is None and not st["laeuft"]


def test_partner_ohne_diese_funktion(paar):
    kyma, aris = paar
    aris.verbund.sicherung = None
    kyma.im_hintergrund("sichern")
    assert "neue Version" in kyma.sicherung.status()["fehler"]


def test_lager_weist_unsinn_ab(paar):
    _, aris = paar
    lager = aris.sicherung.lager
    for daten in ({"aktion": "bloecke", "bloecke": {"../x": ""}}, {"aktion": "bloecke", "bloecke": {"a" * 64: "eA=="}},
                  {"aktion": "fehlende", "summen": "x"}, {"aktion": "abschluss", "id": "../../x", "verzeichnis": ["a" * 64]},
                  {"aktion": "abschluss", "id": "20260101-000000", "verzeichnis": ["a" * 64]}, {"aktion": "loeschen"}):
        with pytest.raises(VerbundFehler):
            asyncio.run(lager.bearbeiten("KYMA", daten))
    for pfad in ("daten/../../x", "/etc/x", "daten", "fremd/x", "daten//x"):
        with pytest.raises(ValueError):
            si.verzeichnis_lesen(json.dumps({"eintraege": [{"p": pfad, "m": 0o644, "b": []}]}).encode())
    import zlib
    with pytest.raises(ValueError):                                     # Packbombe
        si._entpacken(zlib.compress(b"0" * 10_000_000), "a" * 64)


def test_zeitplan(paar):
    kyma, _ = paar
    s, jetzt = kyma.sicherung, time.time()
    s.jetzt = lambda: datetime.fromtimestamp(jetzt).replace(hour=12, minute=0)
    heute = s.jetzt().replace(hour=3, minute=30, second=0, microsecond=0).timestamp()
    assert s.faellig()
    s._merken(letzte={"ts": heute + 60, "ziel": "Aris"})
    assert not s.faellig()
    s._merken(letzte={"ts": heute - 3600, "ziel": "ARIS"})               # vor dem letzten Termin: nachholen
    assert s.faellig()
    s.jetzt = lambda: datetime.fromtimestamp(heute - 60)
    assert not s.faellig()
    s._merken(letzte={"ts": heute + 60, "ziel": "NOVA"})
    assert s.faellig()                                                  # anderes Ziel: dort liegt noch nichts

    s._merken(probe={"ok": True, "ts": jetzt})

    async def ablauf():
        gestartet = []
        s.starten = gestartet.append
        s.einmal()
        s.einmal()                                                      # nach einem Versuch erst nach der Pause wieder
        kyma.cfg.sicherung.aktiv = False
        s._naechster_versuch = 0
        s.einmal()
        kyma.cfg.sicherung.aktiv, kyma.pausiert = True, True
        s.einmal()
        return gestartet
    assert asyncio.run(ablauf()) == ["sichern"]


def test_einstellungen(tmp_path):
    cfg = Config(config_path=tmp_path / "controller.toml", secrets_path=tmp_path / "secrets.toml")
    cfg.config_path.write_text('[llm]\nprovider = "fake"\n')
    with pytest.raises(ValueError, match="kein Partner"):
        settings.save(cfg, {"sicherung": {"aktiv": True, "ziel": "ARIS"}})
    for falsch in ({"uhrzeit": "25:00"}, {"behalten_tage": 0}, {"probe_tage": "x"}, {"annehmen_max_gb": 0}):
        with pytest.raises(ValueError):
            settings.save(cfg, {"sicherung": falsch})
    assert cfg.config_path.read_text() == '[llm]\nprovider = "fake"\n'
    erg = settings.save(cfg, {"system": {"name": "KYMA"}, "verbund": {"partner": {"ARIS": {"url": "https://aris.ts.net"}}},
                              "sicherung": {"aktiv": True, "ziel": "aris", "uhrzeit": "4:05", "behalten_tage": 60}})
    assert erg[-4].uhrzeit == "04:05" and load(cfg.config_path, cfg.secrets_path).sicherung == erg[-4]
    cfg.sicherung = erg[-4]
    assert settings.current(cfg)["sicherung"]["ziel"] == "aris"
    with pytest.raises(ValueError, match="Ziel der Sicherung"):           # das Ziel lässt sich nicht versehentlich entfernen
        settings.save(cfg, {"verbund": {"partner_entfernen": ["ARIS"]}})


def test_admin_methoden(make_config, controller_factory, tmp_path):
    from controller.ipc import RpcError
    cfg = make_config()
    cfg.config_path, cfg.secrets_path = tmp_path / "controller.toml", tmp_path / "secrets.toml"
    rc = controller_factory(cfg)
    assert rc.run(rc.controller.call_admin("controller.status"))["sicherung"]["aktiv"] is False
    assert rc.run(rc.controller.call_admin("sicherung.status"))["annehmen"] is True
    for methode, werte, meldung in (
            ("sicherung.starten", {}, "Kein Ziel"), ("sicherung.starten", {"was": "wiederherstellen"}, "sichern oder proben"),
            ("sicherung.liste", {}, "Kein Ziel"), ("sicherung.wiederherstellen", {}, "id der Sicherung"),
            ("sicherung.wiederherstellen", {"id": "20260101-000000"}, "Kein Ziel")):
        with pytest.raises(RpcError, match=meldung):
            rc.run(rc.controller.call_admin(methode, werte))
