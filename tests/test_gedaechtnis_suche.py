"""Gedächtnissuche (Store.mem_search, BM25) und Abruf (kognition.erinnere) – live gefunden: Auf die Frage eines
anderen Geistes, woher sein Name komme, antwortete der Geist „unbekannt“, obwohl er sich den Namen selbst gegeben
hatte. Die Erinnerung daran stand in der alten Suche auf Rang 487 (Teilzeichenketten wie „er“ zählten überall)."""

import time

from controller import settings
from controller.config import Config, load
from controller.store import Store, suchwoerter
from lifespace import kognition as kg

FRAGE = ("Woher kommt dein Name KYMA? Wer hat ihn vergeben und bezieht er sich auf griechisch kyma = Welle, "
         "oder auf etwas anderes? Antworte kurz, falls du es nicht weißt: einfach unbekannt.")


def _laber(i: int) -> str:
    return (f"Gedanke {i}: Ich frage mich, ob er oder sie den Rahmen der Aufgabe verändert, und ich prüfe, wie es "
            "weitergeht, wenn wir den Fokus verschieben. " * 6)


def test_suche_findet_die_passende_erinnerung(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set("_geteilt", "ep:1:namensgebung", {"text": "mensch: sei kreativ\nIch: Name: Kyma – griechisch für Welle. "
                                                          "Passt zum Strom.", "typ": "dialog"})
    for i in range(40):                          # viele lange, nichtssagende Einträge mit Füllwörtern
        st.mem_set("_geteilt", f"ep:2:{i}", {"text": _laber(i) + " Kyma ist bereit.", "typ": "gedanke"})
    st.mem_set("_geteilt", "selbst:gedankenstrom", [{"gedanke": _laber(i) + " Kyma"} for i in range(50)])
    nur_ep = st.mem_search("_geteilt", FRAGE, 10, "ep:")
    assert nur_ep[0]["key"] == "ep:1:namensgebung"
    assert all(t["key"].startswith("ep:") for t in nur_ep)
    # auch ohne Präfix gewinnt kein großer Sammeleintrag nur durch seine Länge
    assert st.mem_search("_geteilt", FRAGE, 3)[0]["key"] == "ep:1:namensgebung"


def test_suche_stamm_und_aenderungen(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.mem_set("ns", "a", {"text": "Die Namen der griechischen Götter"})
    st.mem_set("ns", "b", {"text": "Apfelkuchen Rezept"})
    assert suchwoerter("Namens Name namen") == ["name", "name", "name"]
    assert [t["key"] for t in st.mem_search("ns", "Name griechisch")] == ["a"]
    st.mem_set("ns", "b", {"text": "Ein Name für den Kuchen"})        # geänderter Wert: Zwischenspeicher veraltet
    assert {t["key"] for t in st.mem_search("ns", "name")} == {"a", "b"}
    st.mem_delete("ns", "a")
    assert [t["key"] for t in st.mem_search("ns", "name")] == ["b"]
    assert st.mem_search("ns", "") == [] and st.mem_search("ns", "gibtsnicht") == []


def test_erinnere_haelt_platz_fuer_alte_relevante(monkeypatch):
    jetzt = time.time()
    treffer = [{"key": f"ep:neu:{i}", "treffer": 5.0, "value": {"text": f"Kyma ist bereit {i}", "erstellt": jetzt - 60,
                                                               "wichtigkeit": 5}} for i in range(8)]
    treffer.append({"key": "ep:alt", "treffer": 9.0, "value": {"text": "Name: Kyma – griechisch für Welle",
                                                               "erstellt": jetzt - 4 * 86400, "wichtigkeit": 5}})
    gesucht = {}

    def suche(anfrage, limit=10, geteilt=False, praefix="", semantisch=False):
        gesucht["praefix"] = praefix
        return treffer
    monkeypatch.setattr(kg.memory, "search", suche)
    monkeypatch.setattr(kg.memory, "set", lambda *a, **k: None)
    er = kg.erinnere(FRAGE, 5)
    assert gesucht["praefix"] == "ep:" and len(er) == 5
    assert "ep:alt" in [e["key"] for e in er]    # nur nach Aktualität wäre sie auf Platz 9 gelandet


def test_identitaet_mit_herkunft():
    block = kg.identitaet_block({"name": "KYMA", "name_herkunft": "Selbst gewählt: griechisch für Welle.",
                                 "verbund_an": False, "partner": []})
    assert "Dein Name ist KYMA" in block and "Selbst gewählt: griechisch für Welle." in block
    assert "Installation" not in block
    ohne = kg.identitaet_block({"name": "KYMA", "name_herkunft": "", "verbund_an": False, "partner": []})
    assert "nie für unbekannt" in ohne


def test_einstellung_namensherkunft(tmp_path):
    cfg = Config(config_path=tmp_path / "controller.toml", secrets_path=tmp_path / "secrets.toml")
    cfg.config_path.write_text('[llm]\nprovider = "fake"\n\n[system]\nname = "KYMA"\n')
    erg = settings.save(cfg, {"system": {"name_herkunft": "  Selbst gewählt\n am 12.12.  "}})
    assert erg[-3] == "Selbst gewählt am 12.12." and erg[-2] == "KYMA"
    geladen = load(cfg.config_path, cfg.secrets_path)
    assert geladen.name == "KYMA" and geladen.name_herkunft == "Selbst gewählt am 12.12."
    assert settings.current(geladen)["system"] == {"name": "KYMA", "name_herkunft": "Selbst gewählt am 12.12."}
