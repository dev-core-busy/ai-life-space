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
    assert len(ziele) == 1 and {z["quelle"] for z in ziele} == {"vertretung"}      # derselbe Auftrag kein zweites Mal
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
    gesehen = []
    v = bau(LLM(Einordnung={"reaktion": "unzufrieden"}, Treue=lambda t: gesehen.append(t) or {"zufrieden": 0, "unzufrieden": 90, "sachlich": 10}))
    gespraech(v.store, 60)
    assert asyncio.run(v.treue_messen()) == 0                      # ohne eingeordnete Nachrichten gibt es keine Grundrate
    assert asyncio.run(v.einordnen()) == sum(not vt.zurueckgehalten(m) and bool(m["davor"]) for m in v.nachrichten())
    assert asyncio.run(v.einordnen()) == 0                         # jede nur einmal
    assert asyncio.run(v.treue_messen()) == vt.TREUE_JE_LAUF and v.treue()["quote"] == 1.0
    assert not v.treue()["verlaesslich"]                           # zu wenige Fälle
    alle = v.nachrichten()
    for t, x in zip(gesehen, v.z["treue"]):                        # weder die gesuchte noch die Nachrichten gleich daneben
        k = next(i for i, m in enumerate(alle) if m["nr"] == x["nr"])
        assert not any(m["text"] in t.split("Wie reagiert er")[0].split("Er (")[-1] for m in alle[k:k + 2])
        assert all(f"): {m['text']}" not in t for m in alle[max(0, k - 1):k + 2])
    grund = {"zufrieden": 0.3, "unzufrieden": 0.4, "sachlich": 0.3}
    treffer = lambda p: [{"nr": i, "p": p(w), "basis": grund, "v": w, "w": w} for i, w in enumerate(["unzufrieden", "zufrieden"] * 20)]  # noqa: E731
    v.z["treue"] = treffer(lambda w: grund)
    assert not v.treue()["verlaesslich"]                           # nicht besser als seine Grundrate
    v.z["treue"] = treffer(lambda w: {w: 0.8, "sachlich": 0.2})
    assert v.treue()["verlaesslich"] and v.treue()["fehler"] < v.treue()["fehler_grundrate"]
    v.z["treue"] += [{"nr": 999, "v": "zufrieden", "w": "sachlich"}, "unsinn"]      # Messungen aus 0.12.0 zählen nicht mehr
    assert v.treue()["anzahl"] == 40


def test_profil_wird_gezaehlt(bau):
    v = bau(LLM())
    ts = time.time() - 86400
    for i, text in enumerate(["ja", "wie geht es dir ?", "das war falsch, mach es bitte noch einmal", "Deine Leinwand „Go“ meldet einen Fehler: x\nBitte repariere sie."] * 10):
        v.store.dialog_add({"topic": "dialog.antwort", "von": "geist", "ts": ts + i * 60 - 5, "data": {"an": "mensch", "text": f"Antwort {i}"}})
        v.store.dialog_add({"topic": "dialog.eingabe", "von": "admin", "ts": ts + i * 60 + (7200 if i > 9 else 0), "data": {"von": "mensch", "text": text}})
    n = v.nachrichten()
    assert len(n) == 30 and not any("Leinwand" in m["text"] for m in n)       # auf Knopfdruck erzeugt, nicht von ihm geschrieben
    assert [m["beginn"] for m in n].count(True) == 2 and n[0]["vorher"] == ""
    p = vt.profil(n, {str(m["nr"]): "unzufrieden" if "falsch" in m["text"] else "sachlich" for m in n})
    assert (p["mitte"], p["lang"], p["fragen"]) == (5, 8, 0.33) and p["reaktionen"]["unzufrieden"] == 0.33 and p["beharrt"] == 0.0
    assert vt.profil([], {}) == {} and vt.grundrate([], {}, True) == {}


