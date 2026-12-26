"""Leinwände: vom Geist gezeichnete, interaktive Darstellungen im Chat (controller/leinwand.py)."""

import importlib.util
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import lifespace
from controller import leinwand
from controller.anmeldung import Anmeldung
from controller.store import Store, StoreError
from controller.web import create_app
from lifespace.client import Client, LifespaceError

ROOT = Path(__file__).resolve().parent.parent
GO = "<!DOCTYPE html>\n<!-- SCHNITTSTELLE: sendet {zug}, versteht {zug} -->\n<html><body><svg></svg></body></html>"


def test_speicher(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    lid = st.leinwand_anlegen("geist", "Go-Brett", "sendet {zug}", GO)
    assert re.fullmatch(r"[0-9a-f]{16}", lid)
    info = st.leinwand(lid)
    assert info["titel"] == "Go-Brett" and info["zustand"] is None and "html" not in info
    assert st.leinwand(lid, mit_html=True)["html"] == GO
    s1, s2 = st.leinwand_nachricht(lid, {"zug": "D4"}), st.leinwand_nachricht(lid, {"zug": "Q16"})
    assert s2 > s1 and [n["nachricht"]["zug"] for n in st.leinwand_nachrichten(lid, s1)] == ["Q16"]
    assert st.leinwand_zustand(lid, {"brett": "…"}, s2) and st.leinwand(lid)["zustand_seq"] == s2
    assert st.leinwand_fehler(lid, "x is not defined") and st.leinwand(lid)["fehler"] == "x is not defined"
    with pytest.raises(StoreError):
        st.leinwand_nachricht("0" * 16, {})                       # unbekannt
    with pytest.raises(StoreError):
        st.leinwand("../etc/passwd")
    with pytest.raises(StoreError):
        st.leinwand_anlegen("g", "t", "", "x" * (Store.LEINWAND_HTML_MAX + 1))
    with pytest.raises(StoreError):
        st.leinwand_zustand(lid, "x" * Store.LEINWAND_ZUSTAND_MAX)
    # Im Gesprächsverlauf bleiben nur gültige Verweise (Titel aus der Datenbank, nicht vom Absender)
    st.dialog_add({"topic": "dialog.antwort", "ts": 1.0, "data": {
        "text": "Dein Zug", "leinwaende": [{"id": lid, "titel": "<script>"}, "f" * 16, "kaputt", 3]}})
    st.dialog_add({"topic": "dialog.eingabe", "ts": 2.0, "data": {"text": "Zug D4", "leinwand": {"id": lid}}})
    st.dialog_add({"topic": "dialog.eingabe", "ts": 3.0, "data": {"text": "x", "leinwand": "unsinn"}})
    a, e, x = st.dialog()
    assert a["data"]["leinwaende"] == [{"id": lid, "titel": "Go-Brett"}]
    assert e["data"]["leinwand"] == {"id": lid, "titel": "Go-Brett"} and x["data"]["leinwand"] is None


def test_aelteste_leinwaende_fallen_weg(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "LEINWAND_MAX", 2)
    st = Store(tmp_path / "db.sqlite")
    ids = [st.leinwand_anlegen("g", f"L{i}", "", "<div></div>") for i in range(3)]
    st.leinwand_nachricht(ids[2], {"a": 1})
    assert st.leinwand(ids[0]) is None and st.leinwand(ids[2])["titel"] == "L2"


def test_dokument_bekommt_bruecke_und_bleibt_standardkonform():
    voll = leinwand.dokument(GO)
    meta = f'<meta http-equiv="Content-Security-Policy" content="{leinwand.csp(meta=True)}">'
    assert voll.startswith("<!DOCTYPE html>\n" + meta + "\n<script>") and voll.endswith("</html>")
    teil = leinwand.dokument('<svg viewBox="0 0 10 10"><circle r="3"/></svg>')
    assert teil.startswith("<!DOCTYPE html>") and "lifespace-Brücke" in teil and "<body>\n<svg" in teil
    ohne = leinwand.dokument("<html><body>x</body></html>")
    assert ohne.startswith("<!DOCTYPE html>\n" + meta)
    csp = leinwand.csp()
    assert csp.startswith("sandbox allow-scripts") and "allow-same-origin" not in csp
    assert "default-src 'none'" in csp and "form-action 'none'" in csp and "'self'" not in csp.split("frame-ancestors")[0]
    assert "sandbox" not in leinwand.csp(meta=True) and "frame-ancestors" not in leinwand.csp(meta=True)


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_bruecke_ist_gueltiges_javascript(tmp_path):
    js = re.search(r"<script>(.*)</script>", leinwand.BRUECKE, re.S).group(1)
    (tmp_path / "b.js").write_text(js)
    subprocess.run(["node", "--check", str(tmp_path / "b.js")], check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_oberflaeche_ist_gueltiges_javascript(tmp_path):
    html = (ROOT / "controller/static/index.html").read_text()
    for i, js in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
        (tmp_path / f"s{i}.js").write_text(js)
        subprocess.run(["node", "--check", str(tmp_path / f"s{i}.js")], check=True)


def test_auslieferung_nur_mit_sitzung_und_isoliert(tmp_path):
    st = Store(tmp_path / "db.sqlite")
    lid = st.leinwand_anlegen("geist", "Go", "", GO)
    ctrl = SimpleNamespace(anmeldung=Anmeldung(tmp_path), cfg=SimpleNamespace(data_dir=tmp_path), store=st,
                           call_admin=None, admin_methods={})
    web = TestClient(create_app(ctrl), base_url="http://als.test")
    assert web.get(f"/api/leinwand/{lid}").status_code == 401
    ctrl.anmeldung.setze_passwort("geheim-123")
    assert web.post("/api/anmelden", json={"benutzer": "admin", "passwort": "geheim-123"}).status_code == 200
    r = web.get(f"/api/leinwand/{lid}")
    assert r.status_code == 200 and r.headers["content-security-policy"] == leinwand.csp()
    assert r.headers["content-type"].startswith("text/html") and "lifespace-Brücke" in r.text
    assert web.get("/api/leinwand/" + "0" * 16).status_code == 404
    assert web.get("/api/leinwand/ABC").status_code == 404


@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_skript_zeichnet_oberflaeche_spielt_mit(ext):
    lw = lifespace.leinwand.erstellen("Go-Brett", GO, "sendet {zug}, versteht {zug}")
    assert lw["url"] == f"/api/leinwand/{lw['id']}"
    admin = Client(str(ext.cfg.admin_socket))
    try:
        geladen = admin.call("leinwand.laden", {"id": lw["id"]})
        assert geladen["titel"] == "Go-Brett" and geladen["zustand"] is None and geladen["nachrichten"] == []
        seq = lifespace.leinwand.senden(lw["id"], {"zug": "Q16"})
        neue = admin.call("leinwand.nachrichten", {"nach": {lw["id"]: 0, "kaputt": 0}})
        assert list(neue) == [lw["id"]] and [(n["seq"], n["nachricht"]) for n in neue[lw["id"]]] == [(seq, {"zug": "Q16"})]
        # Oberfläche speichert den Zustand nach Verarbeitung von seq → beim nächsten Laden nichts doppelt
        admin.call("leinwand.zustand", {"id": lw["id"], "zustand": {"zuege": ["D4", "Q16"]}, "seq": seq})
        neu = admin.call("leinwand.laden", {"id": lw["id"]})
        assert neu["zustand"] == {"zuege": ["D4", "Q16"]} and neu["seq"] == seq and neu["nachrichten"] == []
        admin.call("leinwand.fehler", {"id": lw["id"], "text": "TypeError"})
        info = lifespace.leinwand.lesen(lw["id"], mit_html=True)
        assert info["fehler"] == "TypeError" and info["html"] == GO and info["nachrichten"][0]["seq"] == seq
        with pytest.raises(LifespaceError):
            lifespace.leinwand.senden("0" * 16, {"zug": "A1"})
        with pytest.raises(LifespaceError):
            lifespace.leinwand.erstellen("leer", "")
        # Reparatur: die neue Fassung ersetzt die alte, die Oberfläche zeigt nur noch die neue
        neu_lw = lifespace.leinwand.erstellen("Go-Brett (repariert)", GO, "", ersetzt=lw["id"])
        assert admin.call("leinwand.laden", {"id": lw["id"]})["ersetzt_durch"] == neu_lw["id"]
        assert admin.call("leinwand.laden", {"id": neu_lw["id"]})["ersetzt"] == lw["id"]
        with pytest.raises(LifespaceError, match="Unbekannte"):
            lifespace.leinwand.erstellen("x", GO, "", ersetzt="0" * 16)
        with pytest.raises(LifespaceError, match="Gespräch zwischen dem Menschen und dem Geist"):       # ein Skript zeigt sie dort nicht
            lifespace.events.publish("dialog.antwort", {"text": "Dein Zug", "leinwaende": [lw["id"]]})
        ext.run(ext.controller.events.publish("dialog.antwort", {"text": "Dein Zug", "an": "mensch", "leinwaende": [lw["id"]]}, von="geist"))
        for _ in range(50):
            verlauf = admin.call("dialog.verlauf", {})
            if any(e["data"].get("leinwaende") for e in verlauf):
                break
            time.sleep(0.05)
        (eintrag,) = [e for e in verlauf if e["data"].get("leinwaende")]
        assert eintrag["data"]["leinwaende"] == [{"id": lw["id"], "titel": "Go-Brett"}]
        assert admin.call("dialog.loeschen", {"id": eintrag["id"]}) == {"geloescht": eintrag["id"]}
        assert eintrag["id"] not in [e["id"] for e in admin.call("dialog.verlauf", {})]
        with pytest.raises(Exception, match="nicht gefunden"):
            admin.call("dialog.loeschen", {"id": eintrag["id"]})
    finally:
        admin.close()


# --------------------------------------------------------------------------- Geist
def lade_geist():
    spec = importlib.util.spec_from_file_location("geist_lw_test", ROOT / "examples/geist/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_html_aus_llm_antworten():
    g = lade_geist()
    html, schnitt = g.html_aus("Gern!\n```html\n" + GO + "\n```\nViel Spaß beim Spielen.")
    assert html == GO and schnitt == "sendet {zug}, versteht {zug}"
    roh, _ = g.html_aus("<think>erst <div> überlegen</think>Hier: " + GO + " Fertig.")
    assert roh == GO
    svg, _ = g.html_aus('<svg viewBox="0 0 4 4"><rect width="2" height="2"/></svg>\nDas ist ein Quadrat.')
    assert svg.endswith("</svg>")
    assert g.html_aus("Ich kann leider nicht zeichnen.") == ("", "")
    assert g.html_aus("") == ("", "")
    # Ohne </html> (abgebrochen) nichts abschneiden – auch nicht an einem inneren </svg>
    teil, _ = g.html_aus("<html><body><svg></svg><script>spiel()</script>")
    assert teil.endswith("<script>spiel()</script>")


def test_geist_zeichnet_und_antwortet_in_der_leinwand(monkeypatch):
    g = lade_geist()
    selbst, erstellt, gesendet, prompts = {}, [], [], []
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: selbst.get(f, d))
    monkeypatch.setattr(g.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: prompts.append(msgs) or {"content": "```html\n" + GO + "\n```"})
    monkeypatch.setattr(g.lifespace.leinwand, "erstellen",
                        lambda titel, html, schnitt="", ersetzt="": erstellt.append((titel, html, schnitt))
                        or {"id": "a" * 16})
    monkeypatch.setattr(g.lifespace.leinwand, "senden", lambda lid, n: gesendet.append((lid, n)) or 7)
    monkeypatch.setattr(g.lifespace.leinwand, "lesen", lambda lid, mit_html=False: {
        "titel": "Go-Brett", "schnittstelle": "sendet {zug}", "zustand": {"zuege": ["D4"]}, "fehler": None})

    ergebnis = g.werkzeug("zeichnen", {"titel": "Go-Brett", "auftrag": "Go-Brett 9×9 zum Spielen gegen mich"})
    assert "gezeichnet" in ergebnis and "a" * 16 in ergebnis and "sendet {zug}" in ergebnis
    assert erstellt == [("Go-Brett", GO, "sendet {zug}, versteht {zug}")]
    assert "lifespace.bereit" in prompts[0][0]["content"]
    assert g.gezeichnet == [{"id": "a" * 16, "titel": "Go-Brett"}] and selbst["leinwaende"][-1]["id"] == "a" * 16

    # Der Mensch setzt in der Leinwand – der Geist bekommt Schnittstelle, Daten und Zustand und antwortet dort
    kontext = g.leinwand_kontext({"text": "Zug D4", "leinwand": {"id": "b" * 16}, "leinwand_daten": {"zug": "D4"}})
    assert "Go-Brett" in kontext and '"D4"' in kontext and "leinwand_senden" in kontext
    assert "Nr. 7" in g.werkzeug("leinwand_senden", {"zug": "Q16"})            # ohne id: die aktuelle Leinwand
    assert gesendet == [("b" * 16, {"zug": "Q16"})]
    assert "keine Leinwand" in g.leinwand_senden({"id": "../x", "nachricht": {}})

    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: {"content": "Leider nein."})
    assert g.zeichnen({"auftrag": "etwas"}).startswith("KEINE Leinwand")
    assert g.zeichnen({}).startswith("KEINE Leinwand")
    # Ohne Eingabe aus einer Leinwand: die zuletzt gezeichneten stehen im Kontext
    assert "a" * 16 in g.leinwand_kontext({"text": "und jetzt?"})


def test_abgebrochene_leinwand_wird_nie_ausgeliefert(monkeypatch):
    """Live: Das Nachdenken verbrauchte das Budget, das Go-Brett endete mitten im Skript („historie:[“) und blieb leer."""
    g = lade_geist()
    halb = "<!-- SCHNITTSTELLE: x --><!DOCTYPE html><html><body><canvas></canvas><script>const Z={historie:["
    ganz = halb + "]};</script></body></html>"
    assert g.leinwand_abgebrochen(halb) and not g.leinwand_abgebrochen(ganz, True)
    assert g.leinwand_abgebrochen("<html><body><p>Tex", True) and not g.leinwand_abgebrochen("<div>kurz</div>")
    assert g.leinwand_abgebrochen("<html><style>a{") and g.leinwand_abgebrochen("<div></div><!-- offen")
    assert not g.leinwand_abgebrochen("<html><script>const s='<!-- <style> <script>';</script></html>")

    antworten, aufrufe, erstellt, prompts, selbst = [], [], [], [], {}
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: selbst.get(f, d))
    monkeypatch.setattr(g.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, max_tokens=0, denken=None: aufrufe.append(denken)
                        or prompts.append(msgs[-1]["content"]) or antworten.pop(0))
    monkeypatch.setattr(g.lifespace.leinwand, "erstellen", lambda titel, html, schnitt="", ersetzt="":
                        erstellt.append(html) or {"id": "a" * 16})
    g.gezeichnet.clear()
    antworten[:] = [{"content": halb, "stop_reason": "length"}, {"content": ganz, "stop_reason": "stop"}]
    assert "gezeichnet" in g.zeichnen({"auftrag": "Go"}) and erstellt == [ganz] and aufrufe == [None, False]
    # Auch der zweite Versuch bricht ab, bzw. nur Nachdenken ohne Text: Fehlschlag melden, nichts anzeigen
    g.gezeichnet.clear()
    antworten[:] = [{"content": "", "stop_reason": "length"}, {"content": halb, "stop_reason": "length"}]
    ergebnis = g.zeichnen({"auftrag": "Go"})
    assert ergebnis.startswith("KEINE Leinwand") and "nicht fertig" in ergebnis
    assert erstellt == [ganz] and g.gezeichnet == []
    # Eine früher halb gespeicherte Leinwand reparieren: Das LLM erfährt, was ihr fehlt
    monkeypatch.setattr(g.lifespace.leinwand, "lesen", lambda lid, mit_html=False: {
        "titel": "Go", "schnittstelle": "", "zustand": None, "fehler": None, "html": halb})
    antworten[:] = [{"content": ganz, "stop_reason": "stop"}]
    assert "ersetzt die Leinwand" in g.zeichnen({"auftrag": "reparieren", "basis": "b" * 16})
    assert "bricht mittendrin ab" in prompts[-1]


