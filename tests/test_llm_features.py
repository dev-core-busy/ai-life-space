"""Funktionsumfang wie ein jarvis-LLM-Profil – gegen einen simulierten OpenAI-kompatiblen Server."""

import asyncio
import json

import httpx
import pytest

from controller import llm as llm_mod
from controller.config import LLMConfig, valid_effort, valid_temperature
from controller.llm import LLMError, LLMService, chat_completions_url, parse_prompt_tool_calls


def sse(*chunks, usage=None):
    lines = [f"data: {json.dumps(c)}" for c in chunks]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': usage})}")
    lines.append("data: [DONE]")
    return "\n\n".join(lines) + "\n\n"


def text_chunk(t, finish=None):
    return {"choices": [{"delta": {"content": t}, "finish_reason": finish}]}


class FakeServer:
    """Simulierter OpenAI-kompatibler Server. ``models``: Antwort auf GET /models (None = 404)."""

    def __init__(self, *responses, models=None, down=False):
        self.responses = list(responses)
        self.requests = []
        self.models = models
        self.down = down

    def __call__(self, request: httpx.Request):
        if self.down:
            raise httpx.ConnectError("nicht erreichbar", request=request)
        if request.url.path.endswith("/models"):
            if self.models is None:
                return httpx.Response(404, text="nicht da")
            return httpx.Response(200, json={"data": [{"id": m} for m in self.models]})
        self.requests.append(json.loads(request.content))
        status, body = self.responses.pop(0)
        return httpx.Response(status, text=body, headers={"content-type": "text/event-stream"})


def mock(backend, server):
    backend._http = httpx.AsyncClient(transport=httpx.MockTransport(server))


def service(server, fallback_server=None, **cfg):
    model = cfg.pop("model", "m")
    fb = LLMConfig(provider="openai_compatible", api_url="http://fallback.test/v1", model="fb") \
        if fallback_server else None
    svc = LLMService(LLMConfig(provider=cfg.pop("provider", "openai_compatible"),
                               api_url="http://llm.test/v1", model=model, **cfg), fb)
    mock(svc.default, server)
    if fallback_server:
        mock(svc.fallback, fallback_server)
    return svc


def run(coro):
    return asyncio.run(coro)


def test_config_normalization():
    c = LLMConfig(provider="openai", api_url="", temperature="0,4", reasoning_effort="HIGH", max_tokens=10)
    assert c.provider == "openai_compatible"
    assert c.api_url == "http://localhost:11434/v1"
    assert c.temperature == 0.4 and c.reasoning_effort == "high" and c.max_tokens == 256
    assert valid_temperature("quatsch") == "auto" and valid_temperature(5) == 2.0
    assert valid_effort("extrem") == ""
    with pytest.raises(ValueError):
        LLMConfig(provider="gibtsnicht")


def test_url_completion():
    assert chat_completions_url("https://x/v1/") == "https://x/v1/chat/completions"
    assert chat_completions_url("https://x/v1/chat/completions") == "https://x/v1/chat/completions"


def test_auto_temperature_and_effort_mapping():
    server = FakeServer((200, sse(text_chunk("ok", "stop"))))
    svc = service(server, reasoning_effort="off")
    run(svc.chat([{"role": "user", "content": "x"}]))
    body = server.requests[0]
    assert "temperature" not in body                     # "auto" = nicht senden
    assert body["reasoning_effort"] == "minimal"         # off -> minimal (wie jarvis)


def test_genau_nur_fuer_diesen_aufruf():
    server = FakeServer(*[(200, sse(text_chunk("ok", "stop")))] * 2)
    svc = service(server, temperature=0.7)
    run(svc.chat([{"role": "user", "content": "x"}], genau=True))
    run(svc.chat([{"role": "user", "content": "x"}]))
    assert [r["temperature"] for r in server.requests] == [0.0, 0.7]


def test_openrouter_reasoning_object():
    server = FakeServer((200, sse(text_chunk("ok", "stop"))))
    svc = service(server, provider="openrouter", reasoning_effort="off", temperature=0.2)
    run(svc.chat([{"role": "user", "content": "x"}]))
    assert server.requests[0]["reasoning"] == {"enabled": False}
    assert server.requests[0]["temperature"] == 0.2


