"""Zielbearbeitung (geist), Abschalten kaputter Fähigkeiten (faehigkeiten), Machbarkeit (neugier)."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def lade(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_test", ROOT / f"examples/{name}/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Speicher(dict):
    def get(self, key, default=None, geteilt=False):  # noqa: A003 – wie lifespace.memory.get
        return super().get((geteilt, key), default)

    def set(self, key, wert, geteilt=False):  # noqa: A003
        self[(geteilt, key)] = wert


def geist_vorbereiten(monkeypatch, plaene, max_schritte=2):
    g = lade("geist")
    mem = Speicher()
    mem.set("ziel:t1", {"text": "Drei Wolkenarten herausfinden", "status": "offen", "quelle": "neugier",
                        "kategorie": "wissen", "erstellt": 1}, geteilt=True)
    for attr, fn in (("get", mem.get), ("set", mem.set)):
        monkeypatch.setattr(g.lifespace.memory, attr, fn)
    monkeypatch.setattr(g.lifespace.events, "publish", lambda *a, **k: None)
    for attr, fn in (("selbst", lambda f, d=None: d), ("kontextblock", lambda *a, **k: ""),
                     ("zaehle", lambda *a, **k: None), ("merke", lambda *a, **k: None)):
        monkeypatch.setattr(g.kg, attr, fn)
    prompts, aufrufe = [], []
    it = iter(plaene)

    def frage_json(prompt, standard):
        prompts.append(prompt)
        return next(it, standard)
    monkeypatch.setattr(g.kg, "frage_json", frage_json)
    monkeypatch.setattr(g.kg, "eingeschaltet", lambda dienst: True)
    monkeypatch.setattr(g, "werkzeug", lambda aktion, eingabe: aufrufe.append(aktion) or f"ok:{aktion}")
    k = {"daten": {"key": "ziel:t1"}}
    st = {"max_schritte": max_schritte}
    return g, mem, k, st, prompts, aufrufe


def test_aktion_erkennen():
    g = lade("geist")
    assert g.aktion_erkennen("merkem") == "merken"
    assert g.aktion_erkennen("faehigkiet") == "faehigkeit"
    assert g.aktion_erkennen("faehigkeit({'name': 'x'})") == "faehigkeit"
    assert g.aktion_erkennen("Suchen") == "suchen"
    assert g.aktion_erkennen("warte_auf_controller_validierung") is None
    assert g.aktion_erkennen(None) is None


def test_fehlaufrufe_und_merken_kosten_keinen_schritt(monkeypatch):
    plaene = [None, {"aktion": "zaubern"}, {"aktion": "merkem", "eingabe": "a"},
              {"aktion": "merken", "eingabe": "b"}, {"aktion": "suchen", "eingabe": "Wolken"},
              {"aktion": "fertig", "eingabe": "Cumulus, Stratus, Cirrus", "erreicht": True}]
    g, mem, k, st, _, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "erreicht" and z["ergebnis"].startswith("Cumulus")
    assert aufrufe == ["merken", "merken", "suchen"] and "protokoll" not in z


def test_merken_nur_begrenzt_frei(monkeypatch):
    plaene = [{"aktion": "merken", "eingabe": str(i)} for i in range(6)]
    g, mem, k, st, _, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    g.ziel_verfolgen(k, st)
    assert aufrufe == ["merken"] * g.MERKEN_FREI          # weitere gesperrt und als Schritt gezählt
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and any("merken gesperrt" in p for p in z["protokoll"])


def test_ziel_wird_unterbrochen_fortgesetzt_und_scheitert_erst_spaet(monkeypatch):
    plaene = [{"aktion": "suchen", "eingabe": f"runde{i}"} for i in range(20)]
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and z["runden"] == 1 and len(z["protokoll"]) == 2
    n = len(prompts)
    g.ziel_verfolgen(k, st)                                # Fortsetzung kennt die frühere Runde
    assert "Aus früheren Runden" in prompts[n] and "runde0" in prompts[n]
    assert mem.get("ziel:t1", geteilt=True)["status"] == "unterbrochen"
    for _ in range(g.ZIEL_RUNDEN - 2):
        g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "gescheitert" and z["runden"] == g.ZIEL_RUNDEN and "protokoll" not in z


def test_fremdes_protokoll_wird_gefiltert(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [{"aktion": "fertig", "eingabe": "x"}])
    z = mem.get("ziel:t1", geteilt=True)
    z.update({"status": "unterbrochen", "protokoll": [{"boese": 1}, "1. echter Schritt"], "runden": "kaputt"})
    g.ziel_verfolgen(k, st)
    assert "1. echter Schritt" in prompts[0] and "boese" not in prompts[0]
    assert mem.get("ziel:t1", geteilt=True)["status"] == "erreicht"


def faehigkeiten_vorbereiten(monkeypatch, tmp_path, code):
    f = lade("faehigkeiten")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "kaputt.py").write_text(code)
    mem = Speicher()
    for attr, fn in (("get", mem.get), ("set", mem.set)):
        monkeypatch.setattr(f.lifespace.memory, attr, fn)
    ereignisse = []
    monkeypatch.setattr(f.lifespace.events, "publish", lambda t, d: ereignisse.append((t, d)))

    def retire(pfade, grund=""):                 # wie der Controller: nach abgeschaltet/ verschieben
        for rel in pfade:
            ziel = tmp_path / "abgeschaltet" / rel
            ziel.parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).rename(ziel)
        return {"status": "abgeschaltet"}
    monkeypatch.setattr(f.lifespace.self, "retire", retire)
    for attr in ("zaehle", "merke", "setze_selbst"):
        monkeypatch.setattr(f.kg, attr, lambda *a, **k: None)
    return f, ereignisse


def test_leer():
    f = lade("faehigkeiten")
    for wert in (None, {}, [], "", 0, {"score": 0.0, "n": 0}, {"a": {"b": []}}):
        assert f.leer(wert), wert
    for wert in (False, {"valid": False}, 3, "x", {"n": 0, "werte": [1]}):
        assert not f.leer(wert), wert


def test_kaputte_faehigkeit_wird_abgeschaltet(monkeypatch, tmp_path):
    f, ereignisse = faehigkeiten_vorbereiten(
        monkeypatch, tmp_path, 'BESCHREIBUNG = "x"\n\ndef ausfuehren(**a):\n    raise ValueError("kaputt")\n')
    for _ in range(f.FEHLER_MAX - 1):
        f.ausfuehren({"name": "kaputt", "auftrag": "a"})
    assert (tmp_path / "skills" / "kaputt.py").exists()
    f.ausfuehren({"name": "kaputt", "auftrag": "b"})
    assert not (tmp_path / "skills" / "kaputt.py").exists()
    assert (tmp_path / "abgeschaltet" / "skills" / "kaputt.py").exists()      # verschoben, nicht gelöscht
    letztes = [d for t, d in ereignisse if t == "faehigkeit.ergebnis"][-1]
    assert "abgeschaltet" in letztes and letztes["auftrag"] == "b"
    assert any(t == "faehigkeit.abgeschaltet" for t, _ in ereignisse)


def test_leere_ergebnisse_schalten_ab_brauchbares_setzt_zurueck(monkeypatch, tmp_path):
    f, _ = faehigkeiten_vorbereiten(
        monkeypatch, tmp_path,
        'BESCHREIBUNG = "x"\n\ndef ausfuehren(voll=False):\n    return {"n": 3} if voll else {"score": 0.0, "n": 0}\n')
    for _ in range(f.LEER_MAX - 1):
        f.ausfuehren({"name": "kaputt"})
    f.ausfuehren({"name": "kaputt", "argumente": {"voll": True}})       # Zähler zurück
    for _ in range(f.LEER_MAX - 1):
        f.ausfuehren({"name": "kaputt"})
    assert (tmp_path / "skills" / "kaputt.py").exists()
    f.ausfuehren({"name": "kaputt"})
    assert not (tmp_path / "skills" / "kaputt.py").exists()


def test_unbekannte_faehigkeit_zaehlt_nicht(monkeypatch, tmp_path):
    f, _ = faehigkeiten_vorbereiten(monkeypatch, tmp_path, 'BESCHREIBUNG = "x"\n\ndef ausfuehren():\n    return {"a": 1}\n')
    for _ in range(f.FEHLER_MAX + 1):
        f.ausfuehren({"name": "gibtsnicht"})
    assert not (tmp_path / "abgeschaltet").exists()


def test_neugier_machbarkeit():
    n = lade("neugier")
    for t in ("kontext.extrahieren", "kalibrierung.validieren", "Validierungszyklus für ziel:bf71736801 starten",
              "Fehlende session_id ergänzen", "Anfangsgewissheit auf 0,20 reduzieren", "Controller-Status abfragen"):
        assert n.SELBSTBEZUG.search(t), t
    for t in ("Lerne z.B. drei Redewendungen, d.h. ihre Herkunft", "Die Geschichte der Wolkenklassifikation auf wikipedia.org",
              "Eine Python-Funktion zur Umrechnung von Temperaturen lernen"):
        assert not n.SELBSTBEZUG.search(t), t
    gut = {"text": "Drei Wolkenarten recherchieren", "erfolgskriterium": "drei Arten mit Merkmal gemerkt", "schritte": 3}
    assert n.machbar(gut, 6) is None
    assert n.machbar({**gut, "schritte": 9}, 6) == "zu_gross"
    assert n.machbar({**gut, "text": "x" * 300}, 6) == "zu_gross"
    assert n.machbar({**gut, "erfolgskriterium": " "}, 6) == "nicht_pruefbar"
    assert n.machbar({**gut, "schritte": "viele"}, 6) == "nicht_pruefbar"
    assert n.machbar({**gut, "text": "Brier-Score verbessern"}, 6) == "selbstbezug"


def test_abgeschaltetes_llm_verbraucht_keine_runde(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [])
    monkeypatch.setattr(g.kg, "eingeschaltet", lambda dienst: dienst != "llm")
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "offen" and "runden" not in z and not prompts


def test_abgeschalteter_dienst_zaehlt_nicht_gegen_eine_faehigkeit(monkeypatch):
    f, mem, an = lade("faehigkeiten"), Speicher(), {"internet": False}
    monkeypatch.setattr(f.lifespace.memory, "get", mem.get)
    monkeypatch.setattr(f.lifespace.memory, "set", mem.set)
    monkeypatch.setattr(f.kg, "eingeschaltet", lambda dienst: an.get(dienst, True))
    for _ in range(f.FEHLER_MAX + f.LEER_MAX):
        assert f.bilanz("wetter", {"fehler": "Internetzugang ist abgeschaltet"}) is None
        assert f.bilanz("wetter", {"ergebnis": {}}) is None
    an["internet"] = True
    assert [f.bilanz("wetter", {"fehler": "kaputt"}) for _ in range(f.FEHLER_MAX)][-1]


def test_gespraech_unterbricht_ein_ziel_ohne_runde_zu_kosten(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [])
    monkeypatch.setattr(g, "gespraech_wartet", lambda: True)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and z["runden"] == 0 and not prompts
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:t1"     # geht nach dem Gespräch weiter
