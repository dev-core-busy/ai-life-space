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

    def suche(anfrage, limit=10, geteilt=False, praefix="", semantisch=False, verbund=False):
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


def test_gleichlautende_erinnerungen_nur_einmal(tmp_path):
    from controller.store import SHARED, Store
    st = Store(tmp_path / "m.sqlite")

    def ep(n, text="unsicher", typ="stimmung", **mehr):
        e = {"text": text, "typ": typ, "quelle": "", "erstellt": 100.0 + n, "wichtigkeit": None, "zugriffe": [], **mehr}
        return f"ep:{100 + n}:x", e
    st.ep_set(SHARED, *ep(0, wichtigkeit=2, zugriffe=[101.0]))
    st.ep_set(SHARED, *ep(1))
    st.ep_set(SHARED, *ep(2))
    assert st.mem_keys(SHARED, "ep:") == ["ep:102:x"]                              # nur die neueste, unter ihrem Schlüssel
    e = st.mem_get(SHARED, "ep:102:x")
    assert (e["wiederholt"], e["zuerst"], e["erstellt"], e["wichtigkeit"], e["zugriffe"]) == (2, 100.0, 102.0, 2, [101.0])
    st.ep_set(SHARED, "ep:102:x", {**e, "zugriffe": [101.0, 103.0]})               # Zugriff vermerken ist keine Wiederholung
    assert st.mem_get(SHARED, "ep:102:x")["wiederholt"] == 2
    for anderes in (ep(3, typ="gedanke"), ep(4, quelle="geist"), ep(5, text="unsicher?"), ep(6, person="Maria")):
        st.ep_set(SHARED, *anderes)
    for i in range(2):                                                            # ohne Text: nie zusammenlegen
        st.ep_set(SHARED, f"ep:20{i}:x", {"typ": "leer"})
        st.ep_set(SHARED, f"ep:21{i}:x", "nur Text")
    assert len(st.mem_keys(SHARED, "ep:")) == 9
    befehle = []
    st._db.set_trace_callback(befehle.append)
    st.ep_set(SHARED, *ep(7))
    st._db.set_trace_callback(None)
    suche = next(b for b in befehle if "json_extract" in b and b.startswith("SELECT"))
    plan = str(st._q("EXPLAIN QUERY PLAN " + suche))
    assert "ep_text (script=? AND <expr>=?)" in plan                             # sonst hielte jedes Merken das Gespräch auf
    st.close()


def test_vorhandene_wiederholungen_kommen_ins_archiv(tmp_path):
    from controller.store import SHARED, Store
    st = Store(tmp_path / "m.sqlite")
    for i in range(5):
        st.mem_set(SHARED, f"ep:{100 + i}:x", {"text": "Skript fertig", "typ": "status", "erstellt": 100.0 + i})
    st.mem_set(SHARED, "ep:200:x", {"text": "Etwas anderes", "typ": "status", "erstellt": 200.0})
    assert st.ep_zusammenlegen(SHARED) == 4 and st.ep_zusammenlegen(SHARED) == 0
    assert st.mem_keys(SHARED, "ep:") == ["ep:104:x", "ep:200:x"] and len(st.mem_keys(SHARED, "archiv:ep:")) == 4
    e = st.mem_get(SHARED, "ep:104:x")
    assert e["wiederholt"] == 4 and e["zuerst"] == 100.0
    assert "wiederholt" not in st.mem_get(SHARED, "ep:200:x")
    st.close()


def test_erinnern_an_einen_zeitpunkt(monkeypatch):
    def ts(*t):
        return time.mktime((2026, 12, *t, 0, 0, 0, -1))
    eintraege = {}
    for zeit, text, typ in ((ts(13, 12, 24), "Fahrrad kaputt", "dialog"), (ts(13, 12, 30), "grübel", "gedanke"), (ts(13, 18, 0), "Abendessen", "dialog"),
                            (ts(14, 12, 24), "anderer Tag", "dialog"), (ts(13, 12, 25), "Prüfreiz-7", "dialog")):
        eintraege[f"ep:{int(zeit * 1000)}:x"] = {"text": text, "typ": typ, "quelle": "mensch", "erstellt": zeit}
    monkeypatch.setattr(kg.memory, "eintraege", lambda p, letzte=None, geteilt=False: [(k, v) for k, v in eintraege.items() if k.startswith(p)])
    monkeypatch.setattr(kg, "jetzt", lambda: ts(25, 12, 0))
    texte = lambda a: [e["text"] for e in kg.erinnere_zeitpunkt(a)]  # noqa: E731
    assert texte("Worum ging es am 13.12.2026 gegen 12:24 Uhr?") == ["Fahrrad kaputt", "grübel"]
    assert texte("Was war am 13.12.?") == ["Fahrrad kaputt", "Abendessen", "grübel"]
    assert texte("Fahrrad") == [] == texte("99.99.2026") == texte("Version 0.12.3")