def test_ersetzen_und_altbestand(tmp_path):
    import sqlite3
    pfad = tmp_path / "alt.sqlite"
    db = sqlite3.connect(pfad)                    # Datenbank von vor 0.11.12: ohne Spalte „ersetzt“
    db.execute("CREATE TABLE leinwand (id TEXT PRIMARY KEY, ts REAL NOT NULL, von TEXT, titel TEXT NOT NULL, "
               "schnittstelle TEXT NOT NULL, html TEXT NOT NULL, zustand TEXT, zustand_seq INTEGER NOT NULL DEFAULT 0, "
               "fehler TEXT)")
    db.execute("INSERT INTO leinwand (id, ts, von, titel, schnittstelle, html) VALUES (?,1,'geist','Alt','','<div>')",
               ("c" * 16,))
    db.commit()
    db.close()
    st = Store(pfad)
    assert st.leinwand("c" * 16)["ersetzt"] is None and st.leinwand("c" * 16)["ersetzt_durch"] is None
    neu = st.leinwand_anlegen("geist", "Neu", "", "<div>", ersetzt="c" * 16)
    neuer = st.leinwand_anlegen("geist", "Neuer", "", "<div>", ersetzt=neu)
    assert st.leinwand("c" * 16)["ersetzt_durch"] == neu and st.leinwand(neu)["ersetzt_durch"] == neuer
    assert st.leinwand(neuer)["ersetzt"] == neu and st.leinwand(neuer)["ersetzt_durch"] is None
    with pytest.raises(StoreError, match="eigene"):
        st.leinwand_anlegen("anderes_skript", "X", "", "<div>", ersetzt=neuer)
    with pytest.raises(StoreError):
        st.leinwand_anlegen("geist", "X", "", "<div>", ersetzt="../x")
    st.close()


