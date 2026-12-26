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

    def keys(self, prefix="", geteilt=False):  # noqa: A003
        return sorted(k for g, k in super().keys() if g == geteilt and k.startswith(prefix))

    def erhoehen(self, key, n=1, maximum=None, geteilt=False):
        wert = self.get(key, 0, geteilt) + n
        if maximum is not None and wert > maximum:
            return None
        self.set(key, wert, geteilt)
        return wert


def geist_vorbereiten(monkeypatch, plaene, max_schritte=2):
    g = lade("geist")
    mem = Speicher()
    mem.set("ziel:t1", {"text": "Drei Wolkenarten herausfinden", "status": "offen", "quelle": "neugier",
                        "kategorie": "wissen", "erstellt": 1}, geteilt=True)
    for attr, fn in (("get", mem.get), ("set", mem.set), ("keys", mem.keys), ("erhoehen", mem.erhoehen)):
        monkeypatch.setattr(g.lifespace.memory, attr, fn)
    monkeypatch.setattr(g.lifespace.events, "publish", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "ziel_stand", lambda: {"faehigkeiten": ["wetter"], "pakete": []})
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
    monkeypatch.setattr(g.kg, "llm_fehler", "")
    monkeypatch.setattr(g.kg, "ziel_pruefen", lambda *a, **k: (True, "belegt"))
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


# --------------------------------------------------------------------------- Hartnäckigkeit
def test_zusatzrunden_nur_bei_fortschritt(monkeypatch):
    plaene = [{"aktion": "suchen", "eingabe": f"q{i}"} for i in range(40)]
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    zaehler = iter(range(1000))
    monkeypatch.setattr(g, "werkzeug", lambda aktion, eingabe: f"Neuer Fund {next(zaehler)}")
    for _ in range(g.ZIEL_RUNDEN):
        g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and z["bonus"] == 1 and "Zusatzrunde 1" in z["ergebnis"]
    g.ziel_verfolgen(k, st)
    assert mem.get("ziel:t1", geteilt=True)["bonus"] == 2
    assert f"Runde {g.ZIEL_RUNDEN + 1} von {g.ZIEL_RUNDEN + 1}" in prompts[-1]     # Zusatzrunde im Prompt sichtbar
    g.ziel_verfolgen(k, st)                                   # mehr als BONUS_RUNDEN gibt es nie
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "gescheitert" and z["runden"] == g.ZIEL_RUNDEN + g.BONUS_RUNDEN
    assert z["stand"] == {"faehigkeiten": ["wetter"], "pakete": []}   # Vergleichsbasis für einen Neuversuch


def test_keine_zusatzrunde_bei_fehlern_und_wiederholungen(monkeypatch):
    plaene = [{"aktion": "suchen", "eingabe": f"q{i}"} for i in range(40)]
    g, mem, k, st, _, _ = geist_vorbereiten(monkeypatch, plaene, max_schritte=3)
    antworten = iter(["Fehler: gesperrt", "keine Treffer", "immer dasselbe"] * 20)
    monkeypatch.setattr(g, "werkzeug", lambda aktion, eingabe: next(antworten))
    for _ in range(g.ZIEL_RUNDEN):
        g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "gescheitert" and not z.get("bonus")


def test_wiederaufnahme_reihum(monkeypatch):
    g = lade("geist")
    ziele = [{"key": f"ziel:{i}", "status": "unterbrochen", "erstellt": i, "zuletzt": 100 - i} for i in range(10)]
    ziele.append({"key": "ziel:neu", "status": "offen", "erstellt": 50})        # nie bearbeitet: nach Alter
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [z for z in ziele if z["status"] == status][-n:])
    reihe = [z["key"] for z in g.wiederaufnahme(4)]
    assert reihe == ["ziel:neu", "ziel:9", "ziel:8", "ziel:7"]              # am längsten nicht bearbeitet zuerst


