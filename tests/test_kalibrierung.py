"""Kalibrierung der Metakognition (SDK) und Strategiewahl des Aufmerksamkeitsschemas – ohne Controller."""

import importlib.util
import random
from pathlib import Path

import pytest

from lifespace import kalibrierung

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def speicher(monkeypatch):
    daten: dict = {}
    monkeypatch.setattr(kalibrierung.memory, "get", lambda k, d=None, geteilt=False: daten.get(k, d))
    monkeypatch.setattr(kalibrierung.memory, "set", lambda k, v, geteilt=False: daten.__setitem__(k, v))
    return daten


def test_kalibrierung_lernt_ueberschaetzung(speicher):
    """Das LLM sagt immer 0,95, liegt aber nur in 30 % richtig → kalibriert besser als roh."""
    rng = random.Random(1)
    for _ in range(150):
        kalibrierung.verbuche(0.95, rng.random() < 0.3, "selbstpruefung:x")
    m = speicher[kalibrierung.SCHLUESSEL]
    assert m["anzahl"] == kalibrierung.FENSTER and m["gesamt"] == 150
    assert m["brier_roh"] > 0.4 and m["brier"] < 0.25
    assert 0.2 < kalibrierung.kalibriert(0.95, "selbstpruefung:x") < 0.45


def test_kalibrierung_ohne_erfahrung_und_altlast(speicher):
    speicher[kalibrierung.SCHLUESSEL] = {"summe": 123.8, "anzahl": 320, "brier": 0.387}
    assert kalibrierung.kalibriert(0.7, "dialog") == 0.7          # ohne Proben: Rohschätzung
    m = kalibrierung.verbuche(0.7, True, "dialog")
    assert "summe" not in m and m["anzahl"] == 1 and m["brier"] == pytest.approx(0.09)


