"""Werkstatt (Wegwerf-Sandbox) und Programmier-Agent: Isolation, Trockenlauf, Schleife, Prüfung vor der Übernahme."""

import importlib.util
import json
import os
import shutil
from pathlib import Path

import lifespace
import pytest
from controller.config import LLMLimits, SandboxConfig
from controller.llm import RateLimiter, RateLimitExceeded
from lifespace import LifespaceError, programmierer
from lifespace.werkstatt import Werkstatt
from test_milestone_07 import _user_mode_available

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def ext(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def bash(befehl, nr="1"):
    return {"content": "", "tool_calls": [{"id": nr, "name": "bash", "arguments": {"befehl": befehl}}], "stop_reason": "tool_calls",
            "usage": {"input_tokens": 100, "output_tokens": 10}}


def drehbuch(monkeypatch, *antworten):
    """Das LLM spielt ``antworten`` der Reihe nach; liefert die Liste der gesehenen Verläufe."""
    gesehen, it = [], iter(antworten)

    def chat(verlauf, tools=None, **kw):
        gesehen.append([dict(n) for n in verlauf])
        assert [t["name"] for t in tools] == ["bash"]
        return next(it)
    monkeypatch.setattr(programmierer.llm, "chat", chat)
    return gesehen


ABGABE = bash(f"echo {programmierer.ABGABE}", "ende")


# --------------------------------------------------------------------------- Werkstatt
def test_befehle_sehen_nur_den_eigenen_ordner(ext):
    life = ext.cfg.life_space_dir
    (life / "anderes").mkdir()
    (life / "anderes" / "main.py").write_text("geheim = 1\n")
    with Werkstatt({"a/b.txt": "hallo"}) as w:
        erg = w.ausfuehren("pwd; cat a/b.txt; ls /life-space; echo x > neu.txt; cd /tmp; V=1")
        assert erg["exit"] == 0 and "hallo" in erg["ausgabe"] and "anderes" not in erg["ausgabe"]
        assert "/life-space/extern" in erg["ausgabe"]
        assert w.ausfuehren("pwd; echo \"[$V]\"")["ausgabe"].split() == ["/life-space/extern", "[]"]      # frische Shell
        assert w.ausfuehren("exit 3")["exit"] == 3
        assert w.ausfuehren("sleep 20", zeit_s=1)["zeit_abgelaufen"] is True
        lang = w.ausfuehren("python -c \"print('a' * 50000 + 'ENDE')\"")["ausgabe"]
        assert len(lang) < 9000 and "ausgelassen" in lang and lang.rstrip().endswith("ENDE")
        assert w.lesen(["*.txt", "a/*.txt"]) == {"neu.txt": "x\n", "a/b.txt": "hallo"}
        ordner = ext.cfg.data_dir / "proben" / f"werkstatt-{w.id}"
        assert ordner.is_dir()
    assert not ordner.exists() and not (life / "extern").exists()
    with pytest.raises(LifespaceError, match="nicht"):
        w.ausfuehren("true")


def test_geist_fuehrt_im_gespraech_code_aus(ext, monkeypatch):
    from tests.test_ziele import lade
    g = lade("geist")
    assert "Echte Ausgabe:\n9 von 9" in g.werkzeug("code_ausfuehren", "print('9 von', 3 * 3)")
    assert "42" in g.werkzeug("code_ausfuehren", {"code": "```python\nprint(6 * 7)\n```"})
    # eine Aufgabe in Worten: Das Modell schreibt den Code, ein Fehler geht samt Ausgabe zurück, bis es läuft
    gesehen, texte = [], iter(["```python\nprint(1 / 0)\n```", "```python\nprint('8 von 9 bestanden')\n```"])
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: gesehen.append(msgs[-1]["content"]) or next(texte))
    assert g.werkzeug("code_ausfuehren", "Teste neun Go-Fälle").endswith("8 von 9 bestanden")
    assert "Teste neun Go-Fälle" in gesehen[0] and "ZeroDivisionError" in gesehen[1]
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "```python\nprint(1 / 0)\n```")
    kaputt = g.werkzeug("code_ausfuehren", "print(1 / 0)")
    assert kaputt.startswith("Fehler: der Code endete mit Code 1") and "ZeroDivisionError" in kaputt
    probe = g.werkzeug("code_ausfuehren", "import lifespace\nlifespace.memory.set('code_probe', 1, geteilt=True)\nprint('ok')")
    assert "Nur geprobt" in probe and lifespace.memory.get("code_probe", None, geteilt=True) is None
    monkeypatch.setattr(g.kg, "antwort", lambda msgs, **k: "")
    assert "nichts gelaufen" in g.werkzeug("code_ausfuehren", "Teste neun Go-Fälle")
    assert g.ist_python("import os\nprint(1)") and not g.ist_python("Python-Selbsttest für 9x9. Das Programm soll:\nimport re nutzen")
    lang = g.werkzeug("code_ausfuehren", "print('Fall 1 ROT')\nprint('x' * 9000)\nprint('8 von 9')")
    assert "Fall 1 ROT" in lang and lang.endswith("8 von 9") and len(lang) < g.PROTOKOLL_CODE
    assert g.werkzeug("code_ausfuehren", "").startswith("Fehler: keine Aufgabe")
    assert not ext.controller.werkstatt.raeume