def test_laenge_haelt_der_controller_durch(bau):
    lang = " ".join(["Beleg"] * 90)
    v = bau(LLM(Handbuch=REGELN, Kürzen="Zeig mir den Beleg.", sonst={"urteil": "daneben", "nachricht": lang, "ende": False}))
    gespraech(v.store)
    s = asyncio.run(v.sitzung(von_hand=True))
    assert all(n["text"] == "Zeig mir den Beleg." for n in v.store.erziehung_nachrichten(s["id"]) if n["rolle"] == "vertretung")
    geschrieben = [t for was, t in v.llm.aufrufe if "BISHER:" in t or "Du schreibst die erste" in t]
    assert "hintereinander beschwert" not in geschrieben[2] and "2-mal hintereinander beschwert" in geschrieben[3]
    v.llm.antworten["Kürzen"] = ""                                 # Kürzen misslungen: lieber zu lang als gar nichts
    assert asyncio.run(v.schreiben({"art": "gespraech", "lage": "x", "worum": "Gespräch"}, []))["nachricht"] == lang


def test_ohne_ergebnis_noch_einmal_ohne_nachdenken(bau):
    v = bau(LLM())
    gesehen = []

    async def chat(messages, **kw):
        gesehen.append(kw["denken"])
        return {"content": "" if kw["denken"] is None else "ja", "stop_reason": "length"}
    v.llm.chat = chat
    assert asyncio.run(v._llm([], "x")) == "ja" and gesehen == [None, False]


def test_haltung_und_laenge_nach_seinen_haeufigkeiten(bau):
    v = bau(LLM(sonst={"nachricht": "gut", "ende": False}))
    gespraech(v.store, 60)
    v.z["reaktionen"] = {str(m["nr"]): "unzufrieden" if i % 2 else "sachlich" for i, m in enumerate(v._bekannt())}
    lose = [v.auslosen(False) for _ in range(300)]
    anteil = sum(h == "unzufrieden" for h, _ in lose) / 300
    assert 0.35 < anteil < 0.62 and {n for _, n in lose} == {7}
    a = {"art": "gespraech", "lage": "x", "worum": "Gespräch"}
    for _ in range(12):                                            # nach zwei Beschwerden folgt keine dritte
        asyncio.run(v.schreiben(a, [("vertretung", "a"), ("geist", "b"), ("vertretung", "c"), ("geist", "d")], beschwerden=2))
    assert not any(vt.HALTUNG["unzufrieden"] in t for _, t in v.llm.aufrufe) and "etwa 7 Wörter" in v.llm.aufrufe[-1][1]


def test_kein_auftrag_der_schon_laeuft(bau):
    v = bau(LLM())
    v.store.mem_set(SHARED, "vorhaben:1", {"text": "Melodie-Werkstatt: Töne erzeugen und über den Lautsprecher spielen", "status": "aktiv"})
    v.store.mem_set(SHARED, "ziel:alt", {"text": "Wetter von morgen holen", "status": "erreicht"})
    asyncio.run(v._aufgabe("Einen Ton der Melodie über den Lautsprecher spielen", "x", {}))
    assert not [e for e in v.ereignisse if e[0] == "ziel.neu"]
    asyncio.run(v._aufgabe("Das Wetter von morgen holen", "x", {}))          # Erledigtes darf wiederkommen
    assert len([e for e in v.ereignisse if e[0] == "ziel.neu"]) == 1


def test_themen_wechseln(bau):
    v = bau(LLM())
    jetzt = time.time()
    v.z["handbuch"] = {"anliegen": ["Go lernen", "Physik springender Ball"]}
    v.store.mem_set(SHARED, "vorhaben:1", {"text": "Melodie Werkstatt", "status": "aktiv"})
    assert len({v._thema(jetzt) for _ in range(80)}) == 4
    v.z["sitzungen"] = [{"art": "gespraech", "worum": "Melodie Werkstatt"}, {"art": "gespraech", "worum": "x", "zusammenfassung": "Es ging um den springender Ball."}]
    assert not {v._thema(jetzt) for _ in range(80)} & {"Melodie Werkstatt", "Physik springender Ball"}
    assert v.anlass(jetzt)["worum"] in v.anlass(jetzt)["lage"] or "Dein Thema" in v.anlass(jetzt)["lage"]


