"""Weniger Tokens ohne schlechtere Arbeit (0.12.0): Kontext der Zielschritte, Verbesserungen mit vielen Prüfungen."""

import json
import subprocess
import sys
from pathlib import Path

from lifespace import kognition as kg

from tests.test_ziele import lade

ROOT = Path(__file__).resolve().parent.parent


def test_passende_faehigkeiten_statt_aller_namen():
    liste = [{"name": f"egal_{i}", "beschreibung": "etwas ganz anderes"} for i in range(150)]
    liste += [{"name": "go_regelcheck", "beschreibung": "Prüft eine Go-Partie auf Regelverstöße", "aufruf": "(datei='partie.txt')"}]
    text = kg.faehigkeiten_fuer("Die letzte Partie auf Regelverstöße prüfen", liste)
    assert "go_regelcheck(datei='partie.txt')" in text and "egal_3" not in text and "150 weitere" in text
    assert "egal_7" in kg.faehigkeiten_fuer("Meilenstein 1 hat egal_7 gebaut", liste)          # genannte immer
    assert kg.faehigkeiten_fuer("x", []) == "Vorhandene Fähigkeiten: keine"


def test_wenige_einsichten_sind_die_passenden(monkeypatch):
    alle = [{"key": f"einsicht:{i}", "text": f"Allgemeine Regel {i}", "stimmen": 9 - i} for i in range(8)] + [
        {"key": "einsicht:z", "text": "Wetterdaten zuerst bei Open-Meteo suchen", "stimmen": 1}]
    monkeypatch.setattr(kg, "einsichten", lambda n=12: alle[:n])
    assert kg.passende_einsichten("Wetterdaten für morgen", 2)[0]["key"] == "einsicht:z"
    assert [e["key"] for e in kg.passende_einsichten("Wetterdaten", 8)] == [f"einsicht:{i}" for i in range(8)]


def skill(n):
    return "BESCHREIBUNG = 'x'\n\ndef ausfuehren(a=1):\n    return {'a': a}\n\ndef test():\n" + "".join(f"    assert ausfuehren({i})['a'] == {i}\n" for i in range(n))


def messwert(tmp_path, n):
    (tmp_path / "skills").mkdir(exist_ok=True)
    (tmp_path / "skills/x.py").write_text(skill(n))
    aus = subprocess.run([sys.executable, str(ROOT / "examples/faehigkeiten/test.py")], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    return json.loads(aus.splitlines()[-1])["messwert"]


def test_gut_gepruefte_faehigkeiten_bleiben_verbesserbar(tmp_path):
    werte = [messwert(tmp_path, n) for n in (19, 20, 24, 31)]
    assert werte == sorted(set(werte)) and werte[-1] < 1.5         # eine neue Fähigkeit lohnt immer mehr als viele assert


def test_zu_wenig_pruefungen_faellt_schon_in_der_werkstatt_auf(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "test.py").write_text("")
    f = lade("faehigkeiten")
    gesagt = []

    def arbeite(prompt, dateien, *, pruefen, **kw):
        gesagt.append(pruefen({"skills/x.py": skill(3) + "# neu\n"}, "OK  x: ok (3 assert)", None))
        gesagt.append(pruefen({"skills/x.py": skill(6)}, "OK  x: ok (6 assert)", None))
        return {"status": "fertig", "grund": "", "dateien": {"skills/x.py": skill(6)}, "schritte": 1, "tokens": 1, "dauer_s": 1}
    monkeypatch.setattr(f.lifespace.programmierer, "arbeite", arbeite)
    assert f.programmieren("Verbessere x", {"skills/x.py": skill(5)}, lambda n, c: "")[0] == "x"
    assert "mindestens 3 weiteren" in gesagt[0] and gesagt[1] == ""