@pytest.mark.skipif(not _user_mode_available(), reason="Skript-Benutzer nur im Container eingerichtet")
def test_mit_eigenem_skript_benutzer(make_config, controller_factory, monkeypatch, shared_data_dir):
    """So laufen die echten Systeme: Dateien aus der Werkstatt gehören dem Skript-Benutzer, der Controller muss sie trotzdem
    lesen, ersetzen und restlos wegräumen."""
    cfg = make_config(allow_unidentified=True)
    cfg.sandbox = SandboxConfig(benutzer="skript", ram_mb=512)
    for p in (cfg.life_space_dir.parent, shared_data_dir):
        os.chmod(p, 0o2775)
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    try:
        with Werkstatt({"m.py": "X = 1\n"}) as w:
            erg = w.ausfuehren("id -u; echo 'X = 2' > m.py; mkdir -p tief/er; echo hallo > tief/er/a.txt; chmod 700 tief/er")
            assert erg["exit"] == 0 and int(erg["ausgabe"].split()[0]) != os.getuid(), erg
            assert w.lesen(["m.py"]) == {"m.py": "X = 2\n"}
            assert w.ausfuehren("cat m.py", dateien={"m.py": "X = 3\n"})["ausgabe"] == "X = 3\n"
            assert w.ausfuehren("echo 'X = 4' > m.py; cat m.py; sleep 30", zeit_s=2)["zeit_abgelaufen"] is True
            ordner = rc.controller.werkstatt.raeume[w.id].ordner
        assert not ordner.exists()
    finally:
        if lifespace.client._default:
            lifespace.client._default.close()


def test_controller_folgt_keinen_verweisen(ext, tmp_path):
    """Der Controller liest und schreibt mit seinen eigenen Rechten – ein in der Werkstatt gelegter Verweis darf ihn
    weder an fremde Dateien führen noch fremde Dateien überschreiben lassen."""
    geheim = tmp_path / "geheim.txt"
    geheim.write_text("nicht lesen")
    with Werkstatt() as w:
        w.ausfuehren(f"ln -s {geheim} verweis.txt; ln -s {tmp_path} raus; mkfifo rohr.txt")
        assert w.lesen(["verweis.txt"]) == {} and w.lesen(["raus/*.txt"]) == {} and not w.lesen(["rohr.txt"]).get("rohr.txt")
        with pytest.raises(LifespaceError, match="außerhalb"):
            w.ausfuehren("true", dateien={"raus/neu.txt": "x"})
        for pfad in ("../x", "/etc/x"):
            with pytest.raises(LifespaceError, match="Ungültiger Pfad"):
                w.ausfuehren("true", dateien={pfad: "x"})
        w.ausfuehren("true", dateien={"verweis.txt": "neu"})                    # ersetzt den Verweis, nicht das Ziel
        assert w.lesen(["verweis.txt"]) == {"verweis.txt": "neu"}
    assert geheim.read_text() == "nicht lesen" and not (tmp_path / "neu.txt").exists()


