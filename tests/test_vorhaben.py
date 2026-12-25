"""Vorhaben (kognition, neugier, geist), unabhängige Erfolgsprüfung, Warten auf das LLM, Fähigkeiten ohne Doppelte."""

import json
import subprocess
import sys
from pathlib import Path

from test_ziele import ROOT, Speicher, geist_vorbereiten, kg_vorbereiten, lade

MEILENSTEINE = [{"text": "python-chess installieren", "erfolgskriterium": "Paket ist installiert"},
                {"text": "Fähigkeit schach_zug lernen", "erfolgskriterium": "liefert einen legalen Zug"},
                {"text": "Partie gegen Zufallsspieler vorführen", "erfolgskriterium": "Partie endet mit Sieg"}]


# --------------------------------------------------------------------------- SDK
def test_vorhaben_meilenstein_fuer_meilenstein(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    vkey = kg.vorhaben_anlegen("Schach spielen", MEILENSTEINE + [{"text": "ohne Kriterium"}], nachweis="eine Partie")
    v = mem.get(vkey, geteilt=True)
    assert v["status"] == "aktiv" and len(v["meilensteine"]) == 3      # unprüfbare Meilensteine fallen weg
    z1 = kg.vorhaben_weiter(vkey)
    assert z1 and kg.vorhaben_weiter(vkey) is None                     # läuft schon ein Ziel: kein zweites
    z = mem.get(z1, geteilt=True)
    assert z["quelle"] == "vorhaben" and z["meilenstein"] == 0 and z["erfolgskriterium"] == "Paket ist installiert"
    assert "Meilenstein 1/3" in z["text"]
    assert kg.vorhaben_melden({**z, "status": "erreicht"}, True, "python-chess 1.10 installiert") == "weiter"
    z2 = kg.vorhaben_weiter(vkey)
    assert mem.get(z2, geteilt=True)["meilenstein"] == 1
    block = kg.vorhaben_block(mem.get(z2, geteilt=True))
    assert "python-chess 1.10 installiert" in block and "← DIESER" in block
    assert kg.vorhaben_melden(mem.get(z2, geteilt=True), True, "e2e4") == "weiter"
    z3 = kg.vorhaben_weiter(vkey)
    assert kg.vorhaben_melden(mem.get(z3, geteilt=True), True, "Sieg in 31 Zügen") == "erreicht"
    v = mem.get(vkey, geteilt=True)
    assert v["status"] == "erreicht" and kg.vorhaben_weiter(vkey) is None
    koennen = mem.get("selbst:koennen", geteilt=True)
    assert koennen[-1]["text"] == "Schach spielen" and "Sieg" in koennen[-1]["ergebnis"]


def test_vorhaben_grenzen(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    assert kg.vorhaben_anlegen("zu klein", MEILENSTEINE[:1]) is None             # ein Meilenstein ist kein Vorhaben
    keys = [kg.vorhaben_anlegen(f"Vorhaben {i}", MEILENSTEINE) for i in range(kg.VORHABEN_AKTIV_MAX + 1)]
    assert all(keys[:kg.VORHABEN_AKTIV_MAX]) and keys[-1] is None                # höchstens so viele gleichzeitig
    for k in keys[:kg.VORHABEN_AKTIV_MAX]:
        mem.set(k, {**mem.get(k, geteilt=True), "status": "erreicht"}, geteilt=True)
    neu = [kg.vorhaben_anlegen(f"Weiteres {i}", MEILENSTEINE) for i in range(3)]
    assert sum(bool(k) for k in neu) == kg.VORHABEN_PRO_TAG - kg.VORHABEN_AKTIV_MAX  # Tagesgrenze
    mem.set("vorhaben:kaputt", {"text": 5, "meilensteine": "x"}, geteilt=True)      # fremdbeschreibbar
    assert all(v["key"] != "vorhaben:kaputt" for v in kg.vorhaben())
    assert kg.vorhaben_weiter("vorhaben:kaputt") is None and kg.vorhaben_block({"vorhaben": "vorhaben:kaputt"}) == ""


def test_festgefahrener_meilenstein_wird_umgeplant_dann_aufgegeben(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    vkey = kg.vorhaben_anlegen("Schach spielen", MEILENSTEINE)
    z = mem.get(kg.vorhaben_weiter(vkey), geteilt=True)
    kg.vorhaben_melden(z, True, "installiert")
    for versuch in range(kg.MEILENSTEIN_VERSUCHE):
        z = mem.get(kg.vorhaben_weiter(vkey), geteilt=True)
        status = kg.vorhaben_melden(z, False, f"Fehlschlag {versuch}")
    assert status == "umplanen" and kg.vorhaben_weiter(vkey) is None             # blockiert: kein neues Ziel
    neu = [{"text": "Zug per Stockfish-Paket", "erfolgskriterium": "legaler Zug"}]
    assert kg.vorhaben_umplanen(vkey, neu, "anderer Weg")
    v = mem.get(vkey, geteilt=True)
    assert [m["text"] for m in v["meilensteine"]] == ["python-chess installieren", "Zug per Stockfish-Paket"]
    assert v["meilensteine"][0]["status"] == "erreicht" and kg.vorhaben_weiter(vkey)
    mem.set(vkey, {**mem.get(vkey, geteilt=True), "umplanungen": kg.UMPLANUNGEN_MAX}, geteilt=True)
    assert not kg.vorhaben_umplanen(vkey, neu, "geht nicht")
    assert mem.get(vkey, geteilt=True)["status"] == "aufgegeben"


def test_llm_fehler_wird_gemerkt(monkeypatch):
    from lifespace import kognition as kg

    def kaputt(*a, **k):
        raise RuntimeError("Token-Limit pro hour erreicht")
    monkeypatch.setattr(kg, "antwort", kaputt)
    assert kg.frage_json("x", {"a": 1}) == {"a": 1} and "Token-Limit" in kg.llm_fehler
    monkeypatch.setattr(kg, "antwort", lambda *a, **k: "kein json")
    assert kg.frage_json("x", None) is None and kg.llm_fehler == ""     # geantwortet, nur unbrauchbar


def test_ziel_pruefen(monkeypatch):
    from lifespace import kognition as kg
    antworten = iter([{"belegt": False, "grund": "nur behauptet", "fehlt": "echte Ausführung"}, "unsinn"])
    monkeypatch.setattr(kg, "frage_json", lambda *a, **k: next(antworten))
    assert kg.ziel_pruefen("Ziel", "", "", "100 % Treffer") == (False, "nur behauptet Fehlt: echte Ausführung")
    assert kg.ziel_pruefen("Ziel", "", "", "x") == (None, "")


# --------------------------------------------------------------------------- Geist
def test_token_limit_kostet_keine_runde(monkeypatch):
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, [])
    monkeypatch.setattr(g.kg, "llm_fehler", "Token-Limit pro hour erreicht")
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and z["runden"] == 0 and "wartet auf das LLM" in z["ergebnis"]
    assert len(prompts) == 1 and not aufrufe


def test_unbelegter_erfolg_wird_nicht_abgehakt(monkeypatch):
    plaene = [{"aktion": "fertig", "eingabe": "100 % Trefferquote", "erreicht": True},
              {"aktion": "suchen", "eingabe": "Wolken"},
              {"aktion": "fertig", "eingabe": "Cumulus, Stratus, Cirrus", "erreicht": True}]
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=3)
    urteile = iter([(False, "kein Werkzeugschritt"), (True, "Suche belegt es")])
    monkeypatch.setattr(g.kg, "ziel_pruefen", lambda *a, **kw: next(urteile))
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "erreicht" and z["ergebnis"].startswith("Cumulus") and z["geprueft"] == "Suche belegt es"
    assert "ABGELEHNT von der unabhängigen Prüfung" in prompts[1] and aufrufe == ["suchen"]


def test_wiederholt_unbelegter_erfolg_beendet_die_runde(monkeypatch):
    plaene = [{"aktion": "fertig", "eingabe": "geschafft", "erreicht": True}] * 5
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, plaene, max_schritte=3)
    monkeypatch.setattr(g.kg, "ziel_pruefen", lambda *a, **kw: (False, "nicht belegt"))
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and len(prompts) == 2


