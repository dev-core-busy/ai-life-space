"""Anordnung der Weboberfläche (controller/oberflaeche.py): gespeichert, für jeden Browser gleich, im Verbund abgeglichen."""

import json
import time

import pytest

from controller.abgleich import ANORDNUNG
from controller.oberflaeche import Anordnung, pruefen

from test_abgleich import paar  # noqa: F401  (Fixture: zwei Installationen mit echtem Verbund)


def test_setzen_lesen_und_nach_neustart_gleich(tmp_path):
    a = Anordnung(tmp_path)
    assert a.lesen() is None
    w = a.setzen({"karten": ["c-auftraege", "c-llm-karte"]}, von="KYMA")
    assert w["karten"] == ["c-auftraege", "c-llm-karte"] and w["bereiche"] == [] and w["breit"] is False and w["von"] == "KYMA"
    w2 = a.setzen({"breit": True, "diagramme": ["Überraschung", "Überraschung", "Kalibrierung der Metakognition"]}, von="KYMA")
    assert w2["karten"] == w["karten"]                                  # nur das Übergebene ändert sich
    assert w2["diagramme"] == ["Überraschung", "Kalibrierung der Metakognition"] and w2["breit"] is True
    assert w2["geaendert"] > w["geaendert"]
    assert Anordnung(tmp_path).lesen() == w2                            # nächster Start: dasselbe Bild
    w3 = a.setzen({"zuruecksetzen": True})
    assert w3["karten"] == w3["bereiche"] == w3["diagramme"] == [] and w3["breit"] is True


@pytest.mark.parametrize("params", [{"karten": "c-llm"}, {"karten": [1]}, {"karten": [""]}, {"bereiche": ["x\n"]},
                                    {"diagramme": ["x"] * 61}, {"karten": ["x" * 81]}, {"breit": "ja"}])
def test_ungueltiges_wird_abgelehnt(tmp_path, params):
    a = Anordnung(tmp_path)
    with pytest.raises(ValueError):
        a.setzen(params)
    assert a.lesen() is None and not (tmp_path / "oberflaeche.json").exists()


def test_kaputte_datei_heisst_werksanordnung(tmp_path):
    (tmp_path / "oberflaeche.json").write_text("{kaputt")
    assert Anordnung(tmp_path).lesen() is None
    (tmp_path / "oberflaeche.json").write_text(json.dumps({"karten": "x", "geaendert": 1}))
    assert Anordnung(tmp_path).lesen() is None


def test_pruefen_haelt_fremde_werte_im_zaum():
    assert pruefen({"karten": ["a"], "geaendert": time.time() + 9999})["geaendert"] <= time.time()   # Uhr in der Zukunft
    assert pruefen({"karten": ["a"]}) is None                                                       # ohne Zeitpunkt
    assert pruefen({"karten": ["a"], "geaendert": True}) is None
    assert pruefen({"karten": ["a"], "geaendert": 5, "breit": 1})["breit"] is False                # nur echtes true


def test_nur_juengeres_wird_uebernommen(tmp_path):
    a = Anordnung(tmp_path)
    eigen = a.setzen({"karten": ["a"]}, von="KYMA")
    assert not a.uebernehmen({**eigen, "karten": ["b"], "geaendert": eigen["geaendert"] - 1})
    assert not a.uebernehmen({**eigen, "karten": ["b"]})                 # gleich alt: bleibt
    assert not a.uebernehmen({"karten": 5, "geaendert": time.time()})
    assert a.uebernehmen({**eigen, "karten": ["b"], "geaendert": time.time(), "von": "ARIS"})
    assert a.lesen()["karten"] == ["b"] and a.lesen()["von"] == "ARIS"
    assert a.setzen({"breit": True})["geaendert"] > a.lesen()["geaendert"] - 1   # danach geht die eigene Änderung wieder vor


def test_im_verbund_zeigt_jeder_dasselbe(paar, tmp_path):  # noqa: F811
    kyma, aris, _ = paar
    for inst in (kyma, aris):
        inst.anordnung = inst.abgleich.anordnung = Anordnung(tmp_path / inst.cfg.name)
        (tmp_path / inst.cfg.name).mkdir(exist_ok=True)
    w = kyma.anordnung.setzen({"karten": ["c-auftraege"], "breit": True}, von="KYMA")
    assert aris.holen("KYMA")["neu"] == 1
    assert aris.anordnung.lesen() == w                                   # übernommen, mit Herkunft
    assert aris.kopie("KYMA") == [ANORDNUNG]
    # Übernommenes geht zurück, ist dort aber nicht jünger: nichts pendelt
    assert kyma.holen("ARIS")["neu"] == 1 and kyma.anordnung.lesen() == w
    assert aris.holen("KYMA")["neu"] == 0 and kyma.holen("ARIS")["neu"] == 0
    # Jetzt ändert der Mensch auf ARIS: KYMA folgt
    w2 = aris.anordnung.setzen({"bereiche": ["p-bedarf", "p-bewusstsein"]}, von="ARIS")
    kyma.holen("ARIS")
    assert kyma.anordnung.lesen() == w2 and w2["karten"] == ["c-auftraege"] and w2["breit"] is True
    # Ein Abgleich ohne Anordnungsverwaltung (nur die Kopie) läuft ohne Fehler, übernimmt aber nichts
    aris.abgleich.anordnung = None
    kyma.anordnung.setzen({"breit": False}, von="KYMA")
    assert aris.holen("KYMA")["neu"] == 1 and aris.anordnung.lesen() == w2
