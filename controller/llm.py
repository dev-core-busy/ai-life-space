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
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx

from . import netz
from .config import TEMPERATURE_AUTO, LLMConfig, LLMLimits
from .nutzung import Nutzung

# Dieser Aufruf ist ein Urteil, keine Formulierung: Temperatur 0 statt der eingestellten (gilt je Aufruf, nicht für das Modell)
GENAU: ContextVar[bool] = ContextVar("llm_genau", default=False)

log = logging.getLogger(__name__)

OnDelta = Callable[[str], Awaitable[None]] | None

# Abbildung der Denktiefe je Anbieter (wie jarvis).
_OPENAI_EFFORT = {"off": "minimal", "low": "low", "medium": "medium", "high": "high", "max": "high"}
_ANTHROPIC_EFFORT = {"off": "low", "low": "low", "medium": "medium", "high": "high", "max": "max"}

_UNSUPPORTED_PARAM_MARKERS = (
    "thinking", "reasoning", "output_config", "effort", "budget_tokens",
    "temperature", "top_p", "unexpected keyword", "unknown field",
    "unrecognized", "not supported", "unsupported parameter",
    "extra inputs are not permitted", "additional properties", "chat_template", "unknown parameter",
)
_RETRY_STATUS = (429, 502, 503)
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0