def kg_vorbereiten(monkeypatch, faehigkeiten=("wetter",)):
    import lifespace.packages as pakete
    from lifespace import kognition as kg
    mem = Speicher()
    for attr, fn in (("get", mem.get), ("set", mem.set), ("keys", mem.keys), ("erhoehen", mem.erhoehen)):
        monkeypatch.setattr(kg.memory, attr, fn)
    monkeypatch.setattr(pakete, "list_installed", lambda: [{"name": "requests", "version": "1"}])
    mem.set("selbst:faehigkeiten", [{"name": n} for n in faehigkeiten], geteilt=True)
    return kg, mem


def gescheitert(kg, vor_s, **mehr):
    return {"text": "Wetter in Bonn", "status": "gescheitert", "quelle": "neugier", "erledigt": kg.jetzt() - vor_s,
            "ergebnis": "keine Wetterquelle", "stand": {"faehigkeiten": ["wetter"], "pakete": ["requests"]}, **mehr}


def test_neuversuch_nur_wenn_sich_etwas_geaendert_hat(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    tag = 86400
    assert kg.neuversuch_faellig("ziel:w", gescheitert(kg, 2 * tag)) == []           # nichts Neues
    kg, mem = kg_vorbereiten(monkeypatch, ("wetter", "wetter_api"))
    assert kg.neuversuch_faellig("ziel:w", gescheitert(kg, 3600)) == []              # zu früh
    gruende = kg.neuversuch_faellig("ziel:w", gescheitert(kg, 2 * tag))
    assert gruende == ["neue Fähigkeiten: wetter_api"]
    assert kg.neuversuch_faellig("ziel:w", gescheitert(kg, 2 * tag, neuversuche=2)) == []   # Höchstzahl
    assert kg.neuversuch_faellig("ziel:w", gescheitert(kg, 20 * tag)) == []         # zu lange her
    alt = gescheitert(kg, 2 * tag)
    alt.pop("stand")                                                                  # vor dieser Version gescheitert
    assert kg.neuversuch_faellig("ziel:w", alt) == []
    # Eine Lehre aus genau diesem Ziel zählt, eine ältere nicht
    kg, mem = kg_vorbereiten(monkeypatch)
    mem.set("einsicht:a", {"text": "Wetterdienste haben APIs", "belege": ["ziel:w"], "erstellt": kg.jetzt()}, geteilt=True)
    mem.set("einsicht:b", {"text": "alt", "belege": ["ziel:w"], "erstellt": 1}, geteilt=True)
    assert kg.neuversuch_faellig("ziel:w", gescheitert(kg, 2 * tag)) == ["Lehre: Wetterdienste haben APIs"]
    # Ein Hinweis vom Menschen wirkt sofort – auch ohne gespeicherten Stand
    alt["hinweis"], alt["erledigt"] = "Nimm open-meteo.com", kg.jetzt() - 60
    assert kg.neuversuch_faellig("ziel:w", alt) == ["Hinweis vom Menschen: Nimm open-meteo.com"]


def test_neuversuch_starten_mit_tagesgrenze(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    for i in range(kg.NEUVERSUCHE_PRO_TAG):
        z = gescheitert(kg, 2 * 86400, protokoll=["x"])
        assert kg.neuversuch_starten(f"ziel:{i}", z, ["neue Fähigkeiten: a"])
        z = mem.get(f"ziel:{i}", geteilt=True)
        assert z["status"] == "offen" and z["neuversuche"] == 1 and z["runden"] == 0
        assert "keine Wetterquelle" in z["neuversuch_kontext"] and "neue Fähigkeiten: a" in z["neuversuch_kontext"]
        assert "erledigt" not in z and "protokoll" not in z
    assert not kg.neuversuch_starten("ziel:x", gescheitert(kg, 2 * 86400), ["Lehre: y"])   # Tagesgrenze
    assert kg.neuversuch_starten("ziel:m", gescheitert(kg, 2 * 86400, quelle="mensch"), ["Lehre: y"])
    assert kg.neuversuch_starten("ziel:h", gescheitert(kg, 60, hinweis="so"), ["Hinweis vom Menschen: so"])
    assert "hinweis" not in mem.get("ziel:h", geteilt=True)               # verbraucht – löst nichts erneut aus
    assert not kg.neuversuch_starten("ziel:y", gescheitert(kg, 2 * 86400, quelle="mensch"), [])


def test_neuversuch_kennt_das_neue(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [{"aktion": "fertig", "eingabe": "ok", "erreicht": True}])
    z = mem.get("ziel:t1", geteilt=True)
    z.update({"neuversuche": 1, "neuversuch_kontext": "Neuer Versuch 1 von 2. Seitdem neu:\n- Lehre: API nutzen"})
    g.ziel_verfolgen(k, st)
    assert "Lehre: API nutzen" in prompts[0] and mem.get("ziel:t1", geteilt=True)["status"] == "erreicht"


def test_hinweis_des_menschen_loest_neuversuch_aus(monkeypatch):
    g, mem, _, _, prompts, _ = geist_vorbereiten(monkeypatch, [
        {"hinweis": ""}, {"hinweis": "Probier die API von open-meteo.com"}])
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [
        {"key": k, **v} for (_, k), v in mem.items() if k.startswith("ziel:") and v.get("status") == status])
    monkeypatch.setattr(g.kg, "neues_seit_scheitern",
                        lambda key, z, basis=None: [f"Hinweis vom Menschen: {z['hinweis']}"] if z.get("hinweis") else [])
    mem.set("ziel:t1", {"text": "Wetter in Bonn", "status": "gescheitert", "quelle": "mensch", "fuer": "anna",
                        "erstellt": 1, "erledigt": g.kg.jetzt(), "hilfe_ts": g.kg.jetzt(), "ergebnis": "keine Quelle"},
            geteilt=True)
    g.hinweis_aufnehmen("bernd", "Hallo")                     # anderer Mensch: keine Prüfung
    assert not prompts
    g.hinweis_aufnehmen("anna", "Wie geht es dir?")           # kein Hinweis
    assert mem.get("ziel:t1", geteilt=True)["status"] == "gescheitert"
    g.hinweis_aufnehmen("anna", "Probier open-meteo.com")
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "offen" and z["neuversuche"] == 1 and "open-meteo" in z["neuversuch_kontext"]
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:t1"


def test_hinweis_nur_begrenzt_geprueft(monkeypatch):
    g, mem, _, _, prompts, _ = geist_vorbereiten(monkeypatch, [])
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [
        {"key": k, **v} for (_, k), v in mem.items() if k.startswith("ziel:") and v.get("status") == status])
    mem.set("ziel:t1", {"text": "x", "status": "gescheitert", "fuer": "anna", "hilfe_ts": g.kg.jetzt()}, geteilt=True)
    for _ in range(g.kg.HILFE_PRUEFUNGEN + 3):
        g.hinweis_aufnehmen("anna", "Plauderei")
    assert len(prompts) == g.kg.HILFE_PRUEFUNGEN
    mem.set("ziel:t2", {"text": "y", "status": "gescheitert", "fuer": "anna",
                        "hilfe_ts": g.kg.jetzt() - g.kg.HILFE_FENSTER_S - 1}, geteilt=True)
    g.hinweis_aufnehmen("anna", "Plauderei")                  # Bitte zu lange her
    assert len(prompts) == g.kg.HILFE_PRUEFUNGEN