def test_unsupported_param_retried_without():
    server = FakeServer(
        (400, '{"error": "Unsupported parameter: reasoning_effort"}'),
        (200, sse(text_chunk("ok", "stop"), usage={"prompt_tokens": 3, "completion_tokens": 1})),
    )
    svc = service(server, reasoning_effort="high", temperature=0.5)
    r = run(svc.chat([{"role": "user", "content": "x"}]))
    assert r["content"] == "ok" and r["usage"] == {"input_tokens": 3, "output_tokens": 1}
    assert "reasoning_effort" not in server.requests[1] and "temperature" not in server.requests[1]


def test_retry_on_503(monkeypatch):
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    server = FakeServer((503, "busy"), (429, "slow down"), (200, sse(text_chunk("ok", "stop"))))
    svc = service(server)
    assert run(svc.chat([{"role": "user", "content": "x"}]))["content"] == "ok"
    assert len(server.requests) == 3


def test_no_retry_on_401():
    server = FakeServer((401, "nope"))
    with pytest.raises(LLMError) as e:
        run(service(server).chat([{"role": "user", "content": "x"}]))
    assert e.value.status == 401 and len(server.requests) == 1


def test_native_tool_calls_streamed():
    chunks = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "wetter", "arguments": '{"ort":'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ' "Berlin"}'}}]}, "finish_reason": "tool_calls"}]},
    ]
    server = FakeServer((200, sse(*chunks)))
    r = run(service(server).chat([{"role": "user", "content": "x"}], tools=[{"name": "wetter"}]))
    assert r["tool_calls"] == [{"id": "c1", "name": "wetter", "arguments": {"ort": "Berlin"}}]
    assert server.requests[0]["tools"][0]["function"]["name"] == "wetter"


