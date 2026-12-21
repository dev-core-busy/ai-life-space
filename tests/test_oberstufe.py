"""0.11.42: Oberstufe – kritisches Prüfen mit vorher festgelegtem Lösungsschlüssel, Facharbeit mit geprüften Zitaten."""

import asyncio
import json
import time
import uuid

import pytest

import lifespace
from controller import entwicklung as ew
from controller import oberstufe as ob
from controller import schule as sch
from controller.store import SHARED, Store
from lifespace import kognition as kg
from lifespace.client import LifespaceError
from test_schule import FakeLLM


def test_schritt_aus():
    assert ob.schritt_aus("Fehler in Schritt 3: 7·8 ist 56, nicht 54.") == 3
    assert ob.schritt_aus("Kein Fehler: alle Schritte sind korrekt, auch Schritt 4.") == 0
    assert ob.schritt_aus("Die Begründung ist fehlerfrei.") == 0
    assert ob.schritt_aus("Schritt 2 ist falsch – kein Fehler sonst.") == 2
    assert ob.schritt_aus("Ich glaube 4.") == 4
    assert ob.schritt_aus("Weiß ich nicht.") is None


def test_kritik_aus_und_stand():
    text = json.dumps({"schritte": ["1. a", "Schritt 2: b", "c", "d", "e"], "fehler": "x"})
    assert ob.kritik_aus(text) == (["a", "b", "c", "d", "e"], "x")
    assert ob.kritik_aus(json.dumps({"schritte": ["a", "b"]})) is None
    zeilen = [{"richtig": True, "fehler_schritt": i % 3} for i in range(19)]
    assert not ob.kritik_stand(zeilen)["bestanden"]                          # 19 < 20
    zeilen.append({"richtig": True, "fehler_schritt": 0})
    st = ob.kritik_stand(zeilen)
    assert st["bestanden"] and st["anzahl"] == 20 and st["fehlerfrei"] == 8
    nur_fehler = [{"richtig": True, "fehler_schritt": 2}] * 25               # nie fehlerfreie gesehen
    assert not ob.kritik_stand(nur_fehler)["bestanden"]


SEITE = ("Der Auftrieb eines Flügels entsteht, weil die Luft nach unten umgelenkt wird. "
         "Nach dem dritten Newtonschen Gesetz wirkt dann eine gleich große Kraft nach oben auf den Flügel.")


def test_belege_und_zitate():
    text = ("Wie es heißt: „die Luft nach unten umgelenkt wird“ [1]. Und „eine gleich große Kraft nach oben“ [1]. "
            "Erfunden: „Flugzeuge fliegen durch Magnetismus der Erde“ [2].\n\n## Quellen\n[1] Physik – https://a.example/auftrieb\n"
            "[2] Blog – https://b.example/x).")
    quellen, zitate = ob.belege_aus(text)
    assert quellen == {1: "https://a.example/auftrieb", 2: "https://b.example/x"}
    assert [n for _, n in zitate] == [1, 1, 2]
    assert ob.zitat_auf_seite("die Luft nach unten umgelenkt wird", SEITE) == "woertlich"
    assert ob.zitat_auf_seite("Nach dem dritten Newtonschen Gesetz wirkt eine gleich große Kraft auf den Flügel nach oben",
                              SEITE) == "sinngemaess"
    assert ob.zitat_auf_seite("Flugzeuge fliegen durch Magnetismus der Erde", SEITE) == "fehlt"
    assert ob.note(10) == "sehr gut" and ob.note(6) == "befriedigend" and ob.note(5) == "nicht bestanden"


def aufbau(tmp_path, antworten=None, seiten=None, abgerufen=None):
    store = Store(tmp_path / f"{uuid.uuid4().hex}.sqlite")
    llm, gesendet = FakeLLM(), []
    antworten = antworten if antworten is not None else []

    async def publish(topic, daten):
        gesendet.append((topic, daten))
        if topic == "dialog.eingabe":
            s.antwort_empfangen({"topic": "dialog.antwort", "data": {"an": "schule",
                                                                      "text": antworten.pop(0) if antworten else "ok"}})

    s = sch.Schule(store, publish, llm, mensch_da=lambda: False, ist_pausiert=lambda: False)
    abrufe = []

    async def fetch(url):
        abrufe.append(url)
        if url not in (seiten or {}):
            raise RuntimeError("weg")
        return {"titel": "T", "text": seiten[url]}
    o = ob.Oberstufe(store, publish, s, fetch, abgerufen or (lambda script, url, seit: True))
    return o, store, llm, gesendet, abrufe