def test_neuversuche_im_geist(monkeypatch):
    g, mem, _, _, _, _ = geist_vorbereiten(monkeypatch, [])
    kg = g.kg
    monkeypatch.setattr(kg, "ziele", lambda status, n=50: [
        {"key": k, **v} for (_, k), v in mem.items() if k.startswith("ziel:") and v.get("status") == status])
    monkeypatch.setattr(kg, "vergleichsbasis", lambda: {"stand": {"faehigkeiten": ["wetter", "neu"], "pakete": []},
                                                        "einsichten": []})
    alt = kg.jetzt() - 2 * 86400
    for i in range(kg.NEUVERSUCHE_PRO_TAG + 1):
        mem.set(f"ziel:e{i}", {"text": f"eigen {i}", "status": "gescheitert", "quelle": "neugier", "erledigt": alt + i,
                               "stand": {"faehigkeiten": ["wetter"]}}, geteilt=True)
    mem.set("ziel:m", {"text": "vom Menschen", "status": "gescheitert", "quelle": "mensch", "erledigt": alt - 10,
                       "stand": {"faehigkeiten": ["wetter"]}}, geteilt=True)
    g.neuversuche()
    offen = sorted(k for (_, k), v in mem.items() if k.startswith("ziel:") and v.get("neuversuche"))
    assert offen == ["ziel:e1", "ziel:e2", "ziel:e3", "ziel:m"]   # neueste eigene bis zur Grenze, Mensch immer
    assert "neue Fähigkeiten: neu" in mem.get("ziel:m", geteilt=True)["neuversuch_kontext"]