def test_meilenstein_fuehrt_zum_naechsten_und_vorhaben_wird_gemeldet(monkeypatch):
    plaene = [{"aktion": "paket_installieren", "eingabe": "python-chess"},
              {"aktion": "fertig", "eingabe": "installiert", "erreicht": True}]
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    gesendet = []
    monkeypatch.setattr(g, "antwort_senden", gesendet.append)
    vkey = g.kg.vorhaben_anlegen("Schach spielen", MEILENSTEINE[:2], nachweis="eine Partie")
    zkey = g.kg.vorhaben_weiter(vkey)
    g.ziel_verfolgen({"daten": {"key": zkey}}, st)
    assert "VORHABEN: Schach spielen" in prompts[0] and aufrufe == ["paket_installieren"]
    neu = g.eingang.get_nowait()["data"]["key"]                        # nächster Meilenstein sofort eingereiht
    assert mem.get(neu, geteilt=True)["meilenstein"] == 1 and not gesendet
    plaene.extend([{"aktion": "faehigkeit", "eingabe": {"name": "schach_zug"}},
                   {"aktion": "fertig", "eingabe": "Zug e2e4 ausgeführt", "erreicht": True}])
    monkeypatch.setattr(g.kg, "frage_json", lambda prompt, standard: plaene.pop(0) if plaene else standard)
    g.ziel_verfolgen({"daten": {"key": neu}}, st)
    assert mem.get(vkey, geteilt=True)["status"] == "erreicht"
    assert gesendet and "Schach spielen" in gesendet[0]["text"] and gesendet[0]["an"] == "mensch"


