"""Schlaf (Verdichten, Träumen), Prüfreiz über mehrere Proben, Störungs-Komplexität und schlankere Protokolle (0.12.0)."""

import json
import random
import time

import pytest
from lifespace import indikatoren
from lifespace import kognition as kg

from controller import moeglichkeiten
from controller.audit import Audit
from tests.test_ziele import lade

GESTERN = time.time() - 86400


@pytest.fixture
def schlaf(monkeypatch):
    s = lade("schlaf")
    m = s.speicher = {}
    mem = s.lifespace.memory
    monkeypatch.setattr(mem, "get", lambda k, d=None, geteilt=False: json.loads(json.dumps(m[k])) if k in m else d)
    monkeypatch.setattr(mem, "set", lambda k, v, geteilt=False: m.__setitem__(k, json.loads(json.dumps(v))))
    monkeypatch.setattr(mem, "delete", lambda k, geteilt=False: m.pop(k, None))
    monkeypatch.setattr(mem, "eintraege", lambda p="", n=None, geteilt=False: [(k, m[k]) for k in sorted(m) if k.startswith(p)][-(n or 10**6):])
    s.gemeldet = []
    monkeypatch.setattr(s.lifespace.events, "publish", lambda t, d=None: s.gemeldet.append((t, d)))
    monkeypatch.setattr(s.lifespace.events, "trigger", lambda: None)
    monkeypatch.setattr(kg, "erinnerungstexte", lambda es, n=300: [e["text"][:n] for e in es])
    return s


def episode(s, i, text, typ="gedanke", **mehr):
    s.speicher[f"ep:{int(GESTERN * 1000) + i}:x"] = {"text": text, "typ": typ, "erstellt": GESTERN + i / 1000, "wichtigkeit": 5, **mehr}


WETTER = ["Wetterdaten von Open-Meteo laden klappt, Antwort in 120 ms", "Wetterdaten Open-Meteo laden: Zeitzone fehlte in der Antwort",
          "Open-Meteo Wetterdaten laden braucht den Parameter timezone, sonst kommt UTC"]


def llm(s, monkeypatch, text, urteil, traum=None):
    fragen = []

    def frage(prompt, standard=None, **kw):
        fragen.append(prompt)
        kg.llm_fehler = ""
        if "Fasse sie zu EINER" in prompt:
            return {"text": text, "quellen": [0, 1, 2], "nutzen": 4}
        if "Satz für Satz" in prompt:
            return urteil
        return traum or {"traum": "Ein Brett aus Regen.", "idee": "", "neu": 1, "machbar": 1}
    monkeypatch.setattr(kg, "frage_json", frage)
    return fragen


def test_verdichten_behaelt_quellen_und_streicht_unbelegtes(schlaf, monkeypatch):
    for i, t in enumerate(WETTER):
        episode(schlaf, i, t)
    episode(schlaf, 7, "Die Wetterdaten von Open-Meteo laden wollte der Mensch", typ="dialog")
    episode(schlaf, 8, "Wetterdaten von Open-Meteo laden hat mich geprägt", wichtigkeit=9)
    llm(schlaf, monkeypatch, "Ich lade Wetterdaten von Open-Meteo und das klappt in 120 ms. Der Dienst braucht den Parameter timezone. "
        "Er kostet 99 Euro im Monat. Der Mensch freut sich darüber sehr.", {"0": "ja", "1": "ja", "2": "nein"})
    schlaf.main()
    neu = [v for k, v in schlaf.speicher.items() if k.startswith("ep:") and v.get("verdichtet")]
    assert len(neu) == 1 and neu[0]["verdichtet"] == 3 and neu[0]["typ"] == "gedanke"
    assert "timezone" in neu[0]["text"] and "99" not in neu[0]["text"] and "freut" not in neu[0]["text"]
    assert all(q in schlaf.speicher for q in neu[0]["quellen"]) and len(neu[0]["quellen"]) == 3
    assert abs(neu[0]["erstellt"] - GESTERN) < 1                                      # nicht „von heute“
    assert sum(k.startswith("ep:") for k in schlaf.speicher) == 3                       # Gespräch und Prägendes unberührt
    stand = schlaf.speicher["selbst:schlaf"]
    assert stand["fertig"] and stand["verdichtet"] == 1
    schlaf.main()                                                                       # dieselbe Nacht: kein zweiter Durchgang
    assert len(schlaf.speicher["selbst:schlaf_verlauf"]) == 1