def test_nach_aussen_nur_trockenlauf(ext):
    lifespace.memory.set("ws:test", {"alt": 1}, geteilt=True)
    empfangen = []
    lifespace.events.subscribe("ws.probe", empfangen.append)
    code = '''
import lifespace, json
m = lifespace.memory
aus = [m.get("ws:test", geteilt=True)]
m.set("ws:test", 5, geteilt=True); m.erhoehen("ws:test", 2, geteilt=True)
aus += [m.get("ws:test", geteilt=True), m.delete("ws:test", geteilt=True), m.get("ws:test", "weg", geteilt=True)]
m.set("ws:neu", 1, geteilt=True)
aus += [m.keys("ws:", geteilt=True), lifespace.llm.ask("hallo")]
lifespace.events.publish("ws.probe", {"x": 1})
lifespace.process.spawn("boese", {"main.py": "print(1)"})
for f in (lambda: lifespace.self.propose_change({"main.py": "x"}), lambda: lifespace.werkstatt.Werkstatt(),
          lambda: lifespace.web.fetch("http://127.0.0.1/", method="POST"), lambda: lifespace.events.publish("dialog.antwort", {"text": "x"})):
    try:
        f(); aus.append("ging")
    except lifespace.LifespaceError as exc:
        aus.append("nein")
print(json.dumps(aus))
'''
    with Werkstatt({"main.py": code}) as w:
        erg = w.ausfuehren("python main.py")
        assert erg["exit"] == 0, erg["ausgabe"]
        assert json.loads(erg["ausgabe"].splitlines()[-1]) == [{"alt": 1}, 7, True, "weg", ["ws:neu"], "Echo: hallo",
                                                               "nein", "nein", "nein", "nein"]
        assert any(t.startswith("events.publish") and "ws.probe" in t for t in erg["trockenlauf"])
        assert w.ausfuehren("true")["trockenlauf"] == []
    assert lifespace.memory.get("ws:test", geteilt=True) == {"alt": 1} and not empfangen
    assert lifespace.memory.get("ws:neu", geteilt=True) is None and not (ext.cfg.life_space_dir / "boese").exists()
    lifespace.memory.delete("ws:test", geteilt=True)


def test_zahl_begrenzt_und_verwaiste_werden_entfernt(ext):
    w1, _ = Werkstatt(), Werkstatt()
    with pytest.raises(LifespaceError, match="belegt"):
        Werkstatt()
    raum = ext.controller.werkstatt.raeume[w1.id]
    raum.seit -= 10_000                                                         # abgelaufen
    ext.run(ext.controller.werkstatt.aufraeumen())
    assert w1.id not in ext.controller.werkstatt.raeume and not raum.ordner.exists()
    lifespace.client._default.close()                                           # Skript beendet
    lifespace.client._default = None
    with Werkstatt():
        assert len(ext.controller.werkstatt.raeume) == 1


# --------------------------------------------------------------------------- Agent
def test_agent_berichtigt_bis_die_pruefung_besteht(ext, monkeypatch):
    test = "from m import f\nassert f(2) == 4\nprint('geprüft')\n"
    gesehen = drehbuch(monkeypatch, bash("echo 'def f(x): return x' > m.py; echo 'print(1)' > test.py"), ABGABE,
                       bash("echo 'def f(x): return 2 * x' > m.py; python test.py"), ABGABE, ABGABE)
    einwaende = iter(["zu kurz", ""])
    erg = programmierer.arbeite("Schreibe m.py", abgabe=["m.py"], pruefbefehl="python test.py", fest={"test.py": test},
                                pruefen=lambda d, aus, w: next(einwaende) if "geprüft" in aus else "falsche Prüfdatei")
    assert erg["status"] == "fertig" and erg["dateien"] == {"m.py": "def f(x): return 2 * x\n"}, erg
    assert erg["schritte"] == 5 and erg["tokens"] == 550
    antworten = [n["content"] for n in gesehen[-1] if n["role"] == "tool"]
    assert "AssertionError" in antworten[1] and "zu kurz" in antworten[3]       # eigene test.py zählte nicht
    assert not ext.controller.werkstatt.raeume