def test_lernauftrag_wartet_auf_ergebnis(monkeypatch):
    g, mem = lade("geist"), Speicher()
    monkeypatch.setattr(g.lifespace.memory, "get", mem.get)
    monkeypatch.setattr(g.lifespace.memory, "set", mem.set)
    veroeffentlicht = []

    def publish(topic, daten):
        veroeffentlicht.append((topic, daten))
        g.lernergebnis({"topic": "faehigkeit.gelernt", "data": {"name": "schach_zug", "auftrag": daten["auftrag"]}})
    monkeypatch.setattr(g.lifespace.events, "publish", publish)
    monkeypatch.setattr(g, "gespraech_wartet", lambda: False)
    erg = g.faehigkeit_lernen({"beschreibung": "Schachzug wählen", "verbessern": ""})
    assert "schach_zug gelernt" in erg and not g.offene_lernauftraege
    assert veroeffentlicht[0][0] == "faehigkeit.lernen"
    # Ein Gespräch geht vor: das Ergebnis kommt in der nächsten Runde des Ziels
    monkeypatch.setattr(g.lifespace.events, "publish", lambda t, d: veroeffentlicht.append((t, d)))
    monkeypatch.setattr(g, "gespraech_wartet", lambda: True)
    assert "läuft noch" in g.faehigkeit_lernen("Würfeln") and len(g.offene_lernauftraege) == 1
    auftrag = g.offene_lernauftraege[0]
    g.lernergebnis({"topic": "faehigkeit.abgelehnt", "data": {"auftrag": auftrag, "grund": "Test fehlgeschlagen"}})
    assert g.lernergebnisse[auftrag].startswith("Fehler: Lernen abgelehnt")


