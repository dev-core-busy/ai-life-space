import asyncio

import pytest

from controller.config import LLMConfig, LLMLimits
from controller.llm import LLMService, RateLimiter, RateLimitExceeded, to_anthropic, to_openai

CONVERSATION = [
    {"role": "system", "content": "Sei knapp."},
    {"role": "user", "content": "Wetter?"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "t1", "name": "wetter", "arguments": {"ort": "Berlin"}},
        {"id": "t2", "name": "wetter", "arguments": {"ort": "Köln"}}]},
    {"role": "tool", "tool_call_id": "t1", "content": "12 Grad"},
    {"role": "tool", "tool_call_id": "t2", "content": "14 Grad"},
]
TOOLS = [{"name": "wetter", "description": "Wetter abfragen",
          "parameters": {"type": "object", "properties": {"ort": {"type": "string"}}}}]


def test_to_anthropic():
    system, msgs, tools = to_anthropic(CONVERSATION, TOOLS, "Basis")
    assert system == "Basis\n\nSei knapp."
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["type"] for b in msgs[1]["content"]] == ["tool_use", "tool_use"]
    # Beide Tool-Ergebnisse landen in einer einzigen user-Nachricht.
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["t1", "t2"]
    assert tools[0]["input_schema"]["properties"]["ort"]["type"] == "string"


def test_to_openai():
    msgs, tools = to_openai(CONVERSATION, TOOLS, "Basis")
    assert msgs[0] == {"role": "system", "content": "Basis"}
    assert msgs[3]["tool_calls"][0]["function"] == {"name": "wetter", "arguments": '{"ort": "Berlin"}'}
    assert msgs[4] == {"role": "tool", "tool_call_id": "t1", "content": "12 Grad"}
    assert tools[0]["type"] == "function"


def test_rate_limiter():
    rl = RateLimiter(LLMLimits(requests_per_minute=2, tokens_per_day=100))
    rl.check(); rl.record(10)
    rl.check(); rl.record(10)
    with pytest.raises(RateLimitExceeded):
        rl.check()
    rl2 = RateLimiter(LLMLimits(tokens_per_day=100))
    rl2.record(100)
    with pytest.raises(RateLimitExceeded):
        rl2.check()


def test_rate_limiter_reserve_fuer_gespraeche():
    rl = RateLimiter(LLMLimits(tokens_per_hour=1000))
    rl.record(850)
    with pytest.raises(RateLimitExceeded, match="reserviert"):
        rl.check()
    rl.check(vorrang=True)
    rl.reservieren(vorrang=True)[1] = 200
    with pytest.raises(RateLimitExceeded):
        rl.check(vorrang=True)


def test_fake_stream_matches_content():
    svc = LLMService(LLMConfig(provider="fake"))
    parts = []

    async def on_delta(t):
        parts.append(t)

    result = asyncio.run(svc.chat([{"role": "user", "content": "eins zwei drei"}], on_delta=on_delta))
    assert "".join(parts) == result["content"] == "Echo: eins zwei drei"


def test_invalid_messages():
    svc = LLMService(LLMConfig(provider="fake"))
    with pytest.raises(ValueError):
        asyncio.run(svc.chat([{"role": "hacker", "content": "x"}]))
