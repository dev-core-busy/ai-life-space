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
    gesendet = []
    monkeypatch.setattr(a.lifespace.events, "publish", lambda topic, daten=None, **k: gesendet.append((topic, daten)))
    monkeypatch.setattr(a.lifespace.process, "list", lambda: [{"name": n, "running": True} for n in a.DAUERLAEUFER])
    selbst["_gesendet"] = gesendet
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
    assert selbst["antrieb"]["bedarf_roh"]["kontakt"] == 0.501
    assert selbst["antrieb"]["kontakt_zuletzt"] == {"mensch": 0.0, "verbund": JETZT - 60}


def test_antrieb_merkt_gespraech_ausserhalb_des_fensters(monkeypatch):
    # Das letzte Gespräch ist nicht mehr unter den letzten Episoden, steht aber im gemerkten Zustand
    vorher = {"kontakt_zuletzt": {"mensch": JETZT - 3 * 3600, "verbund": "kaputt"}}
    a, selbst = vorbereiten(monkeypatch, [{"typ": "gedanke", "erstellt": JETZT - 10}], vorher)
    a.main()
    assert selbst["antrieb"]["bedarf_roh"]["kontakt"] == 0.25
    assert selbst["antrieb"]["kontakt_zuletzt"]["verbund"] == 0.0


def test_gewoehnung_macht_chronischen_mangel_wieder_unterscheidbar():
    a = lade()
    assert a.gefuehlt(1.0, 1.0) == 0.8                       # chronisch am Anschlag: spürbar, aber nicht 1,0
    assert a.gefuehlt(0.5, 1.0) < 0.35                       # Besserung hebt sich deutlich ab
    assert a.gefuehlt(0.8, 0.3) > 0.85                       # plötzlicher Mangel wiegt mehr als sein Rohwert
    b = a.basis_neu(1.0, 0.0, 24 * 3600)                     # nach einer Zeitkonstante ~63 % angepasst
    assert 0.3 < b < 0.4 and a.basis_neu("kaputt", 0.4, 60) == 0.4


def test_ohne_grenze_nicht_erschoepft():
    e = lade().erschoepfung
    verbrauch = {"hour": {"tokens": 250_000}}
    assert e({"verbrauch": verbrauch, "limits": {"tokens_per_hour": 0, "tokens_per_day": 0}}) == 0.0
    assert e({"verbrauch": verbrauch, "limits": {"tokens_per_hour": 0}, "auslastung": 0.125}) == 0.125     # der Controller misst
    assert e({"verbrauch": verbrauch, "limits": {"tokens_per_hour": 500_000}}) == 0.5                      # älterer Controller
    assert e({"verbrauch": verbrauch, "limits": {"tokens_per_day": 2_400_000}}) == 1.0
    for kaputt in (None, {}, {"verbrauch": 3, "limits": {"tokens_per_hour": 5}}, {"auslastung": "viel"}):
        assert e(kaputt) == 0.0


def test_lebensfaehigkeit_aus_kontingent_und_dauerlaeufern():
    a = lade()
    alle = set(a.DAUERLAEUFER)
    v = {"verbrauch": {"day": {"tokens": 900}}, "limits": {"tokens_per_day": 1000}}
    assert a.lebensfaehigkeit(v, alle)["wert"] == 0.1
    assert a.lebensfaehigkeit({"verbrauch": {}, "limits": {}}, alle)["wert"] == 1.0
    assert a.lebensfaehigkeit(None, alle - {"geist", "strom", "vorhersage"})["wert"] == 0.5
    assert a.lebensfaehigkeit({"verbrauch": "kaputt", "limits": 3}, alle)["wert"] == 1.0


def test_blockade_meldet_lange_unerfuellten_bedarf_einmal(monkeypatch):
    vorher = {"zeit": JETZT - 60, "gesaettigt": {"wachstum": JETZT - 25 * 3600}}
    a, selbst = vorbereiten(monkeypatch, [], vorher)       # keine Vorhaben → Wachstum roh 1,0
    a.main()
    themen = [t for t, _ in selbst["_gesendet"]]
    assert "reflexion.anstoss" in themen and selbst["antrieb"]["gesaettigt"]["wachstum"] == JETZT - 25 * 3600
    selbst["_gesendet"].clear()
    a.main()                                                # gleich danach: nicht noch einmal
    assert "reflexion.anstoss" not in [t for t, _ in selbst["_gesendet"]]
    assert len(selbst["antrieb"]["verlauf"]) == 1           # stündlich, nicht minütlich


def test_lebensfaehigkeit_bremst_neugier(monkeypatch):
    from lifespace import kognition as kg
    werte = {"antrieb": {"lebensfaehigkeit": {"wert": 0.1}}}
    monkeypatch.setattr(kg, "selbst", lambda feld, standard=None: werte.get(feld, standard))
    assert kg.lebensfaehigkeit() == 0.1 and not kg.lebensfaehig()
    werte["antrieb"] = {"lebensfaehigkeit": {"wert": "viel"}}
    assert kg.lebensfaehigkeit() == 1.0                      # fremdbeschreibbar: Unsinn bremst nicht und erlaubt nichts