def test_unterbrochene_runde_geht_mit_verbrauchten_schritten_weiter(monkeypatch):
    """Live: Jede Runde brach am Token-Limit ab, zählte nicht und begann von vorn – 17-mal dieselbe Installation."""
    g, mem, k, st, _, aufrufe = geist_vorbereiten(monkeypatch, [], max_schritte=3)
    antworten = [{"aktion": "suchen", "eingabe": "a"}, None]

    def frage_json(prompt, standard):
        plan = antworten.pop(0) if antworten else None
        g.kg.llm_fehler = "" if plan else "Token-Limit pro hour erreicht"
        return plan or standard
    monkeypatch.setattr(g.kg, "frage_json", frage_json)
    runden = []
    for _ in range(12):
        g.ziel_verfolgen(k, st)
        z = mem.get("ziel:t1", geteilt=True)
        runden.append(z["runden"])
        if z["status"] == "gescheitert":
            break
        if "wartet" in z:                       # es ruht, bis Kontingent frei ist – ein neuer Anlauf vorher ändert nichts
            davor = dict(z)
            g.ziel_verfolgen(k, st)
            assert mem.get("ziel:t1", geteilt=True) == davor
            z["wartet"]["bis"] = 0
        antworten[:] = [{"aktion": "suchen", "eingabe": "a"}, None]
    assert z["status"] == "gescheitert" and len(aufrufe) == 3 * g.ZIEL_RUNDEN and runden[:3] == [0, 0, 1]


def test_aussichtsloses_paket_fuehrt_sofort_zum_umplanen(monkeypatch):
    g, mem, k, st, _, _ = geist_vorbereiten(
        monkeypatch, [{"aktion": "paket_installieren", "eingabe": "face_recognition"}] * 5, max_schritte=5)
    from lifespace.packages import AUFGEGEBEN
    ereignisse, versuche = [], []
    monkeypatch.setattr(g.lifespace.events, "publish", lambda t, d: ereignisse.append(t))

    def werkzeug(aktion, eingabe):
        versuche.append(aktion)
        return ("Fehler: dlib geht nicht" if len(versuche) == 1
                else f"Fehler: face-recognition ist 2-mal gescheitert: dlib. {AUFGEGEBEN} – anderer Weg.\nlanges Log")
    monkeypatch.setattr(g, "werkzeug", werkzeug)
    vkey = g.kg.vorhaben_anlegen("Gesichter", [{"text": "Installiere Paket `face-recognition`", "erfolgskriterium": "Import"},
                                               {"text": "Vergleichen", "erfolgskriterium": "Wert"}])
    zkey = g.kg.vorhaben_weiter(vkey)
    g.ziel_verfolgen({"daten": {"key": zkey}}, st)
    z, v = mem.get(zkey, geteilt=True), mem.get(vkey, geteilt=True)
    assert len(versuche) == 2 and z["status"] == "gescheitert" and "langes Log" not in z["ergebnis"]
    assert v["meilensteine"][0]["status"] == "blockiert" and "vorhaben.umplanen" in ereignisse
    # Nur wenn es im Schritt selbst um das Paket geht – nicht, weil es im Titel des Vorhabens steht
    assert g.paket_im_ziel({"paket": "python-chess>=1"}, {"text": "python-chess installieren"})
    assert not g.paket_im_ziel("dlib", {"text": "Bild laden (Meilenstein 1/3 von: Gesichter mit dlib)"})
    assert not g.paket_im_ziel("chess", {"text": "python-chess installieren"}) and not g.paket_im_ziel("", {"text": "x"})


def test_eigenes_ziel_spricht_nie(monkeypatch):
    plaene = [{"aktion": "sprechen", "eingabe": "Hilfe!"}] * 8
    g, mem, k, st, _, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=4)
    g.ziel_verfolgen(k, st)
    g.ziel_verfolgen(k, st)                                            # auch über Runden hinweg
    assert aufrufe == []


