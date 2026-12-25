"""Schlange vor dem erschöpften LLM-Kontingent: warten statt abbrechen, Wichtiges zuerst, niemand verhungert."""

import asyncio
import time

import pytest

from controller import llm as L
from controller.config import LLMConfig, LLMLimits
from controller.llm import LLMAbgeloest, LLMError, LLMService, RateLimitExceeded

FRAGE = [{"role": "user", "content": "x"}]


@pytest.fixture(autouse=True)
def schnell(monkeypatch):
    monkeypatch.setattr(L, "SCHLANGE_TAKT_S", 0.02)


def dienst(**limits) -> LLMService:
    return LLMService(LLMConfig(provider="fake", limits=LLMLimits(**limits)))


def voll(svc, frei_in_s: float, tokens: int = 1000):
    svc.limiter._events.append([time.time() - 3600 + frei_in_s, tokens, "alt"])


def test_wartet_und_macht_dann_weiter():
    svc = dienst(tokens_per_hour=1000)
    voll(svc, 0.3)

    async def go():
        lauf = asyncio.create_task(svc.chat(FRAGE, warten_s=30, wer="geist@x", was="Ziel"))
        await asyncio.sleep(0.05)
        st = svc.status()
        assert [(e["wer"], e["was"]) for e in st["schlange"]] == [("geist", "Ziel")]
        assert not st["genutzt"]                              # Warten ist weder Nutzung noch Denken
        return await lauf
    assert asyncio.run(go())["content"] == "Echo: x"
    assert svc.gewartet["aufgegeben"] == 0 and not svc.schlange()


def test_ohne_geduld_und_bei_langer_sperre_sofort_ein_fehler_mit_dauer():
    svc = dienst(tokens_per_hour=1000)
    voll(svc, 900)
    with pytest.raises(RateLimitExceeded):
        asyncio.run(svc.chat(FRAGE))
    beginn = time.monotonic()
    with pytest.raises(RateLimitExceeded) as e:               # wird erst in 15 Minuten frei: Warten hilft nicht
        asyncio.run(svc.chat(FRAGE, warten_s=60))
    assert time.monotonic() - beginn < 2 and 890 < e.value.frei_in_s <= 900 and e.value.fenster == "hour"
    assert not svc._schlange


def test_reihenfolge_nach_rang_und_nur_was_hineinpasst():
    svc = dienst(tokens_per_hour=10000)                       # Hintergrund 8000; je Aufruf rund 1500 geschätzt
    voll(svc, 0.3, 1000)
    svc.limiter.record(7000)
    reihenfolge = []

    async def aufruf(name, rang):
        async def merken(*_a, **_k):
            reihenfolge.append(name)
            return {"content": name, "usage": {"input_tokens": 1500, "output_tokens": 0}, "tool_calls": [], "stop_reason": "end"}
        await svc._zulassen(FRAGE, None, False, None, name, rang, 0.6, "")
        await merken()

    async def go():
        r = await asyncio.gather(aufruf("strom", 3), aufruf("neugier", 4), aufruf("mensch", 8), return_exceptions=True)
        assert sum(isinstance(x, RateLimitExceeded) for x in r) == 2      # eine Freigabe füllt die Lücke, nicht alle auf einmal
    asyncio.run(go())
    assert reihenfolge == ["mensch"]


def test_alterung_und_verbrauch():
    svc = dienst(tokens_per_hour=1000)
    jetzt = time.monotonic()
    a, b = L.Wartend("strom", 3, None, 1, seit=jetzt - 6 * L.ALTERUNG_S), L.Wartend("ziel", 8, None, 1, seit=jetzt)
    svc._schlange = [b, a]
    assert [e.wer for e in svc._geordnet()] == ["strom", "ziel"]            # lange genug gewartet
    c, d = L.Wartend("viel", 5, None, 1, seit=jetzt), L.Wartend("wenig", 4, None, 1, seit=jetzt)
    svc._schlange = [c, d]
    assert [e.wer for e in svc._geordnet()] == ["viel", "wenig"]
    svc.limiter._events.extend([[time.time(), 900, "viel"], [time.time(), 100, "wenig"]])
    assert [e.wer for e in svc._geordnet()] == ["wenig", "viel"]            # wer alles verbraucht hat, stellt sich hinten an