def test_agent_gibt_auf_und_nennt_den_grund(ext, monkeypatch):
    text = {"content": "Ich denke nach", "tool_calls": [], "stop_reason": "end_turn"}
    drehbuch(monkeypatch, text, text, text)
    assert programmierer.arbeite("x", abgabe=["m.py"])["status"] == "ohne_werkzeuge"
    lang = {"content": "", "tool_calls": [], "stop_reason": "length"}          # nur Nachdenken: danach ohne
    arten, it = [], iter([lang, bash("true"), lang, lang, lang])
    with monkeypatch.context() as m:
        m.setattr(programmierer.llm, "chat", lambda *a, denken=None, **k: (arten.append(denken), next(it))[1])
        erg = programmierer.arbeite("x", abgabe=["m.py"])
    assert arten == [None, False, None, False, False] and erg["status"] == "grenze" and "abgeschnitten" in erg["grund"]
    drehbuch(monkeypatch, *[bash("true")] * 3)
    erg = programmierer.arbeite("x", abgabe=["m.py"], schritte=3)
    assert erg["status"] == "grenze" and "3 Schritten" in erg["grund"]
    # Budget verbraucht, aber der letzte Stand besteht die Prüfung: er zählt; besteht er nicht, zählt er nicht
    for code, status in (("X = 1", "fertig"), ("X = 2", "grenze")):
        gesehen = drehbuch(monkeypatch, bash(f"echo '{code}' > m.py"), bash("true"), bash("true"))
        erg = programmierer.arbeite("x", abgabe=["m.py"], schritte=3, pruefbefehl="python -c 'import m; assert m.X == 1'")
        assert erg["status"] == status and bool(erg["dateien"]) == (status == "fertig"), erg
        assert "Budget geht zu Ende" in str(gesehen[-1])
    drehbuch(monkeypatch, *[bash("true")] * 3)
    assert "Token" in programmierer.arbeite("x", abgabe=["m.py"], tokens=200)["grund"]
    drehbuch(monkeypatch, *[ABGABE] * 9)
    erg = programmierer.arbeite("x", abgabe=["m.py"])
    assert erg["status"] == "grenze" and "Keine Datei" in erg["grund"] and erg["schritte"] == programmierer.ABLEHNUNGEN_MAX

    def weg(*a, **k):
        raise LifespaceError(1, "Token-Limit")
    monkeypatch.setattr(programmierer.llm, "chat", weg)
    assert programmierer.arbeite("x", abgabe=["m.py"])["status"] == "llm"
    assert not ext.controller.werkstatt.raeume


def test_wartet_auf_kontingent_und_macht_weiter(ext, monkeypatch):
    """Live war der Hintergrundanteil jede Stunde ausgeschöpft: warten statt aufgeben, in der Schlange etwas weiter vorn."""
    monkeypatch.setattr(programmierer, "WARTE_TAKT_S", 0.01)
    antworten = iter([LifespaceError(programmierer.RATE_LIMITED, "Token-Limit pro hour erreicht"), bash("echo 'X = 1' > m.py"),
                      LifespaceError(programmierer.RATE_LIMITED, "Token-Limit pro hour erreicht"), ABGABE])

    def chat(*a, **k):
        assert werkstatt.rang_zuschlag("strom") == 0 < werkstatt.rang_zuschlag("extern")
        if isinstance(r := next(antworten), Exception):
            raise r
        return r
    werkstatt = ext.controller.werkstatt
    monkeypatch.setattr(programmierer.llm, "chat", chat)
    grenze = RateLimiter(LLMLimits(tokens_per_hour=1000))
    grenze.record(600)
    grenze.check(anteil=0.8)
    grenze.check(vorrang=True, anteil=0.5)
    with pytest.raises(RateLimitExceeded, match="bis 50 %"):
        grenze.check(anteil=0.5)
    erg = programmierer.arbeite("x", abgabe=["m.py"])
    assert erg["status"] == "fertig" and erg["schritte"] == 2, erg
    assert werkstatt.rang_zuschlag("extern") == 0
    for text, warten in (("pro hour", 0), ("pro day", 1500)):                # nicht ewig, und nie einen ganzen Tag
        antworten = iter([LifespaceError(programmierer.RATE_LIMITED, text)])
        assert programmierer.arbeite("x", abgabe=["m.py"], warten_s=warten)["status"] == "llm"