# --------------------------------------------------------------------------- Neugier
def test_neugier_plant_ein_vorhaben_und_startet_den_ersten_meilenstein(monkeypatch):
    n = lade("neugier")
    mem = Speicher()
    for attr in ("get", "set", "keys", "erhoehen"):
        monkeypatch.setattr(n.lifespace.memory, attr, getattr(mem, attr))
    ereignisse = []
    monkeypatch.setattr(n.lifespace.events, "publish", lambda t, d: ereignisse.append((t, d)))
    for attr in ("zaehle", "merke"):
        monkeypatch.setattr(n.kg, attr, lambda *a, **k: None)
    monkeypatch.setattr(n.kg, "vorgaben_block", lambda: "")
    vorschlaege = [{"text": "Antwortlatenz kalibrieren", "meilensteine": MEILENSTEINE, "nutzen": 1, "machbar": 1},
                   {"text": "Wetter abrufen", "meilensteine": MEILENSTEINE[:1], "nutzen": 1, "machbar": 1},
                   {"text": "Schach gegen einen Zufallsspieler gewinnen", "meilensteine": MEILENSTEINE,
                    "nutzen": 0.8, "machbar": 0.6, "nachweis": "Partie"}]
    prompts = []
    monkeypatch.setattr(n.kg, "frage_json", lambda p, s: prompts.append(p) or vorschlaege)
    monkeypatch.setattr(n.random, "random", lambda: 0.5)
    assert n.vorhaben_voranbringen({})
    v = n.kg.vorhaben("aktiv")
    assert [x["text"] for x in v] == ["Schach gegen einen Zufallsspieler gewinnen"]   # Selbstbezug, zu klein verworfen
    assert ("ziel.neu", ereignisse[-1][1]) == ereignisse[-1] and "Meilenstein 1/3" in ereignisse[-1][1]["text"]
    assert "Erfinde keine Beschränkungen" in prompts[0]
    # Nächster Lauf: kein neues Vorhaben, kein zweites Ziel für denselben Meilenstein
    assert n.vorhaben_voranbringen({}) and len(prompts) == 1 and len(n.kg.ziele()) == 1


# --------------------------------------------------------------------------- Fähigkeiten
def test_doppelte_faehigkeit_wird_erkannt():
    f = lade("faehigkeiten")
    vorhanden = [{"name": "bewerte_dialogsaetze", "beschreibung": "Bewertet Dialogsätze nach Floskeln und Inhalt"}]
    code = 'BESCHREIBUNG = "Bewertet Dialogsätze nach Inhalt und Floskeln"\n'
    assert f.doppelt("bewerte_dialogsaetze_modul", code, vorhanden) == "bewerte_dialogsaetze"
    assert f.doppelt("wetter_abrufen", 'BESCHREIBUNG = "Aktuelles Wetter für einen Ort"\n', vorhanden) is None


def test_code_als_block_und_abgeschnitten_gemeldet(monkeypatch):
    """Quelltext als Python-Block nach einer JSON-Zeile, ein Aufruf mit festem Budget; abgeschnitten = klarer Grund
    statt „ungültiger Name“ (live: 26 von 38 Aufrufen am Limit, der Geist rätselte über den Namen)."""
    f = lade("faehigkeiten")
    aufrufe, antworten, gemeldet = [], [], []
    monkeypatch.setattr(f.lifespace.llm, "chat", lambda msgs, **kw: (aufrufe.append(kw), antworten.pop(0))[1])
    monkeypatch.setattr(f.lifespace.events, "publish", lambda topic, daten: gemeldet.append((topic, daten)))
    monkeypatch.setattr(f.lifespace.memory, "get", Speicher().get)
    monkeypatch.setattr(f.kg, "zaehle", lambda *a: None)
    code = 'BESCHREIBUNG = "x"\nTEXT = """```"""\n\ndef test():\n    assert TEXT\n'
    antworten.append({"content": '{"name": "zaehler", "verbessern": ""}\n```python\n' + code + '```\n',
                      "stop_reason": "end"})
    assert f.code_anfragen("Schreib etwas", True) == ({"name": "zaehler", "verbessern": ""}, code.rstrip("\n"), "")
    assert aufrufe == [{"max_tokens": f.CODE_TOKENS}]
    antworten.append({"content": '{"name": "zaehler", "code": "X = 1"}', "stop_reason": "end"})   # altes Format
    assert f.code_anfragen("p", True)[1:] == ("X = 1", "")
    antworten.append({"content": '{"name": "gross"}\n```python\nimport os\ndef ausf', "stop_reason": "length"})
    kopf, code, grund = f.code_anfragen("p", True)
    assert code == "" and grund.startswith("Antwort abgeschnitten") and len(aufrufe) == 3     # keine Wiederholung
    # lernen meldet den Grund mit Auftrag zurück – und reicht nichts ein
    monkeypatch.setattr(f, "programmieren", lambda *a, **k: None)           # keine Werkstatt: in einem Zug wie früher
    monkeypatch.setattr(f, "verzeichnis", lambda: [])
    monkeypatch.setattr(f, "einreichen", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("eingereicht")))
    antworten.append({"content": "", "stop_reason": "length"})
    f.lernen({"beschreibung": "PDF laden", "auftrag": "a1"})
    assert gemeldet[-1][0] == "faehigkeit.abgelehnt" and gemeldet[-1][1]["auftrag"] == "a1"
    assert "abgeschnitten" in gemeldet[-1][1]["grund"] and len(aufrufe) == 4


