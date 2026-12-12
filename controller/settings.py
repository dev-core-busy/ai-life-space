"""Konfiguration aus der Weboberfläche lesen und schreiben.

Nicht geheime Werte landen in ``config/controller.toml``, Geheimnisse (API-Key,
Netzlaufwerk-Zugang) in ``config/secrets.toml`` – beide gitignored. Geheimnisse
werden nie ausgeliefert; ein leeres Feld beim Speichern heißt „unverändert“.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

from .config import (PROVIDERS, REASONING_EFFORT_VALUES, LLMConfig, valid_effort,
                     valid_temperature)
from .mount import TYPES, MountConfig

LLM_FIELDS = ("provider", "model", "api_url", "system_prompt", "reasoning_effort", "temperature",
              "prompt_tool_calling", "max_tokens", "timeout", "cert_file", "cert_check_hostname",
              "anthropic_fallbacks")
LIMIT_FIELDS = ("requests_per_minute", "requests_per_hour", "requests_per_day",
                "tokens_per_minute", "tokens_per_hour", "tokens_per_day")
MOUNT_FIELDS = ("aktiv", "typ", "quelle", "optionen")
MOUNT_SECRETS = ("benutzer", "passwort", "domain")


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def dumps(data: dict, header: str = "") -> str:
    lines = [header.rstrip()] if header else []

    def table(prefix: str, d: dict):
        scalars = {k: v for k, v in d.items() if not isinstance(v, dict)}
        subs = {k: v for k, v in d.items() if isinstance(v, dict)}
        if prefix and (scalars or not subs):
            lines.append("")
            lines.append(f"[{prefix}]")
        for k, v in scalars.items():
            lines.append(f"{k} = {_toml_value(v)}")
        for k, v in subs.items():
            table(f"{prefix}.{k}" if prefix else k, v)

    table("", data)
    return "\n".join(lines).lstrip("\n") + "\n"


def _read(path: Path) -> dict:
    return tomllib.loads(path.read_text()) if path.exists() else {}


def _write(path: Path, data: dict, header: str, mode: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as fh:
        fh.write(dumps(data, header))
    os.replace(tmp, path)


def current(cfg) -> dict:
    """Sichtbare Einstellungen (ohne Geheimnisse) für die Weboberfläche."""
    llm, nl = cfg.llm, cfg.netzlaufwerk
    return {
        "llm": {**{k: getattr(llm, k) for k in LLM_FIELDS},
                "limits": {k: getattr(llm.limits, k) for k in LIMIT_FIELDS},
                "api_key_gesetzt": bool(llm.api_key)},
        "netzlaufwerk": {**{k: getattr(nl, k) for k in MOUNT_FIELDS},
                         "benutzer": nl.benutzer, "domain": nl.domain,
                         "passwort_gesetzt": bool(nl.passwort)},
        "auswahl": {"provider": list(PROVIDERS), "reasoning_effort": list(REASONING_EFFORT_VALUES),
                    "netzlaufwerk_typ": list(TYPES)},
        "datei": str(cfg.config_path),
    }


def save(cfg, update: dict) -> tuple[LLMConfig, MountConfig]:
    """Übernimmt Änderungen, schreibt beide Dateien und liefert die neuen Objekte.

    Wirft ValueError bei ungültigen Werten – dann wird nichts geschrieben.
    """
    raw = _read(cfg.config_path) if cfg.config_path.exists() else _read(
        cfg.config_path.with_name("controller.example.toml"))
    secrets = _read(cfg.secrets_path)

    llm_raw = dict(raw.get("llm", {}))
    llm_raw.pop("base_url", None)
    limits_raw = dict(llm_raw.pop("limits", {}))
    sec_llm = dict(secrets.get("llm", {}))
    u_llm = update.get("llm") or {}
    for k in LLM_FIELDS:
        if k in u_llm:
            llm_raw[k] = u_llm[k]
    for k in LIMIT_FIELDS:
        if k in (u_llm.get("limits") or {}):
            limits_raw[k] = int(u_llm["limits"][k] or 0)
    if str(u_llm.get("api_key") or "").strip():
        sec_llm["api_key"] = str(u_llm["api_key"]).strip()
    if u_llm.get("api_key_entfernen") is True:
        sec_llm["api_key"] = ""
    llm_raw["reasoning_effort"] = valid_effort(llm_raw.get("reasoning_effort"))
    llm_raw["temperature"] = valid_temperature(llm_raw.get("temperature"))

    nl_raw = dict(raw.get("netzlaufwerk", {}))
    sec_nl = dict(secrets.get("netzlaufwerk", {}))
    u_nl = update.get("netzlaufwerk") or {}
    for k in MOUNT_FIELDS:
        if k in u_nl:
            nl_raw[k] = u_nl[k]
    for k in ("benutzer", "domain"):
        if k in u_nl:
            sec_nl[k] = str(u_nl[k] or "")
    if str(u_nl.get("passwort") or "").strip():
        sec_nl["passwort"] = str(u_nl["passwort"])

    # Erst prüfen (wirft ValueError), dann schreiben.
    from .config import LLMLimits, _path, ROOT
    llm_args = dict(llm_raw)
    if llm_args.get("cert_file"):
        llm_args["cert_file"] = str(_path(llm_args["cert_file"], ROOT))
    new_llm = LLMConfig(**llm_args, api_key=sec_llm.get("api_key", ""), limits=LLMLimits(**limits_raw))
    new_nl = MountConfig(**nl_raw, **{k: v for k, v in sec_nl.items() if k in MOUNT_SECRETS})

    llm_raw["limits"] = limits_raw
    raw["llm"] = llm_raw
    raw["netzlaufwerk"] = nl_raw
    secrets["llm"] = sec_llm
    secrets["netzlaufwerk"] = sec_nl
    _write(cfg.config_path, raw, "# Lokal, gitignored – NIE committen. Geschrieben vom Controller.", 0o600)
    _write(cfg.secrets_path, secrets, "# Lokal, gitignored – NIE committen.", 0o600)
    return new_llm, new_nl