def test_abgerissener_befehl_wird_nicht_ausgefuehrt(ext, monkeypatch):
    ab = programmierer.abgerissen
    assert ab("cat <<'EOF' > m.py\nfrom lifespac") and ab("python - <<PY\nx = 1") and ab("cat << 'A' > a\nx\nA\ncat <<B > b\ny")
    assert not ab("cat <<'EOF' > m.py\nx\nEOF") and not ab("cat <<-E\n\tx\n\tE\necho 1") and not ab("grep x <<< 'abc'")
    assert not ab("echo $((1 << 3))") and not ab("ls")
    gesehen = drehbuch(monkeypatch, bash("echo 'X = 1' > m.py"), bash("cat <<'EOF' > m.py\nfrom lifespac"), ABGABE)
    erg = programmierer.arbeite("x", abgabe=["m.py"])
    assert erg["dateien"] == {"m.py": "X = 1\n"} and "unvollständig" in gesehen[2][-1]["content"]


def test_sdk_uebersicht_nennt_die_aufrufe():
    text = programmierer.uebersicht(lade("geist").SKRIPT_SDK)
    for teil in ("lifespace.memory.get(key: str", "lifespace.events.trigger()", "lifespace.web.fetch(", "lifespace.kognition.merke("):
        assert teil in text, teil
    assert len(text) < 6000 and "subscribe" in text and "_dispatch" not in text


def test_langer_verlauf_wird_eingedampft():
    v = [{"role": "system", "content": "s"}, {"role": "user", "content": "AUFTRAG" * 100}]
    for i in range(20):
        v += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(i), "name": "bash", "arguments": {"befehl": "b" * 4000}}]},
              {"role": "tool", "tool_call_id": str(i), "content": "a" * 4000}]
    neu = programmierer.eindampfen(v)
    assert sum(map(programmierer._laenge, neu)) < sum(map(programmierer._laenge, v)) / 2 and len(neu) == len(v)
    assert neu[1] == v[1] and neu[-programmierer.BEHALTEN:] == v[-programmierer.BEHALTEN:]
    assert [n.get("tool_call_id") for n in neu] == [n.get("tool_call_id") for n in v]
    assert programmierer.eindampfen(v[:6]) == v[:6]


# --------------------------------------------------------------------------- Nutzer
def lade(name):
    spec = importlib.util.spec_from_file_location(f"{name}_ws", ROOT / f"examples/{name}/main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FAEHIGKEIT = ('BESCHREIBUNG = "Verdoppelt"\n\ndef ausfuehren(x=1):\n    return {"x": 2 * x}\n\ndef test():\n'
              '    assert ausfuehren(2)["x"] == 4\n    assert ausfuehren(0)["x"] == 0\n')