def test_messwert_belohnt_neue_und_gruendlicher_gepruefte_faehigkeiten(tmp_path):
    (tmp_path / "skills").mkdir()
    zwei = 'BESCHREIBUNG = "a"\n\ndef ausfuehren(x=1):\n    return {"x": x}\n\ndef test():\n    assert ausfuehren()["x"] == 1\n    assert ausfuehren(2)["x"] == 2\n'
    vier = zwei + '    assert ausfuehren(3)["x"] == 3\n    assert True\n    assert ausfuehren(0)["x"] == 0\n'
    trivial = 'BESCHREIBUNG = "b"\n\ndef ausfuehren():\n    return {}\n\ndef test():\n    assert True\n    assert 1\n'

    def messwert(**skills):
        for p in (tmp_path / "skills").glob("*.py"):
            p.unlink()
        for name, code in skills.items():
            (tmp_path / "skills" / f"{name}.py").write_text(code)
        out = subprocess.run([sys.executable, str(ROOT / "examples/faehigkeiten/test.py")], cwd=tmp_path,
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out.strip().splitlines()[-1])["messwert"]
    assert messwert(a=zwei) == 1.02 and messwert(a=vier) == 1.04          # verfeinert: assert True zählt nicht
    assert messwert(a=zwei, b=trivial) == 1.02                            # nur feste Werte: zählt nicht
    assert messwert(a=zwei, c=zwei.replace('"a"', '"c"')) > messwert(a=vier)


def test_antrieb_wachstum(monkeypatch):
    a = lade("antrieb")
    kg, mem = kg_vorbereiten(monkeypatch)
    assert a.letzter_fortschritt() == 0.0
    vkey = kg.vorhaben_anlegen("Schach", MEILENSTEINE)
    kg.vorhaben_melden(mem.get(kg.vorhaben_weiter(vkey), geteilt=True), True, "ok")
    assert kg.jetzt() - a.letzter_fortschritt() < 5
    assert Path(ROOT / "examples/antrieb/main.py").read_text().count("wachstum") >= 4