BRUECKE_TEST = r"""
const posts = [], handler = {};
const oben = {postMessage: (m) => posts.push(m)};
global.window = {parent: oben, addEventListener: (t, f) => (handler[t] = handler[t] || []).push(f)};
global.document = {readyState: "complete", documentElement: {setAttribute() {}, scrollHeight: 100},
                   addEventListener() {}};
global.console = {warn() {}, error() {}};
const feuer = (t, e) => (handler[t] || []).forEach(f => f(e));
const lw = () => window.lifespace;
setTimeout(async () => {                       // erst nachdem die Brücke (unten angehängt) geladen ist
  feuer("message", {source: oben, data: {lifespace: 1, typ: "init", id: "a", zustand: null, seq: 0}});
  await new Promise(r => setTimeout(r, 10));
  const gesendet = () => posts.filter(p => p.typ === "senden");
  const beimLaden = await lw().senden("Spiel bereit", {});               // ohne Handlung: verworfen
  feuer("pointerdown", {isTrusted: false});                                // erzeugte Ereignisse zählen nicht
  const unecht = await lw().senden("x", {});
  feuer("pointerdown", {isTrusted: true});
  const nachKlick = await lw().senden("Zug D4", {zug: "D4"});
  await lw().senden("Beurteile das", {}, {antwort: true});
  let ausEmpfang = null;
  lw().empfangen(n => { ausEmpfang = lw().senden("Antwort auf " + n.zug, {}); });
  feuer("message", {source: oben, data: {lifespace: 1, typ: "nachricht", seq: 1, nachricht: {zug: "Q16"}}});
  const texte = gesendet().map(p => [p.text, p.nutzer, p.antwort]);
  const abgelehnt = [];                          // ungültiger Zug des Geistes: ablehnen darf sie, aber nicht endlos
  lw().empfangen(n => { if (n.ungueltig) abgelehnt.push(lw().senden("Feld besetzt", {}, {antwort: true})); });
  for (let i = 2; i < 2 + @MAX@ + 2; i++) feuer("message", {source: oben, data: {lifespace: 1, typ: "nachricht", seq: i, nachricht: {ungueltig: 1}}});
  const ergebnis = {beimLaden, unecht, nachKlick, ausEmpfang: await ausEmpfang, texte, abgelehnt: await Promise.all(abgelehnt)};
  process.stdout.write(JSON.stringify(ergebnis));
  process.exit(0);                             // offener 4-s-Zeitgeber der Brücke
}, 0);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_bruecke_sendet_nur_nach_handlung_des_menschen(tmp_path):
    """Leinwände dürfen nicht beim Laden („Spiel bereit“) oder als Reaktion auf den Zug des Geistes senden –
    sonst löst jedes Öffnen des Chats Antworten aus, und Geist und Leinwand schaukeln sich auf."""
    import json
    js = re.search(r"<script>(.*)</script>", leinwand.BRUECKE, re.S).group(1)
    (tmp_path / "t.js").write_text(BRUECKE_TEST.replace("@MAX@", str(leinwand.ABLEHNEN_MAX)) + js)
    aus = subprocess.run(["node", str(tmp_path / "t.js")], check=True, capture_output=True, text=True, timeout=30)
    e = json.loads(aus.stdout)
    assert e == {"beimLaden": False, "unecht": False, "nachKlick": True, "ausEmpfang": False,
                 "texte": [["Zug D4", True, False], ["Beurteile das", True, True]],
                 "abgelehnt": [True] * leinwand.ABLEHNEN_MAX + [False] * 2}


SENDEN_TEST = r"""
const NUR_LESEN = false, toast = () => {}, act = async f => { await f(); return true; };
const gesendet = [], rpc = async (m, p) => { gesendet.push([m, p.topic, p.data.text, p.data.antwort === true, !!p.data.bilder]); };
const f = {closest: () => ({dataset: {titel: "Go"}})}, s = {id: "a".repeat(16), gesendet: []};
const d = (text, mehr) => ({nutzer: true, text, daten: "{}", bild: "data:image/jpeg;base64,AAAA", ...mehr});
(async () => {
  await lwSenden(f, s, d("ohne Handlung", {nutzer: false}));
  for (let i = 1; i <= 40; i++) await lwSenden(f, s, d("Zug " + i));      // schnelle Züge: nur der letzte Stand
  await new Promise(r => setTimeout(r, LW_SENDEN_ABSTAND_MS + 200));
  await lwSenden(f, s, d("Zug 41"));
  await lwSenden(f, s, d("Beurteile das", {antwort: true}));               // überholt den stillen Stand
  await new Promise(r => setTimeout(r, LW_SENDEN_ABSTAND_MS + 200));
  process.stdout.write(JSON.stringify(gesendet));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_oberflaeche_schickt_zuege_nie_in_den_dialog(tmp_path):
    import json
    html = (ROOT / "controller/static/index.html").read_text()
    js = re.search(r"const LW_SENDEN_ABSTAND_MS.*?\n", html).group(0) \
        + re.search(r"async function lwSenden.*?\n}\n", html, re.S).group(0)
    (tmp_path / "s.js").write_text(js + SENDEN_TEST)
    aus = subprocess.run(["node", str(tmp_path / "s.js")], check=True, capture_output=True, text=True, timeout=30)
    assert json.loads(aus.stdout) == [["events.publish", "leinwand.eingabe", "Zug 40", False, False],
                                      ["events.publish", "leinwand.eingabe", "Beurteile das", True, True]]


def test_eingabe_in_der_leinwand_steht_nicht_im_dialog(ext):
    admin = Client(str(ext.cfg.admin_socket))
    try:
        vorher = [e["id"] for e in admin.call("dialog.verlauf", {})]
        lw = lifespace.leinwand.erstellen("Go", GO)
        ext.controller.approvals.letzter_kontakt = 0
        admin.call("events.publish", {"topic": "leinwand.eingabe", "data": {
            "text": "Kim setzt E5", "von": "mensch", "leinwand": {"id": lw["id"]}, "leinwand_daten": {"zug": "E5"}}})
        time.sleep(0.2)
        assert [e["id"] for e in admin.call("dialog.verlauf", {})] == vorher
        assert ext.controller.approvals.anwesend()                          # der Mensch ist aber da
    finally:
        admin.close()


def test_geist_antwortet_auf_zuege_nur_wenn_verlangt_und_nie_im_dialog(monkeypatch):
    import queue
    g = lade_geist()
    lid, gesendet, veroeffentlicht, gemerkt, fragen = "f" * 16, [], [], [], []
    monkeypatch.setattr(g, "gespraech", queue.Queue())
    selbst = {"leinwaende": [{"id": lid, "titel": "Go"}]}
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: selbst.get(f, d))
    monkeypatch.setattr(g.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    monkeypatch.setattr(g.kg, "hauptperson", lambda: "Kim")
    monkeypatch.setattr(g.kg, "merke", lambda *a, **k: gemerkt.append(a))
    monkeypatch.setattr(g.lifespace.events, "publish", lambda t, d=None: veroeffentlicht.append(t))
    monkeypatch.setattr(g.lifespace.leinwand, "senden", lambda i, n: gesendet.append((i, n)) or 1)
    monkeypatch.setattr(g.lifespace.leinwand, "lesen", lambda i, mit_html=False: {
        "titel": "Go", "schnittstelle": "versteht {urteil}", "zustand": None, "fehler": None})
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: fragen.append(a) or {
        "aktion": "leinwand_senden", "eingabe": {"id": lid, "nachricht": {"urteil": "gut"}}})

    def eingabe(text, von="admin", **mehr):
        g.einlassen({"topic": "leinwand.eingabe", "von": von, "ts": time.time(), "data": {
            "text": text, "von": "mensch", "leinwand": {"id": lid}, "leinwand_daten": {"brett": "X.O"}, **mehr}})

    eingabe("Zug E5")                                                       # still: kein LLM, keine Antwort, keine Erinnerung
    eingabe("nachgemacht", von="skript", antwort=True)
    assert g.gespraech.empty() and g.eingang.empty() and not fragen
    kontext = g.leinwand_kontext({"text": "wie stehe ich?"})                # der Stand ist trotzdem bekannt
    assert "Zug E5" in kontext and "X.O" in kontext and "nachgemacht" not in kontext

    eingabe("Text 1", antwort=True)
    time.sleep(0.01)
    eingabe("Text 2", antwort=True)                                         # Text 1 ist damit überholt
    g.gespraech_schritt(0.1)
    g.gespraech_schritt(0.1)
    assert gesendet == [(lid, {"urteil": "gut"})] and len(fragen) == 1 and "Text 2" in fragen[0][0]
    assert not gemerkt and not [t for t in veroeffentlicht if t.startswith("dialog.")]


BRETT = {"brett": ["..X..", ".OXO.", ".OX.X", "...X.", "..X.."], "amZug": "geist"}


def geist_mit_partie(monkeypatch, llm):
    """Geist mit einer laufenden Partie; ``llm(msgs, **k)`` antwortet bzw. wirft."""
    import queue
    g = lade_geist()
    lid, selbst, gesendet = "f" * 16, {}, []
    selbst["leinwaende"] = [{"id": lid, "titel": "Go 5x5", "schnittstelle": "versteht {zug}"}]
    monkeypatch.setattr(g, "gespraech", queue.Queue())
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: selbst.get(f, d))
    monkeypatch.setattr(g.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.kg, "hauptperson", lambda: "Kim")
    monkeypatch.setattr(g.lifespace.llm, "chat", llm)
    monkeypatch.setattr(g.lifespace.leinwand, "senden", lambda i, n: gesendet.append((i, n)) or 1)
    monkeypatch.setattr(g.lifespace.leinwand, "lesen", lambda i, mit_html=False: {
        "titel": "Go 5x5", "schnittstelle": "versteht {zug}", "zustand": BRETT, "fehler": None, "ersetzt_durch": None, "html": GO})

    def zug(text="Kim setzt A3"):
        g.einlassen({"topic": "leinwand.eingabe", "von": "admin", "ts": time.time(), "data": {
            "text": text, "leinwand": {"id": lid}, "leinwand_daten": BRETT, "antwort": True}})
    return g, lid, selbst, gesendet, zug