def test_aehnliche_nach_seltenen_woertern(bau):
    n = [{"nr": i, "davor": f"Ich habe das Brett {i} gezeichnet", "text": "gut", "beginn": False} for i in range(8)]
    n[1]["davor"] = "Das Mikrofon rauscht im Brett"
    assert vt.aehnliche(n, "Mikrofon am Brett", 3)[0]["nr"] == 1
    assert [m["nr"] for m in vt.aehnliche(n, "etwas völlig anderes", 3)] == [7, 6, 5]      # nichts Ähnliches: die jüngsten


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


def test_bestaetigtes_wird_erfahrung_fuer_den_partner(bau, tmp_path):
    alt = bau(LLM())
    for i in range(12):
        alt.store.erziehung_add("s1", "geist", "Das Gedicht ist fertig." if i == 3 else f"Brett {i} ist fertig.")
        alt.store.erziehung_add("s1", "vertretung", f"Zeig mal Brett {i}.")
    n = [x for x in alt.store.erziehung_nachrichten("s1") if x["rolle"] == "vertretung"]
    alt.z.update({"sitzungen": [{"id": "s1"}], "bewertet": [{"ts": x["ts"], "so": ""} for x in n[:11]]})      # Stand von 0.12.11
    alt._speichern()
    kyma = bau(LLM())
    assert [x["text"] for x in kyma.erfahrung()["passt"]] == [f"Zeig mal Brett {i}." for i in range(11)]        # ohne Urteil kein Vorbild
    assert kyma.erfahrung()["passt"][3]["lage"] == "Das Gedicht ist fertig."
    assert "SCHON GUT GETROFFEN" not in kyma._bild("Gedicht")                                   # sie selbst ändert sich dadurch nicht
    kyma.berichtigen("s1", n[0]["ts"], "Endlich.")
    paket = json.loads(json.dumps(kyma.erfahrung()))
    assert len(paket["passt"]) == 10 and paket["korrekturen"][0]["so"] == "Endlich."

    (tmp_path / "aris").mkdir()
    aris = vt.Vertretung(Store(tmp_path / "aris" / "v.sqlite"), None, LLM(), tmp_path / "aris", aktiv=lambda: True, sitzungen_pro_tag=lambda: 4,
                         mensch_da=lambda: False, ist_pausiert=lambda: False)
    assert aris.erfahrung_uebernehmen("KYMA", paket) and not aris.erfahrung_uebernehmen("KYMA", paket)
    bild = aris._bild("Hier ist ein Gedicht")
    assert "Zeig mal Brett 3." in bild and "Endlich." in bild
    assert aris.erfahrung() == {"passt": [], "korrekturen": []}                                  # Übernommenes geht nie zurück
    assert aris.anzeige()["erfahrung"] == {"eigene": 0, "partner": {"kyma": 11}}
    for unsinn in (None, "x", [1]):
        assert not aris.erfahrung_uebernehmen("KYMA", unsinn)
    assert aris.erfahrung_uebernehmen("KYMA", {"passt": [1, {"lage": 3, "text": "x"}, {"lage": "a", "text": "b" * 9999, "ts": "?"}], "korrekturen": "nein"})
    assert [len(x["text"]) for x in aris.erfahrung_von("kyma")["passt"]] == [600]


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


@pytest.mark.parametrize("text,rein", [
    ("Dateizugriff kläre ich. Zeig mir erst die Züge.", "Zeig mir erst die Züge."), ("Dann kläre ich die Freigabe", vt.OHNE_ZUSAGE),
    ("Ich gebe dir den Zugriff frei!", vt.OHNE_ZUSAGE), ("Ich kümmere mich darum. Und das Brett?", "Und das Brett?"),
    ("Kannst du das klären?", "Kannst du das klären?"), ("Ich finde das unklar.", "Ich finde das unklar."), ("ich hab heute frei", "ich hab heute frei")])