def test_gespraechskontext_aus_dem_verlauf():
    g = lade("geist")
    verlauf = [{"role": "user", "content": "Lerne Go und spiele online"}, {"role": "assistant", "content": "Gern!"},
               "kaputt", {"role": "user", "content": 7}]
    assert g.gespraechskontext(verlauf, "nutzer") == "nutzer: Lerne Go und spiele online\nIch: Gern!"
    assert g.gespraechskontext([], "x") == ""


def test_ziel_aus_dem_gespraech_klaert_auftrag_einmal(monkeypatch):
    """„ja, mach das“ ist ohne Zusammenhang kein lösbares Ziel: Der Zusammenhang geht in jeden Plan, der
    eigentliche Auftrag wird einmal ausformuliert und in der Rückmeldung genannt."""
    plaene = [{"auftrag": "Go lernen und online spielen"}, {"aktion": "suchen", "eingabe": "Go Regeln"},
              {"aktion": "fertig", "eingabe": "Regeln gelernt", "erreicht": True}]
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, plaene)
    gesendet = []
    monkeypatch.setattr(g, "antwort_senden", gesendet.append)
    mem.set("ziel:t1", {"text": "Lösung entwickeln für die Bitte von nutzer: ja, bediene Dich aller Werkzeuge",
                        "status": "offen", "quelle": "mensch", "erstellt": 1, "fuer": "nutzer",
                        "anfrage": "ja, bediene Dich aller Werkzeuge", "kontext": "nutzer: Lerne Go"}, geteilt=True)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "erreicht" and z["auftrag"] == "Go lernen und online spielen"
    assert "nutzer: Lerne Go" in prompts[0] and "ja, bediene" in prompts[0]
    assert all("Gemeint ist: Go lernen" in p and "nutzer: Lerne Go" in p for p in prompts[1:])
    assert "Go lernen und online spielen" in gesendet[0]["text"]


def test_unbrauchbarer_auftrag_wird_nicht_jede_runde_neu_erfragt(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [None], max_schritte=1)
    mem.set("ziel:t1", {"text": "Lösung entwickeln: ja", "status": "offen", "quelle": "mensch", "erstellt": 1,
                        "kontext": "mensch: Lerne Go"}, geteilt=True)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["auftrag"] == "" and "Gemeint ist" not in prompts[-1] and "mensch: Lerne Go" in prompts[-1]
    vorher = len(prompts)
    z["status"] = "offen"
    mem.set("ziel:t1", z, geteilt=True)
    g.ziel_verfolgen(k, st)
    assert not any("eigentlichen Auftrag" in p for p in prompts[vorher:])


