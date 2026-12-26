"""Gespräch: Freigaben per Chat/Sprache, Anwesenheit, Bilder im Verlauf, behauptete Grenzen, Anteilsschätzung."""

import asyncio
import base64
import time
from types import SimpleNamespace

import pytest

from controller.approvals import ApprovalDenied, ApprovalManager, FreigabeConfig
from controller.events import EventError, dialog_pruefen
from controller.store import Store
from lifespace import kognition as kg


def manager(**cfg):
    gesendet = []

    async def publish(topic, data):
        gesendet.append((topic, data))
    return ApprovalManager(FreigabeConfig(aktiv=True, **cfg), publish=publish), gesendet


def test_anwesend_wird_aktiv_gefragt_und_per_chat_entschieden():
    async def lauf():
        m, gesendet = manager(timeout_s=1)
        m.kontakt()
        t = asyncio.create_task(m.request("neue_domain", "s", "Erster Aufruf von example.org", {}))
        await asyncio.sleep(0.05)
        frage = [d for top, d in gesendet if top == "dialog.antwort"]
        assert frage and "ja" in frage[0]["text"] and frage[0]["freigabe"] == 1
        await asyncio.sleep(1.3)                      # Frist abgelaufen – aber jemand ist da: wartet weiter
        assert not t.done()
        assert await m.antwort_aus_text("Ja, mach das", "Chat")
        return await t
    assert asyncio.run(lauf()) == "per Chat"


def test_nein_und_nummer_und_kein_zufallstreffer():
    async def lauf():
        m, _ = manager(timeout_s=30)
        m.kontakt()
        t1 = asyncio.create_task(m.request("neue_domain", "s", "a.example", {}))
        t2 = asyncio.create_task(m.request("neue_domain", "s", "b.example", {}))
        await asyncio.sleep(0.05)
        assert await m.antwort_aus_text("Ja, ich finde das eine gute Idee, aber erzähl mir erst mehr dazu bitte", "Chat") is None
        assert await m.antwort_aus_text("wie geht es dir?", "Chat") is None
        assert (await m.antwort_aus_text("nein 1", "Chat"))["status"] == "abgelehnt"
        assert (await m.antwort_aus_text("ok", "Sprache"))["id"] == 2        # ohne Nummer: die zuletzt gestellte
        with pytest.raises(ApprovalDenied):
            await t1
        return await t2
    assert asyncio.run(lauf()) == "per Sprache"


def test_ohne_anwesenheit_ablauf_aber_wichtiges_wartet():
    async def lauf():
        m, gesendet = manager(timeout_s=1)
        with pytest.raises(ApprovalDenied):
            await m.request("neue_domain", "s", "x.example", {})
        assert not [d for top, d in gesendet if top == "dialog.antwort"]       # niemand da: nicht im Chat fragen
        t = asyncio.create_task(m.request("selbstaenderung", "s", "Änderung an s", {}))
        await asyncio.sleep(1.3)
        assert not t.done()                                                     # wichtig: kein automatisches Nein
        m.kontakt()                                                             # Mensch kommt dazu …
        for _ in range(40):
            if m.items[2].gefragt:
                break
            await asyncio.sleep(0.1)
        await m.decide(2, True)
        return await t
    asyncio.run(lauf())


def test_bilder_im_verlauf_als_datei(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 100).decode()
    st.dialog_add({"topic": "dialog.antwort", "ts": 1.0, "data": {
        "text": "Hier ist es", "bilder": [{"base64": png, "typ": "image/png", "quelle": "https://example.org/a.png"},
                                          {"base64": "kaputt!!", "typ": "image/png"}, "unsinn"]}},
                  tmp_path / "bilder")
    (eintrag,) = st.dialog()
    bilder = eintrag["data"]["bilder"]
    assert bilder[0]["datei"].endswith(".png") and "base64" not in bilder[0]
    assert (tmp_path / "bilder" / bilder[0]["datei"]).read_bytes().startswith(b"\x89PNG")
    assert "datei" not in bilder[1] and len(bilder) == 2