class LLMError(Exception):
    """``retryable``: gleicher Server, später nochmal versuchen. ``unreachable``: Server nicht
    erreichbar bzw. gestört – dann springt das Fallback-LLM ein."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 unreachable: bool | None = None):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.unreachable = retryable if unreachable is None else unreachable


class RateLimitExceeded(LLMError):
    """Kontingent erschöpft. ``frei_in_s``: So lange dauert es noch (geschätzt), ``fenster``: welches Zeitfenster."""

    def __init__(self, message: str, frei_in_s: float | None = None, fenster: str = ""):
        super().__init__(message)
        self.frei_in_s, self.fenster = frei_in_s, fenster


class LLMAusgefallen(LLMError):
    """Das für diesen Aufruf vorgesehene LLM antwortete nicht: beim anderen anstellen (``LLMService.chat``)."""

    def __init__(self, rolle: str, grund: LLMError):
        super().__init__(str(grund), grund.status, grund.retryable, grund.unreachable)
        self.rolle, self.grund = rolle, grund


class LLMAbgeloest(LLMError):
    """Die Konfiguration wurde geändert, während dieser Aufruf in der Schlange stand: beim neuen Dienst noch einmal anstellen."""


def is_unsupported_param_error(text: str) -> bool:
    t = str(text).lower()
    if not ("400" in t or "invalid" in t or "bad request" in t):
        return False
    return any(m in t for m in _UNSUPPORTED_PARAM_MARKERS)


# --------------------------------------------------------------------------- Limits
# Hintergrundarbeit darf die Limits nur bis zu diesem Anteil ausschöpfen; der Rest bleibt für Aufrufe mit Vorrang
# (ein Mensch wartet auf eine Antwort). Live: 786 Abbrüche „Token-Limit pro hour erreicht“ in drei Tagen, viele davon
# als Antwort an den Menschen („Ich kann gerade nicht denken“), weil Gedankenstrom & Co. das Stundenbudget aufbrauchten.
HINTERGRUND_ANTEIL = 0.8

# Wartet ein Mensch auf eine Antwort (``sofort``), tritt Hintergrundarbeit zurück. Live auf einem Server, der nur einen
# Aufruf zur Zeit rechnet: 9 Tokens Antwort brauchten 45 s, weil Gedankenstrom und Skripte davor in der Schlange standen.
ENGPASS_NACH_S = 1.5          # so lange ohne erstes Wort: Der Server ist mit Hintergrundarbeit belegt → sie anhalten
ENGPASS_MERKEN_S = 3600.0     # … und in dieser Zeit beim nächsten Mal gleich anhalten
VORTRITT_NACHLAUF_S = 8.0     # bei einem Engpass danach noch frei halten: Die nächste Frage kommt meist gleich
VORTRITT_MAX_S = 120.0        # so lange wartet Hintergrundarbeit höchstens
VERDRAENGEN_MAX = 3           # so oft wird derselbe Aufruf höchstens angehalten – danach läuft er durch


# Ist das Kontingent erschöpft, WARTET Hintergrundarbeit in einer Schlange, statt mit einem Fehler abzubrechen. Live brachen in
# zwei Tagen 4761 Aufrufe ab; mit ihnen gingen halbfertige Ziele, Lernaufträge und Vorhaben verloren, und wer am schnellsten
# wiederholte, bekam das nächste freie Kontingent (nicht, wer das Wichtigste vorhatte).
WARTEN_S = 1800.0             # so lange wartet ein Skript höchstens in der Schlange
SCHLANGE_TAKT_S = 2.0
RANG_STANDARD = 4.0           # 0 (unwichtig) … 10 (zuerst) – den Rang bestimmt der Controller (prioritaeten.py)
ALTERUNG_S = 120.0            # je so lange gewartet: ein Rang höher – auch Unwichtiges kommt irgendwann dran
ANTEIL_ABZUG = 4.0            # wer die letzte Stunde allein verbraucht hat, rutscht so viele Ränge ab
AUSGABE_SCHAETZUNG = 1500     # Tokens je Antwort, solange nichts gemessen ist
BILD_TOKENS = 1000
KEINE_BILDER = "Das Sprachmodell versteht derzeit keine Bilder"
BILDER_SPERRE_S = 6 * 3600.0  # so lange wird ein LLM, das keine Bilder annimmt, nicht wieder mit einem gefragt
_KEINE_BILDER = re.compile(r"at most 0 image|not a multimodal|does not support (?:image|vision)|image input is not supported"
                           r"|no endpoints found that support image", re.I)


# Damit das Stundenkontingent nicht in 20 Minuten verbraucht ist und danach alles stillsteht (live 25.12.: 620 000 Tokens in
# 20 min, dann eine halbe Stunde Pause – auch für den Auftrag des Menschen), bekommt Hintergrundarbeit es in Scheiben.
SCHEIBE_S = 600.0
MENSCH_RANG = 7.5             # ab diesem Rang ist es ein Auftrag des Menschen: keine Scheiben …
MENSCH_ANTEIL = 0.92          # … und ein größerer Anteil des Kontingents


def ohne_denktext(text: str) -> str:
    """Manche Server liefern das stille Nachdenken im Text mit, oft ohne das öffnende ``<think>``. Steht ``</think>`` mitten in
    einem Text, der ``<think>`` davor selbst enthält (Programmcode), bleibt er unverändert."""
    vorn, trenner, rest = text.partition("</think>")
    return rest.lstrip() if trenner and ("<think>" not in vorn or vorn.lstrip().startswith("<think>")) else text


def hat_bilder(messages) -> bool:
    return any(isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") == "image" for p in m["content"])
               for m in messages if isinstance(m, dict))


def tokens_schaetzen(messages) -> int:
    """Grobe Schätzung der Eingabe (rund vier Zeichen je Token) – für die Reservierung vor dem Aufruf."""
    zeichen = sum(len(parts_to_text(m.get("content"))) + len(str(m.get("tool_calls") or "")) for m in messages)
    bilder = sum(sum(1 for p in m["content"] if isinstance(p, dict) and p.get("type") == "image")
                 for m in messages if isinstance(m.get("content"), list))
    return zeichen // 4 + bilder * BILD_TOKENS


class RateLimiter:
    WINDOWS = {"minute": 60, "hour": 3600, "day": 86400}

    def __init__(self, limits: LLMLimits):
        self.limits = limits
        self._events: deque[list] = deque()  # [Zeit, Tokens, wer] – Liste, damit Reservierungen nachgetragen werden

    def _prune(self, now: float):
        while self._events and now - self._events[0][0] > 86400:
            self._events.popleft()

    def usage(self, now: float | None = None) -> dict:
        now = now or time.time()
        self._prune(now)
        out = {}
        for name, secs in self.WINDOWS.items():
            recent = [e[1] for e in self._events if now - e[0] <= secs]
            out[name] = {"requests": len(recent), "tokens": sum(recent)}
        return out

    def grenzen(self) -> dict:
        """Eingestellte Grenzen je Zeitfenster (0 = keine) – für die Balken der LLM-Kachel."""
        return {name: {"requests": getattr(self.limits, f"requests_per_{name}") or 0,
                       "tokens": getattr(self.limits, f"tokens_per_{name}") or 0} for name in self.WINDOWS}

    def check(self, vorrang: bool = False, anteil: float | None = None):
        """Ohne ``vorrang`` gilt nur ``anteil`` (Standard ``HINTERGRUND_ANTEIL``) der Limits – der Rest ist für den Menschen
        reserviert."""
        usage = self.usage()
        anteil = 1.0 if vorrang else HINTERGRUND_ANTEIL if anteil is None else anteil
        zusatz = "" if vorrang else f" – Rest für Gespräche reserviert (Hintergrund bis {round(anteil * 100)} %)"
        for name in self.WINDOWS:
            req_limit = getattr(self.limits, f"requests_per_{name}")
            tok_limit = getattr(self.limits, f"tokens_per_{name}")
            if req_limit and usage[name]["requests"] >= req_limit * anteil:
                raise RateLimitExceeded(f"Request-Limit pro {name} erreicht ({req_limit}){zusatz}")
            if tok_limit and usage[name]["tokens"] >= tok_limit * anteil:
                raise RateLimitExceeded(f"Token-Limit pro {name} erreicht ({tok_limit}){zusatz}")

    def anteile(self, secs: float = 3600.0) -> dict[str, float]:
        """Wer hat wie viel des Verbrauchs der letzten Stunde (0–1)?"""
        now, je = time.time(), {}
        for e in self._events:
            if now - e[0] <= secs and len(e) > 2 and e[2]:
                je[e[2]] = je.get(e[2], 0) + e[1]
        gesamt = sum(e[1] for e in self._events if now - e[0] <= secs)
        return {w: t / gesamt for w, t in je.items()} if gesamt else {}

    def scheibe_voll(self, now: float | None = None) -> bool:
        """Hat Hintergrundarbeit in den letzten ``SCHEIBE_S`` schon ihren Teil des Stundenkontingents verbraucht?"""
        if not (grenze := self.limits.tokens_per_hour):
            return False
        now = now or time.time()
        return sum(e[1] for e in self._events if now - e[0] <= SCHEIBE_S) >= grenze * HINTERGRUND_ANTEIL * SCHEIBE_S / 3600

    def record(self, tokens: int):
        self._events.append([time.time(), tokens])

    def sperre(self, anteil: float = HINTERGRUND_ANTEIL, now: float | None = None) -> dict | None:
        """Ist das Kontingent für Hintergrundarbeit erschöpft? Für die Anzeige: welches Limit, ob auch Gespräche
        betroffen sind (volles Limit) und wann genug alte Aufrufe aus dem Zeitfenster gefallen sind."""
        now = now or time.time()
        self._prune(now)
        treffer = None
        for name, secs in self.WINDOWS.items():
            im_fenster = [e for e in self._events if now - e[0] <= secs]
            for art, grenze, wert in (("requests", getattr(self.limits, f"requests_per_{name}"), lambda e: 1),
                                      ("tokens", getattr(self.limits, f"tokens_per_{name}"), lambda e: e[1])):
                if not grenze:
                    continue
                gesamt = summe = sum(wert(e) for e in im_fenster)
                if gesamt < grenze * anteil:
                    continue
                frei = now                 # die ältesten fallen zuerst heraus: bis die Summe unter die Grenze sinkt
                for e in im_fenster:
                    summe -= wert(e)
                    frei = e[0] + secs
                    if summe < grenze * anteil:
                        break
                eintrag = {"fenster": name, "art": art, "grenze": grenze, "anteil": anteil,
                           "frei_in_s": max(0, round(frei - now)), "auch_gespraeche": gesamt >= grenze}
                if not treffer or eintrag["frei_in_s"] > treffer["frei_in_s"]:
                    treffer = eintrag
        return treffer

    def reservieren(self, vorrang: bool = False, anteil: float | None = None, tokens: int = 0, wer: str = "", rolle: str = "") -> list:
        """Prüfen UND sofort verbuchen (``tokens`` geschätzt, nach dem Aufruf berichtigt): gleichzeitige
        Aufrufe können die Limits so nicht gemeinsam überschreiten. ``rolle``: welches LLM den Aufruf übernimmt (leer = offen)."""
        self.check(vorrang, anteil)
        eintrag = [time.time(), tokens, wer, rolle]
        self._events.append(eintrag)
        return eintrag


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


def _parts(content) -> list[dict] | None:
    """Neutrale Inhaltsteile: {"type": "text", "text"} und {"type": "image", "media_type", "data"(base64)}."""
    return content if isinstance(content, list) else None


def parts_to_openai(content):
    parts = _parts(content)
    if parts is None:
        return content
    out = []
    for p in parts:
        if p.get("type") == "image":
            out.append({"type": "image_url", "image_url": {
                "url": f"data:{p.get('media_type', 'image/jpeg')};base64,{p.get('data', '')}"}})
        else:
            out.append({"type": "text", "text": str(p.get("text", ""))})
    return out


def parts_to_anthropic(content):
    parts = _parts(content)
    if parts is None:
        return _text(content)
    out = []
    for p in parts:
        if p.get("type") == "image":
            out.append({"type": "image", "source": {"type": "base64", "media_type": p.get("media_type", "image/jpeg"),
                                                    "data": p.get("data", "")}})
        else:
            out.append({"type": "text", "text": str(p.get("text", ""))})
    return out


def parts_to_text(content) -> str:
    parts = _parts(content)
    if parts is None:
        return _text(content)
    return "\n".join(str(p.get("text", "")) if p.get("type") != "image" else "[Bild – in diesem Modus nicht übertragbar]"
                     for p in parts)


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
        out.append({"role": role, "content": parts_to_anthropic(m.get("content"))})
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
            out.append({"role": m["role"], "content": parts_to_openai(m.get("content"))})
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
            out.append({"role": role, "content": parts_to_text(m.get("content"))})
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


# --------------------------------------------------------------------------- Backend
MODELS_CACHE_SECONDS = 300
TEST_MAX_S = 90.0             # „Verbindung testen“: so lange wartet der Mensch höchstens
# Auf dem Server wurde das Modell gewechselt (live: danach scheiterte jeder Aufruf, bis die Modellliste von selbst veraltete)
_MODELL_WEG = re.compile(r"is not loaded|model[^.\n]{0,120}(?:not found|does not exist)|(?:unknown|invalid) model|no such model", re.I)


class LLMBackend:
    """Eine LLM-Konfiguration (Default oder Fallback) samt Modellerkennung."""

    def __init__(self, cfg: LLMConfig, rolle: str = "default"):
        self.cfg = cfg
        self.rolle = rolle
        self._anthropic = None
        self._http: httpx.AsyncClient | None = None
        self.model = cfg.model
        self._models: list[str] | None = None
        self._models_at = 0.0
        self.models_error = ""
        self._models_unerreichbar = False
        self.last_error = ""
        self._ohne_vorlage = False            # Server kennt chat_template_kwargs nicht (einmal abgelehnt)
        self._nur_vorlage = False             # Server kennt es, lehnt aber die Denktiefe „minimal“ daneben ab
        self._ohne_bilder: tuple[str, float] | None = None    # (Modell, bis): nimmt keine Bilder an (einmal abgelehnt)

    def status(self) -> dict:
        c = self.cfg
        return {"rolle": self.rolle, "provider": c.provider, "model": self.model,
                "model_konfiguriert": c.model, "modelle": self._models or [],
                "modelle_fehler": self.models_error, "api_url": c.api_url,
                "api_key_set": bool(c.api_key), "reasoning_effort": c.reasoning_effort,
                "temperature": c.temperature, "prompt_tool_calling": c.prompt_tool_calling,
                "max_tokens": c.max_tokens, "timeout": c.timeout, "cert_pinned": bool(c.cert_file),
                "bilder": self.sieht(), "letzter_fehler": self.last_error}

    def sieht(self) -> bool:
        """Nimmt dieses LLM Bilder an? Erst nach einer Absage steht fest, dass nicht (dann für ``BILDER_SPERRE_S``)."""
        return not (self._ohne_bilder and self._ohne_bilder[0] == self.model and time.time() < self._ohne_bilder[1])

    # -- Modelle --------------------------------------------------------------
    def _base_url(self) -> str:
        url = self.cfg.api_url.rstrip("/")
        return url[: -len("/chat/completions")] if url.endswith("/chat/completions") else url

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        if self.cfg.provider == "openrouter":
            headers["X-Title"] = "ai-life-space"
        return headers

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self.cfg.timeout, verify=self._verify())
        return self._http

    def _anthropic_client(self):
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
        return self._anthropic

    async def models(self, force: bool = False) -> list[str]:
        """Verfügbare Modelle des Anbieters (zwischengespeichert)."""
        if not force and self._models is not None and time.time() - self._models_at < MODELS_CACHE_SECONDS:
            return self._models
        try:
            if self.cfg.provider == "fake":
                found = ["fake"]
            elif self.cfg.provider == "anthropic":
                page = await self._anthropic_client().models.list()
                found = [m.id for m in page.data]
            else:
                resp = await self._client().get(self._base_url() + "/models", headers=self._headers(),
                                                timeout=min(self.cfg.timeout, 20))
                resp.raise_for_status()
                data = resp.json()
                items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
                found = []
                for m in items or []:
                    mid = m.get("id") or m.get("name") if isinstance(m, dict) else m
                    if isinstance(mid, str) and mid:
                        found.append(mid.removeprefix("models/"))
            self.models_error = ""
        except Exception as exc:  # noqa: BLE001 – ohne Modellliste gilt der konfigurierte Name
            hinweis = await netz.filter_hinweis(self.cfg.api_url) if isinstance(exc, httpx.ConnectError) else ""
            self.models_error = f"{type(exc).__name__}: {exc}"[:300] + hinweis
            self._models_unerreichbar = isinstance(exc, httpx.TransportError)
            found = []
        # eine misslungene Abfrage bald wiederholen – sonst gälte sie nach dem Beheben der Ursache noch lange
        self._models, self._models_at = found, time.time() - (MODELS_CACHE_SECONDS - FALLBACK_COOLDOWN if self.models_error else 0)
        return found

    async def resolve_model(self) -> str:
        """Bietet der Anbieter genau ein Modell an, wird es genommen – auch wenn der Name abweicht."""
        found = await self.models()
        conf = self.cfg.model
        if len(found) == 1:
            model = found[0]
        elif conf:
            model = conf
            if found and conf not in found:
                log.warning("LLM %s: Modell %r nicht in der Liste des Anbieters (%s)", self.rolle, conf,
                            ", ".join(found[:10]))
        elif found:
            model = found[0]
        else:
            raise LLMError(f"LLM {self.rolle}: kein Modell eingetragen und keine Modellliste erhältlich"
                           + (f" ({self.models_error})" if self.models_error else ""), unreachable=bool(self.models_error) and self._models_unerreichbar)
        if model != self.model:
            log.info("LLM %s: verwende Modell %r%s", self.rolle, model,
                     f" (konfiguriert: {conf!r})" if conf and conf != model else "")
        self.model = model
        return model

    def _verify(self):
        if self.cfg.cert_file:
            return tls_context(self.cfg.cert_file, self.cfg.cert_check_hostname)
        return True

    async def chat(self, messages, tools, max_tokens, on_delta: OnDelta, state: dict,
                   denken: bool | None = None) -> dict:
        max_tokens = int(max_tokens or self.cfg.max_tokens)
        provider = self.cfg.provider
        try:
            if provider == "fake":
                self.model = "fake"
                result = await self._chat_fake(messages, on_delta)
            else:
                await self.resolve_model()
                if not self.sieht() and hat_bilder(messages):
                    # Live: 900 aussichtslose Anfragen in zwei Tagen, jede mit einem ganzen Bild
                    raise LLMError(f"{KEINE_BILDER} (Modell {self.model})", 400)
                call = self._chat_anthropic if provider == "anthropic" else self._chat_openai
                async def fragen():
                    return await self._with_retry(lambda st: call(messages, tools, max_tokens, on_delta, st, denken), state)
                try:
                    result = await fragen()
                except LLMError as exc:
                    vorher = self.model
                    if state["streamed"] or not _MODELL_WEG.search(str(exc)):
                        raise
                    await self.models(force=True)
                    if not self._models or await self.resolve_model() == vorher:
                        raise
                    log.info("LLM %s: Modell %r gibt es nicht mehr – Wiederholung mit %r", self.rolle, vorher, self.model)
                    result = await fragen()
        except LLMError as exc:
            self.last_error = str(exc)[:300]
            if exc.status in (400, 404, 422) and hat_bilder(messages) and _KEINE_BILDER.search(str(exc)):
                self._ohne_bilder = (self.model, time.time() + BILDER_SPERRE_S)
                raise LLMError(f"{KEINE_BILDER} (Modell {self.model})", exc.status) from exc
            raise
        self.last_error = ""
        result["llm"] = self.rolle
        result["model"] = self.model
        return result

    async def _with_retry(self, fn, state: dict):
        """Backoff bei 429/502/503/Verbindungsfehlern – aber nie, wenn schon Text gestreamt wurde."""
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
    async def _chat_anthropic(self, messages, tools, max_tokens, on_delta, state, denken=None):
        import anthropic

        self._anthropic_client()
        system, amsgs, atools = to_anthropic(messages, tools, self.cfg.system_prompt)
        req = {"model": self.model, "max_tokens": max_tokens, "messages": amsgs}
        if system:
            req["system"] = system
        if atools:
            req["tools"] = atools
        extras = {}
        if (effort := "off" if denken is False else self.cfg.reasoning_effort):
            extras["output_config"] = {"effort": _ANTHROPIC_EFFORT[effort]}
        if (temperatur := self._temperatur()) is not None:
            extras["temperature"] = temperatur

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
                           exc.status_code in _RETRY_STATUS,
                           unreachable=exc.status_code in _RETRY_STATUS or exc.status_code >= 500) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic nicht erreichbar: {exc}", retryable=True) from exc
        return from_anthropic(final)

    # -- OpenAI-kompatibel (auch OpenRouter, Gemini) ------------------------
    def _temperatur(self) -> float | None:
        return 0.0 if GENAU.get() else None if self.cfg.temperature == TEMPERATURE_AUTO else self.cfg.temperature

    def _apply_reasoning(self, body: dict, denken: bool | None = None):
        """Denktiefe der Konfiguration; ``denken=False`` schaltet das Denken für diesen Aufruf ab.

        Server mit Qwen-Vorlage (vLLM) übergehen ``reasoning_effort`` (gemessen: „minimal“ dachte so lange wie ohne
        Angabe, 1100 statt 50 Tokens) – dort wirkt nur ``enable_thinking`` der Chat-Vorlage. Andere Server lehnen das
        Feld ab; dann geht es ohne weiter, und der Server wird nicht noch einmal damit gefragt."""
        effort = "off" if denken is False else self.cfg.reasoning_effort
        if not effort:
            return
        if effort == "off" and self.cfg.provider == "openai_compatible" and not self._ohne_vorlage:
            body["chat_template_kwargs"] = {"enable_thinking": False}
            if self._nur_vorlage:
                return
        if self.cfg.provider == "openrouter":
            body["reasoning"] = {"enabled": False} if effort == "off" else {"effort": _OPENAI_EFFORT[effort]}
        else:
            body["reasoning_effort"] = _OPENAI_EFFORT[effort]

    async def _chat_openai(self, messages, tools, max_tokens, on_delta, state, denken=None):
        self._client()
        prompt_mode = self.cfg.prompt_tool_calling
        if prompt_mode:
            omsgs, otools = to_prompt_mode(messages, tools, self.cfg.system_prompt), []
        else:
            omsgs, otools = to_openai(messages, tools, self.cfg.system_prompt)
        body = {"model": self.model, "messages": omsgs, "max_tokens": max_tokens,
                "stream": True, "stream_options": {"include_usage": True}}
        if (temperatur := self._temperatur()) is not None:
            body["temperature"] = temperatur
        self._apply_reasoning(body, denken)
        if otools:
            body["tools"] = otools
        headers = self._headers()
        url = chat_completions_url(self.cfg.api_url)
        # Im Prompt-Modus erst am Ende ausliefern: der Rohtext enthält ggf. Tool-Markup.
        forward = None if prompt_mode else on_delta

        def abgelehnt(exc: LLMError) -> bool:
            return exc.status in (400, 422) and not state["streamed"] and is_unsupported_param_error(str(exc))

        try:
            try:
                result = await self._openai_stream(url, headers, body, forward, state)
            except LLMError as exc:
                if "chat_template_kwargs" not in body or not abgelehnt(exc):
                    raise
                result = None
                if "reasoning_effort" in body and "chat_template" not in str(exc).lower():
                    # Live ab 22.12. (Qwen4): Der Server kennt den Schalter, aber nicht die Denktiefe „minimal“. Beides zu streichen
                    # hieß: Jede Antwort „ohne Nachdenken“ dachte voll nach, bis das Budget leer war.
                    try:
                        result = await self._openai_stream(url, headers, {k: v for k, v in body.items() if k != "reasoning_effort"},
                                                           forward, state)
                        self._nur_vorlage = True
                        log.info("LLM: reasoning_effort abgelehnt, das Denken schaltet hier allein chat_template_kwargs ab")
                    except LLMError as exc2:
                        if not abgelehnt(exc2):
                            raise
                if result is None:
                    log.info("LLM: chat_template_kwargs abgelehnt, Wiederholung ohne")
                    body.pop("chat_template_kwargs")
                    result = await self._openai_stream(url, headers, body, forward, state)
                    self._ohne_vorlage = True          # erst jetzt steht fest, dass es an diesem Feld lag
        except LLMError as exc:
            optional = [k for k in ("reasoning_effort", "reasoning", "temperature") if k in body]
            if optional and abgelehnt(exc):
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
                                   resp.status_code in _RETRY_STATUS,
                                   unreachable=resp.status_code in _RETRY_STATUS or resp.status_code >= 500)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError as exc:
                        raise LLMError(f"Unlesbare Antwort im Datenstrom: {data[:200]!r}") from exc
                    if not isinstance(chunk, dict):
                        continue
                    state["begonnen"] = True
                    if chunk.get("error"):        # Fehler im Datenstrom bei HTTP 200 (OpenRouter, vLLM, LiteLLM)
                        err = chunk["error"] if isinstance(chunk["error"], dict) else {"message": chunk["error"]}
                        code = err.get("code")
                        code = code if isinstance(code, int) else 0
                        raise LLMError(f"LLM-Fehler im Datenstrom: {str(err.get('message'))[:1000]}", code or None,
                                       code in _RETRY_STATUS, unreachable=code in _RETRY_STATUS or code >= 500)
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
            hinweis = await netz.filter_hinweis(self.cfg.api_url)
            raise LLMError(f"LLM nicht erreichbar: {exc}{hinweis}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM-Verbindungsfehler: {type(exc).__name__}: {exc}", unreachable=True) from exc
        return {
            "content": ohne_denktext("".join(content)),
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


# --------------------------------------------------------------------------- Service
FALLBACK_COOLDOWN = 60.0      # so lange nach einem Ausfall direkt das Fallback nehmen


@dataclass(eq=False)
class Wartend:
    """Ein Aufruf in der Schlange vor dem erschöpften Kontingent."""
    wer: str
    rang: float
    anteil: float | None
    tokens: int
    was: str = ""
    ohne: frozenset = frozenset()       # LLMs, die bei diesem Aufruf schon versagt haben
    bilder: bool = False
    seit: float = field(default_factory=time.monotonic)
    frei: asyncio.Event = field(default_factory=asyncio.Event)
    reservierung: list | None = None


class LLMService:
    """Das LLM des Systems: Default-Konfiguration, bei Nichterreichbarkeit das Fallback.

    Skripte wählen kein Modell. Mit ``bei_kontingent`` springt das Fallback auch ein, wenn das Kontingent des Default erschöpft
    ist; dann zählt jedes LLM gegen seine eigenen Limits. Sonst gelten die Limits des Default für beide."""

    def __init__(self, cfg: LLMConfig, fallback: LLMConfig | None = None):
        self.cfg = cfg
        self.limiter = RateLimiter(cfg.limits)
        self.default = LLMBackend(cfg, "default")
        self.fallback = LLMBackend(fallback, "fallback") if fallback and fallback.aktiv else None
        self.fallback_cfg = fallback
        self.ausweichen = bool(self.fallback and fallback.bei_kontingent)
        self.fallback_limiter = RateLimiter(fallback.limits) if self.ausweichen else None
        self.default_down_until = self.fallback_down_until = 0.0
        self.last_used = "default"
        self.nutzung = Nutzung()      # Aufrufe, die gerade auf das LLM warten
        self._sofort = 0              # Antworten, auf die gerade ein Mensch wartet
        self._frei_ab = 0.0           # monotonic: bis dahin beginnt keine Hintergrundarbeit
        self._frei = asyncio.Event()
        self._frei.set()
        self._engpass_bis = 0.0
        self._hintergrund: dict[asyncio.Task, dict] = {}     # laufende Hintergrundaufrufe → Zustand
        self._verdraengt: set[asyncio.Task] = set()
        self._schlange: list[Wartend] = []                   # wartet auf Kontingent
        self._verteilt_am = 0.0
        self._ausgabe: dict[str, float] = {}                 # wer → übliche Tokens je Antwort (gleitend)
        self.abgeloest = False                               # Konfiguration geändert: neuer Dienst übernimmt
        self.gewartet = {"aufrufe": 0, "sekunden": 0.0, "aufgegeben": 0}

    def status(self) -> dict:
        d = self.default.status()
        return {**d,  # Felder des Default oben für einfache Anzeigen
                "aktiv": self.last_used,
                "eingeschaltet": self.cfg.aktiv,
                "genutzt": self.nutzung.aktiv(),
                "aktivitaet": self.nutzung.stand(),
                "default_gestoert_bis": self.default_down_until if self.default_down_until > time.time() else None,
                "default": d,
                "fallback": self.fallback.status() if self.fallback else None,
                "usage": self.limiter.usage(),
                "limits": self.limiter.grenzen(), "hintergrund_anteil": HINTERGRUND_ANTEIL,
                "fallback_usage": self.fallback_limiter.usage() if self.ausweichen else None,
                "fallback_limits": self.fallback_limiter.grenzen() if self.ausweichen else None,
                # Kontingent des Default erschöpft, das Fallback übernimmt (dann ist ``sperre`` leer: niemand muss warten)
                "ausgewichen": self.limiter.sperre() if self.ausweichen and not self.sperre() else None,
                "sperre": self.sperre(), "schlange": self.schlange(), "gewartet": dict(self.gewartet)}

    def verbrauch_gesamt(self) -> dict:
        """Verbrauch beider LLMs zusammen."""
        u = self.limiter.usage()
        if self.fallback_limiter:
            f = self.fallback_limiter.usage()
            u = {k: {a: w + f[k][a] for a, w in v.items()} for k, v in u.items()}
        return u

    def auslastung(self) -> float:
        """Wie erschöpft ist das Kontingent (0–1)? Gemessen an der Stundengrenze (sonst Tagesgrenze/24) des Default; ohne Grenze 0.
        Solange das Fallback einspringen kann, höchstens ``HINTERGRUND_ANTEIL``: sparsam, aber es geht weiter."""
        def anteil(limiter: RateLimiter) -> float:
            grenze = limiter.limits.tokens_per_hour or (limiter.limits.tokens_per_day or 0) / 24
            return min(1.0, limiter.usage()["hour"]["tokens"] / grenze) if grenze else 0.0
        wert = anteil(self.limiter)
        if self.ausweichen and not self.fallback_limiter.sperre():
            wert = min(wert, HINTERGRUND_ANTEIL)
        return round(wert, 3)

    def sieht(self) -> bool:
        """Kann das gerade benutzte LLM Bilder ansehen?"""
        return self._order()[0].sieht()

    # -- Konten: welches LLM hat noch Kontingent? -------------------------------
    def _konten(self, ohne=frozenset(), bilder: bool = False) -> list[tuple[RateLimiter, str]]:
        """Wer den nächsten Aufruf übernehmen darf, in dieser Reihenfolge. Ohne ``bei_kontingent`` gibt es nur ein gemeinsames Konto
        (Rolle leer: ``_order`` entscheidet)."""
        if not self.ausweichen:
            return [(self.limiter, "")]
        jetzt, default, fallback = time.time(), (self.limiter, "default"), (self.fallback_limiter, "fallback")
        if "default" in ohne:
            return [fallback]
        if "fallback" in ohne or jetzt < self.fallback_down_until or (bilder and self.default.sieht() and not self.fallback.sieht()):
            return [default]
        return [fallback, default] if jetzt < self.default_down_until else [default, fallback]

    def sperre(self, anteil: float = HINTERGRUND_ANTEIL, ohne=frozenset(), bilder: bool = False) -> dict | None:
        """Wie ``RateLimiter.sperre``, aber erst, wenn auch das Fallback nichts mehr hergibt – dann gilt, was zuerst frei wird."""
        sperren = [limiter.sperre(anteil) for limiter, _ in self._konten(ohne, bilder)]
        return None if None in sperren else min(sperren, key=lambda s: s["frei_in_s"])

    # -- Schlange vor dem Kontingent ------------------------------------------
    def schlange(self) -> list[dict]:
        """Wer wartet gerade auf Kontingent, in der Reihenfolge, in der es weitergeht."""
        jetzt = time.monotonic()
        return [{"wer": e.wer, "was": e.was, "rang": round(e.rang, 1), "wartet_s": round(jetzt - e.seit)} for e in self._geordnet()[:20]]

    def _geordnet(self) -> list[Wartend]:
        """Rang + Wartezeit − eigener Verbrauch: Wichtiges zuerst, aber niemand verhungert und keiner nimmt alles."""
        jetzt, anteile = time.monotonic(), self.limiter.anteile()
        return sorted((e for e in self._schlange if e.reservierung is None),
                      key=lambda e: (-(e.rang + (jetzt - e.seit) / ALTERUNG_S - ANTEIL_ABZUG * anteile.get(e.wer, 0.0)), e.seit))

    def _verteilen(self):
        """Gibt frei, was die Limits gerade hergeben – jeder Aufruf mit seiner geschätzten Größe verbucht, sonst liefen nach
        einer Sperre alle auf einmal los und die nächste wäre länger."""
        self._verteilt_am = time.monotonic()
        voll: dict[int, float] = {}                          # je Konto: bei diesem Anteil ist kein Platz mehr
        for e in self._geordnet():
            anteil = HINTERGRUND_ANTEIL if e.anteil is None else e.anteil
            konten = self._konten(e.ohne, e.bilder)
            for nr, (limiter, rolle) in enumerate(konten):
                # (die Scheiben erst beim letzten Konto: Solange ein anderes LLM übernimmt, steht nach dem ersten nichts still)
                if nr == len(konten) - 1 and e.rang < MENSCH_RANG and limiter.scheibe_voll() or anteil <= voll.get(id(limiter), -1.0):
                    continue
                try:
                    e.reservierung = limiter.reservieren(False, e.anteil, e.tokens, e.wer, rolle)
                except RateLimitExceeded:
                    voll[id(limiter)] = anteil
                    continue
                e.frei.set()
                break

    async def _zulassen(self, messages, max_tokens, vorrang: bool, anteil, wer: str, rang: float, warten_s: float, was: str,
                        ohne=frozenset()) -> list:
        bilder = self.ausweichen and hat_bilder(messages)
        ausgabe = min(self._ausgabe.get(wer, AUSGABE_SCHAETZUNG), max_tokens or 1e9)
        tokens = int(tokens_schaetzen(messages) + ausgabe)
        if vorrang or warten_s <= 0:
            fehler = None
            for limiter, rolle in self._konten(ohne, bilder):
                try:
                    return limiter.reservieren(vorrang, anteil, tokens, wer, rolle)
                except RateLimitExceeded as exc:
                    fehler = fehler or exc
            raise fehler
        if anteil is None and rang >= MENSCH_RANG:
            anteil = MENSCH_ANTEIL
        e = Wartend(wer, rang, anteil, tokens, was, ohne, bilder)
        self._schlange.append(e)
        ende, geprueft = e.seit + warten_s, 0.0
        try:
            self._verteilen()
            while e.reservierung is None:
                if self.abgeloest:
                    raise LLMAbgeloest("LLM-Konfiguration geändert")
                jetzt = time.monotonic()
                if jetzt >= ende or jetzt - geprueft > 30:
                    geprueft = jetzt
                    sperre = self.sperre(HINTERGRUND_ANTEIL if anteil is None else anteil, ohne, bilder) or {}
                    frei_in = sperre.get("frei_in_s", 0)
                    if jetzt >= ende or frei_in > ende - jetzt:     # z. B. Tageslimit: Warten hilft hier nicht mehr
                        self.gewartet["aufgegeben"] += 1
                        try:
                            self._konten(ohne, bilder)[0][0].check(vorrang, anteil)
                            text = "Kontingent des LLM ausgelastet, andere waren vorher dran"
                        except RateLimitExceeded as exc:
                            text = str(exc)
                        raise RateLimitExceeded(text, frei_in, sperre.get("fenster", ""))
                try:
                    await asyncio.wait_for(e.frei.wait(), max(0.01, min(ende - jetzt, SCHLANGE_TAKT_S)))
                except asyncio.TimeoutError:
                    if time.monotonic() - self._verteilt_am >= SCHLANGE_TAKT_S / 2:
                        self._verteilen()
            if (dauer := time.monotonic() - e.seit) > 0.5:
                self.gewartet["aufrufe"] += 1
                self.gewartet["sekunden"] = round(self.gewartet["sekunden"] + dauer, 1)
            return e.reservierung
        except asyncio.CancelledError:
            if e.reservierung is not None:
                e.reservierung[1] = 0                        # freigegeben, aber niemand ruft mehr auf
            raise
        finally:
            self._schlange.remove(e)

    def _order(self) -> list[LLMBackend]:
        if not self.fallback:
            return [self.default]
        if time.time() < self.default_down_until:
            return [self.fallback, self.default]
        return [self.default, self.fallback]

    async def chat(self, messages, tools=None, max_tokens=None, on_delta: OnDelta = None, *,
                   vorrang: bool = False, wer: str | None = None, denken: bool | None = None,
                   sofort: bool = False, anteil: float | None = None, genau: bool = False,
                   skript: bool = False, warten_s: float = 0.0, rang: float = RANG_STANDARD, was: str = "") -> dict:
        """``vorrang``: ein Mensch wartet auf das Ergebnis – darf die für Gespräche reservierten Limits nutzen.
        ``wer``: Aufrufer für die Anzeige in der Kopfzeile. ``denken=False``: ohne stilles Nachdenken antworten
        (Gespräch: erster Satz nach 0,2 statt 4 s). ``sofort``: Ein Mensch wartet JETZT – Hintergrundarbeit tritt
        zurück (beginnt später, auf einem belegten Server wird sie angehalten und danach wiederholt). ``anteil``: so viel
        der Limits darf dieser Hintergrundaufruf nutzen (Standard ``HINTERGRUND_ANTEIL``). ``genau``: Temperatur 0.
        ``warten_s``: so lange wartet der Aufruf bei erschöpftem Kontingent in der Schlange (0 = sofort Fehler), ``rang``: wie
        wichtig er dort ist, ``was``: wofür (Anzeige).
        ``skript``: Aufruf eines Skripts (des Geistes) – zählt für die Anzeige, wie viel Zeit der Geist mit Denken verbringt."""
        if not self.cfg.aktiv:
            raise LLMError("Das LLM ist abgeschaltet (Schalter in der Kopfzeile der Oberfläche)")
        messages = validate_messages(messages)
        tools = validate_tools(tools)
        name = (wer or "Controller").split("@")[0]

        gewartet, ohne = 0.0, frozenset()

        async def zulassen():
            nonlocal gewartet
            beginn = time.monotonic()
            r = await self._zulassen(messages, max_tokens, vorrang, anteil, name, rang,
                                     0.0 if sofort else max(0.0, warten_s - gewartet), was, ohne)
            gewartet += time.monotonic() - beginn
            return r

        @contextmanager
        def lauf():                              # erst ab der Freigabe: Warten ist weder Nutzung noch Denken
            with self.nutzung.lauf(wer, "im Gespräch" if vorrang else was, art="geist" if skript else None):
                yield
        args = (messages, tools, max_tokens, on_delta, denken)
        marke = GENAU.set(genau)
        try:
            while True:
                try:
                    r = await (self._mit_vortritt if sofort else self._im_hintergrund)(zulassen, lauf, *args)
                    break
                except LLMAusgefallen as exc:                # jedes LLM höchstens einmal je Aufruf
                    if ohne:
                        raise exc.grund from None
                    ohne = frozenset({exc.rolle})
                    log.warning("LLM %s ausgefallen (%s) – weiter mit dem anderen", exc.rolle, exc)
            return {**r, "gewartet_s": round(gewartet, 1)} if gewartet > 0.5 else r      # wer eine Frist hat, rechnet das heraus
        finally:
            GENAU.reset(marke)

    async def _mit_vortritt(self, zulassen, anzeige, *args) -> dict:
        reservierung = await zulassen()
        state = {"streamed": False}
        with self._vortritt(state, lambda rolle: rolle == reservierung[3]), anzeige():
            return await self._chat(*args, state=state, reservierung=reservierung)

    @contextmanager
    def _vortritt(self, state: dict, stoert):
        """Solange beginnt keine Hintergrundarbeit; ist der Server belegt, wird laufende angehalten. ``stoert(rolle)``: nutzt ein Aufruf
        mit dieser Rolle dasselbe LLM? Das andere stört nicht."""
        self._sofort += 1
        self._frei.clear()

        async def wache():
            if time.monotonic() >= self._engpass_bis:
                await asyncio.sleep(ENGPASS_NACH_S)
                if state.get("begonnen") or state["streamed"] or not any(stoert(st["rolle"]) for st in self._hintergrund.values()):
                    return
                log.info("LLM belegt: Hintergrundarbeit tritt für einen wartenden Menschen zurück")
            self._engpass_bis = time.monotonic() + ENGPASS_MERKEN_S
            for lauf, st in list(self._hintergrund.items()):
                if not st["streamed"] and st["verdraengt"] < VERDRAENGEN_MAX and stoert(st["rolle"]):
                    self._verdraengt.add(lauf)
                    lauf.cancel()
        waechter = asyncio.ensure_future(wache())
        try:
            yield
        finally:
            waechter.cancel()
            self._sofort -= 1
            if not self._sofort:
                engpass = time.monotonic() < self._engpass_bis
                self._frei_ab = time.monotonic() + (VORTRITT_NACHLAUF_S if engpass else 0)
                asyncio.get_running_loop().call_later(VORTRITT_NACHLAUF_S if engpass else 0, self._freigeben)

    def _freigeben(self):
        if not self._sofort and time.monotonic() >= self._frei_ab - 0.01:
            self._frei.set()

    async def _im_hintergrund(self, zulassen, anzeige, *args) -> dict:
        verdraengt, ende = 0, time.monotonic() + VORTRITT_MAX_S
        while True:
            if not self._frei.is_set() and (rest := ende - time.monotonic()) > 0:
                try:
                    await asyncio.wait_for(self._frei.wait(), rest)
                except asyncio.TimeoutError:
                    pass
            reservierung = await zulassen()
            state = {"streamed": False, "verdraengt": verdraengt, "rolle": reservierung[3]}
            lauf = asyncio.ensure_future(self._chat(*args, state=state, reservierung=reservierung))
            self._hintergrund[lauf] = state
            try:
                with anzeige():
                    return await lauf
            except asyncio.CancelledError:
                if lauf not in self._verdraengt or asyncio.current_task().cancelling():
                    lauf.cancel()
                    raise
                verdraengt += 1                  # nur angehalten: von vorn, sobald der Mensch seine Antwort hat
            finally:
                self._hintergrund.pop(lauf, None)
                self._verdraengt.discard(lauf)

    async def _chat(self, messages, tools, max_tokens, on_delta, denken=None, *, reservierung: list, state=None) -> dict:
        state = state if state is not None else {"streamed": False}
        gestreamt = [0]

        async def mitzaehlen(text: str):
            gestreamt[0] += len(text)
            await on_delta(text)
        zaehlen = mitzaehlen if on_delta else None
        rolle = reservierung[3] if len(reservierung) > 3 else ""
        order = [self.fallback if rolle == "fallback" else self.default] if rolle else self._order()
        last_exc: LLMError | None = None
        for i, backend in enumerate(order):
            try:
                result = await backend.chat(messages, tools, max_tokens, zaehlen, state, denken)
            except asyncio.CancelledError:
                # Abgebrochen (Mensch fällt ins Wort): verbraucht ist es trotzdem – geschätzt, der Server meldet nichts mehr
                reservierung[1] = (sum(len(parts_to_text(m.get("content"))) for m in messages) + gestreamt[0]) // 4
                raise
            except LLMError as exc:
                last_exc = exc
                if backend is self.default and exc.unreachable:
                    self.default_down_until = time.time() + FALLBACK_COOLDOWN
                if exc.unreachable and not state["streamed"] and i + 1 < len(order):
                    log.warning("LLM %s nicht erreichbar (%s) – weiter mit %s", backend.rolle, exc,
                                order[i + 1].rolle)
                    continue
                reservierung[1] = 0              # nichts verbraucht (geschätzt war mehr)
                if rolle == "fallback":
                    self.fallback_down_until = time.time() + FALLBACK_COOLDOWN
                # Versagt das Fallback (auch: falscher Schlüssel, zu langer Text), wartet der Aufruf wie sonst auf das Default
                if rolle and not state["streamed"] and (exc.unreachable or rolle == "fallback"):
                    raise LLMAusgefallen(rolle, exc) from exc
                raise
            except BaseException:
                reservierung[1] = 0
                raise
            if backend is self.default:
                self.default_down_until = 0.0
            else:
                self.fallback_down_until = 0.0
            self.last_used = backend.rolle
            u = result["usage"]
            reservierung[1] = u["input_tokens"] + u["output_tokens"]
            if wer := reservierung[2] if len(reservierung) > 2 else "":
                self._ausgabe[wer] = 0.8 * self._ausgabe.get(wer, AUSGABE_SCHAETZUNG) + 0.2 * u["output_tokens"]
            return result
        raise last_exc or LLMError("Kein LLM verfügbar")

    @asynccontextmanager
    async def _backend(self, rolle: str):
        """Ein bestimmtes LLM, auch das eingerichtete, aber abgeschaltete Fallback (dann nur für diesen Zugriff)."""
        if rolle != "fallback" or self.fallback:
            yield self.fallback if rolle == "fallback" else self.default
            return
        if self.fallback_cfg is None:
            raise LLMError("Das Fallback-LLM ist noch nicht eingerichtet – erst ausfüllen und speichern")
        backend = LLMBackend(self.fallback_cfg, "fallback")
        try:
            yield backend
        finally:
            await backend.close()

    async def testen(self, rolle: str, prompt: str, max_tokens: int | None = None) -> dict:
        """Fragt genau dieses LLM, ohne Ausweichen und auch bei erschöpftem Kontingent – gezählt wird der Verbrauch trotzdem. Ohne
        Nachdenken, mit Vortritt vor der Hintergrundarbeit (live wartete er 90 s hinter vier Aufrufen) und mit Frist."""
        def stoert(r: str) -> bool:                          # leer: gemeinsames Konto, dann entscheidet ``_order``
            return (r or self._order()[0].rolle) == rolle
        async with self._backend(rolle) as backend:
            with self.nutzung.lauf("Verbindungstest", ""):
                await backend.models(force=True)             # der jetzige Stand, nicht der von vor fünf Minuten
                state = {"streamed": False}
                # Ein Fallback, das gerade niemand nutzt, hält die Arbeit am Default nicht auf
                belegt = rolle != "fallback" or any(stoert(st["rolle"]) for st in self._hintergrund.values())
                try:
                    with self._vortritt(state, stoert) if belegt else nullcontext():
                        r = await asyncio.wait_for(backend.chat([{"role": "user", "content": prompt}], [], max_tokens, None,
                                                                state, False), TEST_MAX_S)
                except asyncio.TimeoutError:
                    andere = self.nutzung.anzahl - 1
                    raise LLMError((f"Der Server ist erreichbar (Modell {backend.model}), hat aber" if backend._models
                                    else "Der Server hat keine Modellliste geliefert und")
                                   + f" nach {TEST_MAX_S:.0f} s noch nicht geantwortet – er ist vermutlich beschäftigt"
                                   + (f" (von hier laufen gerade {andere} weitere Aufrufe)" if andere > 0 else "")) from None
        limiter = self.fallback_limiter if rolle == "fallback" and self.fallback_limiter else self.limiter
        limiter.record(r["usage"]["input_tokens"] + r["usage"]["output_tokens"])
        if rolle == "fallback":
            self.fallback_down_until = 0.0
        else:
            self.default_down_until = 0.0
        return r

    def uebernehmen(self, alt: "LLMService"):
        """Neue Konfiguration: Der Verbrauch bleibt gezählt, laufende Aufrufe bleiben sichtbar, Wartende stellen sich hier an."""
        self.limiter._events = alt.limiter._events
        if self.fallback_limiter and alt.fallback_limiter:
            self.fallback_limiter._events = alt.fallback_limiter._events
        self.nutzung = alt.nutzung
        alt.abgeloest = True

    async def models(self, rolle: str = "default") -> dict:
        async with self._backend(rolle) as backend:
            found = await backend.models(force=True)
        return {"rolle": rolle, "modelle": found, "fehler": backend.models_error,
                "konfiguriert": backend.cfg.model,
                "verwendet": found[0] if len(found) == 1 else (backend.cfg.model or (found[0] if found else ""))}

    async def close(self):
        await self.default.close()
        if self.fallback:
            await self.fallback.close()
