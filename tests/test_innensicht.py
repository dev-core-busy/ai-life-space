"""0.11.38: Innensicht-Kern – Logik im Controller mit einem Ersatz-Hilfsprozess; der echte Kern (torch) nur mit
``LIFESPACE_TEST_INNENSICHT`` = Python der Innensicht-Umgebung und ``LIFESPACE_TEST_MODELLE/innensicht``."""

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from controller import innensicht as ins
from controller.store import SHARED


class ErsatzWorker:
    laeuft, fehler = False, ""

    def __init__(self, antwort):
        self.antwort, self.anfragen = antwort, []

    async def anfrage(self, d, timeout_s=None):
        self.anfragen.append(d)
        return self.antwort(d)

    async def stop(self):
        pass


def _lesen(d):
    return {"ergebnisse": [{"ueberraschung": 3.0 + i / 10, "valenz": 0.5, "erregung": -0.2,
                            "emotionen": [["Freude", 0.2]]} for i, _ in enumerate(d["texte"])]}


@pytest.fixture
def kern(make_config, controller_factory, tmp_path):
    rc = controller_factory(make_config(allow_unidentified=True))
    c = rc.controller
    c.cfg.geist.innensicht = True
    i = c.innensicht
    i.venv = tmp_path / "venv"
    (i.venv / "bin").mkdir(parents=True)
    (i.venv / "bin" / "python").write_text("")
    (i.venv / "pakete.txt").write_text(i._marke())
    i.modelle.vorhanden = lambda name: True
    i.verzeichnis = tmp_path / "innensicht"
    i.adapter, i.kandidat = i.verzeichnis / "adapter", i.verzeichnis / "kandidat"
    c.store.mem_delete(SHARED, ins.SCHLUESSEL)
    yield rc
    c.cfg.geist.innensicht = False


def test_entscheidung_ueber_konsolidierung():
    assert ins.uebernehmen({"eigen_vorher": 3.0, "eigen_nachher": 2.5, "allgemein_vorher": 3.0,
                            "allgemein_nachher": 3.03})[0]
    ok, grund = ins.uebernehmen({"eigen_vorher": 3.0, "eigen_nachher": 2.99, "allgemein_vorher": 3.0,
                                 "allgemein_nachher": 3.0})
    assert not ok and "nicht genug" in grund
    ok, grund = ins.uebernehmen({"eigen_vorher": 3.0, "eigen_nachher": 2.0, "allgemein_vorher": 3.0,
                                 "allgemein_nachher": 3.2})
    assert not ok and "Vergessen" in grund
    assert not ins.uebernehmen({"eigen_vorher": "x"})[0]


def test_pearson():
    assert ins.pearson([[i, i * 2] for i in range(5)]) is None                    # zu wenige
    assert ins.pearson([[i, i * 2 + 1] for i in range(12)]) == 1.0
    assert ins.pearson([[i, -i] for i in range(12)] + ["kaputt", [1, "x"]]) == -1.0
    assert ins.pearson([[1, i] for i in range(12)]) is None                       # keine Streuung


def test_erfahrung_nur_eigenes_und_gepruftes():
    dialog = [
        {"ts": 10, "topic": "dialog.eingabe", "data": {"von": "admin", "text": "Wie heißt mein Hund?"}},
        {"ts": 11, "topic": "dialog.antwort", "data": {"text": "Er heißt Bello."}},
        {"ts": 12, "topic": "dialog.eingabe", "data": {"von": "pruefstand", "text": "Erinnerungsprüfung …"}},
        {"ts": 13, "topic": "dialog.antwort", "data": {"an": "pruefstand", "text": "geraten"}},
        {"ts": 1, "topic": "dialog.eingabe", "data": {"von": "admin", "text": "zu alt"}},
    ]
    ziele = [{"status": "erreicht", "geprueft": "belegt", "erledigt": 20, "text": "Schach", "ergebnis": "gewonnen"},
             {"status": "erreicht", "geprueft": "nicht prüfbar (LLM)", "erledigt": 20, "text": "x"},
             {"status": "gescheitert", "geprueft": "belegt", "erledigt": 20}, "kaputt"]
    texte = ins.erfahrung(dialog, ziele, seit=5)
    assert texte == ["Mensch: Wie heißt mein Hund?\nIch: Er heißt Bello.", "Ziel: Schach\nErreicht: gewonnen"]


