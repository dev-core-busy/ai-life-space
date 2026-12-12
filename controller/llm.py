"""Das eine LLM des Systems. Skripte wählen kein Modell – das legt allein die Konfiguration fest.

Funktionsumfang wie ein LLM-Profil in jarvis:

* Anbieter ``openai_compatible`` (OpenAI, Ollama, vLLM, LiteLLM …), ``openrouter``,
  ``google`` (Gemini über dessen OpenAI-kompatiblen Endpunkt), ``anthropic``
  (offizielles SDK) und ``fake`` (Echo-Modell für Tests).
* ``reasoning_effort`` (off/low/medium/high/max), ``temperature`` ("auto" = nicht senden),
  ``prompt_tool_calling`` (Tools per Prompt für Modelle ohne Tool-API),
  ``max_tokens``, ``timeout``.
* Zertifikatsanker (``cert_file``): akzeptiert wird nur das hinterlegte Zertifikat.
* Wiederholung mit Backoff bei 429/502/503 und Verbindungsfehlern; lehnt der Server
  einen Zusatzparameter (Denktiefe, temperature) ab, wird einmal ohne ihn wiederholt.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
import time
from collections import deque
from typing import Awaitable, Callable

import httpx

from .config import TEMPERATURE_AUTO, LLMConfig, LLMLimits

log = logging.getLogger(__name__)

OnDelta = Callable[[str], Awaitable[None]] | None

# Abbildung der Denktiefe je Anbieter (wie jarvis).
_OPENAI_EFFORT = {"off": "minimal", "low": "low", "medium": "medium", "high": "high", "max": "high"}
_ANTHROPIC_EFFORT = {"off": "low", "low": "low", "medium": "medium", "high": "high", "max": "max"}

_UNSUPPORTED_PARAM_MARKERS = (
    "thinking", "reasoning", "output_config", "effort", "budget_tokens",
    "temperature", "top_p", "unexpected keyword", "unknown field",
    "unrecognized", "not supported", "unsupported parameter",
    "extra inputs are not permitted", "additional properties",
)
_RETRY_STATUS = (429, 502, 503)
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class RateLimitExceeded(LLMError):
    pass


def is_unsupported_param_error(text: str) -> bool:
    t = str(text).lower()
    if not ("400" in t or "invalid" in t or "bad request" in t):
        return False
    return any(m in t for m in _UNSUPPORTED_PARAM_MARKERS)


# --------------------------------------------------------------------------- Limits
class RateLimiter:
    WINDOWS = {"minute": 60, "hour": 3600, "day": 86400}

    def __init__(self, limits: LLMLimits):
        self.limits = limits
        self._events: deque[tuple[float, int]] = deque()  # (Zeit, Tokens)

    def _prune(self, now: float):
        while self._events and now - self._events[0][0] > 86400:
            self._events.popleft()

    def usage(self, now: float | None = None) -> dict:
        now = now or time.time()
        self._prune(now)
        out = {}
        for name, secs in self.WINDOWS.items():
            recent = [t for ts, t in self._events if now - ts <= secs]
            out[name] = {"requests": len(recent), "tokens": sum(recent)}
        return out

    def check(self):
        usage = self.usage()
        for name in self.WINDOWS:
            req_limit = getattr(self.limits, f"requests_per_{name}")
            tok_limit = getattr(self.limits, f"tokens_per_{name}")
            if req_limit and usage[name]["requests"] >= req_limit:
                raise RateLimitExceeded(f"Request-Limit pro {name} erreicht ({req_limit})")
            if tok_limit and usage[name]["tokens"] >= tok_limit:
                raise RateLimitExceeded(f"Token-Limit pro {name} erreicht ({tok_limit})")

    def record(self, tokens: int):
        self._events.append((time.time(), tokens))


# --------------------------------------------------------------------------- Validierung
def validate_messages(messages) -> list[dict]:
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages muss eine nicht-leere Liste sein")
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant", "tool"):
            raise ValueError(f"Ungültige Nachricht: {m!r}")
    return messages


def validate_tools(tools) -> list[dict]:
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise ValueError("tools muss eine Liste sein")
    for t in tools:
        if not isinstance(t, dict) or not t.get("name"):
            raise ValueError(f"Ungültiges Tool: {t!r}")
    return tools


def _text(content) -> str:
    if content is None:
        return ""
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def chat_completions_url(api_url: str) -> str:
    url = api_url.rstrip("/")
    return url if url.endswith("/chat/completions") else url + "/chat/completions"


def tls_context(cert_file: str, check_hostname: bool = True) -> ssl.SSLContext:
    """TLS-Kontext mit GENAU diesem Zertifikat als Anker (wie jarvis llm_tls)."""
    with open(cert_file) as fh:
        ctx = ssl.create_default_context(cadata=fh.read())
    if not check_hostname:
        ctx.check_hostname = False
    return ctx


# --------------------------------------------------------------------------- Anthropic
def to_anthropic(messages: list[dict], tools: list[dict], system_prompt: str):
    system_parts = [system_prompt] if system_prompt else []
    out: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            system_parts.append(_text(m.get("content")))
            continue
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                     "content": _text(m.get("content"))}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and all(b.get("type") == "tool_result" for b in out[-1]["content"]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if role == "assistant" and m.get("tool_calls"):
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": _text(m["content"])})
            for tc in m["tool_calls"]:
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"],
                               "input": tc.get("arguments") or {}})
            out.append({"role": "assistant", "content": blocks})
            continue
        out.append({"role": role, "content": m.get("content") if isinstance(m.get("content"), list)
                    else _text(m.get("content"))})
    atools = [{"name": t["name"], "description": t.get("description", ""),
               "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
              for t in tools]
    return "\n\n".join(p for p in system_parts if p), out, atools


def from_anthropic(msg) -> dict:
    text, calls = [], []
    for block in msg.content:
        btype = getattr(block, "type", None)
        if btype == "text":
            text.append(block.text)
        elif btype == "tool_use":
            calls.append({"id": block.id, "name": block.name, "arguments": block.input or {}})
    usage = getattr(msg, "usage", None)
    return {
        "content": "".join(text),
        "tool_calls": calls,
        "stop_reason": msg.stop_reason,
        "usage": {"input_tokens": getattr(usage, "input_tokens", 0) or 0,
                  "output_tokens": getattr(usage, "output_tokens", 0) or 0},
    }


# --------------------------------------------------------------------------- OpenAI-kompatibel
def to_openai(messages: list[dict], tools: list[dict], system_prompt: str):
    out = [{"role": "system", "content": system_prompt}] if system_prompt else []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant", "content": m.get("content") or None,
                "tool_calls": [{"id": tc["id"], "type": "function",
                                "function": {"name": tc["name"],
                                             "arguments": json.dumps(tc.get("arguments") or {})}}
                               for tc in m["tool_calls"]],
            })
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""),
                        "content": _text(m.get("content"))})
        else:
            out.append({"role": m["role"], "content": m.get("content")})
    otools = [{"type": "function", "function": {
        "name": t["name"], "description": t.get("description", ""),
        "parameters": t.get("parameters") or {"type": "object", "properties": {}}}} for t in tools]
    return out, otools


def _parse_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        val = json.loads(raw) if raw else {}
    except ValueError:
        return {"input": raw}
    return val if isinstance(val, dict) else {"input": val}


# --------------------------------------------------------------------------- Prompt-Tool-Calling
_TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)
_TOOL_MARKUP_RE = re.compile(r"</?tool_call>")


def tools_prompt(tools: list[dict]) -> str:
    if not tools:
        return ""
    lines = [
        "\n\n## Tool-Nutzung",
        "Du hast Zugriff auf folgende Tools. Um ein Tool aufzurufen, antworte AUSSCHLIESSLICH "
        "mit einem oder mehreren <tool_call>-Blöcken – kein anderer Text davor oder danach:",
        "",
        "<tool_call>",
        '{"name": "TOOL_NAME", "arguments": {"param": "wert"}}',
        "</tool_call>",
        "",
        "Wenn du kein Tool benötigst, antworte normal – in der Sprache des Benutzers.",
        "",
        "### Verfügbare Tools:",
    ]
    for t in tools:
        schema = t.get("parameters") or {}
        props, req = schema.get("properties", {}), set(schema.get("required", []))
        params = ", ".join(f"{k}{'*' if k in req else ''} ({v.get('type', 'any')}): {v.get('description', '')}"
                           for k, v in props.items())
        lines.append(f"\n**{t['name']}**: {t.get('description', '')}\n  Parameter: {params or 'keine'}")
    return "\n".join(lines)


def to_prompt_mode(messages: list[dict], tools: list[dict], system_prompt: str) -> list[dict]:
    """Tool-Aufrufe und -Ergebnisse als Klartext; Tools stehen im System-Prompt."""
    system = (system_prompt or "") + tools_prompt(tools)
    out = [{"role": "system", "content": system}] if system else []
    names: dict[str, str] = {}
    for m in messages:
        role = m["role"]
        if role == "assistant" and m.get("tool_calls"):
            parts = [_text(m.get("content"))] if m.get("content") else []
            for tc in m["tool_calls"]:
                names[tc["id"]] = tc["name"]
                parts.append("<tool_call>\n" + json.dumps(
                    {"name": tc["name"], "arguments": tc.get("arguments") or {}}, ensure_ascii=False)
                    + "\n</tool_call>")
            out.append({"role": "assistant", "content": "\n".join(parts)})
        elif role == "tool":
            name = names.get(m.get("tool_call_id", ""), "?")
            out.append({"role": "user", "content": f"Tool-Ergebnis für '{name}':\n{_text(m.get('content'))}"})
        else:
            out.append({"role": role, "content": _text(m.get("content"))})
    return out


def parse_prompt_tool_calls(text: str) -> tuple[str, list[dict]]:
    """``(text_ohne_tool_calls, [tool_call, …])``. Ohne Tool-Syntax bleibt der Text unangetastet."""
    if not text or "<tool_call>" not in text:
        return text, []
    calls, rest = [], text
    for m in _TOOL_CALL_RE.finditer(text):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        name = d.get("name") or d.get("function") or d.get("tool")
        if not name:
            continue
        args = d.get("arguments", d.get("args", d.get("parameters", {})))
        calls.append({"id": f"call_{len(calls) + 1}", "name": name, "arguments": _parse_args(args)})
        rest = rest.replace(m.group(0), "")
    rest = _TOOL_MARKUP_RE.sub("", rest)
    return re.sub(r"\n{3,}", "\n\n", rest).strip(), calls


# --------------------------------------------------------------------------- Service
class LLMService:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.limiter = RateLimiter(cfg.limits)
        self._anthropic = None
        self._http: httpx.AsyncClient | None = None

    def status(self) -> dict:
        c = self.cfg
        return {"provider": c.provider, "model": c.model, "api_url": c.api_url,
                "api_key_set": bool(c.api_key), "reasoning_effort": c.reasoning_effort,
                "temperature": c.temperature, "prompt_tool_calling": c.prompt_tool_calling,
                "max_tokens": c.max_tokens, "timeout": c.timeout, "cert_pinned": bool(c.cert_file),
                "usage": self.limiter.usage()}

    def _verify(self):
        if self.cfg.cert_file:
            return tls_context(self.cfg.cert_file, self.cfg.cert_check_hostname)
        return True

    async def chat(self, messages, tools=None, max_tokens=None, on_delta: OnDelta = None) -> dict:
        messages = validate_messages(messages)
        tools = validate_tools(tools)
        max_tokens = int(max_tokens or self.cfg.max_tokens)
        self.limiter.check()
        provider = self.cfg.provider
        if provider == "fake":
            result = await self._chat_fake(messages, on_delta)
        else:
            call = self._chat_anthropic if provider == "anthropic" else self._chat_openai
            result = await self._with_retry(lambda st: call(messages, tools, max_tokens, on_delta, st))
        u = result["usage"]
        self.limiter.record(u["input_tokens"] + u["output_tokens"])
        return result

    async def _with_retry(self, fn):
        """Backoff bei 429/502/503/Verbindungsfehlern – aber nie, wenn schon Text gestreamt wurde."""
        state = {"streamed": False}
        for attempt in range(MAX_RETRIES + 1):
            try:
                return await fn(state)
            except LLMError as exc:
                if not exc.retryable or state["streamed"] or attempt >= MAX_RETRIES:
                    raise
                delay = RETRY_BASE_DELAY * (2 ** attempt)
                log.warning("LLM: Wiederholung %d/%d in %.0fs (%s)", attempt + 1, MAX_RETRIES, delay, exc)
                await asyncio.sleep(delay)
        raise LLMError("Wiederholungs-Limit erreicht")

    async def close(self):
        if self._http:
            await self._http.aclose()
        if self._anthropic:
            await self._anthropic.close()

    # -- Anthropic ----------------------------------------------------------
    async def _chat_anthropic(self, messages, tools, max_tokens, on_delta, state):
        import anthropic

        if self._anthropic is None:
            kwargs = {"timeout": self.cfg.timeout, "max_retries": 0}
            if self.cfg.api_key:
                kwargs["api_key"] = self.cfg.api_key
            if self.cfg.api_url:
                kwargs["base_url"] = self.cfg.api_url
            if self.cfg.cert_file:
                kwargs["http_client"] = anthropic.DefaultAsyncHttpxClient(verify=self._verify())
            self._anthropic = anthropic.AsyncAnthropic(**kwargs)
        system, amsgs, atools = to_anthropic(messages, tools, self.cfg.system_prompt)
        req = {"model": self.cfg.model, "max_tokens": max_tokens, "messages": amsgs}
        if system:
            req["system"] = system
        if atools:
            req["tools"] = atools
        extras = {}
        if self.cfg.reasoning_effort:
            extras["output_config"] = {"effort": _ANTHROPIC_EFFORT[self.cfg.reasoning_effort]}
        if self.cfg.temperature != TEMPERATURE_AUTO:
            extras["temperature"] = self.cfg.temperature

        async def run(extra: dict):
            body = {"extra_body": extra} if extra else {}
            # Immer streamen: vermeidet HTTP-Timeouts bei langen Antworten.
            if self.cfg.anthropic_fallbacks:
                cm = self._anthropic.beta.messages.stream(
                    **req, **body, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            else:
                cm = self._anthropic.messages.stream(**req, **body)
            async with cm as stream:
                async for text in stream.text_stream:
                    if on_delta:
                        state["streamed"] = True
                        await on_delta(text)
                return await stream.get_final_message()

        try:
            try:
                final = await run(extras)
            except anthropic.BadRequestError as exc:
                if extras and not state["streamed"] and is_unsupported_param_error(f"400 {exc.message}"):
                    log.info("LLM: Zusatzparameter abgelehnt, Wiederholung ohne (%s)", exc.message)
                    final = await run({})
                else:
                    raise
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic-Fehler {exc.status_code}: {exc.message}", exc.status_code,
                           exc.status_code in _RETRY_STATUS) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic nicht erreichbar: {exc}", retryable=True) from exc
        return from_anthropic(final)

    # -- OpenAI-kompatibel (auch OpenRouter, Gemini) ------------------------
    def _apply_reasoning(self, body: dict):
        effort = self.cfg.reasoning_effort
        if not effort:
            return
        if self.cfg.provider == "openrouter":
            body["reasoning"] = {"enabled": False} if effort == "off" else {"effort": _OPENAI_EFFORT[effort]}
        else:
            body["reasoning_effort"] = _OPENAI_EFFORT[effort]

    async def _chat_openai(self, messages, tools, max_tokens, on_delta, state):
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self.cfg.timeout, verify=self._verify())
        prompt_mode = self.cfg.prompt_tool_calling
        if prompt_mode:
            omsgs, otools = to_prompt_mode(messages, tools, self.cfg.system_prompt), []
        else:
            omsgs, otools = to_openai(messages, tools, self.cfg.system_prompt)
        body = {"model": self.cfg.model, "messages": omsgs, "max_tokens": max_tokens,
                "stream": True, "stream_options": {"include_usage": True}}
        if self.cfg.temperature != TEMPERATURE_AUTO:
            body["temperature"] = self.cfg.temperature
        self._apply_reasoning(body)
        if otools:
            body["tools"] = otools
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        if self.cfg.provider == "openrouter":
            headers["X-Title"] = "ai-life-space"
        url = chat_completions_url(self.cfg.api_url)
        # Im Prompt-Modus erst am Ende ausliefern: der Rohtext enthält ggf. Tool-Markup.
        forward = None if prompt_mode else on_delta

        try:
            result = await self._openai_stream(url, headers, body, forward, state)
        except LLMError as exc:
            optional = [k for k in ("reasoning_effort", "reasoning", "temperature") if k in body]
            if exc.status == 400 and optional and not state["streamed"] and is_unsupported_param_error(str(exc)):
                log.info("LLM: Zusatzparameter %s abgelehnt, Wiederholung ohne", optional)
                for k in optional:
                    body.pop(k)
                result = await self._openai_stream(url, headers, body, forward, state)
            else:
                raise
        if prompt_mode:
            text, calls = parse_prompt_tool_calls(result["content"])
            result["content"], result["tool_calls"] = text, calls
            if calls:
                result["stop_reason"] = "tool_calls"
            if on_delta and text:
                state["streamed"] = True
                await on_delta(text)
        return result

    async def _openai_stream(self, url, headers, body, on_delta, state) -> dict:
        content, calls, stop, usage = [], {}, None, {}
        try:
            async with self._http.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code >= 400:
                    raw = (await resp.aread()).decode(errors="replace")
                    raise LLMError(f"LLM-Fehler {resp.status_code}: {raw[:2000]}", resp.status_code,
                                   resp.status_code in _RETRY_STATUS)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            content.append(delta["content"])
                            if on_delta:
                                state["streamed"] = True
                                await on_delta(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] = fn.get("name") or slot["name"]
                            slot["args"] += fn.get("arguments") or ""
                        stop = choice.get("finish_reason") or stop
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as exc:
            raise LLMError(f"LLM nicht erreichbar: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM-Verbindungsfehler: {type(exc).__name__}: {exc}") from exc
        return {
            "content": "".join(content),
            "tool_calls": [{"id": c["id"] or f"call_{i + 1}", "name": c["name"],
                            "arguments": _parse_args(c["args"])}
                           for i, (_, c) in enumerate(sorted(calls.items()))],
            "stop_reason": stop,
            "usage": {"input_tokens": usage.get("prompt_tokens", 0) or 0,
                      "output_tokens": usage.get("completion_tokens", 0) or 0},
        }

    # -- Fake ---------------------------------------------------------------
    async def _chat_fake(self, messages, on_delta):
        last = next((m for m in reversed(messages) if m["role"] == "user"), {"content": ""})
        reply = f"Echo: {_text(last.get('content'))}"
        if on_delta:
            for i, word in enumerate(reply.split(" ")):
                await on_delta(word if i == 0 else " " + word)
        return {"content": reply, "tool_calls": [], "stop_reason": "end_turn",
                "usage": {"input_tokens": sum(len(_text(m.get("content")).split()) for m in messages),
                          "output_tokens": len(reply.split())}}
