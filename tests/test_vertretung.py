"""Vertretung des Menschen (0.12.0): gebildet nach echten Nachrichten, ehrlich gemessen, nie der Mensch selbst."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from controller import entwicklung, vertretung as vt
from controller.config import GeistConfig
from controller.store import SHARED, Store


def gespraech(store, n=30, beginn=None):
    """n Wechsel: Nachricht des Menschen, Antwort des Geistes."""
    ts = beginn or time.time() - 5 * 86400
    for i in range(n):
        store.dialog_add({"topic": "dialog.eingabe", "von": "admin", "ts": ts + i * 60, "data": {"von": "mensch", "text": f"Nein, das Brett {i} ist wieder leer."}})
        store.dialog_add({"topic": "dialog.antwort", "von": "geist", "ts": ts + i * 60 + 5, "data": {"an": "mensch", "text": f"Ich habe Brett {i} neu gezeichnet."}})


class LLM:
    """Antwortet nach dem Zweck (``was``) des Aufrufs."""
    def __init__(self, **antworten):
        self.antworten, self.aufrufe, self.cfg = antworten, [], SimpleNamespace(aktiv=True)

    async def chat(self, messages, max_tokens=None, *, wer, warten_s, rang, was="", genau=False, denken=None):
        text = "\n".join(m["content"] for m in messages)
        self.aufrufe.append((was, text))
        a = next((v for k, v in self.antworten.items() if was.startswith(k)), self.antworten.get("sonst", {}))
        a = a(text) if callable(a) else a
        return {"content": a if isinstance(a, str) else json.dumps(a), "stop_reason": "stop"}


REGELN = {"stil": "Kurz und direkt.", "anliegen": ["ein Go-Brett, das funktioniert"], "regeln": [
    {"lage": f"wenn {i}", "so": "beschwert er sich", "beispiel": f"das Brett {i} ist wieder leer"} for i in (1, 3, 4, 7, 9)]
    + [{"lage": "wenn er gelobt wird", "so": "bedankt er sich überschwänglich", "beispiel": "Vielen lieben Dank, du bist wunderbar!"}]}


@pytest.fixture
def bau(tmp_path):
    def machen(llm, da=False, geist="Gute Frage.", **kw):
        store = Store(tmp_path / "v.sqlite")
        ereignisse = []

        async def publish(thema, daten):
            ereignisse.append((thema, daten))
            if thema == "dialog.eingabe" and geist is not None:
                v.antwort_empfangen({"topic": "dialog.antwort", "data": {"an": "vertretung", "auf": daten["text"], "text": geist}})
        v = vt.Vertretung(store, publish, llm, tmp_path, **{**dict(aktiv=lambda: True, sitzungen_pro_tag=lambda: 4, mensch_da=lambda: da,
                                                                   ist_pausiert=lambda: False), **kw})
        v.ereignisse = ereignisse
        return v
    return machen


def test_nur_echte_nachrichten_zaehlen(bau):
    v = bau(LLM())
    gespraech(v.store, 2)
    for von, d in (("controller", {"von": "erzieher", "text": "Übung"}), ("admin", {"von": "mensch", "text": "ja", "freigabe_antwort": True})):
        v.store.dialog_add({"topic": "dialog.eingabe", "von": von, "ts": time.time(), "data": d})
    v.store.dialog_add({"topic": "dialog.antwort", "von": "geist", "ts": time.time(), "data": {"an": "mensch", "kanal": "sprache", "auf": "Mach das Licht an", "text": "Ja"}})
    n = v.nachrichten()
    assert [m["text"] for m in n] == ["Nein, das Brett 0 ist wieder leer.", "Nein, das Brett 1 ist wieder leer.", "Mach das Licht an"]
    assert vt.nachrichten([{"id": 1, "ts": 1, "topic": "dialog.eingabe", "von": "admin", "data": {"text": "Zug D4", "leinwand": {"id": "x"}}}]) == []
    assert n[1]["davor"] == "Ich habe Brett 0 neu gezeichnet." and n[1]["vorher"] == n[0]["text"]


def test_handbuch_nur_mit_woertlichen_beispielen(bau):
    v = bau(LLM(Handbuch=REGELN))
    gespraech(v.store)
    assert asyncio.run(v.handbuch_schreiben())
    beispiele = [r["beispiel"] for r in v.z["handbuch"]["regeln"]]
    assert 4 <= len(beispiele) <= 5 and not any("wunderbar" in b for b in beispiele)
    gesehen = v.llm.aufrufe[0][1]                                 # zurückgehaltene Nachrichten stehen in keinem Prompt
    geheim = [m for m in v.nachrichten() if vt.zurueckgehalten(m)]
    assert geheim and not any(m["text"] in gesehen or m["text"] in v._bild(m["davor"]) for m in geheim)
    assert (v.pfad.stat().st_mode & 0o777) == 0o600
    v.llm.antworten["Handbuch"] = {"regeln": REGELN["regeln"][-1:]}
    assert not asyncio.run(v.handbuch_schreiben()) and len(v.z["handbuch"]["regeln"]) == len(beispiele)    # das alte bleibt


def test_hilfe_zuerst_und_nur_einmal(bau):
    v = bau(LLM(Handbuch=REGELN, sonst={"urteil": "passt", "nachricht": "Nimm Open-Meteo statt der gesperrten Seite.", "frage_an_mensch": "", "ende": True}))
    gespraech(v.store)
    v.store.mem_set(SHARED, "ziel:1", {"text": "Wetter holen", "status": "gescheitert", "fuer": "mensch", "hilfe_ts": time.time() - 7200, "ergebnis": "403"})
    v.store.mem_set(SHARED, "ziel:2", {"text": "eben erst", "status": "gescheitert", "fuer": "mensch", "hilfe_ts": time.time() - 60, "ergebnis": "?"})
    s = asyncio.run(v.sitzung(von_hand=True))
    assert s["art"] == "hilfe" and s["wechsel"] == 1 and "abbruch" not in s
    gesendet = next(d for t, d in v.ereignisse if t == "dialog.eingabe")
    assert gesendet["von"] == "vertretung" and gesendet["vertretung"]["ziel"] == "ziel:1"
    assert v.anlass(time.time())["art"] == "gespraech"             # die Bitte ist beantwortet, die frische wartet noch auf den Menschen
    assert not [e for e in v.store.dialog() if e["data"].get("von") == "vertretung"]


def test_fragen_an_den_menschen_und_aufgaben(bau):
    antwort = {"urteil": "daneben", "nachricht": "Das musst du ihn selbst fragen.", "frage_an_mensch": "Wann hast du wieder Zeit für eine Partie Go?",
               "aufgabe": "Bau das Go-Brett so um, dass Züge sofort erscheinen", "ende": False}
    v = bau(LLM(Handbuch=REGELN, sonst=antwort))
    gespraech(v.store)
    s = asyncio.run(v.sitzung(von_hand=True))
    assert s["wechsel"] == vt.WECHSEL["gespraech"] and s["urteile"]["daneben"] == s["wechsel"] - 1
    assert len(v.z["fragen"]) == 1                                 # dieselbe Frage nur einmal
    ziele = [z for _, z in v.store.mem_eintraege(SHARED, "ziel:")]
    assert len(ziele) == vt.AUFGABEN_PRO_TAG and {z["quelle"] for z in ziele} == {"vertretung"}
    r = asyncio.run(v.frage_beantworten(v.z["fragen"][0]["id"], "Am Wochenende."))
    assert "Zeit für eine Partie" in r["text"] and r["text"].endswith("Am Wochenende.") and not v.z["fragen"]
    with pytest.raises(vt.VertretungFehler):
        asyncio.run(v.frage_beantworten("weg", "x"))


def test_wann_sie_nicht_spricht(bau):
    mittag = time.mktime((2026, 12, 25, 12, 0, 0, 0, 0, -1))
    v = bau(LLM())
    assert "kennt dich noch zu wenig" in v.grund_gegen_sitzung(mittag)
    gespraech(v.store)
    assert v.grund_gegen_sitzung(mittag) is None
    assert v.grund_gegen_sitzung(mittag + 11 * 3600) == "Nachtruhe"
    v.z["sitzungen"] = [{"start": mittag - 600, "wechsel": 0}]     # ohne ein Wort abgebrochen: zählt nicht
    assert v.grund_gegen_sitzung(mittag) is None
    v.z["sitzungen"] = [{"start": mittag - 600, "wechsel": 2}]
    assert "Abstand" in v.grund_gegen_sitzung(mittag)
    assert "Vorrang" in bau(LLM(), da=True).grund_gegen_sitzung(mittag)
    assert "unterrichtet" in bau(LLM(), belegt=lambda: True).grund_gegen_sitzung(mittag, von_hand=True)


def test_abbruch_laesst_sich_wiederholen(bau):
    v = bau(LLM(Handbuch=REGELN, sonst={"nachricht": "Was macht das Brett?", "ende": False}), geist=None)
    gespraech(v.store)
    s = asyncio.run(v.sitzung(von_hand=True, warten_s=0.05))
    assert s["abbruch"] == "Geist hat nicht geantwortet" and v.laeuft is None

    async def lauf():
        await v.von_hand(s["id"])
    vt.BEGINN_S, alt = 0.05, vt.BEGINN_S
    try:
        v.llm.antworten["sonst"] = {"nachricht": "", "ende": True}
        asyncio.run(lauf())
    finally:
        vt.BEGINN_S = alt
    assert len(v.z["sitzungen"]) == 2 and v.z["sitzungen"][1]["worum"] == s["worum"]
    with pytest.raises(vt.VertretungFehler):
        v.von_hand("gibt-es-nicht")


def test_treue_gegen_die_grundrate(bau):
    v = bau(LLM(Treue=lambda t: {"reaktion": "unzufrieden"}))
    gespraech(v.store, 60)
    neu = asyncio.run(v.treue_messen())
    assert neu == vt.TREUE_JE_LAUF and v.treue()["quote"] == 1.0
    assert not v.treue()["verlaesslich"]                           # zu wenige Fälle
    v.z["treue"] = [{"nr": i, "v": "unzufrieden", "w": "unzufrieden"} for i in range(20)]
    assert not v.treue()["verlaesslich"]                           # immer dasselbe zu raten wäre genauso gut
    v.z["treue"] = [{"nr": i, "v": w, "w": w} for i, w in enumerate(["unzufrieden", "zufrieden"] * 10)]
    assert v.treue()["verlaesslich"]


def test_berichtigung_geht_in_ihr_bild_ein(bau):
    v = bau(LLM())
    gespraech(v.store)
    v.store.erziehung_add("s1", "geist", "Ich habe ein Gedicht geschrieben.")
    v.store.erziehung_add("s1", "vertretung", "Wunderbar, vielen Dank!")
    ts = v.store.erziehung_nachrichten("s1")[1]["ts"]
    v.berichtigen("s1", ts, "Und was soll ich damit?")
    assert "Und was soll ich damit?" in v._bild("Gedicht") and "SEINE BERICHTIGUNGEN" in v._bild("Gedicht")
    v.berichtigen("s1", ts, "")                                    # doch passend
    assert "Und was soll ich damit?" not in v._bild("Gedicht")
    with pytest.raises(vt.VertretungFehler):
        v.berichtigen("s1", 1.0, "x")


def test_stufen_mit_vertretung_nur_vorlaeufig(tmp_path):
    store = Store(tmp_path / "e.sqlite")
    jetzt = time.time()
    store.mem_set(SHARED, "metrik:metakognition", {"proben": [{"t": jetzt + i, "k": 0.9, "ok": 1, "q": "dialog:vertretung"} for i in range(entwicklung.BEZUG_MIN + 5)]})
    treu = [False]

    async def publish(*a):
        pass
    e = entwicklung.Entwicklung(store, publish, lambda: True, lambda: False, vertretung_treu=lambda: treu[0])
    bezug = lambda: next(s for s in e.pruefen()["stufen"] if s["kennung"] == "bezug")  # noqa: E731
    assert not bezug()["bestanden"] and not bezug()["vertretung"]["vorlaeufig"]
    treu[0] = True
    assert bezug()["vertretung"]["vorlaeufig"] and not bezug()["bestanden"]


def test_einstellung_folgt_dem_erzieher():
    assert GeistConfig(erzieher=True).vertretung is True and GeistConfig().vertretung is False
    assert GeistConfig(erzieher=True, vertretung=False).vertretung is False


def test_hinweis_der_vertretung_gilt_genau_diesem_ziel(monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    ziele = [{"key": "ziel:a", "text": "A", "fuer": "mensch", "hilfe_ts": time.time(), "status": "gescheitert"},
             {"key": "ziel:b", "text": "B", "fuer": "mensch", "hilfe_ts": time.time(), "status": "gescheitert"}]
    neu = []
    monkeypatch.setattr(g.kg, "ziele", lambda *a: [dict(z) for z in ziele])
    monkeypatch.setattr(g.kg, "jetzt", time.time)
    monkeypatch.setattr(g.lifespace.memory, "set", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: {"hinweis": "Nimm die andere Quelle"})
    monkeypatch.setattr(g.kg, "neues_seit_scheitern", lambda *a: "")
    monkeypatch.setattr(g.kg, "neuversuch_starten", lambda key, z, grund: neu.append(key) or True)
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: None)
    g.hinweis_aufnehmen("vertretung", "Nimm die andere Quelle", "ziel:b")
    assert neu == ["ziel:b"]
    g.hinweis_aufnehmen("vertretung", "Nimm die andere Quelle")
    assert neu == ["ziel:b"]                                       # ohne Bezug hilft sie keinem Ziel des Menschen
