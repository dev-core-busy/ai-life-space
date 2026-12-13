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
