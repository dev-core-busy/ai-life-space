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
        lifespace.events.publish("dialog.antwort", {"text": "Dein Zug", "an": "mensch", "leinwaende": [lw["id"]]})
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
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, max_tokens=0: prompts.append(msgs) or "```html\n" + GO + "\n```")
    monkeypatch.setattr(g.lifespace.leinwand, "erstellen",
                        lambda titel, html, schnitt="": erstellt.append((titel, html, schnitt)) or {"id": "a" * 16})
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

    monkeypatch.setattr(g.kg, "antwort", lambda msgs, max_tokens=0: "Leider nein.")
    assert g.zeichnen({"auftrag": "etwas"}).startswith("KEINE Leinwand")
    assert g.zeichnen({}).startswith("KEINE Leinwand")
    # Ohne Eingabe aus einer Leinwand: die zuletzt gezeichneten stehen im Kontext
    assert "a" * 16 in g.leinwand_kontext({"text": "und jetzt?"})