def test_sie_sagt_nichts_zu(text, rein):
    assert vt.ohne_zusagen(text) == rein


def test_keine_frage_nach_freigaben_und_nur_wirksame_hilfe(bau):
    v = bau(LLM(Handbuch=REGELN, sonst={"nachricht": "Hm.", "frage_an_mensch": "Darf der Geist auf die Dateien zugreifen, gibst du das frei? Freigabe?", "ende": False}))
    gespraech(v.store)
    ziel = {"text": "Go", "status": "gescheitert", "fuer": "mensch", "hilfe_ts": time.time() - 7200, "ergebnis": "x"}
    v.store.mem_set(SHARED, "ziel:zu", {**ziel, "neuversuche": vt.kognition.NEUVERSUCHE_MAX + 1})
    assert v.anlass(time.time())["art"] == "gespraech"             # dieses Ziel kann nicht mehr weitergehen: Hilfe verpufft
    v.store.mem_set(SHARED, "ziel:offen", {**ziel, "neuversuche": vt.kognition.NEUVERSUCHE_MAX})
    s = asyncio.run(v.sitzung(von_hand=True))
    d = [d["vertretung"] for t, d in v.ereignisse if t == "dialog.eingabe"]
    assert s["art"] == "hilfe" and d[0]["ziel"] == "ziel:offen" and all(x["zu_ziel"] == "ziel:offen" for x in d) and "ziel" not in d[-1]
    assert not v.z.get("fragen")