def lade_aufmerksamkeit(monkeypatch):
    spec = importlib.util.spec_from_file_location("aufm", ROOT / "examples/aufmerksamkeit/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "steuere", lambda typ: None)
    monkeypatch.setattr(mod, "speichere", lambda: None)
    return mod


def test_aufmerksamkeit_schlaegt_grundrate_bei_dauerfokus(monkeypatch):
    """Lange Phasen gleichen Fokus: die Strategie „bleiben“ setzt sich durch und schlägt die Grundrate."""
    mod = lade_aufmerksamkeit(monkeypatch)
    folge = (["frage"] * 6 + ["dialog"] * 4 + ["gedanke"] * 5) * 6
    for typ in folge:
        mod.broadcast({"data": {"typ": typ}})
    quote = sum(mod.treffer) / len(mod.treffer)
    verlauf = list(mod.verlauf)
    grundrate = max(verlauf.count(t) for t in set(verlauf)) / len(verlauf)
    assert len(mod.treffer) == len(verlauf) == mod.FENSTER
    assert quote > grundrate


# --- Ablauf der eigenen Auswahl: Warteschlange und Zielrunde (nach 0.12.6)

def verbreitung(typ, ts, quelle="strom", **feld):
    return {"ts": ts, "data": {"typ": typ, "quelle": quelle, "wartend": [], "ziele": 1, "zielrunde_s": 600, **feld}}


def wartet(typ, salienz, gewicht=1.0, alter_s=0, rest_s=100):
    return {"typ": typ, "salienz": salienz, "gewicht": gewicht, "alter_s": alter_s, "rest_s": rest_s}


def test_aufmerksamkeit_erwartet_das_wichtigste_wartende(monkeypatch):
    mod = lade_aufmerksamkeit(monkeypatch)
    mod.broadcast(verbreitung("ziel", 1000, "ziel.neu", wartend=[wartet("ziel", 1.1), wartet("gedanke", 0.8)]))
    assert (mod.zustand["erwartet"], mod.zustand["grund"]) == ("ziel", "warteschlange")
    mod.gewichte["ziel"] = 0.5                       # ich dämpfe „ziel“ gerade selbst – das gehört in die Vorhersage
    mod.broadcast(verbreitung("ziel", 1010, "ziel.neu", wartend=[wartet("ziel", 1.1), wartet("gedanke", 0.8)]))
    assert mod.zustand["erwartet"] == "gedanke"
    mod.broadcast(verbreitung("gedanke", 1020, wartend=[wartet("ziel", 2.0), wartet("dialog", 0.1, rest_s=None)]))
    assert mod.zustand["erwartet"] == "dialog"       # Menschen kommen immer zuerst


def test_aufmerksamkeit_rechnet_mit_dem_verfall(monkeypatch):
    """Dauert die Zielrunde gewöhnlich länger, als ein Gedanke wartet, kommt er nicht mehr dran."""
    mod = lade_aufmerksamkeit(monkeypatch)
    schlange = [wartet("gedanke", 1.5, rest_s=100), wartet("ziel", 0.7, rest_s=590)]
    mod.dauern["ziel|voll"] = mod.deque([200, 240, 300], maxlen=15)
    mod.broadcast(verbreitung("ziel", 1000, "ziel.neu", wartend=schlange))
    assert mod.zustand["erwartet"] == "ziel"


def test_aufmerksamkeit_kennt_die_zielrunde(monkeypatch):
    """Ablauf wie live: Ketten aus vier Gedanken im Abstand von 25 s, dann 150 s Pause, alle 10 min die Zielrunde."""
    mod = lade_aufmerksamkeit(monkeypatch)
    rng, ts, runde, ziel_treffer, grundtreffer = random.Random(3), 0.0, 600.0, [], 0
    folge = []
    while len(folge) < 200:
        for kette in range(4):
            typ = "gedanke" if rng.random() < 0.6 else "frage"
            folge.append(typ)
            mod.broadcast(verbreitung(typ, ts, kette=kette, zielrunde_s=max(0, runde - ts)))
            ts += 25 if kette < 3 else 150
        if ts > runde:                               # die Zielrunde fällt in die Pause
            ziel_treffer.append(mod.zustand["erwartet"] == "ziel")
            folge.append("ziel")
            mod.broadcast(verbreitung("ziel", runde + 20, "ziel.neu", zielrunde_s=600))
            ts, runde = runde + 25, runde + 620
    assert len(ziel_treffer) > 8 and sum(ziel_treffer[3:]) / len(ziel_treffer[3:]) > 0.9
    quote = sum(mod.treffer) / len(mod.treffer)
    verlauf = list(mod.verlauf)
    assert quote > max(verlauf.count(t) for t in set(verlauf)) / len(verlauf)


def test_aufmerksamkeit_lernt_laengere_denkpausen(monkeypatch):
    """Live: Der Gedankenstrom machte 540 statt 150 s Pause – sichtbar nur daran, dass jedes Mal die Zielrunde dazwischenkam."""
    mod = lade_aufmerksamkeit(monkeypatch)
    mod.dauern["strom:3|leer"] = mod.deque([150.0] * 15, maxlen=15)
    ts, erwartet = 0.0, []
    for _ in range(15):
        for kette in range(4):
            mod.broadcast(verbreitung("gedanke", ts, kette=kette, zielrunde_s=530 - 25 * kette))
            ts += 25
        erwartet.append(mod.zustand["erwartet"])
        mod.broadcast(verbreitung("ziel", ts + 440, "ziel.neu", zielrunde_s=600))
        ts += 450
    assert erwartet[-3:] == ["ziel"] * 3
    vorher = list(mod.dauern["strom:3|leer"])
    mod.broadcast(verbreitung("gedanke", ts, kette=3))
    mod.broadcast(verbreitung("ziel", ts + 60, "ziel.neu"))      # früher als gewohnt unterbrochen: sagt nichts über die Pause
    assert list(mod.dauern["strom:3|leer"]) == vorher


def test_aufmerksamkeit_verwirft_ablauf_der_nicht_trifft(monkeypatch):
    mod = lade_aufmerksamkeit(monkeypatch)
    for i in range(30):                              # angeblich wartet immer ein Bild, es kommt aber nie dran
        mod.broadcast(verbreitung("gedanke", i * 25.0, wartend=[wartet("bild", 5.0)]))
    assert (mod.zustand["erwartet"], mod.zustand["grund"]) == ("gedanke", "muster")


def test_aufmerksamkeit_vertraegt_alte_und_kaputte_daten(monkeypatch):
    mod = lade_aufmerksamkeit(monkeypatch)
    for d in ({"typ": "frage"}, {"typ": "ziel", "wartend": "x", "ziele": "viele"}, {"typ": "frage", "wartend": [3, {"typ": "ziel"}]}, None):
        mod.broadcast({"data": d})
    monkeypatch.setattr(mod.kg, "selbst", lambda *a, **k: {"ablauf_treffer": {"zielrunde": [[1, 0], "x"], "fremd": []},
                                                           "dauern": {"a": ["x", 5], "b": 3}})
    mod.lade()
    assert list(mod.ablauf_treffer["zielrunde"]) == [[1, 0]] and list(mod.dauern["a"]) == [5.0] and "b" not in mod.dauern
