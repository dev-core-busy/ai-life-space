"""Antrieb: Kontakt-Bedarf aus Gesprächen mit Menschen und (abgeschwächt) aus dem Verbund."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JETZT = 1_000_000_000.0


def lade():
    spec = importlib.util.spec_from_file_location("antrieb_test", ROOT / "examples/antrieb/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def vorbereiten(monkeypatch, episoden, vorher=None):
    a = lade()
    selbst = {"antrieb": vorher} if vorher is not None else {}
    monkeypatch.setattr(a.kg, "jetzt", lambda: JETZT)
    monkeypatch.setattr(a.kg, "letzte_episoden", lambda n=20, seit=0.0: episoden)
    monkeypatch.setattr(a.kg, "ziele", lambda *a, **k: [])
    monkeypatch.setattr(a.kg, "vorhaben", lambda *a, **k: [])
    monkeypatch.setattr(a.kg, "selbst", lambda feld, standard=None: selbst.get(feld, standard))
    monkeypatch.setattr(a.kg, "setze_selbst", lambda feld, wert: selbst.__setitem__(feld, wert))
    monkeypatch.setattr(a.lifespace.llm, "verbrauch",
                        lambda: {"verbrauch": {"hour": {"tokens": 0}}, "limits": {"tokens_per_hour": 1000}})
    monkeypatch.setattr(a.lifespace.events, "publish", lambda *a, **k: None)
    return a, selbst


def test_kontakt_bedarf_verbund_abgeschwaecht():
    a = lade()
    assert a.kontakt_bedarf(0, 48) == 0.0                     # Mensch gerade eben: gestillt
    assert a.kontakt_bedarf(48, 48) == 1.0                    # niemand: voll
    assert a.kontakt_bedarf(48, 0) == a.VERBUND_BODEN         # nur Verbund: höchstens bis zum Boden
    assert a.kontakt_bedarf(48, 6) == 0.75                    # Verbund vor 6 h: halb abgeklungen
    assert a.kontakt_bedarf(3, 0) == 0.25                     # Mensch vor 3 h wiegt mehr als frischer Verbund


def test_antrieb_zaehlt_verbund(monkeypatch):
    a, selbst = vorbereiten(monkeypatch, [{"typ": "verbund", "erstellt": JETZT - 60}])
    a.main()
    assert selbst["antrieb"]["bedarf"]["kontakt"] == 0.501
    assert selbst["antrieb"]["kontakt_zuletzt"] == {"mensch": 0.0, "verbund": JETZT - 60}


def test_antrieb_merkt_gespraech_ausserhalb_des_fensters(monkeypatch):
    # Das letzte Gespräch ist nicht mehr unter den letzten Episoden, steht aber im gemerkten Zustand
    vorher = {"kontakt_zuletzt": {"mensch": JETZT - 3 * 3600, "verbund": "kaputt"}}
    a, selbst = vorbereiten(monkeypatch, [{"typ": "gedanke", "erstellt": JETZT - 10}], vorher)
    a.main()
    assert selbst["antrieb"]["bedarf"]["kontakt"] == 0.25
    assert selbst["antrieb"]["kontakt_zuletzt"]["verbund"] == 0.0
