"""Nur die eingesprochene Stimme zählt (controller/sprecher.py) – ohne Modell: „Stimme“ ist hier die Lautstärke des Tons."""

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from controller import hardware as hw
from controller.hardware import HardwareConfig, HardwareError, HardwareHub, MikrofonConfig, STTConfig, name_richten
from controller.modelle import KATALOG
from controller.sprecher import MODELL, RATE, Sprecher, SprecherFehler, Urteil, eigene_stellen

ICH, FREMD, STILL = 4000, 12000, 0


def ton(art: int, sekunden: float) -> bytes:
    return art.to_bytes(2, "little", signed=True) * int(RATE * sekunden)


def anteil(pcm: bytes, art: int) -> float:
    return pcm.count(art.to_bytes(2, "little", signed=True)) / (RATE)


class FakeSprecher(Sprecher):
    """Vergleicht wie der echte in Fenstern, nur ohne Netz und Modell."""
    kaputt = False

    async def _fragen(self, daten):
        import base64
        if self.kaputt:
            raise SprecherFehler("Stimmvergleich nicht möglich: kaputt")
        pcm = base64.b64decode(daten["pcm"])
        if daten.get("anlernen"):
            return {"profil": [1.0] * 192, "gleich": 0.2 if anteil(pcm, FREMD) else 0.9, "teile": 3}
        n, f, s = len(pcm) // 2, int(1.2 * RATE), int(0.4 * RATE)
        fenster = [(0, n)] if n < f + s else [(a, a + f) for a in [*range(0, n - f, s), n - f]]
        return {"teile": [[a, e, round(0.8 * anteil(pcm[a * 2:e * 2], ICH) * RATE / (e - a), 3)] for a, e in fenster]}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr("controller.sprecher.nur_stimme", lambda pcm: pcm if any(pcm) else b"")
    ereignisse = []

    async def publish(topic, data):
        ereignisse.append((topic, data))
    h = HardwareHub(HardwareConfig(mikrofon=MikrofonConfig(aktiv=True, zuhoeren=True), stt=STTConfig(anbieter="fake")), tmp_path, publish)
    h.sprecher.__class__ = FakeSprecher
    h.gehoert, h.ereignisse = [], ereignisse

    async def transcribe(wav, sprache=None):
        pcm = await hw.to_pcm(wav)
        h.gehoert.append(pcm)
        return "Wie spät ist es?"
    h.stt.transcribe = transcribe
    return h


def einsprechen(h):
    return h.sprecher.anlernen(ton(ICH, 12))


def transkripte(h):
    return [d["text"] for t, d in h.ereignisse if t == "mikrofon.transkript"]


def test_fremde_stimme_erreicht_die_spracherkennung_nie(hub):
    async def go():
        await hub._utterance(ton(FREMD, 3))
        assert len(hub.gehoert) == 1                                    # ohne eingesprochene Stimme: wie bisher
        hub.gehoert.clear(), hub.ereignisse.clear()
        await einsprechen(hub)
        await hub._utterance(ton(FREMD, 3))
        assert not hub.gehoert and not transkripte(hub)
        assert hub.status()["stimme"]["wirkt"] and hub.status()["stimme"]["fremd_vor_s"] is not None
        await hub._utterance(ton(ICH, 2))
        assert transkripte(hub) == ["Wie spät ist es?"]
        hub.cfg.mikrofon.nur_meine_stimme = False
        await hub._utterance(ton(FREMD, 3))
        assert len(transkripte(hub)) == 2
    asyncio.run(go())


def test_aus_gemischter_aufnahme_bleiben_nur_meine_stellen(hub):
    async def go():
        await einsprechen(hub)
        await hub._utterance(ton(FREMD, 4) + ton(ICH, 3) + ton(FREMD, 4))
        assert len(hub.gehoert) == 1
        assert anteil(hub.gehoert[0], ICH) > 2.5 and anteil(hub.gehoert[0], FREMD) < 1.3
    asyncio.run(go())