def test_lesen_schreibt_affekt_und_wahrnehmungsfenster(kern):
    c, i = kern.controller, kern.controller.innensicht
    i.worker = ErsatzWorker(_lesen)
    marke = uuid.uuid4().hex[:6]
    jetzt = time.time()
    c.store.mem_set(SHARED, ins.SCHLUESSEL, {"gelesen_bis": jetzt - 10})
    c.store.mem_set(SHARED, "selbst:antrieb", {"stimmung": {"valenz": 0.3}})
    for n in range(ins.WAHRNEHMUNG_FENSTER + 2):
        c.store.dialog_add({"topic": "dialog.eingabe", "von": "admin", "ts": jetzt - 5 + n / 100,
                            "data": {"von": "admin", "text": f"Nachricht {marke} {n}"}})
    c.store.dialog_add({"topic": "dialog.antwort", "von": "geist", "ts": jetzt,
                        "data": {"text": f"Antwort {marke}"}})
    gesendet = []
    i.publish = lambda t, d: gesendet.append((t, d)) or _fertig()
    z = kern.run(i.lesen())
    # je Runde höchstens LESEN_JE_RUNDE Texte, die ältesten zuerst – der Rest folgt in der nächsten
    assert i.worker.anfragen[0]["texte"] == [f"Nachricht {marke} {n}" for n in range(ins.LESEN_JE_RUNDE)]
    assert "affekt" not in z and len(z["wahrnehmung_offen"]) == ins.LESEN_JE_RUNDE and not z["wahrnehmung_fenster"]
    z = kern.run(i.lesen())
    assert i.worker.anfragen[1]["texte"][0] == f"Antwort {marke}"          # eigene Texte zuerst im Aufruf
    assert len(i.worker.anfragen[1]["texte"]) == ins.WAHRNEHMUNG_FENSTER + 2 - ins.LESEN_JE_RUNDE + 1
    assert z["affekt"]["valenz"] == 0.5 and gesendet[0][0] == "innensicht.affekt"
    assert z["kohaerenz_paare"] == [[0.3, 0.5]]
    assert len(z["wahrnehmung_fenster"]) == 1 and len(z["wahrnehmung_offen"]) == 2
    assert kern.run(i.lesen())["gelesen_bis"] == z["gelesen_bis"]          # nichts Neues → nichts gelesen
    assert len(i.worker.anfragen) == 2
    anzeige = c._innensicht_anzeige()
    assert "affekt_verlauf" not in anzeige and anzeige["status"]["bereit"]


async def _fertig():
    return None


def test_introspektion_summiert_laeufe(kern):
    i = kern.controller.innensicht
    i.worker = ErsatzWorker(lambda d: {"injiziert": d["versuche"], "kontrolle": d["versuche"], "treffer": 4,
                                       "fehlalarme": 1, "benannt": 2, "beispiele": [{"konzept": "Mond"}] * 12,
                                       "schicht": 12, "staerke": d["staerke"]})
    for _ in range(ins.INTROSPEKTION_TAGE + 2):
        r = kern.run(i.introspektion())
    assert r["laeufe"] == ins.INTROSPEKTION_TAGE and r["injiziert"] == ins.INTROSPEKTION_TAGE * 12
    assert r["treffer"] == 4 * ins.INTROSPEKTION_TAGE and len(r["beispiele"]) == 8
    assert i.worker.anfragen[0]["staerke"] == ins.STAERKE


def test_konsolidierung_uebernimmt_nur_besseres(kern):
    c, i = kern.controller, kern.controller.innensicht
    jetzt = time.time()
    for n in range(ins.KONSOLIDIEREN_MIN + 3):
        c.store.dialog_add({"topic": "dialog.eingabe", "von": "admin", "ts": jetzt - 100 + n,
                            "data": {"von": "admin", "text": f"Frage {n}"}})
        c.store.dialog_add({"topic": "dialog.antwort", "von": "geist", "ts": jetzt - 99.5 + n,
                            "data": {"text": f"Antwort {n}"}})

    def trainieren(gut):
        def f(d):
            Path(d["ziel"]).mkdir(parents=True)
            (Path(d["ziel"]) / "adapter_config.json").write_text("{}")
            assert d["heldout"] and d["allgemein"] and not set(d["heldout"]) & set(d["beispiele"])
            return {"eigen_vorher": 3.0, "eigen_nachher": 2.5 if gut else 2.99,
                    "allgemein_vorher": 3.0, "allgemein_nachher": 3.0, "schritte": d["schritte"]}
        return f

    gesendet = []
    i.publish = lambda t, d: gesendet.append(d) or _fertig()
    i.worker = ErsatzWorker(trainieren(False))
    e = kern.run(i.konsolidieren(jetzt))
    assert e and not e["uebernommen"] and not i.adapter.exists() and not i.kandidat.exists()
    assert kern.run(i.konsolidieren(jetzt + 1)) is None          # dieselbe Erfahrung zählt nicht zweimal
    c.store.mem_set(SHARED, ins.SCHLUESSEL, {**i.zustand(), "konsolidiert_bis": 0})
    i.worker = ErsatzWorker(trainieren(True))
    e = kern.run(i.konsolidieren(jetzt + 2))
    assert e["uebernommen"] and (i.adapter / "adapter_config.json").exists()
    assert [g["uebernommen"] for g in gesendet] == [False, True]
    z = i.zustand()
    assert [k["uebernommen"] for k in z["konsolidierung"]] == [False, True]