def test_bild_metadaten_bleiben_im_verlauf(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    st.dialog_add({"topic": "dialog.antwort", "ts": 1.0, "data": {"text": "x", "bilder": [
        {"quelle": "https://e.org/a.jpg", "typ": "image/jpeg", "titel": "Wolke", "urheber": "Anna",
         "lizenz": "CC BY 2.0", "seite": "https://e.org/a", "fremd": "weg", "titel2": 5}]}}, tmp_path / "b")
    (b,) = st.dialog()[0]["data"]["bilder"]
    assert b == {"quelle": "https://e.org/a.jpg", "typ": "image/jpeg", "titel": "Wolke", "urheber": "Anna",
                 "lizenz": "CC BY 2.0", "seite": "https://e.org/a"}


def test_dialog_verlauf_begrenzt(tmp_path, monkeypatch):
    st = Store(tmp_path / "db.sqlite")
    monkeypatch.setattr(Store, "DIALOG_MAX", 10)
    for i in range(25):
        st.dialog_add({"topic": "dialog.eingabe", "ts": i, "data": {"text": str(i)}})
    texte = [e["data"]["text"] for e in st.dialog(100)]
    assert texte == [str(i) for i in range(15, 25)]


def test_dialog_ordnen_antwort_unter_ihre_frage():
    def e(ts, art, **d):
        return {"ts": ts, "topic": "dialog." + art, "von": "x", "data": d}
    verlauf = [
        e(1, "eingabe", text="Frage A"), e(2, "eingabe", text="Frage B"),
        e(10, "antwort", text="zu A", auf="Frage A"),
        e(11, "antwort", text="zu gesprochen", auf="Gesagt", kanal="sprache", auf_ts=1.5),
        e(12, "antwort", text="zu B", auf="Frage B"),
        e(14, "eingabe", text="Frage A"), e(15, "antwort", text="Hallo!", auf=""),
        e(16, "antwort", text="zu A, neu", auf="Frage A"),
        e(17, "antwort", text="alt", auf="Früher gesagt", kanal="sprache"),
        e(18, "antwort", text="seltsam", auf="Fremd", kanal="sprache", auf_ts="morgen")]
    neu = Store.dialog_ordnen(verlauf)
    assert [x["data"]["text"] for x in neu] == ["Frage A", "zu A", "zu gesprochen", "Frage B", "zu B", "Frage A",
                                                "Hallo!", "zu A, neu", "alt", "seltsam"]
    assert neu[2]["frage_ts"] == 1.5 and neu[-2]["frage_ts"] == 17 and neu[-1]["frage_ts"] == 18
    assert "frage_ts" not in verlauf[3]                        # Eingabe bleibt unverändert


def test_dialog_ordnen_zeiten_laufen_nie_rueckwaerts():
    """Live: Eine Ansage kam zwischen Frage und später Antwort und stand darunter – 07:44:30 über 07:43:38."""
    def e(ts, art, **d):
        return {"ts": ts, "topic": "dialog." + art, "von": "x", "data": d}
    neu = Store.dialog_ordnen([e(1, "eingabe", text="Frage A"), e(5, "antwort", text="Ansage", auf="", kanal="sprache", ansage=True),
                               e(7, "eingabe", text="Frage B"), e(9, "antwort", text="zu A", auf="Frage A"),
                               e(10, "antwort", text="zu B", auf="Frage B")])
    assert [x["data"]["text"] for x in neu] == ["Frage A", "Ansage", "zu A", "Frage B", "zu B"]


def test_behauptete_grenzen():
    for t in ("Ich kann leider keine Bilder aus dem Internet laden.", "Ich bin ein textbasiertes System.",
              "Darauf habe ich keinen Zugriff.", "Das liegt außerhalb meiner Fähigkeiten.",
              "Ich zeige keine Bilder direkt – hier arbeitet nur Text.", "Bilder kann ich hier nicht anzeigen."):
        assert kg.behauptete_grenze(t), t
    for t in ("Ich kann dir gern helfen.", "Das Bild zeigt einen Hund.", "Gern, hier ist die Antwort.",
              "Das Bild zeigt nur Text auf einem Schild.", "Das kann ich dir gern zeigen."):
        assert not kg.behauptete_grenze(t), t


def test_anteil_geist():
    eigenes = "Erinnerung: Gespräch über Bubblewrap und Sandboxen. Notiz: mag Python"
    hoch = kg.anteil_geist("Wir hatten über Bubblewrap und Sandboxen gesprochen, du magst Python.", eigenes, "Weißt du noch?")
    niedrig = kg.anteil_geist("Paris ist die Hauptstadt von Frankreich und liegt an der Seine.", eigenes, "Hauptstadt?")
    assert hoch > 0.3 and niedrig == 0.0
    assert kg.anteil_geist("Ja.", eigenes) is None


def lade_geist(monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("geist_test", Path(__file__).resolve().parent.parent / "examples/geist/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dialog_handelt_wirklich_und_zeigt_bild(monkeypatch):
    """„Lade ein Wolkenbild und zeig es“: Bild wird gesucht, geladen, angesehen und der Antwort beigelegt."""
    import json as _json
    g = lade_geist(monkeypatch)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"1" * 200).decode()
    commons = {"query": {"pages": {"1": {"title": "File:Wolke.jpg", "imageinfo": [{
        "thumburl": "https://upload.wikimedia.org/x/thumb/a/Wolke.jpg/500px-Wolke.jpg", "mime": "image/jpeg",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Wolke.jpg"}]}}}}
    abrufe = []

    def fetch(url, mode="text", **_):
        abrufe.append(url)
        if "api.php" in url:
            return {"text": _json.dumps(commons)}
        return {"content_type": "image/png", "data_base64": png}
    monkeypatch.setattr(g.lifespace.web, "fetch", fetch)
    monkeypatch.setattr(g.lifespace.llm, "see", lambda daten, frage, media_type="", **k: "Eine Haufenwolke vor blauem Himmel.")
    plaene = iter([{"aktion": "bild_suchen", "eingabe": "Wolken"}, {"aktion": "antworten"}])
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: next(plaene, {"aktion": "antworten"}))
    g.gesehen.clear()
    getan = g.handeln("Lade ein zufälliges Wolkenbild und zeig es mir", "mensch", [])
    assert len(getan) == 1 and "Haufenwolke" in getan[0] and "Wolke.jpg" in getan[0]
    assert g.gesehen and g.gesehen[0]["base64"] == png and g.gesehen[0]["typ"] == "image/png"
    assert any("api.php" in u for u in abrufe) and any("500px" in u for u in abrufe)


def test_dialog_ohne_handlung_bei_unbrauchbarem_plan(monkeypatch):
    g = lade_geist(monkeypatch)
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: ["kein", "plan"])
    assert g.handeln("Wie geht es dir?", "mensch", []) == []


def test_bild_suchen_ueber_openverse_mit_lizenz(monkeypatch):
    import json as _json
    g = lade_geist(monkeypatch)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"2" * 100).decode()
    ov = {"results": [{"title": "Cumulus", "creator": "Anna", "license": "by", "license_version": "2.0",
                       "thumbnail": "https://api.openverse.org/v1/images/1/thumb/",
                       "foreign_landing_url": "https://flickr.com/p/1"}]}

    def fetch(url, mode="text", **_):
        if "/v1/images/?" in url:
            return {"status": 200, "text": _json.dumps(ov)}
        return {"status": 200, "content_type": "image/jpeg", "data_base64": png}
    monkeypatch.setattr(g.lifespace.web, "fetch", fetch)
    monkeypatch.setattr(g.lifespace.llm, "see", lambda *a, **k: "Weiße Haufenwolke.")
    g.gesehen.clear()
    erg = g.bild_suchen("cloud")
    assert "Openverse" in erg and "CC BY 2.0" in erg and "Haufenwolke" in erg
    assert g.gesehen[0]["titel"] == "Cumulus" and g.gesehen[0]["seite"] == "https://flickr.com/p/1"


def test_bild_suchen_meldet_sperre_klar(monkeypatch):
    """Verweigert eine Quelle den Zugriff (HTTP 403), steht das im Ergebnis – nicht „kein passendes Bild“."""
    g = lade_geist(monkeypatch)
    monkeypatch.setattr(g.lifespace.web, "fetch", lambda url, mode="text", **_: {"status": 403, "text": "Please respect"})
    g.gesehen.clear()
    erg = g.bild_suchen("Wolke")
    assert erg.startswith("KEIN Bild geladen") and "Openverse: HTTP 403" in erg and "Commons: HTTP 403" in erg
    assert not g.gesehen


def test_angekuendigtes_bild_wird_ehrlich_neu_formuliert(monkeypatch):
    g = lade_geist(monkeypatch)
    assert g.VERSPRECHEN.search("*[Bild: Wolke – wird jetzt geladen und angezeigt]*")
    assert g.VERSPRECHEN.search("Ich hole mir jetzt ein lizenzfreies Wolkenbild.")
    for t in ("Ich zeige dir jetzt Schritt für Schritt, wie das geht.", "Das Bild zeigt eine Wolke."):
        assert not g.VERSPRECHEN.search(t), t
    antworten = iter(["Ich hole mir gleich ein Bild.", "Das Laden ist gescheitert (HTTP 403)."])
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: next(antworten))
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    erste = g.ehrlich_neu([], "[Bild: kommt]", ["bild_suchen(Wolke) → KEIN Bild geladen"])
    assert erste.startswith("Ehrlich gesagt: In diesem Zug habe ich kein Bild geladen (bild_suchen(Wolke)")
    assert g.ehrlich_neu([], "[Bild: kommt]", []) == "Das Laden ist gescheitert (HTTP 403)."


def test_dialog_nimmt_kamerafoto_auf_und_zeigt_es(monkeypatch):
    g = lade_geist(monkeypatch)
    jpg = b"\xff\xd8\xff\xe0kamera-test\xff\xd9"
    monkeypatch.setattr(g.lifespace.kamera, "foto", lambda *a, **k: jpg)
    fragen = []
    monkeypatch.setattr(g.lifespace.llm, "see",
                        lambda daten, frage, media_type="", **k: fragen.append((daten, media_type)) or "Ein Schreibtisch.")
    plaene = iter([{"aktion": "kamera_foto", "eingabe": "Was liegt auf dem Tisch?"}, {"aktion": "antworten"}])
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: next(plaene, {"aktion": "antworten"}))
    g.gesehen.clear()
    getan = g.handeln("Mach einen Snapshot der Kamera", "mensch", [])
    assert len(getan) == 1 and "Schreibtisch" in getan[0]
    assert fragen == [(jpg, "image/jpeg")]
    assert g.gesehen[0]["quelle"] == "kamera" and base64.b64decode(g.gesehen[0]["base64"]) == jpg


def test_kamerafoto_meldet_fehlende_kamera(monkeypatch):
    g = lade_geist(monkeypatch)

    def kaputt(*a, **k):
        raise g.lifespace.LifespaceError(-32000, "Kamera nicht konfiguriert")
    monkeypatch.setattr(g.lifespace.kamera, "foto", kaputt)
    g.gesehen.clear()
    erg = g.werkzeug("kamera_foto", "")
    assert erg.startswith("KEIN Kamerafoto") and "nicht konfiguriert" in erg and not g.gesehen


def test_dialog_eintrag_loeschen(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    ordner = tmp_path / "bilder"
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"1" * 50).decode()
    bild = {"base64": png, "typ": "image/png", "quelle": "q"}
    st.dialog_add({"topic": "dialog.eingabe", "ts": 1.0, "data": {"text": "Frage"}})
    st.dialog_add({"topic": "dialog.antwort", "ts": 2.0, "data": {"text": "A", "bilder": [bild]}}, ordner)
    st.dialog_add({"topic": "dialog.antwort", "ts": 3.0, "data": {"text": "B", "bilder": [bild], "auf": "Gesagt",
                                                                    "kanal": "sprache", "auf_ts": 2.5}}, ordner)
    frage, a, b = st.dialog()
    datei = ordner / a["data"]["bilder"][0]["datei"]
    assert st.dialog_loeschen(a["id"], bilder=ordner)
    assert datei.exists()                                     # B verweist noch auf dasselbe Bild
    assert st.dialog_loeschen(b["id"], nur_frage=True, bilder=ordner)
    (_, b2) = st.dialog()
    assert b2["data"]["text"] == "B" and "auf" not in b2["data"] and "auf_ts" not in b2["data"]
    assert st.dialog_loeschen(b["id"], bilder=ordner)
    assert not datei.exists()
    assert [e["data"]["text"] for e in st.dialog()] == ["Frage"]
    assert not st.dialog_loeschen(a["id"])
    with pytest.raises(Exception):
        st.dialog_loeschen("1; DROP TABLE dialog")


def test_im_dialog_sprechen_nur_mensch_und_geist(tmp_path):
    """Live stellte ein selbst entwickeltes Skript jede Stunde „Passt das?“ in den Dialog, auch nachts."""
    for script in ("leinwand_block_schreiber", "faehigkeiten", "faehigkeiten@probe", "geist@werkstatt:1", None):
        for topic in ("dialog.antwort", "dialog.eingabe"):
            with pytest.raises(EventError, match="Gespräch zwischen dem Menschen und dem Geist"):
                dialog_pruefen(script, topic)
        dialog_pruefen(script, "briefing.fertig")
        dialog_pruefen(script, ["kaputt"])
    dialog_pruefen("geist", "dialog.antwort")
    dialog_pruefen("geist@probe", "dialog.antwort")
    dialog_pruefen("pruefstand", "dialog.eingabe")
    with pytest.raises(EventError):
        dialog_pruefen("geist", "dialog.eingabe")         # er spricht nicht mit der Stimme des Menschen
    st = Store(tmp_path / "db.sqlite")                       # was früher hineingeschrieben wurde: gespeichert, aber nicht mehr zu sehen
    for ts, topic, von, text in ((1, "dialog.eingabe", "admin", "Hallo"), (2, "dialog.antwort", "geist", "Guten Tag"),
                                 (3, "dialog.antwort", "leinwand_block_schreiber", "Passt das?"), (4, "dialog.antwort", "controller", "Freigabe?")):
        st.dialog_add({"topic": topic, "ts": ts, "von": von, "data": {"text": text}})
    assert [e["data"]["text"] for e in st.dialog()] == ["Hallo", "Guten Tag", "Freigabe?"]
    assert [e["data"]["text"] for e in st.dialog(2)] == ["Guten Tag", "Freigabe?"]
