"""Live auf einer Installation gefundene Abbrüche des Geistes (0.11.32): Vorgaben-Aufträge als eigene Ziele,
URL aus Werkzeugeingaben, MQTT-Platzhalter in Abo-Mustern, Vorrang des Gesprächs beim LLM-Budget."""

import importlib.util
from pathlib import Path

import pytest

import lifespace
from controller.events import EventError, check_pattern, matches

ROOT = Path(__file__).resolve().parent.parent


def _geist(monkeypatch):
    spec = importlib.util.spec_from_file_location("geist_robust_test", ROOT / "examples/geist/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    gedaechtnis: dict = {}
    monkeypatch.setattr(mod.lifespace.memory, "get", lambda k, d=None, geteilt=False: gedaechtnis.get(k, d))
    monkeypatch.setattr(mod.lifespace.memory, "set", lambda k, v, geteilt=False: gedaechtnis.__setitem__(k, v))
    monkeypatch.setattr(mod.kg, "merke", lambda *a, **k: None)
    return mod, gedaechtnis


def test_url_aus_werkzeugeingabe(monkeypatch):
    mod, _ = _geist(monkeypatch)
    assert mod.url_aus("https://a.de/x") == "https://a.de/x"
    assert mod.url_aus({"url": "https://arxiv.org/html/1", "frage": "was?"}) == "https://arxiv.org/html/1"
    assert mod.url_aus("{'url': 'https://b.de/y?z=1', 'frage': 'f'}") == "https://b.de/y?z=1"
    assert mod.url_aus("ftp://c") == "ftp://c"                          # Unsinn bleibt Unsinn (Controller meldet ihn)


def test_mqtt_platzhalter_in_abos():
    assert check_pattern("sentiment.#") == "sentiment.#"
    assert matches("sentiment.#", "sentiment.neu") and matches("sentiment.#", "sentiment.a.b")
    assert matches("sentiment.#", "sentiment") and not matches("sentiment.#", "sentimental")
    assert matches("sensor.*", "sensor.x") and not matches("pause.#", "sentiment.x")
    with pytest.raises(EventError, match="Platzhalter"):
        check_pattern("a b")


def test_vorgabe_als_auftrag_wird_ziel(monkeypatch):
    mod, gedaechtnis = _geist(monkeypatch)
    vorgaben = [{"id": "v1", "text": "lerne GO zu spielen ohne das LLM zum Spielen zu verwenden"},
                {"id": "v2", "text": "Antworte immer auf Deutsch"}]
    monkeypatch.setattr(mod.kg, "vorgaben", lambda: vorgaben)
    fragen = []

    def frage_json(prompt, standard=None, **k):
        fragen.append(prompt)
        if "GO" in prompt:
            return {"auftrag": True, "ziel": "Go spielen lernen – rein algorithmisch, ohne LLM",
                    "erfolgskriterium": "gewinnt"}
        return {"auftrag": False, "ziel": ""}
    monkeypatch.setattr(mod.kg, "frage_json", frage_json)
    angelegt = []

    def ziel_anlegen(text, kategorie="allgemein", quelle=""):
        angelegt.append((text, quelle))
        gedaechtnis["ziel:1"] = {"text": text}
        return "ziel:1"
    monkeypatch.setattr(mod.kg, "ziel_anlegen", ziel_anlegen)
    mod.vorgaben_auftraege()
    assert angelegt == [("Go spielen lernen – rein algorithmisch, ohne LLM", "mensch")]
    assert gedaechtnis["ziel:1"]["vorgabe"] == "v1" and gedaechtnis["ziel:1"]["erfolgskriterium"] == "gewinnt"
    assert mod.eingang.get_nowait()["data"]["key"] == "ziel:1"
    mod.vorgaben_auftraege()                                            # jede Vorgabe nur einmal prüfen
    assert len(fragen) == 2 and len(angelegt) == 1
    vorgaben[1] = {"id": "v2", "text": "Antworte immer auf Englisch"}  # geänderter Text: neu prüfen
    mod.vorgaben_auftraege()
    assert len(fragen) == 3


def test_vorgabe_pruefung_bei_llm_ausfall_spaeter(monkeypatch):
    mod, gedaechtnis = _geist(monkeypatch)
    monkeypatch.setattr(mod.kg, "vorgaben", lambda: [{"id": "v1", "text": "bau ein Schachprogramm"}])
    monkeypatch.setattr(mod.kg, "frage_json", lambda *a, **k: None)
    mod.vorgaben_auftraege()
    assert not gedaechtnis.get("vorgaben:geprueft")


def test_vorrang_im_sdk():
    assert "vorrang" not in lifespace.llm._params([{"role": "user", "content": "x"}], None, None, False)
    with lifespace.llm.vorrang():
        assert lifespace.llm._params([{"role": "user", "content": "x"}], None, None, False)["vorrang"] is True
    erg = lifespace.llm.mit_vorrang(lambda: lifespace.llm._params([], None, None, False))()
    assert erg["vorrang"] is True and "vorrang" not in lifespace.llm._params([], None, None, False)


def test_vorgaben_block_trennt_regel_und_auftrag(monkeypatch):
    from lifespace import kognition as kg
    monkeypatch.setattr(kg, "vorgaben", lambda: [{"id": "v", "text": "lerne Go", "erstellt": 0}])
    assert "eigenem Ziel" in kg.vorgaben_block() and "- lerne Go" in kg.vorgaben_block()