def test_ueberwiegend_erfundenes_wird_verworfen(schlaf, monkeypatch):
    for i, t in enumerate(WETTER):
        episode(schlaf, i, t)
    llm(schlaf, monkeypatch, "Ich lade Wetterdaten von Open-Meteo ohne Mühe. Das kostet 99 Euro. Das dauert 7 Tage.", {"0": "ja"})
    schlaf.main()
    assert sorted(v["text"] for k, v in schlaf.speicher.items() if k.startswith("ep:")) == sorted(WETTER)


def test_token_mangel_unterbricht_und_die_naechste_stunde_macht_weiter(schlaf, monkeypatch):
    for i, t in enumerate(WETTER):
        episode(schlaf, i, t)

    def kein_llm(*a, **kw):
        kg.llm_fehler = "Token-Limit pro hour erreicht"
        return a[1] if len(a) > 1 else None
    monkeypatch.setattr(kg, "frage_json", kein_llm)
    schlaf.main()
    stand = schlaf.speicher["selbst:schlaf"]
    assert not stand["fertig"] and "Token-Limit" in stand["unterbrochen"] and stand["tage"] == []
    llm(schlaf, monkeypatch, "Ich lade Wetterdaten von Open-Meteo. Der Dienst braucht den Parameter timezone.", {"0": "ja", "1": "ja"})
    schlaf.main()
    assert schlaf.speicher["selbst:schlaf"]["fertig"] and schlaf.speicher["selbst:schlaf"]["verdichtet"] == 1


def test_traum_bleibt_vorstellung_und_regt_hoechstens_eine_idee_an(schlaf, monkeypatch):
    random.seed(3)
    for i in range(14):
        episode(schlaf, i, f"Wort{chr(97 + i)}eins Wort{chr(97 + i)}zwei Wort{chr(97 + i)}drei", typ="dialog")
    schlaf.speicher |= {k: {**v, "erstellt": time.time()} for k, v in list(schlaf.speicher.items())[:3]}
    llm(schlaf, monkeypatch, "", {}, {"traum": "Das Brett regnet.", "idee": "Ein Regenbrett bauen", "pruefung": "Skizze", "neu": 4, "machbar": 3})
    schlaf.main()
    traeume = {k: v for k, v in schlaf.speicher.items() if k.startswith("traum:")}
    assert traeume and all(t["realitaet"] == "vorstellung" for t in traeume.values())
    assert not any("Brett" in v["text"] for k, v in schlaf.speicher.items() if k.startswith("ep:"))
    anregungen = [d for t, d in schlaf.gemeldet if t == "neugier.anregung"]
    assert len(anregungen) == 1 and "ungeprüft" in anregungen[0]["text"]
    assert sum(bool(t.get("angeregt")) for t in traeume.values()) == 1


def test_genaues_muss_in_den_quellen_stehen(schlaf):
    q = [{"text": "Der Test mit ms5_kette lief in 3,5 s auf NORD"}]
    assert schlaf.unbelegt("ms5_kette brauchte 3,5 s auf NORD.", q) == []
    assert schlaf.unbelegt("ms6_kette brauchte 4 s bei WEST.", q) == ["ms6_kette", "4", "WEST"]