def test_zug_wird_nach_token_limit_und_neustart_nachgeholt(monkeypatch):
    """Live: Ein ausgefallener Zug galt als „nichts zu tun“, das Brett stand für immer auf „denkt …“."""
    def limit(msgs, **k):
        raise lifespace.LifespaceError(-32001, "Token-Limit pro hour erreicht (1000000)")
    g, lid, selbst, gesendet, zug = geist_mit_partie(monkeypatch, limit)
    zug()
    g.gespraech_schritt(0.05)
    offen = selbst["leinwand_offen"][lid]
    assert not gesendet and "Token-Limit" in offen["grund"] and offen["versuche"] == 0 and offen["ab"] > time.time() + 30
    g.gespraech_schritt(0.05)                                               # noch nicht wieder fällig
    assert not gesendet

    fragen = []
    neu, lid, _, gesendet, _ = geist_mit_partie(monkeypatch, lambda msgs, **k: fragen.append(msgs[-1]["content"]) or {
        "content": '{"aktion": "leinwand_senden", "eingabe": {"nachricht": {"zug": "A2"}}}', "stop_reason": "stop"})
    monkeypatch.setattr(neu.kg, "selbst", lambda f, d=None: selbst.get(f, d))      # neu gestartet, gleiches Gedächtnis
    monkeypatch.setattr(neu.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    offen["ab"] = 0
    neu.gespraech_schritt(0.05)
    assert gesendet == [(lid, {"zug": "A2"})] and "Kim setzt A3" in fragen[0] and ".OXO." in fragen[0]
    assert selbst["leinwand_offen"] == {}
    neu.gespraech_schritt(0.05)
    assert len(gesendet) == 1                                               # kein zweiter Zug


def test_zu_langes_nachdenken_endet_mit_einem_zug(monkeypatch):
    """Live: 8000 und dann 16000 Tokens nur Nachdenken, 107 Sekunden, kein Zug. Jetzt schnell zuerst, gründlich im zweiten Anlauf."""
    aufrufe = []

    def llm(msgs, max_tokens=0, denken=None, **k):
        aufrufe.append((max_tokens, denken))
        return {"content": "Hm.", "stop_reason": "stop"} if denken is False else {
            "content": '{"aktion": "leinwand_senden", "eingabe": {"nachricht": {"zug": "A2"}}}', "stop_reason": "stop"}
    g, lid, selbst, gesendet, zug = geist_mit_partie(monkeypatch, llm)
    zug()
    g.gespraech_schritt(0.05)
    assert not gesendet and g.leinwand_faellig()                            # gleich noch einmal
    g.gespraech_schritt(0.05)
    assert gesendet == [(lid, {"zug": "A2"})] and aufrufe == [(g.kg.TOKENS, False), (g.kg.TOKENS, None)]
    # Gar nichts Brauchbares: bleibt offen, mit wachsendem Abstand und begrenzt
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: {"content": "", "stop_reason": "length"})
    zug("Kim setzt E5")
    g.gespraech_schritt(0.05)
    for _ in range(20):
        if lid in selbst["leinwand_offen"]:
            selbst["leinwand_offen"][lid]["ab"] = 0
        g.leinwand_nachholen()
    assert selbst["leinwand_offen"][lid]["versuche"] == g.LEINWAND_VERSUCHE and len(gesendet) == 1
    # Ehrlich nicht am Zug: erledigt
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: {"content": '{"aktion": "nichts"}', "stop_reason": "stop"})
    zug("Kim passt")
    g.gespraech_schritt(0.05)
    assert selbst["leinwand_offen"] == {} and len(gesendet) == 1