def test_aus_heisst_aus(make_config, controller_factory):
    rc = controller_factory(make_config(allow_unidentified=True))
    i = rc.controller.innensicht
    assert not i.bereit() and i.status()["aktiv"] is False
    assert rc.controller.cfg.geist.innensicht is False


@pytest.mark.skipif(not os.environ.get("LIFESPACE_TEST_INNENSICHT"), reason="nur mit Innensicht-Umgebung")
def test_echter_kern_mit_winzigem_modell(tmp_path):
    """Echter Hilfsprozess mit torch – ein zufällig initialisiertes Mini-Qwen2, ohne Download."""
    python = os.environ["LIFESPACE_TEST_INNENSICHT"]
    modell = tmp_path / "modell"
    quelle = Path(os.environ.get("LIFESPACE_TEST_MODELLE", "")) / "innensicht"
    skript = f"""
import json, torch
from transformers import AutoTokenizer, Qwen2Config, Qwen2ForCausalLM
cfg = Qwen2Config(vocab_size=151936, hidden_size=64, intermediate_size=128, num_hidden_layers=4,
                  num_attention_heads=4, num_key_value_heads=2, tie_word_embeddings=True)
torch.manual_seed(0)
Qwen2ForCausalLM(cfg).save_pretrained({str(modell)!r})
AutoTokenizer.from_pretrained({str(quelle)!r}).save_pretrained({str(modell)!r})
"""
    if not (quelle / "tokenizer.json").exists():
        pytest.skip("Tokenizer des Innensicht-Modells fehlt (LIFESPACE_TEST_MODELLE)")
    subprocess.run([python, "-c", skript], check=True, capture_output=True)
    root = Path(__file__).resolve().parent.parent
    anfragen = [{"id": 1, "art": "info"}, {"id": 2, "art": "lesen", "texte": ["Ich freue mich.", ""]},
                {"id": 3, "art": "introspektion", "versuche": 1, "staerke": 0.5},
                {"id": 4, "art": "konsolidieren", "beispiele": ["Mensch: A\nIch: B"] * 3, "heldout": ["Mensch: A\nIch: B"],
                 "allgemein": ["Brot wird gebacken."], "ziel": str(tmp_path / "adapter"), "schritte": 2}]
    p = subprocess.run([python, "-m", "controller.innensicht_worker", str(modell), ""], cwd=root,
                       input="".join(json.dumps(a) + "\n" for a in anfragen), capture_output=True, text=True,
                       timeout=600)
    zeilen = [json.loads(z) for z in p.stdout.splitlines() if z.startswith("{")]
    erg = {z["id"]: z for z in zeilen}
    assert erg[1]["schichten"] == 4
    assert erg[2]["ergebnisse"][1] is None and -1 <= erg[2]["ergebnisse"][0]["valenz"] <= 1
    assert erg[3]["injiziert"] == 1 and erg[3]["kontrolle"] == 1
    assert erg[4]["schritte"] == 2 and (tmp_path / "adapter" / "adapter_config.json").exists()


def test_laedt_nur_bei_genug_speicher(kern, monkeypatch):
    i = kern.controller.innensicht
    monkeypatch.setattr(ins, "speicher", lambda *_: {"gesamt": 2 * 2**30, "belegt": 2 * 2**30 - 100 * 2**20})
    assert not i.platz() and "100 MB" in i.fehler
    monkeypatch.setattr(ins, "speicher", lambda *_: {"gesamt": 2 * 2**30, "belegt": 2**30})
    assert i.platz()
    monkeypatch.setattr(ins, "speicher", lambda *_: None)          # nicht messbar: wie bisher
    assert i.platz()