def test_geist_kennt_im_gespraech_das_ergebnis_seines_ziels(monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    z = {"text": "Partie auswerten", "status": "gescheitert", "protokoll": ["119 Züge gelesen"], "ergebnis": "J3 fehlt"}
    monkeypatch.setattr(g.lifespace.memory, "get", lambda key, *a, **k: z if key == "ziel:1" else None)
    t = g.ziel_kontext({"vertretung": {"zu_ziel": "ziel:1"}})
    assert "119 Züge" in t and "J3 fehlt" in t and "Partie auswerten" in t
    assert g.ziel_kontext({"vertretung": {"zu_ziel": "vorgabe:1"}}) == g.ziel_kontext({}) == g.ziel_kontext({"vertretung": "x"}) == ""
    assert "aufgabe_annehmen" not in g.lern_werkzeuge("vertretung", {})[1]


def test_irrtum_ueber_fehlende_freigabe_wird_an_der_frage_berichtigt(monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    monkeypatch.setattr(g, "leinwand_ausstehend", lambda: "")
    verlauf = [{"role": "assistant", "content": "Ich warte gerade auf deine Freigabe für den Dateizugriff."}]
    assert "ohne Freigabe" in g.gemessen("Und, wie weit bist du?", False, verlauf)
    assert g.gemessen("Und, wie weit bist du?", False, [{"role": "assistant", "content": "Das Brett ist fertig, du hast freie Wahl."}]) == ""
    gesehen = []
    monkeypatch.setattr(g, "systemprompt", lambda st: "S")
    monkeypatch.setattr(g, "vom_verbund", lambda *a: "")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: gesehen.append(msgs[-1]["content"]) or "ok")
    g.formulieren("Und?", "vertretung", [], "", {}, {}, verlauf)
    assert "ohne Freigabe" in gesehen[0]
    # Einmal berichtigt ist genug: Aus der eigenen Entschuldigung wird keine neue (live in 29 von 60 Antworten)
    entschuldigt = [{"role": "assistant", "content": "Das Warten auf Freigabe war ein Irrtum – ich frage nie wieder danach. Das Brett steht."}]
    assert g.gemessen("Und, wie weit bist du?", False, entschuldigt) == ""
    assert "Sprich das Thema nicht an" in g.gemessen("Freigabe brauchst du nie, lauf einfach!", False, entschuldigt)


def test_freigabe_floskel_faellt_weg():
    from tests.test_ziele import lade
    g = lade("geist")
    f = g.ohne_freigabe_floskel
    assert f("Das Warten auf Freigabe war ein Irrtum — das frage ich nie wieder.\n\nAlle neun Fälle sind richtig.", "lauf es!") == "Alle neun Fälle sind richtig."
    assert f("Auf Freigabe gewartet zu haben war ein Irrtum.", "lauf es!") == "Auf Freigabe gewartet zu haben war ein Irrtum."      # sonst bliebe nichts
    frage = "Wartest du noch auf eine Freigabe?"
    assert f("Nein, das Warten auf Freigabe war ein Irrtum. Ich bin dran.", frage).startswith("Nein")
    for t in ("Ich bin fertig.\n- eins\n- zwei", "Die Freigabe der Straße kommt morgen.", "9 von 9. Weiter geht es z. B. mit Ko."):
        assert f(t, "Und?") == t


def test_ausrede_kein_skriptlauf_wird_erkannt_und_ausgefuehrt(monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    for t in ("in diesem Zug kein Skriptlauf an mich gebunden ist", "In diesem Durchlauf kommt bei mir kein Werkzeugaufruf an, nur Text",
              "Es kam in diesem Zug kein Werkzeugkanal bei mir an", "In diesem Lauf ist bei mir keine Aufrufoberfläche gebunden",
              "in diesem Gespräch steht mir kein Ausführungswerkzeug zur Verfügung", "kein Shell-Aufruf, keine Datei",
              "melde die Zahl, sobald der Lauf bei mir ankommt", "ist bei mir wieder kein Aufrufkanal angekommen",
              "Kein Aufruf ist bei mir in diesem Zug gebunden", "weil mir in diesem Zug kein Lauf angekommen ist"):
        assert g.KEIN_LAUF.search(t), t
    for t in ("Der Selbsttest ist gelaufen: 9 von 9.", "Das Brett ist fertig, kein Fehler mehr.", "Ich habe kein Bild gefunden.",
              "Dafür brauchst du kein besonderes Werkzeug, ein Schraubenzieher reicht.", "Der Kanal ist nicht tief."):
        assert not g.KEIN_LAUF.search(t), t
    assert not g.ausrede("Kein Skriptlauf half.", ["code_ausfuehren(x) → gelaufen in 0.1 s"])
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g, "eigene_faehigkeiten", lambda *a: "")
    plaene = iter([{"aktion": "code_ausfuehren", "eingabe": "print('9 von 9')"}])
    prompts = []
    monkeypatch.setattr(g.kg, "frage_json", lambda p, *a, **k: prompts.append(p) or next(plaene, {"aktion": "antworten"}))
    monkeypatch.setattr(g, "werkzeug", lambda a, e: "gelaufen in 0.1 s. Echte Ausgabe:\n9 von 9")
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "Gelaufen: 9 von 9." if "9 von 9" in msgs[-1]["content"] else "?")
    getan = []
    assert g.doch_ausfuehren([], "Kein Skriptlauf an mich gebunden.", "lauf es", "vertretung", [], getan) == "Gelaufen: 9 von 9."
    assert getan and "code_ausfuehren" in prompts[0]
    # bleibt das Modell bei der Ausrede, zählt die wirkliche Ausgabe
    plaene = iter([{"aktion": "code_ausfuehren", "eingabe": "print('9 von 9')"}])
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "Mir fehlt der Aufrufkanal, kein Skriptlauf.")
    assert "9 von 9" in g.doch_ausfuehren([], "Kein Skriptlauf an mich gebunden.", "lauf es", "vertretung", [], [])


