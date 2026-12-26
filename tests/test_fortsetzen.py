"""Was nur an Token-Mangel, einem fehlenden Gerät oder einem Neustart hängt, geht von selbst weiter – nichts gilt als gescheitert."""

import pytest
from test_ziele import Speicher, geist_vorbereiten, kg_vorbereiten, lade

LIMIT = "Fehler: Token-Limit pro hour erreicht (800000)"


def test_ausfall_erkennt_nur_stoerungen():
    from lifespace import kognition as kg
    assert kg.ausfall(LIMIT) == ("llm", "") and kg.ausfall("LLM nicht verfügbar: x")[0] == "llm"
    assert kg.ausfall("Fehler: Kein Browser als Kamera verbunden") == ("geraet", "kamera")
    for text in ("Fehler: HTTP 404", "", None, "keine Treffer", "Test fehlgeschlagen"):
        assert kg.ausfall(text) is None


def test_werkzeug_ohne_kontingent_kostet_keinen_schritt(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [{"aktion": "faehigkeit", "eingabe": {"name": "x"}}] * 3)
    monkeypatch.setattr(g, "werkzeug", lambda *a: "{'fehler': 'Token-Limit pro hour erreicht'}")
    g.zielrunde["ab"] = 9e12
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and z["runden"] == 0 and z["schritte_offen"] == 0 and z["wartet"]["art"] == "llm"
    assert g.zielrunde["ab"] < g.kg.jetzt() + 3700                 # die Zielrunde kommt, sobald es sich lohnt
    g.ziel_verfolgen(k, st)
    assert len(prompts) == 1                                       # vorher kein weiterer Aufruf


def test_seite_ueber_fehler_ist_keine_stoerung(monkeypatch):
    g = lade("geist")
    assert g.stoerung("lesen", "Das Forum meldet: Token-Limit pro hour erreicht") is None
    assert g.stoerung("lesen", LIMIT) == ("llm", "")


def test_fehlendes_geraet_anderer_weg_dann_warten(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [{"aktion": "kamera_foto", "eingabe": ""}] * 6, max_schritte=3)
    monkeypatch.setattr(g, "werkzeug", lambda *a: "Fehler: Kein Browser als Kamera verbunden")
    da = [False]
    monkeypatch.setattr(g.kg, "geraet_bereit", lambda name: da[0])
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert "Kamera nicht verbunden" in prompts[1] and len(prompts) == 2
    assert z["wartet"]["was"] == "kamera" and z["runden"] == 0 and z["status"] == "unterbrochen"
    g.ziel_verfolgen(k, st)
    assert len(prompts) == 2
    da[0] = True
    monkeypatch.setattr(g, "werkzeug", lambda *a: "ok: Foto")
    g.ziel_verfolgen(k, st)
    assert len(prompts) > 2


def test_meilenstein_ohne_geraet_wird_nach_einem_tag_umgeplant(monkeypatch):
    g, mem, k, st, *_ = geist_vorbereiten(monkeypatch, [{"aktion": "kamera_foto", "eingabe": ""}] * 6, max_schritte=3)
    monkeypatch.setattr(g, "werkzeug", lambda *a: "Fehler: Kein Browser als Kamera verbunden")
    ereignisse = []
    monkeypatch.setattr(g.lifespace.events, "publish", lambda t, d: ereignisse.append(t))
    vkey = g.kg.vorhaben_anlegen("Sehen", [{"text": "Foto machen", "erfolgskriterium": "Foto"}, {"text": "Auswerten", "erfolgskriterium": "Wert"}])
    zkey = g.kg.vorhaben_weiter(vkey)
    mem.set(zkey, {**mem.get(zkey, geteilt=True), "geraet_seit": g.kg.jetzt() - g.kg.WARTEN_MEILENSTEIN_S - 5}, geteilt=True)
    g.ziel_verfolgen({"daten": {"key": zkey}}, st)
    assert mem.get(zkey, geteilt=True)["status"] == "gescheitert" and "vorhaben.umplanen" in ereignisse


