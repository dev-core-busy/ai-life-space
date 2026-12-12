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
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request: httpx.Request):
        self.requests.append(json.loads(request.content))
        status, body = self.responses.pop(0)
        return httpx.Response(status, text=body, headers={"content-type": "text/event-stream"})


def service(server, **cfg):
    svc = LLMService(LLMConfig(provider=cfg.pop("provider", "openai_compatible"),
                               api_url="http://llm.test/v1", model="m", **cfg))
    svc._http = httpx.AsyncClient(transport=httpx.MockTransport(server))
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