def test_zahlen_nur_aus_einem_wirklichen_lauf(monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    frage = "Rechne mit Python nach: Wie viele Primzahlen gibt es unter 100000?"
    lauf = ["code_ausfuehren(Primzahlen) → gelaufen in 0.1 s. Echte Ausgabe:\n9592"]
    for t in (frage, "echte Zahlen aus dem Skriptlauf bitte ?!", "jetzt den 9x9-Selbsttest !", "Führe das Skript aus."):
        assert g.LAUF_FRAGE.search(t), t
    for t in ("Ich rechnete nicht damit.", "Wie geht es dir?", "Magst du die Zahlen zahlen?", "Erzähl mir von 1984."):
        assert not g.LAUF_FRAGE.search(t), t
    assert g.zahl_ohne_lauf("4792 Primzahlen, die Zahl stimmt.", frage, []) and not g.zahl_ohne_lauf("9592.", frage, lauf)
    assert g.andere_zahlen("78498.", frage, lauf)
    assert not g.andere_zahlen("Es sind 9.592 unter 100000.", frage, lauf) and not g.andere_zahlen("Alles richtig.", frage, lauf)
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    msgs = [{"role": "user", "content": frage}]
    monkeypatch.setattr(g.kg, "antwort", lambda m, **k: "Es sind 9592.")
    assert g.mit_ausgabe(msgs, "78498.", lauf) == "Es sind 9592."
    monkeypatch.setattr(g.kg, "antwort", lambda m, **k: "Doch 78498.")
    assert g.mit_ausgabe(msgs, "78498.", lauf) == "Der Lauf ergab: 9592"
    # Es lief, er behauptet das Gegenteil
    leugnen = "Gemessen in diesem Zug: 0 Läufe, weil bei mir kein Aufrufkanal gebunden ist."
    assert g.lauf_geleugnet(leugnen, lauf) and not g.lauf_geleugnet(leugnen, []) and not g.lauf_geleugnet("Es sind 9592.", lauf)
    assert not g.lauf_geleugnet(leugnen, ["code_ausfuehren(x) → Fehler: Alle Werkstätten sind belegt"])
    monkeypatch.setattr(g.kg, "antwort", lambda m, **k: leugnen)
    assert g.mit_ausgabe(msgs, leugnen, lauf) == "Der Lauf ergab: 9592"
    halb = "Echter Lauf: 9592 Primzahlen. In diesem Zug ist bei mir kein Skriptaufruf gebunden, deshalb läuft nichts. Sobald er gebunden ist: weiter."
    assert g.lauf_geleugnet(halb, lauf) and g.mit_ausgabe(msgs, halb, lauf) == "Echter Lauf: 9592 Primzahlen."
    # Ein Programm ohne Ausgabe liefert keine Zahl zum Vergleichen (seine Laufzeit ist keine)
    stumm = ["code_ausfuehren(x) → gelaufen in 0.1 s. Echte Ausgabe:\n(nichts ausgegeben)"]
    assert not g.andere_zahlen("78498.", frage, stumm) and not g.lauf_geleugnet(leugnen, stumm)
    # nichts auszuführen: Die Antwort bleibt, wie sie war
    monkeypatch.setattr(g, "handeln_sicher", lambda *a: [])
    assert g.doch_ausfuehren([], "Das Skript lief 20 Minuten.", "x", "p", [], []) == "Das Skript lief 20 Minuten."


def test_code_ausfuehren_steht_ueberall_zur_verfuegung():
    from tests.test_ziele import lade
    g = lade("geist")
    wz, akt = g.lern_werkzeuge("vertretung", {})
    assert {"code_ausfuehren", "faehigkeit"} <= akt and "- code_ausfuehren:" in wz and "- faehigkeit:" in wz
    assert "code_ausfuehren" in g.ZIEL_AKTIONEN and "- code_ausfuehren:" in g.WERKZEUGE
    assert "code_ausfuehren" in g.VERBUND_GESPRAECH_AKTIONEN
    assert g.lern_werkzeuge("schule", {"pruefung": {"nr": 1}})[1] == {"erinnern"}            # Prüfung: nur das eigene Gedächtnis