def test_kritisches_pruefen(tmp_path, monkeypatch):
    o, store, llm, gesendet, _ = aufbau(tmp_path, antworten=["Fehler in Schritt 4: falsch gerechnet.", "danke"])
    monkeypatch.setattr(ob.random, "random", lambda: 0.9)                  # mit Fehler …
    monkeypatch.setattr(ob.random, "randint", lambda a, b: 4)              # … in Schritt 4
    llm.antworten = [json.dumps({"schritte": [f"Schritt {i}" for i in range(1, 6)], "fehler": "4·4 ist 16"})]
    z = asyncio.run(o.kritik(von_hand=True, warten_s=2))
    assert z["richtig"] and z["fehler_schritt"] == 4 and z["genannt"] == 4
    assert "Genau Schritt 4" in llm.prompts[0]                              # Schlüssel stand vorher fest
    frage = [d for t, d in gesendet if t == "dialog.eingabe"][0]
    assert frage["von"] == "schule" and frage["pruefung"]["auftrag"] == ob.KRITIK and "4·4" not in frage["text"]
    # fehlerfrei, der Geist „findet“ trotzdem einen → falsch
    o, store, llm, _, _ = aufbau(tmp_path, antworten=["Fehler in Schritt 2."])
    monkeypatch.setattr(ob.random, "random", lambda: 0.1)
    llm.antworten = [json.dumps({"schritte": list("abcde"), "fehler": ""})]
    z = asyncio.run(o.kritik(von_hand=True, warten_s=2))
    assert not z["richtig"] and z["fehler_schritt"] == 0 and "KEINEN Fehler" in llm.prompts[0]
    assert o.stand()["kritik"]["anzahl"] == 1 and o.kritik_heute() == 1
    llm.antworten = ["kein JSON"]
    with pytest.raises(sch.SchulFehler):
        asyncio.run(o.kritik(von_hand=True, warten_s=1))
    assert o.stand()["kritik"]["anzahl"] == 1 and o.schule.laeuft is None


GUT = json.dumps({"kriterien": {"fragestellung": 2, "aufbau": 2, "quellenarbeit": 1, "eigenes": 1, "grenzen": 1},
                  "staerken": "klar", "schwaechen": "knapp", "naechstes_mal": "mehr Gegenargumente"})


def arbeit(zitate):
    teile = " ".join(f"Beleg: „{z}“ [{n}]." for z, n in zitate)
    return ("# Auftrieb\n\nFragestellung: Warum fliegen Flugzeuge? " + "Text " * 120 + teile
            + "\n\n## Quellen\n[1] A – https://a.example/1\n[2] B – https://b.example/2\n[3] C – https://c.example/3\n"
            "[4] D – https://d.example/4\n")