def test_laufende_partie_wird_im_gespraech_nicht_vergessen_oder_geleert(monkeypatch):
    """Live: „spielen wir hier weiter?“ → „Das Brett ist leer“, danach ersetzte ein leeres Brett die laufende Partie."""
    def limit(msgs, **k):
        raise lifespace.LifespaceError(-32001, "Token-Limit")
    g, lid, selbst, gesendet, zug = geist_mit_partie(monkeypatch, limit)
    zug()
    g.gespraech_schritt(0.05)
    g.leinwand_stand.clear()                                                # Neustart: der flüchtige Stand ist weg
    assert ".OXO." in g.leinwand_kontext({"text": "spielen wir hier weiter?"})
    hinweis = g.gemessen("spielen wir irgendwann hier weiter ?", False)
    assert "Kim setzt A3" in hinweis and ".OXO." in hinweis and "NICHT leer" in hinweis
    assert g.leinwand_faellig()                                             # er ist da: sofort wieder versuchen

    erg, _ = g.gespraech_werkzeug("leinwand_senden", {"id": lid, "nachricht": {"zug": "C2"}}, "spielen wir weiter?", "", set())
    assert "Noch NICHT geschickt" in erg and not gesendet                   # den Zug macht der geprüfte Weg gleich danach
    monkeypatch.setattr(g, "zeichnen_nebenher", lambda e: "gezeichnet")
    for frage, erlaubt in (("das Spielfeld ist NICHT leer, wir hatten gespielt", False), ("lass uns hier weiterspielen", False),
                           ("fang ein neues Spiel an", True), ("lass uns 9x9 spielen", True), ("ja", True)):
        erg, _ = g.gespraech_werkzeug("zeichnen", {"auftrag": "leeres Brett", "basis": lid}, frage, "", set())
        assert (erg == "gezeichnet") is erlaubt, frage

    # Eine Reparatur übernimmt Stand und ausstehenden Zug, ein Neubeginn beides nicht
    erstellt, prompts = [], []
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: prompts.append(msgs[-1]["content"]) or {"content": GO, "stop_reason": "stop"})
    monkeypatch.setattr(g.lifespace.leinwand, "erstellen", lambda titel, html, schnitt="", **k: erstellt.append(k)
                        or {"id": f"{len(erstellt):016x}"})
    assert "Stand ist übernommen" in g.zeichnen({"auftrag": "größer", "basis": lid})
    assert erstellt[-1] == {"ersetzt": lid, "zustand_uebernehmen": True} and "MUSS damit" in prompts[-1]
    assert list(selbst["leinwand_offen"]) == [f"{1:016x}"]
    g.zeichnen({"auftrag": "neues Spiel", "basis": f"{1:016x}", "neu_beginnen": "ja"})
    assert erstellt[-1] == {"ersetzt": f"{1:016x}"} and "MUSS damit" not in prompts[-1] and selbst["leinwand_offen"] == {}