def test_gestoerter_vergleich_laesst_nichts_durch_und_meldet_sich(hub):
    async def go():
        await einsprechen(hub)
        hub.sprecher.kaputt = True
        await hub._utterance(ton(ICH, 2))
        assert not hub.gehoert and not transkripte(hub)
        assert "kaputt" in hub.status()["stt"]["gestoert"]
    asyncio.run(go())


def test_satz_endet_obwohl_der_fernseher_weiterlaeuft(hub, monkeypatch):
    """Und bevor jemand Bekanntes spricht, sammelt sich nichts an und niemand wartet auf „Ausreden“."""
    async def go():
        await einsprechen(hub)
        hub._stimme_nachziehen()
        fertig, im_satz = [], []

        async def stuecke(quelle):
            alles = ton(FREMD, 8) + ton(ICH, 3) + ton(FREMD, 8)
            for i in range(0, len(alles), hw.CHUNK_BYTES):
                im_satz.append(hub.mikrofon.im_satz)
                yield alles[i:i + hw.CHUNK_BYTES]
                await asyncio.sleep(0.001)
            fertig.append("ende")
            await asyncio.sleep(60)
        monkeypatch.setattr(hub.mikrofon, "_chunks", stuecke)

        async def utterance(pcm, einwurf=False):
            fertig.append(pcm)
        hub.mikrofon.on_utterance = utterance
        hub.mikrofon.ensure()
        while "ende" not in fertig:
            await asyncio.sleep(0.01)
        await hub.stop()
        assert fertig[0] != "ende" and 2.5 < anteil(fertig[0], ICH) and len(fertig[0]) < 10 * RATE * 2
        assert not any(im_satz[40:75])                                  # nur Fremdes: zählt nicht als angefangener Satz
    asyncio.run(go())


def test_fremde_fallen_nicht_ins_wort(hub):
    async def go():
        await einsprechen(hub)
        assert await hub._einwurf_pruefen(ton(FREMD, 2)) == "fremd"
        assert await hub._einwurf_pruefen(ton(FREMD, 0.6)) == "nein"     # zu kurz für ein Urteil: weiter sammeln
        assert not hub.gehoert
        assert await hub._einwurf_pruefen(ton(ICH, 2)) == "ja"
    asyncio.run(go())


def test_profil_anlegen_pruefen_loeschen(hub, tmp_path):
    async def go():
        with pytest.raises(SprecherFehler, match="Zu wenig"):
            await hub.sprecher.anlernen(ton(ICH, 3))
        with pytest.raises(SprecherFehler, match="verschiedene Stimmen"):
            await hub.sprecher.anlernen(ton(ICH, 6) + ton(FREMD, 6))
        assert not hub.sprecher.eingerichtet
        await einsprechen(hub)
        datei = tmp_path / "stimmprofil.json"
        assert stat.S_IMODE(datei.stat().st_mode) == 0o600
        assert set(json.loads(datei.read_text())) == {"vektor", "modell", "angelegt", "sprache_s"}      # keine Aufnahme
        assert Sprecher(hub.modelle, datei).eingerichtet
        datei.write_text(datei.read_text().replace(KATALOG[MODELL][0].sha256, "anderes-modell"))
        assert not Sprecher(hub.modelle, datei).eingerichtet             # Profil eines anderen Modells passt nicht
        hub.stimme_loeschen()
        assert set(json.loads(datei.read_text())) == {"geloescht"} and not hub.nur_meine() and hub.mikrofon.ist_meine is None
        assert not Sprecher(hub.modelle, datei).eingerichtet
    asyncio.run(go())