def test_im_leerlauf_geht_das_naechste_ziel_gleich_weiter(monkeypatch):
    """Live stand der Geist acht Minuten still, obwohl zwölf Ziele warteten."""
    g = lade("geist")
    jetzt, energie = g.kg.jetzt(), {"wert": 0.1}
    ziele = [{"key": "ziel:eben", "status": "unterbrochen", "quelle": "verbund", "erstellt": 1, "zuletzt": jetzt - 30},
             {"key": "ziel:wartet", "status": "unterbrochen", "quelle": "verbund", "erstellt": 1, "wartet": {"art": "llm", "bis": 9e12}},
             {"key": "ziel:alt", "status": "unterbrochen", "quelle": "verbund", "erstellt": 1, "zuletzt": jetzt - 700},
             {"key": "ziel:mensch", "status": "unterbrochen", "quelle": "mensch", "erstellt": 1, "zuletzt": jetzt - 650}]
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [z for z in ziele if z["status"] == status])
    monkeypatch.setattr(g.kg, "aufgaben", lambda: [])
    monkeypatch.setattr(g.kg, "eingeschaltet", lambda dienst: True)
    monkeypatch.setattr(g.kg, "selbst", lambda feld, standard=None: {"bedarf": {"energie": energie["wert"]}} if feld == "antrieb" else standard)
    g.im_leerlauf()
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:alt" and g.eingang.empty()       # genau eines, das am längsten ruht
    energie["wert"] = 1.0                                                                    # Kontingent leer: nur Aufträge des Menschen
    g.im_leerlauf()
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:mensch"
    ziele[:] = ziele[:2]
    g.im_leerlauf()
    assert g.eingang.empty()


def test_ohne_pruefer_kein_haken(monkeypatch):
    g, mem, k, st, *_ = geist_vorbereiten(monkeypatch, [{"aktion": "fertig", "eingabe": "alles da", "erreicht": True}])

    def pruefen(*a):
        g.kg.llm_fehler = "Token-Limit pro hour erreicht"
        return None, ""
    monkeypatch.setattr(g.kg, "ziel_pruefen", pruefen)
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    assert z["status"] == "unterbrochen" and "alles da" in z["protokoll"][-1] and z["wartet"]["art"] == "llm"


def test_angehaltenes_ruht_und_wichtiges_kommt_zuerst(monkeypatch):
    g = lade("geist")
    ziele = [{"key": f"ziel:{i}", "status": "offen", "erstellt": i} for i in range(10)]
    ziele[1]["wartet"] = {"art": "llm", "bis": 9e12}
    monkeypatch.setattr(g.kg, "ziele", lambda status, n=50: [z for z in ziele if z["status"] == status])
    monkeypatch.setattr(g.kg, "aufgaben", lambda: [{"key": "ziel:9", "gewicht": 9.5}, {"key": "vorhaben:v", "ziel": "ziel:7", "gewicht": 8},
                                                   {"key": "ziel:0", "gewicht": 9, "pausiert": True}])
    assert [z["key"] for z in g.wiederaufnahme(4)] == ["ziel:9", "ziel:7", "ziel:2", "ziel:3"]
    leicht, schwer = ({"typ": "ziel", "quelle": "x", "basis": 0.5, "eingang": 9e12, "daten": {"gewicht": w}} for w in (2, 9))
    assert g.salienz(schwer, {}) > 1.5 * g.salienz(leicht, {})


def test_ausfaelle_nachholen_genau_einmal(monkeypatch):
    kg, mem = kg_vorbereiten(monkeypatch)
    basis = {"text": "Wolken", "status": "gescheitert", "quelle": "neugier", "erledigt": kg.jetzt() - 3600}
    mem.set("ziel:a", {**basis, "ergebnis": LIMIT}, geteilt=True)
    mem.set("ziel:b", {**basis, "ergebnis": "Fehler: Kein Browser als Mikrofon verbunden"}, geteilt=True)
    mem.set("ziel:c", {**basis, "ergebnis": "keine Quelle gefunden"}, geteilt=True)
    mem.set("ziel:d", {**basis, "ergebnis": LIMIT, "erledigt": kg.jetzt() - 30 * 86400}, geteilt=True)
    ms = [{"text": "eins", "status": "erreicht"}, {"text": "zwei", "status": "blockiert", "versuche": 2, "ergebnis": LIMIT}]
    mem.set("vorhaben:v", {"text": "Schach", "status": "aufgegeben", "erledigt": kg.jetzt() - 60, "meilensteine": ms}, geteilt=True)
    assert len(kg.ausfaelle_nachholen()) == 3 and kg.ausfaelle_nachholen() == []
    assert mem.get("ziel:a", geteilt=True)["status"] == "unterbrochen" and mem.get("ziel:b", geteilt=True)["wartet"]["was"] == "mikrofon"
    assert [mem.get(f"ziel:{x}", geteilt=True)["status"] for x in "cd"] == ["gescheitert"] * 2
    v = mem.get("vorhaben:v", geteilt=True)
    assert v["status"] == "aktiv" and [m["status"] for m in v["meilensteine"]] == ["erreicht", "offen"]