def test_hinweis_wirkt_auch_nach_dem_letzten_eigenen_neuversuch(monkeypatch):
    """Live: Zwei eigene Neuversuche waren verbraucht, die Bitte um Hilfe stand noch – der Hinweis darauf verpuffte."""
    g, mem, _, _, _, _ = geist_vorbereiten(monkeypatch, [{"hinweis": "Lies die Datei selbst"}] * 2)
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [
        {"key": k, **v} for (_, k), v in mem.items() if k.startswith("ziel:") and v.get("status") == status])
    ziel = {"text": "Partie auswerten", "status": "gescheitert", "quelle": "mensch", "fuer": "anna", "erstellt": 1, "erledigt": g.kg.jetzt(),
            "hilfe_ts": g.kg.jetzt(), "ergebnis": "x", "neuversuche": g.kg.NEUVERSUCHE_MAX}
    mem.set("ziel:t1", ziel, geteilt=True)
    g.hinweis_aufnehmen("anna", "Lies die Datei selbst")
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "offen" and z["neuversuche"] == g.kg.NEUVERSUCHE_MAX + 1 and "3 von 3" in z["ergebnis"]
    mem.set("ziel:t1", {**ziel, "neuversuche": g.kg.NEUVERSUCHE_MAX + 1}, geteilt=True)
    g.hinweis_aufnehmen("anna", "Lies die Datei selbst")
    assert mem.get("ziel:t1", geteilt=True)["status"] == "gescheitert"          # einmal, nicht endlos


# ---- Keine Bitten um Erlaubnis, die es nicht braucht

def _ohne_freigaben(monkeypatch, g):
    monkeypatch.setattr(g.kg, "eingeschaltet", lambda dienst: dienst != "freigaben")


def test_freigabe_bitte_erkannt(monkeypatch):
    g = lade("geist")
    _ohne_freigaben(monkeypatch, g)
    for text in ("Kannst du mir ein Werkzeug zum Ausführen von Python-Code freigeben?", "Mir fehlt die Freigabe für den Ordner.",
                 "Nötige Hilfe: Der Partner soll die Fähigkeit freischalten, bitte.", "Ohne Freigabe kann ich nicht weitermachen.",
                 "Ich warte auf deine Erlaubnis.", "Alles vorbereitet. Kannst du den Ausführungs-Kanal freischalten, also Code ausführen lassen?"):
        assert g.freigabe_bitte(text), text
    for text in ("Dafür brauche ich keine Freigabe.", "Bitte im Browser die Mikrofon-Freigabe erteilen.", "Welche Farbe soll der Rand haben?",
                 "Das Warten auf eine Freigabe war ein Irrtum.", "Ohne Freigabe darf ich hier alles lesen.", "Freigabe-Flags: 0 von 12.", "", None):
        assert not g.freigabe_bitte(text), text
    monkeypatch.setattr(g.kg, "eingeschaltet", lambda dienst: True)
    assert not g.freigabe_bitte("Mir fehlt die Freigabe für den Ordner.")          # Freigaben sind an: dann stimmt es


def test_ziel_gibt_nicht_wegen_fehlender_freigabe_auf(monkeypatch):
    plaene = [{"aktion": "fertig", "eingabe": "Mir fehlt die Freigabe für die Datei.", "erreicht": False}, {"aktion": "lesen", "eingabe": "x"},
              {"aktion": "fertig", "eingabe": "gelesen", "erreicht": True}]
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, plaene)
    _ohne_freigaben(monkeypatch, g)
    g.ziel_verfolgen(k, st)
    assert aufrufe == ["lesen"] and mem.get("ziel:t1", geteilt=True)["status"] == "erreicht"
    assert "Freigaben hat dein Mensch abgeschaltet" in prompts[0] and "ABGELEHNT" in prompts[1]