def test_faehigkeit_lernen_und_verbessern_ueber_die_werkstatt(ext, monkeypatch, tmp_path):
    f = lade("faehigkeiten")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "skills").mkdir()
    shutil.copy(ROOT / "examples/faehigkeiten/test.py", tmp_path / "test.py")
    eingereicht, gemeldet = [], []
    monkeypatch.setattr(f, "einreichen", lambda name, code, *a, **kw: eingereicht.append((name, code, kw.get("ersetzen", False))))
    monkeypatch.setattr(f, "passende", lambda *a: "")
    monkeypatch.setattr(f, "ablehnen", lambda *a: gemeldet.append(a))
    schreiben = lambda pfad, code: bash(f"mkdir -p skills; cat > {pfad} <<'EOF'\n{code}EOF")  # noqa: E731
    gesehen = drehbuch(monkeypatch, schreiben("skills/verdoppeln.py", FAEHIGKEIT.replace("== 4", "== 5")), ABGABE,
                       schreiben("skills/verdoppeln.py", FAEHIGKEIT), ABGABE)
    f.lernen({"beschreibung": "Zahlen verdoppeln"})
    assert eingereicht == [("verdoppeln", FAEHIGKEIT, False)] and not gemeldet
    # nach der Änderung von selbst geprüft, mit den wirklichen Werten
    assert "Automatische Prüfung" in gesehen[1][-1]["content"]
    assert "ausfuehren(2)['x'] war 4; verlangt: ausfuehren(2)['x'] == 5" in gesehen[1][-1]["content"]
    assert "NEIN verdoppeln: AssertionError" in gesehen[2][-1]["content"] and "bestanden" in gesehen[3][-1]["content"]
    # Verbessern: nur die eine Datei, unverändert zählt nicht
    (tmp_path / "skills" / "verdoppeln.py").write_text(FAEHIGKEIT)
    neu = FAEHIGKEIT + '    assert ausfuehren(-1)["x"] == -2\n'
    gesehen = drehbuch(monkeypatch, ABGABE, schreiben("skills/verdoppeln.py", neu), ABGABE)
    f.lernen({"beschreibung": "auch negativ", "verbessern": "verdoppeln"})
    assert eingereicht[-1] == ("verdoppeln", neu, True) and "genau eine Datei" in gesehen[1][-1]["content"]
    # Nicht fertig geworden: Grund an den Auftraggeber
    monkeypatch.setattr(f.lifespace.programmierer, "arbeite", lambda *a, **k: {
        "status": "grenze", "grund": "nach 24 Schritten", "dateien": {}, "schritte": 24, "tokens": 1, "dauer_s": 1})
    f.lernen({"beschreibung": "anderes", "auftrag": "a1"})
    assert gemeldet[-1][2] == "a1" and "24 Schritten" in gemeldet[-1][3] and len(eingereicht) == 2


def test_passende_faehigkeit_wird_vorher_erkannt(monkeypatch):
    f = lade("faehigkeiten")
    da = [{"name": "wetter", "beschreibung": "Wetter"}]
    for antwort, soll in (({"verbessern": "wetter"}, "wetter"), ({"verbessern": "erfunden"}, ""), ([], ""), ({}, "")):
        monkeypatch.setattr(f.kg, "frage_json", lambda *a, **k: antwort)
        assert f.passende("Wetter holen", da) == soll
    assert f.passende("x", []) == ""