def test_stimme_vom_partner_gilt_nur_ohne_eigene(hub, monkeypatch):
    def profil(von, angelegt, **k):
        return {"vektor": [1.0] * 192, "modell": KATALOG[MODELL][0].sha256, "angelegt": angelegt, "sprache_s": 12.0, "von": von, **k}

    async def go():
        geladen = []

        async def sicherstellen(name):
            geladen.append(name)
            if len(geladen) == 1:
                raise OSError("kein Netz")
        monkeypatch.setattr(hub.modelle, "sicherstellen", sicherstellen)
        s = hub.sprecher
        await hub.stimme_vom_verbund([profil("ARIS", 100.0, modell="anderes")])
        assert not s.eingerichtet and not geladen                       # Profil eines anderen Modells
        await hub.stimme_vom_verbund([profil("ARIS", 100.0)])
        assert not s.eingerichtet and hub.mikrofon.ist_meine is None    # ohne Modell würde nichts mehr durchgelassen
        await hub.stimme_vom_verbund([profil("ARIS", 100.0)])
        assert hub.nur_meine() and hub.mikrofon.ist_meine and s.status()["von"] == "ARIS"
        assert s.eigenes() is None and not s.datei.exists()             # geht nicht als eigenes zurück
        await hub._utterance(ton(FREMD, 3))
        assert not hub.gehoert
        await hub._utterance(ton(ICH, 2))
        assert transkripte(hub) == ["Wie spät ist es?"]
        # Hier gelöscht: kommt nicht wieder, erst ein neu eingesprochenes
        hub.stimme_loeschen()
        await hub.stimme_vom_verbund([profil("ARIS", 100.0)])
        assert not hub.nur_meine()
        neu = Sprecher(hub.modelle, s.datei)
        neu.__class__ = FakeSprecher
        assert not await neu.vom_verbund([profil("ARIS", 100.0)]) and await neu.vom_verbund([profil("ARIS", 9e12)])
        await hub.stimme_vom_verbund([profil("ARIS", 9e12)])
        assert hub.nur_meine()
        await hub.stimme_vom_verbund([])                                # beim Partner gelöscht
        assert not hub.nur_meine() and hub.mikrofon.ist_meine is None
        # Selbst eingesprochen geht vor
        await einsprechen(hub)
        await hub.stimme_vom_verbund([profil("ARIS", 9e12)])
        assert s.eigenes() and s.status()["von"] == ""
    asyncio.run(go())


def test_live_test_zeigt_auch_verworfenes_und_schweigt_sonst(hub):
    async def go():
        await einsprechen(hub)
        hub.mikrofon.ensure = lambda: None
        async with hub.test_lauschen(stimme=True) as q:
            await hub._utterance(ton(FREMD, 3))
            await hub._utterance(ton(ICH, 2))
            a, b = q.get_nowait(), q.get_nowait()
        assert (a["ich"], a["text"]) == (False, "") and (b["ich"], b["text"]) == (True, "Wie spät ist es?")
        assert b["wert"] > a["wert"] and not hub.ereignisse
    asyncio.run(go())


def test_einsprechen_geht_auch_wenn_das_mikrofon_nur_im_browser_an_ist(hub, monkeypatch):
    async def go():
        hub.cfg.mikrofon.aktiv = False
        with pytest.raises(HardwareError, match="nicht aktiviert"):
            await hub.stimme_anlernen(12)

        class Browser:
            async def send_json(self, d): pass
            async def send_bytes(self, d): pass
            async def close(self, code=1000): pass
        await hub.browser.verbinden(Browser(), ["mikrofon"])
        gesehen = []

        async def aufnahme(sekunden):
            gesehen.append((hw._eingeschaltet(hub.cfg.mikrofon, "mikrofon", hub.browser), hw.effektive_quelle(hub.cfg.mikrofon, "mikrofon", hub.browser)))
            return ton(ICH, sekunden)
        monkeypatch.setattr(hub.mikrofon, "record", aufnahme)
        assert (await hub.stimme_anlernen(12))["sprache_s"] == 12 and gesehen == [(True, "browser")]
        assert hub.nur_meine() and not hw._eingeschaltet(hub.cfg.mikrofon, "mikrofon", hub.browser) and not hub.mikrofon.running
        await hub.stop()
    asyncio.run(go())