def test_neue_fassung_erbt_zustand_und_skripte_verdraengen_sich_nicht(tmp_path, monkeypatch):
    st = Store(tmp_path / "s.sqlite")
    monkeypatch.setattr(Store, "LEINWAND_MAX", 3)
    partie = st.leinwand_anlegen("geist", "Go", "", GO)
    st.leinwand_zustand(partie, BRETT, 5)
    for i in range(10):                                                     # live: 292 von 300 Plätzen belegten Probe-Leinwände
        st.leinwand_anlegen("probe", f"P{i}", "", "<div>")
    assert st.leinwand(partie)["zustand"] == BRETT
    neu = st.leinwand_anlegen("geist", "Go", "", GO, ersetzt=partie, zustand_uebernehmen=True)
    leer = st.leinwand_anlegen("geist", "Go", "", GO, ersetzt=neu)
    assert st.leinwand(neu)["zustand"] == BRETT and st.leinwand(leer)["zustand"] is None
    st.close()


GROESSE_TEST = r"""
const neu = () => ({hoehe: 0, breite: 0, zuwachs: 0, folge: 0, fest: false});
const melden = (s, px, breite = 0, fenster = false) => { lwGemeldet(s, px, breite, fenster); return s; };
const aus = {};
aus.klein = lwMass(melden(neu(), 200), 700, 600);
aus.brett = lwMass(melden(neu(), 798), 700, 600);
aus.breit = lwMass(melden(neu(), 400, 998), 700, 600);
aus.lang = lwMass(melden(neu(), 2998), 700, 600);
let s = neu(), fenster = 380, n = 0;                     // 100vh plus 20 px Abstand: wächst mit jeder Anpassung
while (!s.fest && n++ < 100) { melden(s, fenster + 20, 0, true); fenster = lwMass(s, 700, 600).h; }
aus.fensterhoch = {n, ...lwMass(s, 700, 600)};
s = neu(); fenster = 380; n = 0;                         // 80vh plus 200 px: läuft auf einen festen Wert zu
while (n++ < 100) { const h = Math.round(fenster * 0.8 + 200); if (h <= fenster) break; melden(s, h, 0, true); fenster = lwMass(s, 700, 600).h; }
aus.zulaufend = {fest: s.fest, passt: lwMass(s, 700, 600).h * lwMass(s, 700, 600).k <= 600.5};
aus.handy = lwMass(melden(neu(), 698), 300, 322);
s = melden(melden(neu(), 900), 500);            // Ausgeklapptes wieder zu: wieder größer
aus.zurueck = lwMass(s, 700, 600);
process.stdout.write(JSON.stringify(aus));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node fehlt")
def test_leinwand_passt_ohne_scrollbalken_in_den_dialog(tmp_path):
    """Ein Go-Brett, das höher als das Dialogfenster war, bekam Scrollbalken – jetzt wird es als Ganzes verkleinert."""
    import json
    html = (ROOT / "controller/static/index.html").read_text()
    js = re.search(r"const LW_SKALA_MIN.*?(?=function lwAnpassen)", html, re.S).group(0)
    (tmp_path / "g.js").write_text(js + GROESSE_TEST)
    e = json.loads(subprocess.run(["node", str(tmp_path / "g.js")], check=True, capture_output=True, text=True, timeout=30).stdout)
    assert e["klein"] == {"b": 700, "h": 380, "k": 1}
    assert e["brett"] == {"b": 700, "h": 800, "k": 0.75}                 # ganz sichtbar: 800 * 0,75 = 600
    assert e["breit"] == {"b": 1000, "h": 402, "k": 0.7}
    assert e["lang"] == {"b": 700, "h": 3000, "k": 1}                    # lesbar groß, der Dialog scrollt
    assert e["fensterhoch"].pop("n") < 15 and e["fensterhoch"] == {"b": 700, "h": 600, "k": 1}      # hört auf zu wachsen
    assert e["zulaufend"] == {"fest": False, "passt": True}
    assert e["handy"] == {"b": 300, "h": 700, "k": 1}                    # verkleinert wäre es zu klein zum Antippen
    assert e["zurueck"] == {"b": 700, "h": 502, "k": 1}


def test_geist_zeichnet_und_zieht_hoechstens_einmal_je_antwort(monkeypatch):
    g = lade_geist()
    selbst, erstellt, gesendet = {}, [], []
    monkeypatch.setattr(g.kg, "selbst", lambda f, d=None: selbst.get(f, d))
    monkeypatch.setattr(g.kg, "setze_selbst", lambda f, w: selbst.__setitem__(f, w))
    monkeypatch.setattr(g.kg, "zaehle", lambda *a, **k: None)
    monkeypatch.setattr(g.lifespace.llm, "chat", lambda msgs, **k: {"content": GO, "stop_reason": "stop"})
    monkeypatch.setattr(g.lifespace.leinwand, "erstellen", lambda titel, html, schnitt="", ersetzt="":
                        erstellt.append(ersetzt) or {"id": f"{len(erstellt):016x}"})
    monkeypatch.setattr(g.lifespace.leinwand, "senden", lambda lid, n: gesendet.append((lid, n)) or 1)
    monkeypatch.setattr(g.lifespace.leinwand, "lesen", lambda lid, mit_html=False: {
        "titel": "Go", "schnittstelle": "versteht {zug}", "zustand": None, "fehler": None, "html": GO})
    # Das Modell will dreimal zeichnen (live: drei Go-Bretter in einer Antwort) – nur das erste geschieht
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: {"aktion": "zeichnen", "eingabe": {"auftrag": "Go-Brett"}})
    g.gezeichnet.clear()
    g.leinwand_kontext({"text": "Go?"})
    assert len(g.handeln("Lass uns Go spielen", "mensch", [])) == 1 and erstellt == [""] and len(g.gezeichnet) == 1
    # Aus der Leinwand heraus: höchstens ein Zug; eine „neue“ Zeichnung ersetzt die Leinwand, statt daneben zu stehen
    lid = "e" * 16
    g.leinwand_kontext({"text": "Zug D4", "leinwand": {"id": lid}, "leinwand_daten": {"zug": "D4"}})
    monkeypatch.setattr(g.kg, "frage_json", lambda *a, **k: {"aktion": "leinwand_senden",
                                                             "eingabe": {"id": lid, "nachricht": {"zug": "Q16"}}})
    assert len(g.handeln("Zug D4", "mensch", [])) == 1 and gesendet == [(lid, {"zug": "Q16"})]
    g.gezeichnet.clear()
    assert "ersetzt die Leinwand " + lid in g.zeichnen({"auftrag": "Brett neu"}) and erstellt[-1] == lid
    assert [x["id"] for x in selbst["leinwaende"]].count(lid) == 0


def test_erzaehlte_werkzeugaufrufe_verschwinden_aus_der_antwort():
    g = lade_geist()
    assert g.werkzeugtext_entfernen(
        "Ich setze auf E5.  `leinwand_senden({'id': 'c52eb3ec5c1d4f96', 'nachricht': {'row': 4}})`  Du bist dran."
    ) == "Ich setze auf E5. Du bist dran."
    assert g.werkzeugtext_entfernen('Zug e5.\n\n```json\n{"id": "6445", "nachricht": {"zug": "e5"}}\n```\nDu.') \
        == "Zug e5.\n\nDu."
    assert g.werkzeugtext_entfernen("Neu.\n```python\nleinwand_senden({'id': 'x'})\n```") == "Neu."
    code = "So geht es:\n```python\nprint(1)\n```"
    assert g.werkzeugtext_entfernen(code) == code