# --------------------------------------------------------------------------- Lernaufträge
@pytest.fixture
def dienst(monkeypatch):
    f, mem, ereignisse = lade("faehigkeiten"), Speicher(), []
    for attr in ("get", "set", "keys", "erhoehen"):
        monkeypatch.setattr(f.lifespace.memory, attr, getattr(mem, attr))
    monkeypatch.setattr(f.lifespace.memory, "delete", lambda k, geteilt=False: mem.pop((geteilt, k), None))
    monkeypatch.setattr(f.lifespace.events, "publish", lambda t, d: ereignisse.append((t, d)))
    monkeypatch.setattr(f.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(f.kg, "aufgaben", lambda: [])
    return f, mem, ereignisse


def test_lernauftrag_uebersteht_token_mangel_und_neustart(dienst, monkeypatch):
    f, mem, ereignisse = dienst
    f.annehmen({"beschreibung": "Wetter holen", "auftrag": "a1"})
    monkeypatch.setattr(f, "lernen", lambda d: f.ablehnen("", d["beschreibung"], d["auftrag"], "LLM nicht verfügbar: Token-Limit"))
    f.bearbeiten(f.naechster())
    a = mem.get("lernauftrag:a1", geteilt=True)
    assert a["status"] == "offen" and a["wartet"]["art"] == "llm" and not ereignisse and f.naechster() is None
    mem.set("lernauftrag:a1", {**a, "status": "in_arbeit", "wartet": None}, geteilt=True)      # Neustart mitten in der Arbeit
    f.nach_neustart()
    assert mem.get("lernauftrag:a1", geteilt=True)["neustarts"] == 1
    monkeypatch.setattr(f, "lernen", lambda d: f.melden("faehigkeit.gelernt", {"name": "wetter", "auftrag": d["auftrag"]}))
    f.bearbeiten(f.naechster())
    a = mem.get("lernauftrag:a1", geteilt=True)
    assert a["status"] == "gelernt" and "wetter" in a["ergebnis"] and ereignisse[-1][0] == "faehigkeit.gelernt"
    mem.set("lernauftrag:a1", {**a, "erledigt": 1}, geteilt=True)
    f.nach_neustart()
    assert mem.get("archiv:lernauftrag:a1", geteilt=True) and not mem.get("lernauftrag:a1", geteilt=True)


def test_lernauftrag_reihenfolge_und_grenzen(dienst, monkeypatch):
    f, mem, ereignisse = dienst
    for i in range(3):
        f.annehmen({"beschreibung": f"Fähigkeit {i}", "auftrag": f"a{i}"})
    monkeypatch.setattr(f.kg, "aufgaben", lambda: [{"key": "lernauftrag:a2", "gewicht": 9}, {"key": "lernauftrag:a1", "gewicht": 9.5, "pausiert": True}])
    assert f.naechster()["key"] == "lernauftrag:a2"
    monkeypatch.setattr(f, "lernen", lambda d: 1 / 0)              # ein Fehler im Dienst: abgelehnt statt endlos wiederholt
    f.bearbeiten(f.naechster())
    assert mem.get("lernauftrag:a2", geteilt=True)["status"] == "abgelehnt" and "ZeroDivisionError" in ereignisse[-1][1]["grund"]
    mem.set("lernauftrag:a0", {**mem.get("lernauftrag:a0", geteilt=True), "status": "in_arbeit", "neustarts": f.NEUSTARTS_MAX}, geteilt=True)
    f.nach_neustart()
    assert mem.get("lernauftrag:a0", geteilt=True)["status"] == "abgelehnt"


def test_ziel_ruht_bis_zur_faehigkeit_und_kennt_dann_das_ergebnis(monkeypatch):
    g, mem, k, st, prompts, _ = geist_vorbereiten(monkeypatch, [{"aktion": "faehigkeit_lernen", "eingabe": "Wetter holen"}] +
                                                  [{"aktion": "fertig", "eingabe": "x", "erreicht": True}])
    monkeypatch.setattr(g, "LERNEN_WARTEN_S", 0)
    monkeypatch.setattr(g, "werkzeug", lambda aktion, e: g.faehigkeit_lernen(e))
    g.ziel_verfolgen(k, st)
    z = mem.get("ziel:t1", geteilt=True)
    auftrag = z["lernauftraege"][0]
    lern = mem.get(f"lernauftrag:{auftrag}", geteilt=True)
    assert z["wartet"] == {**z["wartet"], "art": "lernen", "was": auftrag} and lern["fuer"] == "ziel:t1"
    g.ziel_verfolgen(k, st)
    assert len(prompts) == 1                                       # ruht
    mem.set(f"lernauftrag:{auftrag}", {**lern, "status": "gelernt", "ergebnis": "Fähigkeit wetter gelernt"}, geteilt=True)
    g.lernergebnis({"topic": "faehigkeit.gelernt", "data": {"auftrag": auftrag, "name": "wetter"}})
    assert g.eingang.get_nowait()["data"]["key"] == "ziel:t1"
    g.lernergebnisse.clear()                                       # auch nach einem Neustart des Geistes
    g.ziel_verfolgen(k, st)
    assert "Fähigkeit wetter gelernt" in prompts[1] and mem.get("ziel:t1", geteilt=True)["status"] == "erreicht"