def test_ortszeit_kommt_vom_browser(tmp_path):
    """Live: Der Container läuft in UTC – Logs, Erinnerungszeiten und Stundenregeln lagen eine Stunde zurück."""
    import os
    import time
    from types import SimpleNamespace
    from controller import zeitzone
    from controller.app import Controller
    vorher = os.environ.get("TZ")
    try:
        c = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path))
        c.ortszeit = lambda: Controller.ortszeit(c)
        Controller.zeitzone_merken(c, "../../etc/passwd")
        Controller.zeitzone_merken(c, "Quatsch/Stadt")
        assert not (tmp_path / "zeitzone").exists() and os.environ.get("TZ") == vorher
        Controller.zeitzone_merken(c, "Asia/Tokyo")
        from datetime import datetime
        from zoneinfo import ZoneInfo
        assert datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%H:") in Controller.jetzt(c) and Controller.jetzt(c).endswith(" Uhr")
        # gilt für den ganzen Prozess (time.localtime) und jede danach gestartete Sandbox
        assert time.localtime().tm_gmtoff == 9 * 3600 and zeitzone.gespeichert(tmp_path) == "Asia/Tokyo"
        assert zeitzone.umgebung() == {"TZ": "Asia/Tokyo"}
    finally:
        if vorher is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = vorher
        time.tzset()


def test_abgebrochene_anfrage_vertauscht_keine_antworten(tmp_path, monkeypatch):
    """Live: Ab der ersten verworfenen Vorab-Erkennung bekam jede Anfrage die Antwort der vorigen."""
    (tmp_path / "echo.py").write_text("import json, sys, time\nfor z in sys.stdin:\n    d = json.loads(z)\n"
                                      "    time.sleep(0.2)\n    print(json.dumps({'ok': d}), flush=True)\n")
    monkeypatch.setattr("controller.worker.ROOT", tmp_path)
    from controller.worker import Worker

    async def go():
        w = Worker("echo", [], timeout_s=10)
        assert await w.anfrage({"n": 0}) == {"n": 0}
        verworfen = asyncio.create_task(w.anfrage({"n": 1}))
        await asyncio.sleep(0.05)
        verworfen.cancel()
        assert [await w.anfrage({"n": i}) for i in (2, 3)] == [{"n": 2}, {"n": 3}]
        await w.stop()
    asyncio.run(go())


def test_eigene_stellen():
    s = RATE
    assert eigene_stellen([[0, s, 0.2], [s, 2 * s, 0.9]], 2 * s, 0.4) == [(s, 2 * s)]
    assert eigene_stellen([[0, s, 0.9], [s, int(1.5 * s), 0.1], [int(1.5 * s), 3 * s, 0.9]], 3 * s, 0.4) == [(0, 3 * s)]
    assert eigene_stellen([], s, 0.4) == []


def test_grenzen():
    for falsch in (0.05, 1.0, "viel"):
        with pytest.raises(ValueError):
            MikrofonConfig(stimm_schwelle=falsch)


def test_name_wird_gerichtet():
    """Live: „Hallo Kühmer, was geht? Hallo Küma, was geht?“ – und der Geist belehrte den Menschen über seinen Namen."""
    r = lambda t: name_richten(t, "Kyma")       # noqa: E731
    assert r("Hallo Kühmer, was geht? Hallo Küma, was geht?") == "Hallo Kyma, was geht? Hallo Kyma, was geht?"
    assert r("Was meinst du, Kima?") == "Was meinst du, Kyma?"
    for gleich in ("Was ist der Unterschied zwischen Wetter und Klima?", "Hallo Maria, komm mal.", "Das Thema ist Komma.", "Guten Morgen zusammen."):
        assert r(gleich) == gleich
    assert name_richten("Hallo Kühmer", "") == "Hallo Kühmer"


# ---------------------------------------------------------------- echtes Modell (nur mit LIFESPACE_TEST_MODELLE)
MODELLE = os.environ.get("LIFESPACE_TEST_MODELLE", "")


@pytest.mark.skipif(not (MODELLE and (Path(MODELLE) / KATALOG[MODELL][0].pfad).is_file()), reason="Stimmmodell nicht vorhanden")
def test_echtes_modell_antwortet(tmp_path):
    from controller.modelle import Modelle

    async def go():
        import array
        import random
        s = Sprecher(Modelle(Path(MODELLE)), tmp_path / "p.json")
        rausch = array.array("h", (random.randint(-3000, 3000) for _ in range(RATE * 2))).tobytes()
        import base64
        r = await s._fragen({"pcm": base64.b64encode(rausch).decode(), "anlernen": True})
        assert len(r["profil"]) >= 100
        await s.stop()
    asyncio.run(go())