# --------------------------------------------------------------------------- Prüfstand
def test_eine_einzelne_probe_entscheidet_nicht_mehr():
    ja, nein, aus = {"rekurrent": True, "introspektion": True}, {"rekurrent": False, "introspektion": False}, {"rekurrent": False, "introspektion": None}
    assert indikatoren.zusammengenommen([nein])["rekurrent"] is False
    z = indikatoren.zusammengenommen([ja, ja, aus, nein])
    assert z["rekurrent"] is True and z["quoten"]["rekurrent"] == [2, 4]
    assert z["introspektion"] is True and z["quoten"]["introspektion"] == [2, 3]       # ohne LLM = nicht geprüft
    assert indikatoren.zusammengenommen([nein, nein, nein, ja])["rekurrent"] is False
    assert indikatoren.zusammengenommen([]) == {}


def test_stoerungs_komplexitaet():
    reiz, module = 1000.0, [f"m{i}" for i in range(6)]
    r = random.Random(2)
    ruhig = [(reiz - 60 + i * 10, m) for i in range(6) for m in module]
    alle_gleich = ruhig + [(reiz + s * 5 + 1, m) for s in range(0, 12, 2) for m in module for _ in range(2)]
    vielfaeltig = ruhig + [(reiz + s * 5 + 1, m) for s in range(12) for m in module for _ in range(2) if r.random() < 0.5]
    still = indikatoren.stoerungs_komplexitaet(ruhig, reiz)
    a, b = indikatoren.stoerungs_komplexitaet(alle_gleich, reiz), indikatoren.stoerungs_komplexitaet(vielfaeltig, reiz)
    assert still["wert"] == 0 and 0 < a["wert"] < b["wert"] and b["beteiligt"] == module


def test_erfolgsaussicht_aus_der_eigenen_bilanz():
    z = [{"quelle": "vorhaben", "kategorie": "vorhaben", "status": "gescheitert"}] * 30 + [{"quelle": "neugier", "kategorie": "wissen", "status": "erreicht"}] * 20
    assert kg.erfolgsaussicht("vorhaben", "vorhaben", z) < 0.1 < 0.9 < kg.erfolgsaussicht("neugier", "wissen", z)
    assert kg.erfolgsaussicht("neugier", "wissen", []) == 0.5


# --------------------------------------------------------------------------- Last
def test_haeufige_lesezugriffe_stehen_zusammengefasst(tmp_path):
    a = Audit(tmp_path / "a.sqlite")
    for _ in range(500):
        a.ipc("antrieb", "memory.get", "ok", 1)
    a.ipc("antrieb", "memory.get", "error", 1)
    a.ipc("geist", "llm.chat", "ok", 900)
    zeilen = a.tail(limit=10)
    assert len(zeilen) == 3 and {"anzahl": 500} in [json.loads(z["detail"]) for z in zeilen if z["detail"]]
    a._db.execute("UPDATE ipc_log SET ts = 5 WHERE method = 'llm.chat'")
    assert a.aufraeumen() == 1 and a.aufraeumen() == 0 and len(a.tail(limit=10)) == 2
    a.close()


def test_grosse_logs_behalten_ihr_ende(make_config, monkeypatch):
    from controller.sandbox import SandboxManager
    cfg = make_config()
    sb = SandboxManager.__new__(SandboxManager)
    sb.cfg = cfg
    monkeypatch.setattr(SandboxManager, "LOG_MAX", 1000)
    monkeypatch.setattr(SandboxManager, "LOG_REST", 100)
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    p = cfg.log_dir / "zugross.log"
    with open(p, "ab") as schreiber:                     # wie ein laufendes Skript
        schreiber.write(b"a" * 2000 + b"ENDE")
        schreiber.flush()
        assert "zugross" in sb.logs_kuerzen()
        schreiber.write(b"weiter")
    assert p.read_bytes() == b"weiter" and p.with_suffix(".log.1").read_bytes().endswith(b"ENDE")
    p.unlink()
    p.with_suffix(".log.1").unlink()


def test_moeglichkeiten_nennen_fehlendes_bildverstaendnis():
    llm = lambda sieht: next(a for a in moeglichkeiten.erstellen({}, [], [], llm_sieht=sieht)["angebot"] if a["kennung"] == "llm")  # noqa: E731
    assert "NICHT" in llm(False)["was"] and "auch Bilder" in llm(True)["was"]
