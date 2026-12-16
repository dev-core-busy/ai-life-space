"""Semantische Gedächtnissuche (controller/einbettung.py, Store.emb_*). Tests laden nie Modelle – ein Ersatz
liefert Vektoren; mit ``LIFESPACE_TEST_MODELLE`` (Verzeichnis mit ``einbettung/``) läuft zusätzlich das echte Modell."""

import asyncio
import os
from pathlib import Path

import numpy as np
import pytest

from controller import einbettung as eb
from controller.einbettung import Einbettung, mischen
from controller.modelle import KATALOG, Modelle
from controller.store import SHARED, Store

MODELLE = os.environ.get("LIFESPACE_TEST_MODELLE", "")

THEMEN = {"name": 0, "welle": 0, "heißt": 0, "go": 1, "brett": 1, "ball": 2, "aufprall": 2}


def _vektor(text: str) -> np.ndarray:
    """Ersatz-Einbettung: ein Achse je Thema – „Brettspiel“ und „Go“ landen beieinander, ohne gleiches Wort."""
    v = np.full(4, 0.05, dtype=np.float32)
    for wort, achse in THEMEN.items():
        if wort in text.lower():
            v[achse] += 1
    return v / np.linalg.norm(v)


class ErsatzEinbettung(Einbettung):
    def __init__(self, store, tmp: Path, aktiv=True):
        super().__init__(store, Modelle(tmp / "modelle"), aktiv=lambda: aktiv)
        self.aufrufe = []

    def bereit(self) -> bool:
        return self.aktiv()

    async def vektoren(self, texte, art):
        self.aufrufe.append((art, len(texte)))
        return np.stack([_vektor(t) for t in texte])


def test_store_haelt_vektoren_aktuell(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set(SHARED, "ep:1", {"text": "Name: Kyma – griechisch für Welle"})
    st.mem_set(SHARED, "ep:2", {"text": "Go-Brett 19x19"})
    st.mem_set(SHARED, "ziel:x", {"text": "nicht eingebettet"})
    offen = st.emb_offen(SHARED, ("ep:",), "m")
    assert sorted(k for k, _, _ in offen) == ["ep:1", "ep:2"]
    st.emb_setzen(SHARED, "m", [(k, s, _vektor(t)) for k, t, s in offen])
    assert st.emb_offen(SHARED, ("ep:",), "m") == []
    # Zugriff ändert nur „updated“, nicht den Text → kein neuer Vektor
    st.mem_set(SHARED, "ep:1", {"text": "Name: Kyma – griechisch für Welle", "zugriffe": [1]})
    assert st.emb_offen(SHARED, ("ep:",), "m") == []
    # geänderter Text → neu; gelöschter Eintrag → Vektor weg; anderes Modell → alles neu
    st.mem_set(SHARED, "ep:2", {"text": "Ein Ball beim Aufprall"})
    assert [k for k, _, _ in st.emb_offen(SHARED, ("ep:",), "m")] == ["ep:2"]
    st.mem_delete(SHARED, "ep:1")
    st.emb_offen(SHARED, ("ep:",), "m")
    assert st.emb_anzahl(SHARED, "m") == 1
    assert len(st.emb_offen(SHARED, ("ep:",), "anderes")) == 1
    # Neustart: Vektoren kommen aus der Datenbank
    st2 = Store(tmp_path / "db.sqlite")
    assert st2.emb_anzahl(SHARED, "m") == 1
    treffer = st2.emb_suche(SHARED, "ep:", "m", _vektor("Go Brett"), 5)
    assert [k for k, _ in treffer] == ["ep:2"]


def test_mischen_bevorzugt_beide_und_behaelt_nur_vektor_treffer():
    bm25 = [{"key": "a", "value": 1, "treffer": 9.0}, {"key": "b", "value": 2, "treffer": 5.0}]
    vektor = [("b", 0.9), ("c", 0.8)]
    out = mischen(bm25, vektor, lambda k: {"c": 3}.get(k), 10)
    assert [t["key"] for t in out] == ["b", "a", "c"]               # b in beiden Listen
    assert out[2]["value"] == 3 and out[2]["aehnlichkeit"] == 0.8 and "bm25" not in out[2]
    assert [t["key"] for t in mischen([], [("weg", 0.9)], lambda k: None, 5)] == []


def test_suche_findet_bedeutung_ohne_gleiches_wort(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set(SHARED, "ep:name", {"text": "Name: Kyma – griechisch für Welle"})
    st.mem_set(SHARED, "ep:go", {"text": "MCTS-Runner auf dem 19x19-Brett fertig (Go)"})
    for i in range(5):
        st.mem_set(SHARED, f"ep:ball{i}", {"text": f"Ball {i}: Aufprall gemessen"})
    e = ErsatzEinbettung(st, tmp_path)
    assert asyncio.run(e.runde()) == 7 and asyncio.run(e.runde()) == 0
    frage = "Hast du ein Brettspiel gelernt?"
    bm25 = st.mem_search(SHARED, frage, 30, "ep:")
    assert "ep:go" not in [t["key"] for t in bm25]                  # kein gemeinsames Wort
    out = asyncio.run(e.suchen(SHARED, frage, 5, "ep:", bm25))
    assert out[0]["key"] == "ep:go"
    # außerhalb von Erinnerungen/Einsichten oder abgeschaltet: nur BM25
    assert asyncio.run(e.suchen(SHARED, frage, 5, "ziel:", bm25)) is None
    assert asyncio.run(ErsatzEinbettung(st, tmp_path, aktiv=False).suchen(SHARED, frage, 5, "ep:", bm25)) is None


def test_ohne_modell_bleibt_es_bei_bm25(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    e = Einbettung(st, Modelle(tmp_path / "modelle"), aktiv=lambda: True)
    assert not e.bereit() and asyncio.run(e.anfrage("x")) is None
    s = e.status()
    assert s["aktiv"] and not s["modell_vorhanden"] and s["vektoren"] == 0


def test_katalog_eintrag():
    dateien = KATALOG["einbettung"]
    assert [Path(d.pfad).name for d in dateien] == ["model_quantized.onnx", "tokenizer.json"]
    assert all(len(d.sha256) == 64 and "/resolve/761b726" in d.url for d in dateien)
    assert eb.EINBETTEN == ("ep:", "einsicht:")


@pytest.mark.skipif(not (MODELLE and (Path(MODELLE) / "einbettung").is_dir()), reason="LIFESPACE_TEST_MODELLE nicht gesetzt")
def test_echtes_modell():
    from controller.einbettung_worker import Einbetter
    e = Einbetter(Path(MODELLE) / "einbettung")
    d = e.vektoren(["Name: Kyma – griechisch für Welle, passt zum Strom.",
                    "MCTS-Runner auf dem 19x19-Brett, Ko-Regel geprüft.",
                    "Der Ball verliert beim Aufprall Energie."], "passage")
    assert d.shape == (3, 384) and np.allclose(np.linalg.norm(d, axis=1), 1, atol=1e-3)
    assert int(np.argmax(d @ e.vektoren(["Woher kommt dein Name?"], "query")[0])) == 0
    assert int(np.argmax(d @ e.vektoren(["Hast du ein Brettspiel gelernt?"], "query")[0])) == 1