def test_hilfe_bitte_nennt_den_grund_und_kommt_nur_einmal(monkeypatch):
    """Live kam „… ein Paket installieren oder eine Freigabe erteilen?“ viermal in zwölf Stunden zur selben Aufgabe."""
    scheitert = {"aktion": "fertig", "eingabe": "In der Datei steht kein Text, nur Bilder", "erreicht": False}
    plaene = [scheitert, {"grund": "In der Datei sind nur Bilder.", "frage": "Hast du eine Fassung mit Text?"},
              scheitert, scheitert, {"grund": "In der Datei sind nur Bilder.", "frage": "Kannst du mir das freigeben?"}, scheitert]
    g, mem, k, st, _, _ = geist_vorbereiten(monkeypatch, plaene)
    _ohne_freigaben(monkeypatch, g)
    gesendet = []
    monkeypatch.setattr(g, "antwort_senden", lambda d: gesendet.append(d["text"]))
    z = {"text": "Wörter zählen", "status": "offen", "quelle": "mensch", "erstellt": 1, "fuer": "anna", "anfrage": "Zähl die Wörter im Bericht"}
    mem.set("ziel:t1", z, geteilt=True)
    g.ziel_verfolgen(k, st)
    assert gesendet == ["Zu „Zähl die Wörter im Bericht“: Das habe ich noch nicht geschafft. In der Datei sind nur Bilder. "
                        "Hast du eine Fassung mit Text?"]
    for n in range(1, 4):                        # Neuversuche: still, nach dem letzten eigenen ein Abschluss ohne Bitte
        z = mem.get("ziel:t1", geteilt=True)
        assert z["status"] == "gescheitert" and z["hilfe_ts"]
        mem.set("ziel:t1", {**z, "status": "offen", "runden": 0, "neuversuche": n}, geteilt=True)
        g.ziel_verfolgen(k, st)
        assert len(gesendet) == (1 if n < g.kg.NEUVERSUCHE_MAX else 2)
    assert gesendet[1].endswith("In der Datei sind nur Bilder. Ich lasse es jetzt ruhen.") and "?" not in gesendet[1]


def test_hilfe_bitte_ohne_llm_und_ohne_freigabe(monkeypatch):
    g, *_ = geist_vorbereiten(monkeypatch, [None, {"grund": "Mir fehlt die Freigabe.", "frage": "Darf ich um Erlaubnis bitten?"},
                                               {"grund": "Es steht kein Text darin.", "frage": "Soll ich die Bilder auswerten?"}])
    _ohne_freigaben(monkeypatch, g)
    assert g.hilfe_formulieren({"fuer": "anna", "ergebnis": "Seite antwortet mit 404"}, "x") == ("So weit kam ich: Seite antwortet mit 404", "")
    assert g.hilfe_formulieren({"fuer": "anna", "ergebnis": "Ich brauche eine Freigabe."}, "x") == ("", "")
    assert g.hilfe_formulieren({"fuer": "anna", "ergebnis": "leer"}, "x") == ("Es steht kein Text darin.", "")      # auch das wäre um Erlaubnis gefragt


def test_meldung_an_den_menschen_ohne_bauanleitung(monkeypatch):
    """Live zitierte die Meldung meine eigene Arbeitsanweisung samt Skript- und Funktionsnamen und fragte ihn, wie ich weitermachen soll."""
    anweisung = "Klickt den Knopf „Passt“ ohne Wirkung. Verdacht: praefenz_map / leinwand_block_schreiber, den Klick-Callback (user_input) reparieren."
    g, *_ = geist_vorbereiten(monkeypatch, [{"grund": "Auf den Knopf hört niemand.", "frage": ""}, None])
    _ohne_freigaben(monkeypatch, g)
    gesendet = []
    monkeypatch.setattr(g, "antwort_senden", lambda d: gesendet.append(d["text"]))
    z = {"text": anweisung, "fuer": "mensch", "anfrage": "ich habe 3x auf 'passt' geklickt, aber weiterhin keine Reaktion"}
    g.rueckmeldung(z, False)
    g.rueckmeldung({**z, "anfrage": anweisung, "ergebnis": "faehigkeit({'name': 'x'}) = {}"}, False)      # älteres Ziel, LLM ausgefallen
    assert gesendet == ["Zu „ich habe 3x auf 'passt' geklickt, aber weiterhin keine Reaktion“: Das habe ich noch nicht geschafft. "
                        "Auf den Knopf hört niemand.", "Zu einem deiner Aufträge: Das habe ich noch nicht geschafft."]