def test_abbruch_in_der_schlange_und_abloesung():
    svc = dienst(tokens_per_hour=1000)
    voll(svc, 20)

    async def go():
        lauf = asyncio.create_task(svc.chat(FRAGE, warten_s=60))
        await asyncio.sleep(0.05)
        lauf.cancel()
        with pytest.raises(asyncio.CancelledError):
            await lauf
        assert not svc._schlange
        lauf = asyncio.create_task(svc.chat(FRAGE, warten_s=60))
        await asyncio.sleep(0.05)
        svc.abgeloest = True
        with pytest.raises(LLMAbgeloest):
            await lauf
    asyncio.run(go())


def test_gescheiterter_aufruf_verbraucht_nichts():
    svc = dienst(tokens_per_hour=100000)

    async def kaputt(*_a, **_k):
        raise LLMError("LLM-Fehler 400: nein", 400)
    svc.default.chat = kaputt
    with pytest.raises(LLMError):
        asyncio.run(svc.chat(FRAGE))
    assert svc.limiter.usage()["hour"]["tokens"] == 0


def test_llm_ohne_bilder_wird_nicht_wieder_mit_bildern_gefragt():
    svc = LLMService(LLMConfig(provider="openai_compatible", api_url="http://x/v1", model="m"))
    n = []

    async def server(messages, *_a, **_k):
        n.append(1)
        if L.hat_bilder(messages):
            raise LLMError('LLM-Fehler 400: {"message": "At most 0 image(s) may be provided in one prompt."}', 400)
        return {"content": "ok", "tool_calls": [], "stop_reason": "stop", "usage": {"input_tokens": 1, "output_tokens": 1}}
    svc.default._chat_openai = server

    async def modell():
        return "m"
    svc.default.resolve_model = modell
    bild = [{"role": "user", "content": [{"type": "text", "text": "Was siehst du?"}, {"type": "image", "data": "AAAA"}]}]

    async def go():
        for _ in range(3):
            with pytest.raises(LLMError, match="keine Bilder"):
                await svc.chat(bild)
        assert (await svc.chat(FRAGE))["content"] == "ok"
    asyncio.run(go())
    assert len(n) == 2 and not svc.sieht()                                  # eine Absage, danach nur noch der Textaufruf
    svc.default.model = "anderes"
    assert svc.sieht()                                                      # neues Modell: neu versuchen


def test_kontingent_ueber_die_stunde_verteilt():
    svc = dienst(tokens_per_hour=60000)                       # Hintergrund 48000 je Stunde, also 8000 je zehn Minuten
    svc.limiter.record(8000)

    async def go():
        hintergrund = asyncio.create_task(svc.chat(FRAGE, warten_s=30, rang=5, wer="strom"))
        await asyncio.sleep(0.1)
        assert not hintergrund.done()                         # seine Scheibe ist verbraucht …
        assert (await svc.chat(FRAGE, warten_s=30, rang=8, wer="geist"))["content"] == "Echo: x"      # … der Auftrag des Menschen läuft
        svc.limiter._events[0][0] -= L.SCHEIBE_S
        return await asyncio.wait_for(hintergrund, 2)
    assert asyncio.run(go())["content"] == "Echo: x"


def test_auftrag_des_menschen_darf_mehr_vom_kontingent():
    svc = dienst(tokens_per_hour=100000)
    svc.limiter._events.append([time.time() - 1800, 85000, "alt"])
    assert asyncio.run(svc.chat(FRAGE, warten_s=1, rang=8))["content"] == "Echo: x"
    with pytest.raises(RateLimitExceeded):
        asyncio.run(svc.chat(FRAGE, warten_s=1, rang=5))