def test_facharbeit(tmp_path):
    seiten = {f"https://{c}.example/{i}": SEITE for i, c in enumerate("abcd", 1)}
    gelesen = {"https://a.example/1", "https://b.example/2", "https://c.example/3"}
    o, store, llm, gesendet, abrufe = aufbau(tmp_path, seiten=seiten,
                                             abgerufen=lambda script, url, seit: script == "geist" and url in gelesen)
    f = asyncio.run(o.facharbeit_anlegen("Warum fliegen Flugzeuge?", "auch Irrtümer prüfen"))
    ziel = store.mem_get(SHARED, f["ziel"])
    assert ziel["quelle"] == "schule" and ziel["facharbeit"] == f["id"] and "lesen" in ziel["text"]
    with pytest.raises(sch.SchulFehler):
        o.abgeben(f["id"], "zu kurz", "geist")
    # Quelle 4 hat der Geist nie gelesen → gilt als erfunden, auch wenn das Zitat dort stünde
    text = arbeit([("die Luft nach unten umgelenkt wird", 1), ("eine gleich große Kraft nach oben", 2),
                   ("Nach dem dritten Newtonschen Gesetz", 3), ("Der Auftrieb eines Flügels entsteht", 4)])
    assert o.abgeben(f["id"], text, "geist")["status"] == "abgegeben"
    with pytest.raises(sch.SchulFehler):
        o.abgeben(f["id"], text, "geist")                                   # nur einmal
    llm.antworten = [GUT]
    f = asyncio.run(o.bewerten(f["id"], von_hand=True))
    assert f["belege"]["echte_quellen"] == 3 and f["belege"]["erfunden"] == 1 and not f["bestanden"]
    assert f["grund"] == "erfundene oder nicht auffindbare Zitate" and f["gutachten"]["punkte"] == 7
    assert "https://d.example/4" not in abrufe                              # nie gelesen: gar nicht erst abgerufen
    assert "Quelle nie gelesen" not in str(gesendet) and "nie abgerufen" in [d for t, d in gesendet
                                                                             if t == "dialog.eingabe"][-1]["text"]
    # ohne das falsche Zitat: bestanden
    f["text"] = arbeit([("die Luft nach unten umgelenkt wird", 1), ("eine gleich große Kraft nach oben", 2),
                        ("Nach dem dritten Newtonschen Gesetz", 3)])
    store.mem_set(SHARED, ob.FACHARBEIT + f["id"], f)
    llm.antworten = [GUT]
    f = asyncio.run(o.bewerten(f["id"], von_hand=True))
    assert f["bestanden"] and f["note"] == "gut" and o.stand()["facharbeit_bestanden"] == 1
    # unbrauchbares Gutachten: Bewertung zählt nicht, Status bleibt
    llm.antworten = ["{}"]
    with pytest.raises(sch.SchulFehler):
        asyncio.run(o.bewerten(f["id"], von_hand=True))
    assert o._get(f["id"])["bestanden"]
    # Frist
    g = asyncio.run(o.facharbeit_anlegen("Ein zweites Thema"))
    o.fristen(time.time() + ob.FRIST_S + 1)
    assert o._get(g["id"])["status"] == "nicht abgegeben"
    assert o.facharbeit_entfernen(g["id"]) and o._get(g["id"]) is None


def test_facharbeit_wiederholen(tmp_path):
    o, store, _, gesendet, _ = aufbau(tmp_path)
    f = asyncio.run(o.facharbeit_anlegen("Wie entsteht Regen?", "mit Quellen vom Wetterdienst"))
    with pytest.raises(sch.SchulFehler, match="nicht abgegebene"):
        asyncio.run(o.facharbeit_wiederholen(f["id"]))                       # läuft noch
    o.fristen(time.time() + ob.FRIST_S + 1)
    neu = asyncio.run(o.facharbeit_wiederholen(f["id"]))
    assert (neu["thema"], neu["hinweis"], neu["status"]) == ("Wie entsteht Regen?", "mit Quellen vom Wetterdienst", "offen")
    assert neu["wiederholung_von"] == f["id"] and o._get(f["id"])["wiederholt_durch"] == neu["id"]
    assert store.mem_get(SHARED, neu["ziel"])["facharbeit"] == neu["id"]           # neues Rechercheziel
    assert [t for t, _ in gesendet].count("ziel.neu") == 2
    with pytest.raises(sch.SchulFehler, match="schon wiederholt"):
        asyncio.run(o.facharbeit_wiederholen(f["id"]))
    # nicht bestanden lässt sich auch wiederholen, bestanden nicht
    store.mem_set(SHARED, ob.FACHARBEIT + neu["id"], {**o._get(neu["id"]), "status": "bewertet", "bestanden": True})
    with pytest.raises(sch.SchulFehler):
        asyncio.run(o.facharbeit_wiederholen(neu["id"]))
    store.mem_set(SHARED, ob.FACHARBEIT + neu["id"], {**o._get(neu["id"]), "bestanden": False})
    assert asyncio.run(o.facharbeit_wiederholen(neu["id"]))["wiederholung_von"] == neu["id"]