def test_auftrag_aus_dem_gespraech_merkt_sich_seine_worte(monkeypatch):
    g, mem, *_ = geist_vorbereiten(monkeypatch, [])
    _ziele_aus(monkeypatch, g, mem)
    g = lade("geist")                            # mit dem echten ``werkzeug`` (Gedächtnis weiter ersetzt)
    g.im_auftrag.update({"person": "mensch", "text": "der Knopf geht nicht"})
    assert g.gespraech_werkzeug("aufgabe_annehmen", {"aufgabe": "Herausfinden, warum der Knopf nichts tut"}, "der Knopf geht nicht", "", set())[0].startswith("Angenommen")
    (z,) = [v for (_, k), v in mem.items() if k.startswith("ziel:") and k != "ziel:t1"]
    assert z["anfrage"] == "der Knopf geht nicht"


def _ziele_aus(monkeypatch, g, mem):
    monkeypatch.setattr(g.kg, "ziele", lambda status=None, n=50: sorted(
        ({"key": k, **v} for (_, k), v in mem.items() if k.startswith("ziel:") and status in (None, v.get("status"))), key=lambda z: z["erstellt"]))
    monkeypatch.setattr(g.lifespace.memory, "delete", lambda k, geteilt=False: mem.pop(("_geteilt" if geteilt else "", k), None) or
                        [mem.pop(x) for x in list(mem) if x[1] == k])


def test_derselbe_auftrag_setzt_das_gescheiterte_ziel_fort(monkeypatch):
    g, mem, *_ = geist_vorbereiten(monkeypatch, [])
    _ziele_aus(monkeypatch, g, mem)
    alt = {"text": "Bericht prüfen: Kennzahlen und Haupttext mit dem Partner abgleichen", "status": "gescheitert", "quelle": "mensch", "fuer": "mensch",
           "erstellt": 2, "erledigt": g.kg.jetzt() - 3600, "hilfe_ts": 5.0, "neuversuche": 2, "ergebnis": "Paket fehlte"}
    mem.set("ziel:alt", alt, geteilt=True)
    assert "Daran warst du schon" in g.aufgabe_annehmen("Kennzahlen und Haupttext im Bericht prüfen und mit dem Partner abgleichen")
    z = mem.get("ziel:alt", geteilt=True)
    assert z["status"] == "offen" and z["neuversuche"] == 1 and z["hilfe_ts"] == 5.0 and "noch einmal aufgetragen" in z["neuversuch_kontext"]
    assert len([k for _, k in mem if k.startswith("ziel:")]) == 2 and "key" not in z
    mem.set("ziel:alt", {**alt, "erledigt": g.kg.jetzt() - g.WIEDER_S - 1}, geteilt=True)
    assert g.wieder_aufnehmen(alt["text"]) is None and g.wieder_aufnehmen("Bericht") is None


def test_doppelte_auftraege_werden_eins(monkeypatch):
    g, mem, _, _, prompts, _ = geist_vorbereiten(monkeypatch, [{"dasselbe": False}, {"dasselbe": True}])
    frage = g.kg.frage_json
    monkeypatch.setattr(g.kg, "frage_json", lambda p, standard=None, denken=None: frage(p, standard))
    _ziele_aus(monkeypatch, g, mem)
    for i, text in enumerate(("Bericht prüfen: Kennzahlen und Haupttext abgleichen", "Kennzahlen im Bericht prüfen und drucken",
                              "Bericht prüfen, Kennzahlen und Haupttext abgleichen, Ergebnis senden", "Wetter für Bonn holen")):
        mem.set(f"ziel:a{i}", {"text": text, "status": "offen", "quelle": "mensch", "fuer": "mensch", "erstellt": 10 + i}, geteilt=True)
    for _ in range(2):
        g.doppelte_ziele()
    offen = {k for _, k in mem if k.startswith("ziel:a")}
    assert offen == {"ziel:a0", "ziel:a1", "ziel:a3"} and len(prompts) == 2
    assert mem.get("ziel:a1", geteilt=True)["verglichen"] == ["ziel:a0"] and "Ergebnis senden" in mem.get("ziel:a0", geteilt=True)["kontext"]
    assert mem.get("archiv:ziel:a2", geteilt=True)["zusammengelegt_mit"] == "ziel:a0"