def test_prompt_tool_calling():
    answer = 'Moment.\n<tool_call>\n{"name": "wetter", "arguments": {"ort": "Köln"}}\n</tool_call>'
    server = FakeServer((200, sse(text_chunk(answer, "stop"))))
    svc = service(server, prompt_tool_calling=True)
    deltas = []

    async def on_delta(t):
        deltas.append(t)

    tools = [{"name": "wetter", "description": "Wetter", "parameters": {
        "type": "object", "properties": {"ort": {"type": "string"}}, "required": ["ort"]}}]
    history = [
        {"role": "user", "content": "Wetter in Berlin und Köln?"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "name": "wetter", "arguments": {"ort": "Berlin"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "12 Grad"},
    ]
    r = run(svc.chat(history, tools=tools, on_delta=on_delta))
    body = server.requests[0]
    assert "tools" not in body
    assert "**wetter**" in body["messages"][0]["content"] and "ort* (string)" in body["messages"][0]["content"]
    assert "<tool_call>" in body["messages"][2]["content"]
    assert body["messages"][3] == {"role": "user", "content": "Tool-Ergebnis für 'wetter':\n12 Grad"}
    assert r["tool_calls"] == [{"id": "call_1", "name": "wetter", "arguments": {"ort": "Köln"}}]
    assert r["content"] == "Moment." and deltas == ["Moment."]   # kein Tool-Markup im Stream
    assert r["stop_reason"] == "tool_calls"


def test_prompt_parse_leaves_plain_text_alone():
    text = "WHERE a < b und {\"x\": 1}"
    assert parse_prompt_tool_calls(text) == (text, [])


def test_tls_context_requires_anchor(tmp_path):
    from controller.llm import tls_context

    pem = tmp_path / "x.pem"
    pem.write_text("kein Zertifikat")
    with pytest.raises(Exception):
        tls_context(str(pem))


# --------------------------------------------------------------------------- Default / Fallback
def test_fallback_when_default_unreachable(monkeypatch):
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    default = FakeServer(down=True)
    fallback = FakeServer((200, sse(text_chunk("vom Fallback", "stop"))),
                          (200, sse(text_chunk("wieder Fallback", "stop"))))
    svc = service(default, fallback)
    r = run(svc.chat([{"role": "user", "content": "x"}]))
    assert (r["content"], r["llm"], r["model"]) == ("vom Fallback", "fallback", "fb")
    assert svc.status()["aktiv"] == "fallback" and svc.status()["default_gestoert_bis"]
    # in der Wartezeit direkt zum Fallback, ohne erneuten Versuch beim Default
    default.down = False
    default.responses.append((200, sse(text_chunk("Default", "stop"))))
    assert run(svc.chat([{"role": "user", "content": "x"}]))["content"] == "wieder Fallback"
    # nach Ablauf der Wartezeit wieder das Default
    svc.default_down_until = 0
    r = run(svc.chat([{"role": "user", "content": "x"}]))
    assert (r["content"], r["llm"]) == ("Default", "default")


def test_fallback_on_server_error_but_not_on_auth_error(monkeypatch):
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    svc = service(FakeServer((500, "kaputt")), FakeServer((200, sse(text_chunk("ok", "stop")))))
    assert run(svc.chat([{"role": "user", "content": "x"}]))["llm"] == "fallback"
    svc = service(FakeServer((401, "falscher Key")), FakeServer((200, sse(text_chunk("ok", "stop")))))
    with pytest.raises(LLMError) as e:
        run(svc.chat([{"role": "user", "content": "x"}]))
    assert e.value.status == 401                       # erreichbar, aber falsch konfiguriert: kein Fallback


def test_inactive_fallback_is_ignored():
    svc = LLMService(LLMConfig(provider="fake"),
                     LLMConfig(provider="fake", aktiv=False))
    assert svc.fallback is None and svc.status()["fallback"] is None


# --------------------------------------------------------------------------- Modellnamen
def test_single_model_is_used_even_if_name_differs():
    server = FakeServer((200, sse(text_chunk("ok", "stop"))), models=["Qwen3.7-neu"])
    svc = service(server, model="Qwen3.6-alt")
    r = run(svc.chat([{"role": "user", "content": "x"}]))
    assert server.requests[0]["model"] == "Qwen3.7-neu" and r["model"] == "Qwen3.7-neu"
    assert svc.status()["model_konfiguriert"] == "Qwen3.6-alt"


def test_configured_model_kept_when_several_or_list_unavailable():
    server = FakeServer((200, sse(text_chunk("ok", "stop"))), models=["a", "m", "b"])
    run(service(server).chat([{"role": "user", "content": "x"}]))
    assert server.requests[0]["model"] == "m"
    server = FakeServer((200, sse(text_chunk("ok", "stop"))), models=None)       # /models gibt 404
    svc = service(server)
    run(svc.chat([{"role": "user", "content": "x"}]))
    assert server.requests[0]["model"] == "m" and svc.default.models_error


def test_empty_model_name_takes_first_offered():
    server = FakeServer((200, sse(text_chunk("ok", "stop"))), models=["x1", "x2"])
    run(service(server, model="").chat([{"role": "user", "content": "x"}]))
    assert server.requests[0]["model"] == "x1"


def test_models_listing():
    svc = service(FakeServer(models=["eins"]))
    r = run(svc.models("default"))
    assert r["modelle"] == ["eins"] and r["verwendet"] == "eins"
    with pytest.raises(LLMError):
        run(svc.models("fallback"))


# --------------------------------------------------------------------------- Denken je Aufruf (0.11.55)
def test_denken_aus_schaltet_ueber_die_chatvorlage_ab():
    """vLLM mit Qwen-Vorlage übergeht reasoning_effort – nur enable_thinking wirkt. Ohne Angabe bleibt alles wie eingestellt."""
    server = FakeServer((200, sse(text_chunk("a", "stop"))), (200, sse(text_chunk("b", "stop"))))
    svc = service(server)

    async def go():
        await svc.chat([{"role": "user", "content": "x"}], denken=False)
        await svc.chat([{"role": "user", "content": "x"}])
    asyncio.run(go())
    assert server.requests[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in server.requests[1] and "reasoning_effort" not in server.requests[1]


def test_server_ohne_chatvorlage_wird_nur_einmal_gefragt():
    ab = (400, '{"error": {"message": "Unrecognized request argument supplied: chat_template_kwargs"}}')
    ok = (200, sse(text_chunk("a", "stop")))
    server = FakeServer(ab, ok, ok)
    svc = service(server)

    async def go():
        for _ in range(2):
            assert (await svc.chat([{"role": "user", "content": "x"}], denken=False))["content"] == "a"
    asyncio.run(go())
    assert ["chat_template_kwargs" in r for r in server.requests] == [True, False, False]
    assert server.requests[1]["reasoning_effort"] == "minimal"          # die Denktiefe selbst bleibt erhalten


def test_abgelehnte_denktiefe_schaltet_das_denken_nicht_wieder_ein():
    """Live (Qwen4): Der Server kennt enable_thinking, aber nicht „minimal“. Beides fiel weg, jede schnelle Antwort dachte voll nach."""
    ab = (400, '{"error": {"message": "Unexpected reasoning effort minimal. Supported efforts are xhigh, high, low and off."}}')
    ok = (200, sse(text_chunk("a", "stop")))
    server = FakeServer(ab, ok, ok)
    svc = service(server)

    async def go():
        for _ in range(2):
            assert (await svc.chat([{"role": "user", "content": "x"}], denken=False))["content"] == "a"
    asyncio.run(go())
    assert [r.get("chat_template_kwargs") for r in server.requests] == [{"enable_thinking": False}] * 3
    assert ["reasoning_effort" in r for r in server.requests] == [True, False, False]      # danach nur noch eine Anfrage je Aufruf


def test_abgebrochener_aufruf_zaehlt_auf_das_limit():
    svc = service(FakeServer())

    async def langsam(messages, tools, max_tokens, on_delta, state, denken=None):
        await on_delta("y" * 400)
        await asyncio.sleep(30)
    svc.default.chat = langsam

    async def go():
        async def on_delta(_t):
            pass
        t = asyncio.create_task(svc.chat([{"role": "user", "content": "x" * 800}], on_delta=on_delta))
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(go())
    assert svc.limiter._events[-1][1] == 300


# --------------------------------------------------------------------------- Ausweichen bei erschöpftem Kontingent (0.12.3)
def mit_kontingent(default, fallback, grenze=1000, **fb):
    svc = LLMService(LLMConfig(provider="openai_compatible", api_url="http://llm.test/v1", model="m",
                               limits=llm_mod.LLMLimits(tokens_per_hour=grenze)),
                     LLMConfig(provider="openai_compatible", api_url="http://fallback.test/v1", model="fb", **fb))
    mock(svc.default, default)
    if svc.fallback:
        mock(svc.fallback, fallback)
    return svc


def ok(text, n=1):
    return [(200, sse(text_chunk(text, "stop"))) for _ in range(n)]


FRAGE = [{"role": "user", "content": "x"}]


def test_fallback_uebernimmt_bei_erschoepftem_kontingent():
    default, fallback = FakeServer(*ok("Default")), FakeServer(*ok("Fallback", 3))
    svc = mit_kontingent(default, fallback)
    svc.limiter.record(1000)
    assert run(svc.chat(FRAGE))["llm"] == "fallback"                       # ohne Geduld …
    assert run(svc.chat(FRAGE, warten_s=60))["llm"] == "fallback"          # … und aus der Schlange, ohne zu warten
    assert run(svc.chat(FRAGE, vorrang=True, sofort=True))["llm"] == "fallback"
    st = svc.status()
    assert st["ausgewichen"]["fenster"] == "hour" and st["sperre"] is None and not default.requests
    assert st["fallback_usage"]["hour"]["requests"] == 3 and st["usage"]["hour"]["tokens"] == 1000      # jedes auf eigene Rechnung
    svc.limiter._events.clear()                                            # wieder Kontingent: zurück zum Default
    assert run(svc.chat(FRAGE))["llm"] == "default" and svc.status()["ausgewichen"] is None


def test_auslastung_des_kontingents():
    """Live zählte ein Fallback ohne Grenze als „keine Angabe“ – der Antrieb setzte 150 000 Tokens/h ein, der Geist hielt sich für erschöpft."""
    grenze = llm_mod.LLMLimits
    svc = mit_kontingent(FakeServer(), FakeServer(), grenze=2_000_000)
    assert svc.auslastung() == 0.0
    svc.limiter.record(250_000)
    assert svc.auslastung() == 0.125
    svc.limiter.record(1_750_000)
    assert svc.auslastung() == llm_mod.HINTERGRUND_ANTEIL                     # das Fallback übernimmt: sparsam, aber weiter
    svc.fallback_limiter.limits = grenze(tokens_per_hour=10)
    svc.fallback_limiter.record(10)
    assert svc.auslastung() == 1.0                                         # beide leer
    allein = mit_kontingent(FakeServer(), FakeServer(), bei_kontingent=False)
    allein.limiter.record(900)
    assert allein.auslastung() == 0.9
    allein.limiter.limits = grenze(tokens_per_day=24_000)
    assert allein.auslastung() == 0.9                                      # nur Tagesgrenze: auf die Stunde umgelegt
    allein.limiter.limits = grenze()
    assert allein.auslastung() == 0.0                                      # keine Grenze: nie erschöpft


def test_ohne_erlaubnis_bleibt_es_beim_warten():
    fallback = FakeServer(*ok("Fallback"))
    svc = mit_kontingent(FakeServer(), fallback, bei_kontingent=False)
    svc.limiter.record(1000)
    with pytest.raises(llm_mod.RateLimitExceeded):
        run(svc.chat(FRAGE))
    assert svc.status()["sperre"] and svc.status()["fallback_usage"] is None and not fallback.requests


def test_eigene_limits_des_fallbacks():
    svc = mit_kontingent(FakeServer(), FakeServer(*ok("Fallback")), limits=llm_mod.LLMLimits(requests_per_hour=1))
    svc.limiter.record(1000)
    assert run(svc.chat(FRAGE, vorrang=True))["llm"] == "fallback"
    with pytest.raises(llm_mod.RateLimitExceeded):
        run(svc.chat(FRAGE, vorrang=True))
    assert svc.status()["sperre"] and svc.status()["ausgewichen"] is None  # jetzt muss wirklich gewartet werden


@pytest.mark.parametrize("fehler", [(500, "kaputt"), (401, "falscher Key")])
def test_versagt_das_fallback_wartet_der_aufruf_auf_das_default(monkeypatch, fehler):
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    monkeypatch.setattr(llm_mod, "SCHLANGE_TAKT_S", 0.02)
    default, fallback = FakeServer(*ok("Default")), FakeServer(*[fehler] * 6)
    svc = mit_kontingent(default, fallback)
    svc.limiter._events.append([llm_mod.time.time() - 3600 + 0.4, 1000, "alt", ""])      # gleich wieder frei
    assert run(svc.chat(FRAGE, warten_s=30))["llm"] == "default"
    assert svc.fallback_down_until > llm_mod.time.time()
    svc.limiter.record(1000)
    n = len(fallback.requests)
    with pytest.raises(llm_mod.RateLimitExceeded):                         # und wird nicht gleich wieder gefragt
        run(svc.chat(FRAGE))
    assert len(fallback.requests) == n


def test_beide_ausgefallen_nennt_den_fehler(monkeypatch):
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    svc = mit_kontingent(FakeServer(down=True), FakeServer(down=True))
    with pytest.raises(LLMError) as e:
        run(svc.chat(FRAGE))
    assert e.value.unreachable and not isinstance(e.value, llm_mod.LLMAusgefallen)
    assert svc.limiter.usage()["hour"]["tokens"] == svc.fallback_limiter.usage()["hour"]["tokens"] == 0


def test_bilder_nur_an_ein_llm_das_sie_versteht():
    svc = mit_kontingent(FakeServer(), FakeServer())
    svc.fallback._ohne_bilder = ("fb", llm_mod.time.time() + 100)
    assert [r for _, r in svc._konten()] == ["default", "fallback"] and [r for _, r in svc._konten(bilder=True)] == ["default"]


def test_verbindung_testen_fragt_genau_dieses_llm():
    default, fallback = FakeServer(*ok("D")), FakeServer(*ok("F"))
    svc = mit_kontingent(default, fallback)
    svc.limiter.record(5000)                                               # auch bei erschöpftem Kontingent
    assert run(svc.testen("default", "x"))["content"] == "D" and run(svc.testen("fallback", "x"))["content"] == "F"
    default.down = True
    with pytest.raises(LLMError):                                          # kein Ausweichen: Es geht um genau dieses LLM
        run(svc.testen("default", "x"))
    aus = LLMService(LLMConfig(provider="fake"), LLMConfig(provider="fake", aktiv=False))
    assert run(aus.testen("fallback", "x"))["llm"] == "fallback"           # abgeschaltet, aber eingerichtet
    with pytest.raises(LLMError, match="noch nicht eingerichtet"):
        run(LLMService(LLMConfig(provider="fake")).testen("fallback", "x"))


def test_neue_konfiguration_behaelt_den_verbrauch():
    alt, neu = mit_kontingent(FakeServer(), FakeServer()), mit_kontingent(FakeServer(), FakeServer())
    alt.limiter.record(700), alt.fallback_limiter.record(300)
    neu.uebernehmen(alt)
    assert neu.verbrauch_gesamt()["hour"]["tokens"] == 1000 and alt.abgeloest


# --------------------------------------------------------------------------- Denktext
@pytest.mark.parametrize("roh,rein", [
    ("Der Nutzer will …\n</think>\n\nHallo!", "Hallo!"), ("<think>grübel</think>Hallo!", "Hallo!"), ("Hallo!", "Hallo!"),
    ("text.split('<think>')[1].split('</think>')", "text.split('<think>')[1].split('</think>')")])
def test_denktext_kommt_nie_in_die_antwort(roh, rein):
    assert llm_mod.ohne_denktext(roh) == rein
    if "split" not in roh:
        assert run(service(FakeServer((200, sse(text_chunk(roh, "stop"))))).chat(FRAGE))["content"] == rein


def test_ohne_modellliste_steht_die_ursache_in_der_meldung(monkeypatch):
    """Live: Das Fallback war vom Netzfilter gesperrt, gemeldet wurde nur „keine Modellliste verfügbar“."""
    async def hinweis(url):
        return " – der Netzfilter des Containers sperrt fallback.test"
    monkeypatch.setattr(llm_mod.netz, "filter_hinweis", hinweis)
    monkeypatch.setattr(llm_mod, "RETRY_BASE_DELAY", 0.0)
    fallback = FakeServer(*ok("F"), down=True, models=["fb"])
    svc = mit_kontingent(FakeServer(), fallback)
    svc.fallback.cfg.model = svc.fallback.model = ""
    with pytest.raises(LLMError, match="Netzfilter") as e:
        run(svc.testen("fallback", "x"))
    assert e.value.unreachable
    fallback.down = False                                                  # behoben: der nächste Test sieht es sofort
    assert run(svc.testen("fallback", "x"))["content"] == "F"


# --------------------------------------------------------------------------- Modell auf dem Server gewechselt (0.12.5)
WEG = json.dumps({"error": {"message": '"alt" is not loaded.', "type": "not_found"}})


@pytest.mark.parametrize("fehler", [(404, WEG), (200, "data: " + json.dumps({"error": {"message": '"alt" is not loaded.'}}) + "\n\n")])
def test_modellwechsel_auf_dem_server(fehler):
    """Live: Nach dem Wechsel scheiterten alle Aufrufe, bis die Modellliste nach fünf Minuten veraltet war."""
    server = FakeServer(*ok("a"), fehler, *ok("b"), models=["alt"])
    svc = service(server, model="")
    assert run(svc.chat(FRAGE))["model"] == "alt"
    server.models = ["neu"]
    r = run(svc.chat(FRAGE))
    assert (r["content"], r["model"]) == ("b", "neu") and [q["model"] for q in server.requests] == ["alt", "alt", "neu"]


def test_modell_weg_und_kein_anderes_nennt_den_fehler():
    server = FakeServer((404, WEG), models=["alt"])
    with pytest.raises(LLMError, match="is not loaded"):
        run(service(server, model="").chat(FRAGE))
    assert len(server.requests) == 1                                       # dasselbe Modell nicht noch einmal


def test_verbindungstest_hat_eine_frist(monkeypatch):
    svc = service(FakeServer(models=["m"]))

    async def langsam(*a, **k):
        await asyncio.sleep(30)
    monkeypatch.setattr(svc.default, "_chat_openai", langsam)
    monkeypatch.setattr(llm_mod, "TEST_MAX_S", 0.05)
    with pytest.raises(LLMError, match=r"erreichbar \(Modell m\), hat aber nach .* nicht geantwortet"):
        run(svc.testen("default", "x"))
    assert svc.nutzung.anzahl == 0