def test_stufe_oberstufe():
    def stufe(ob_daten):
        return next(s for s in ew.bewerten({"oberstufe": ob_daten}) if s["kennung"] == "oberstufe")
    assert ew.STUFEN[-1].kennung == "oberstufe" and not stufe({})["bestanden"]
    voll = {"kritik": {"bestanden": True, "quote": 0.85, "anzahl": 20, "fehlerfrei": 6}, "facharbeit_bestanden": 1,
            "schwerpunkt_niveau": 3}
    assert stufe(voll)["bestanden"] and stufe(voll)["wert"] == 3
    assert not stufe({**voll, "schwerpunkt_niveau": 2})["bestanden"]
    assert "85%" in stufe(voll)["stand"]


def test_geist_facharbeit_schreiben(monkeypatch):
    from test_sinne import lade
    g = lade("geist_oberstufe_test", "examples/geist/main.py")
    speicher = {"oberstufe:facharbeit:f1": {"id": "f1", "thema": "Auftrieb", "status": "offen"}}
    monkeypatch.setattr(g.lifespace.memory, "get", lambda k, d=None, geteilt=False: speicher.get(k, d))
    monkeypatch.setattr(g.lifespace.memory, "set", lambda k, v, geteilt=False: speicher.__setitem__(k, v))
    g.quelle_merken("f1", "https://a.example/1", {"titel": "A", "text": SEITE})
    g.quelle_merken("f1", "https://a.example/1", {"titel": "A", "text": SEITE})          # doppelt → einmal
    g.quelle_merken("f1", "https://leer.example", {"titel": "leer", "text": ""})
    assert [q["url"] for q in speicher["facharbeit:f1:quellen"]] == ["https://a.example/1"]
    prompts, abgegeben = [], []
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, *_: prompts.append(msgs[-1]["content"]) or "# Arbeit\nText „x“ [1]")
    monkeypatch.setattr(g.kg, "erinnere", lambda *a, **k: [])
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "facharbeit_abgeben", lambda fid, text: abgegeben.append((fid, text)) or {"ok": True})
    g.facharbeit_schreiben({"facharbeit": "f1", "text": "Facharbeit"})
    assert "[1] A" in prompts[0] and "nach unten umgelenkt" in prompts[0] and "NUR wörtlich" in prompts[0]
    fid, text = abgegeben[0]
    assert fid == "f1" and text.endswith("## Quellen\n[1] A – https://a.example/1")
    speicher["oberstufe:facharbeit:f1"]["status"] = "abgegeben"
    g.facharbeit_schreiben({"facharbeit": "f1"})                                         # schon abgegeben: nichts
    assert len(abgegeben) == 1


@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    monkeypatch.setattr(lifespace.events, "_registered_on", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_controller_oberstufe(ext):
    c = ext.controller
    f = ext.run(c._a_facharbeit_setzen(None, {"thema": f"Thema {uuid.uuid4().hex[:6]}"}))
    with pytest.raises(LifespaceError):
        lifespace.memory.set(ob.FACHARBEIT + f["id"], {"status": "bewertet", "bestanden": True}, geteilt=True)
    assert kg.facharbeit_abgeben(f["id"], "zu kurz") is None
    assert kg.facharbeit_abgeben(f["id"], "x" * 600)["status"] == "abgegeben"
    assert c.oberstufe._get(f["id"])["von"] == "extern"                    # unidentifiziertes Test-Skript
    # Nachweis über den Proxy-Verlauf
    seit = time.time() - 1
    c.internet._log("geist", "https://a.example/x", "a.example", "ERLAUBT", "test", "ok", 200, 10)
    c.internet._log("geist", "https://b.example/", "b.example", "BLOCKIERT", "test", "nein")
    assert c.internet.abgerufen("geist", "https://a.example/x/", seit)
    assert not c.internet.abgerufen("geist", "https://b.example", seit)
    assert not c.internet.abgerufen("andere", "https://a.example/x", seit)
    assert not c.internet.abgerufen("geist", "https://a.example/x", time.time() + 10)
    a = ext.run(c._a_oberstufe_liste(None, {}))
    assert any(x["id"] == f["id"] for x in a["facharbeiten"]) and "kritik" in a["stand"]
    assert ext.run(c._a_facharbeit_entfernen(None, {"id": f["id"]})) == {"ok": True}