def test_geist_schreibt_und_verbessert_skripte_in_der_werkstatt(ext, monkeypatch):
    g = lade("geist")
    plan = {"ziel": "Zählt Antworten", "ausloeser": ["dialog.antwort"], "zeitplan": "", "autostart": False}
    haupt = "import lifespace\nev = lifespace.events.trigger()\nif ev:\n    lifespace.memory.set('n', len(ev['data']['text']))\n"
    ablegen = lambda p, code: bash(  # noqa: E731
        f"cat > main.py <<'EOF'\n{code}EOF\ncat > plan.json <<'EOF'\n{json.dumps(p)}\nEOF\n"
        "echo '{\"topic\": \"dialog.antwort\", \"data\": {\"text\": \"abc\"}, \"von\": \"geist\", \"ts\": 0}' > ereignis.json")
    gesehen = drehbuch(monkeypatch, ablegen({**plan, "ausloeser": ["strom.*"]}, haupt), ABGABE,
                       ablegen({**plan, "ausloeser": [], "autostart": True}, haupt), ABGABE,
                       ablegen(plan, haupt.replace("'text'", "'fehlt'")), ABGABE, ablegen(plan, haupt), ABGABE)
    assert g.skript_programmieren("zaehler", "Antworten zählen") == {**plan, "code": haupt}
    einwaende = [gesehen[i][-1]["content"] for i in (2, 4, 6)]
    assert "nicht erlaubt: strom.*" in einwaende[0] and "Dauerläufer" in einwaende[1] and "KeyError" in einwaende[2]
    # Verbessern: nur Geändertes kommt zurück
    d = {"befund": "kaputt", "ziel": "z", "log": "KeyError"}
    alt = {"main.py": "raise KeyError('x')\n", "hilfe.py": "A = 1\n", "skript.yaml": "autostart: false\n"}
    drehbuch(monkeypatch, bash("echo 'print(1)' > main.py"), ABGABE)
    assert g.skript_verbessern("zaehler", d, alt, "Fehler beheben") == {"main.py": "print(1)\n"}
    gesehen = drehbuch(monkeypatch, bash("echo 'print(2)' > main.py; echo 'ausloeser: dialog.eingabe' > skript.yaml"),
                       bash("printf 'ausloeser: [dialog.eingabe]\\nneustart: immer\\n' > skript.yaml"),
                       bash("printf 'ausloeser: [dialog.eingabe]\\n' > skript.yaml"), ABGABE)
    assert g.skript_verbessern("zaehler", d, alt, "per Ereignis") == {"main.py": "print(2)\n", "skript.yaml": "ausloeser: [dialog.eingabe]\n"}
    assert "Liste von Texten" in gesehen[1][-1]["content"] and "bei_fehler" in gesehen[2][-1]["content"]
    # Dauerläufer, der sofort endet, wird nicht angenommen; leerer Auftrag an einen ohne Dateien auch nicht
    assert g.skript_einwand({"main.py": "print(1)"}, "PROBELAUF=0", True) and not g.skript_einwand({"main.py": "print(1)"}, "", True)
    assert "kein Programm" in g.skript_einwand({"main.py": '"""x"""\nimport os\n'}, "", False)


def test_lizenzhinweis_liegt_bei():
    text = (ROOT / "docs/lizenzen/mini-swe-agent.txt").read_text()
    assert "Permission is hereby granted" in text and "Kilian A. Lieret" in text
    assert "docs/lizenzen/mini-swe-agent.txt" in (programmierer.__doc__ or "") and os.path.basename(programmierer.__file__)


def test_ueberholte_fassungen_werden_nicht_weiter_mitgeschickt():
    from lifespace import programmierer as p
    alt, mittel, neu = "def a():\n    return 1\n" * 9, "def a():\n    return 2\n" * 9, "def a():\n    return 3\n" * 9

    def schritt(nr, befehl, antwort="Exit-Code 0"):
        return [{"role": "assistant", "content": "", "tool_calls": [{"id": str(nr), "name": "bash", "arguments": {"befehl": befehl}}]},
                {"role": "tool", "tool_call_id": str(nr), "content": antwort}]
    verlauf = [{"role": "system", "content": "S"}, {"role": "user", "content": f"Verbessere:\n{alt}\nEnde"},
               *schritt(1, f"cat <<'EOF' > ./skills/x.py\n{mittel}EOF\npython test.py"),
               *schritt(2, f"cat <<'EOF' > skills/andere.py\n{mittel}EOF"),
               *schritt(3, f"cat > skills/x.py <<'EOF'\n{neu}EOF"),
               *schritt(4, "cat <<'EOF' >> skills/andere.py\n# mehr\nEOF")]
    out = p.ueberholtes(verlauf, {"skills/x.py": alt})
    b = [n["tool_calls"][0]["arguments"]["befehl"] for n in out if n.get("tool_calls")]
    assert mittel not in b[0] and p.UEBERHOLT in b[0] and b[0].endswith("EOF\npython test.py")
    assert mittel in b[1] and neu in b[2]                          # Gültiges bleibt vollständig, Anhängen ersetzt nichts
    assert alt not in out[1]["content"] and out[1]["content"].endswith("Ende")
    assert mittel in verlauf[2]["tool_calls"][0]["arguments"]["befehl"]            # das Original bleibt unangetastet
    # Kam die spätere Fassung nie an, gilt die frühere weiter
    verlauf[7]["content"] = "Nicht ausgeführt: unvollständig"
    out = p.ueberholtes(verlauf, {"skills/x.py": alt})
    assert mittel in out[2]["tool_calls"][0]["arguments"]["befehl"] and alt not in out[1]["content"]