# --------------------------------------------------------------------------- Evolution (0.11.37)
def test_evolution_misst_neu_und_waehlt_eltern_nur_aus_aktueller_bewertung(monkeypatch, tmp_path):
    evo = lade("evolution")
    speicher = Speicher()
    speicher.eintraege = lambda prefix, letzte=None, geteilt=False: [(k, speicher.get(k, None, geteilt)) for k in speicher.keys(prefix, geteilt)]
    monkeypatch.setattr(evo.lifespace, "memory", speicher)
    aktuell = {"stil": "Antworte knapp.", "max_schritte": 5, "gedaechtnis_k": 5}
    alt = {"stil": "Resonanz-Loop über drei Zyklen", "max_schritte": 4, "gedaechtnis_k": 4}
    evo.speichere(evo.kennung(aktuell), {"strategie": aktuell, "messwert": 1.0, "nachkommen": 3, "erfolge": 1})
    evo.speichere(evo.kennung(alt), {"strategie": alt, "messwert": 1.0, "nachkommen": 9, "erfolge": 9})
    (tmp_path / "strategie.json").write_text(evo.json.dumps(aktuell))
    monkeypatch.chdir(tmp_path)
    gemessen, eltern, prompts = [], [], []
    monkeypatch.setattr(evo, "bewerte_strategie", lambda s: gemessen.append(s) or
                        {"messwert": 0.6, "kategorien": {"rechnen": "3/7"}, "version": 2})
    monkeypatch.setattr(evo.kg, "frage_json", lambda prompt, *a, **k: prompts.append(prompt) or {})
    original = evo.eltern_waehlen
    monkeypatch.setattr(evo, "eltern_waehlen", lambda arch: eltern.append(set(arch)) or original(arch))
    evo.main()
    assert gemessen == [aktuell]                                   # mit alter Bewertung gemessen → neu gemessen
    e = evo.archiv()[evo.kennung(aktuell)]
    assert e["bewertung"] == evo.BEWERTUNG_VERSION and e["messwert"] == 0.6 and e["nachkommen"] == 3
    assert eltern and all(x == {evo.kennung(aktuell)} for x in eltern)   # Jargon-Strategie ist kein Elternteil
    assert "Resonanz" not in prompts[0] and "einfacher Sprache" in prompts[0]


def test_archiviertes_vorhaben_wird_nicht_neu_geplant(monkeypatch):
    n = lade("neugier")
    _, mem = kg_vorbereiten(monkeypatch)
    text = "Visuelles Wiedererkennungsmodul für Gesichter bauen"
    assert n.vorhaben_neu_genug(text)
    mem.set("archiv:vorhaben:a", {"text": text}, geteilt=True)
    mem.set("archiv:vorhaben:kaputt", "x", geteilt=True)
    assert not n.vorhaben_neu_genug(text) and n.vorhaben_neu_genug("Sternbilder am Abendhimmel bestimmen")


def test_eigene_ziele_sprechen_nicht(monkeypatch):
    """Benutzer, 22.12.: Ein eigenes Vorhaben sprach nachts viermal eine erfundene „Live-Demo“ in den leeren Raum."""
    plaene = [{"aktion": "sprechen", "eingabe": "Live-Demo aktiv: Kontext-Score 0,85"},
              {"aktion": "suchen", "eingabe": "Wolken"},
              {"aktion": "fertig", "eingabe": "Cumulus, Stratus, Cirrus", "erreicht": True}]
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    g.ziel_verfolgen(k, st)
    assert aufrufe == ["suchen"] and mem.get("ziel:t1", geteilt=True)["status"] == "erreicht"
    assert "- sprechen:" not in prompts[0] and "sprechen gibt es nur für Aufträge meines Menschen" in prompts[1]
    assert "- sprechen:" in g.ziel_werkzeuge({"quelle": "mensch"}) and "{sprechen}" not in g.ziel_werkzeuge({})
    w, akt = g.lern_werkzeuge("erzieher", {})                          # Unterricht: niemand im Raum
    assert "- sprechen:" not in w and "sprechen" not in akt and "- suchen:" in w


def test_auftrag_des_menschen_darf_sprechen(monkeypatch):
    plaene = [{"aktion": "sprechen", "eingabe": "Es ist acht Uhr."},
              {"aktion": "fertig", "eingabe": "gesagt", "erreicht": True}]
    g, mem, k, st, prompts, aufrufe = geist_vorbereiten(monkeypatch, plaene, max_schritte=2)
    mem.set("ziel:t1", {**mem.get("ziel:t1", geteilt=True), "quelle": "mensch"}, geteilt=True)
    g.ziel_verfolgen(k, st)
    assert aufrufe == ["sprechen"] and "- sprechen:" in prompts[0]
