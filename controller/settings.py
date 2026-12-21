"""Konfiguration aus der Weboberfläche lesen und schreiben.

Nicht geheime Werte landen in ``config/controller.toml``, Geheimnisse (API-Key,
Netzlaufwerk-Zugang) in ``config/secrets.toml`` – beide gitignored. Geheimnisse
liefert ``current`` nie mit aus; ein leeres Feld beim Speichern heißt „unverändert“.
Im Klartext gibt sie nur ``geheimnis`` heraus (Auge am Kennwortfeld, siehe ``web.py``).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

from .config import (GEIST_FIELDS, PROVIDERS, REASONING_EFFORT_VALUES, SANDBOX_FIELDS, GeistConfig, LLMConfig,
                     SandboxConfig, valid_effort, valid_temperature)
from .modelle import STIMMEN, WHISPER
from .mount import TYPES, MountConfig
from .sicherung import FELDER as SICHERUNG_FIELDS, aus_raw as sicherung_aus_raw
from .verbund import VERBUND_FIELDS, gueltiger_name

LLM_FIELDS = ("provider", "model", "api_url", "system_prompt", "reasoning_effort", "temperature",
              "prompt_tool_calling", "max_tokens", "timeout", "cert_file", "cert_check_hostname",
              "anthropic_fallbacks")
LIMIT_FIELDS = ("requests_per_minute", "requests_per_hour", "requests_per_day",
                "tokens_per_minute", "tokens_per_hour", "tokens_per_day")
MOUNT_FIELDS = ("aktiv", "typ", "quelle", "optionen")
SCHWAERZEN_AB = 4            # kürzere „Geheimnisse“ träfen beliebige Wörter
MOUNT_SECRETS = ("benutzer", "passwort", "domain")
HW_SECTIONS = {
    "mikrofon": ("aktiv", "quelle", "geraet", "zuhoeren", "sprach_schwelle", "stille_ms", "min_sprache_ms",
                 "max_aeusserung_s", "weckwort", "weckwort_aehnlichkeit", "gespraech_nachlauf_s",
                 "unterbrechen", "browser_vorrang", "nur_meine_stimme", "stimm_schwelle"),
    "kamera": ("aktiv", "quelle", "geraet", "breite", "hoehe", "fps", "qualitaet", "bewegung",
               "bewegung_schwelle", "bewegung_pause_s", "browser_vorrang"),
    "lautsprecher": ("aktiv", "quelle", "geraet", "lautstaerke", "max_lautstaerke", "browser_vorrang"),
    "stt": ("anbieter", "url", "sprache", "modell", "lokal_modell", "timeout", "cert_file"),
    "tts": ("aktiv", "stimme", "tempo"),
    "vision": ("aktiv",),
}
UPDATE_FIELDS = ("aktiv", "zweig", "intervall_min", "tests")
FREIGABE_FIELDS = ("aktiv", "selbstaenderung", "neue_domain", "timeout_s", "anwesend_s")
INTERNET_FIELDS = ("aktiv", "ki_bewertung", "bei_bewertungsfehler", "bewertung_gueltig_tage", "blocklisten",
                   "aktualisierung_stunden", "max_bytes", "timeout", "suche_anbieter", "suche_url", "suche_sprache",
                   "gesperrte_netze", "interne_ausnahmen", "wikipedia_kontakt")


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


LLM_SECTIONS = ("llm", "llm_fallback")


def _rel(path: str) -> str:
    """Pfade im Projekt relativ anzeigen – sonst landete der Container-Pfad /app/… in der Datei."""
    from . import HOME
    try:
        return str(Path(path).relative_to(HOME)) if path else path
    except ValueError:
        return path


def _llm_view(c: LLMConfig | None) -> dict | None:
    if c is None:
        return None
    return {**{k: getattr(c, k) for k in LLM_FIELDS}, "cert_file": _rel(c.cert_file), "aktiv": c.aktiv,
            "limits": {k: getattr(c.limits, k) for k in LIMIT_FIELDS},
            "api_key_gesetzt": bool(c.api_key)}


def geheimnis(cfg, bereich: str, name: str = "") -> str:
    """Ein einzelnes gespeichertes Geheimnis im Klartext ("" = nichts gespeichert) – nur für den bestätigten Admin
    (``web.py``). Unbekannter Bereich: ValueError."""
    if bereich == "verbund":
        p = next((p for n, p in cfg.verbund.partner.items() if n.lower() == name.strip().lower()), None)
        return p.schluessel if p else ""
    quellen = {"llm": lambda: cfg.llm.api_key, "llm_fallback": lambda: cfg.llm_fallback.api_key if cfg.llm_fallback else "",
               "internet": lambda: cfg.internet.suche_key, "netzlaufwerk": lambda: cfg.netzlaufwerk.passwort,
               "stt": lambda: cfg.hardware.stt.token}
    if bereich not in quellen:
        raise ValueError(f"Unbekannter Bereich: {bereich}")
    return quellen[bereich]() or ""


# Geheimnisse, die jemand in ein offenes Feld geschrieben hat: Mount-Optionen, Adressen (user:pw@, ?key=…)
_IN_TEXT = (re.compile(r"(?:^|[,\s])(?:pass|password|password2)=([^,\s]+)", re.I), re.compile(r"://[^/\s:@]*:([^/\s@]+)@"),
            re.compile(r"[?&][\w-]*(?:key|token|secret|passwor[dt])=([^&\s#]+)", re.I))


def _texte(wert):
    if isinstance(wert, str):
        yield wert
    elif isinstance(wert, dict):
        for v in wert.values():
            yield from _texte(v)
    elif isinstance(wert, (list, tuple)):
        for v in wert:
            yield from _texte(v)


def geheime_werte(cfg) -> list[str]:
    """Alle gespeicherten Geheimnisse, längste zuerst – zum Schwärzen dessen, was der Gast sieht."""
    werte = {geheimnis(cfg, b) for b in ("llm", "llm_fallback", "internet", "netzlaufwerk", "stt")}
    werte |= {p.schluessel for p in cfg.verbund.partner.values()}
    werte |= {m for t in _texte(current(cfg)) for muster in _IN_TEXT for m in muster.findall(t)}
    return sorted({w for w in werte if w and len(w) >= SCHWAERZEN_AB}, key=len, reverse=True)


def schwaerzen(daten, werte: list[str]):
    """Ersetzt die Geheimnisse überall in einer Antwort (auch in Schlüsseln und Fehlermeldungen)."""
    if isinstance(daten, str):
        for w in werte:
            daten = daten.replace(w, "•••")
        return daten
    if isinstance(daten, dict):
        return {schwaerzen(k, werte): schwaerzen(v, werte) for k, v in daten.items()}
    if isinstance(daten, (list, tuple)):
        return [schwaerzen(v, werte) for v in daten]
    return daten


def current(cfg) -> dict:
    """Sichtbare Einstellungen (ohne Geheimnisse) für die Weboberfläche."""
    nl = cfg.netzlaufwerk
    return {
        "llm": _llm_view(cfg.llm),
        "llm_fallback": _llm_view(cfg.llm_fallback),
        "netzlaufwerk": {**{k: getattr(nl, k) for k in MOUNT_FIELDS},
                         "benutzer": nl.benutzer, "domain": nl.domain,
                         "passwort_gesetzt": bool(nl.passwort)},
        **{name: {k: (_rel(getattr(getattr(cfg.hardware, name), k)) if k == "cert_file"
                      else getattr(getattr(cfg.hardware, name), k)) for k in fields}
           for name, fields in HW_SECTIONS.items()},
        "stt_token_gesetzt": bool(cfg.hardware.stt.token),
        "freigabe": {k: getattr(cfg.freigabe, k) for k in FREIGABE_FIELDS},
        "aktualisierung": {k: getattr(cfg.aktualisierung, k) for k in UPDATE_FIELDS},
        "geist": {k: getattr(cfg.geist, k) for k in GEIST_FIELDS},
        "sandbox": {k: getattr(cfg.sandbox, k) for k in SANDBOX_FIELDS},
        "sicherung": {k: getattr(cfg.sicherung, k) for k in SICHERUNG_FIELDS},
        "system": {"name": cfg.name, "name_herkunft": cfg.name_herkunft},
        "verbund": {**{k: getattr(cfg.verbund, k) for k in VERBUND_FIELDS},
                    "partner": [{"name": n, "url": p.url, "erlaubt": p.erlaubt, "schluessel_gesetzt": bool(p.schluessel)}
                                for n, p in sorted(cfg.verbund.partner.items(), key=lambda x: x[0].lower())]},
        "internet": {**{k: getattr(cfg.internet, k) for k in INTERNET_FIELDS},
                     "suche_key_gesetzt": bool(cfg.internet.suche_key)},
        "auswahl": {"provider": list(PROVIDERS), "reasoning_effort": list(REASONING_EFFORT_VALUES),
                    "netzlaufwerk_typ": list(TYPES), "suche_anbieter": ["searxng", "brave", "wikipedia"],
                    "stimme": list(STIMMEN), "lokal_modell": list(WHISPER)},
        "datei": str(cfg.config_path),
    }


def _merge_llm(section: dict, sec: dict, update: dict, with_limits: bool) -> tuple[dict, dict]:
    section = dict(section or {})
    section.pop("base_url", None)
    limits_raw = dict(section.pop("limits", {}))
    sec = dict(sec or {})
    for k in LLM_FIELDS + ("aktiv",):
        if k in update:
            section[k] = update[k]
    if with_limits:
        for k in LIMIT_FIELDS:
            if k in (update.get("limits") or {}):
                limits_raw[k] = int(update["limits"][k] or 0)
    if str(update.get("api_key") or "").strip():
        sec["api_key"] = str(update["api_key"]).strip()
    if update.get("api_key_entfernen") is True:
        sec["api_key"] = ""
    section["reasoning_effort"] = valid_effort(section.get("reasoning_effort"))
    section["temperature"] = valid_temperature(section.get("temperature"))
    if limits_raw:
        section["limits"] = limits_raw
    return section, sec


def save(cfg, update: dict) -> tuple:
    """Übernimmt Änderungen, schreibt beide Dateien und liefert die neuen Objekte.

    Wirft ValueError bei ungültigen Werten – dann wird nichts geschrieben.
    """
    from .config import llm_from_raw

    from . import ROOT
    raw = _read(cfg.config_path) if cfg.config_path.exists() else _read(
        ROOT / "config" / "controller.example.toml")
    secrets = _read(cfg.secrets_path)

    for name in LLM_SECTIONS:
        if name in update or name in raw:
            if name == "llm_fallback" and name not in raw and not update.get(name):
                continue
            raw[name], secrets[name] = _merge_llm(raw.get(name, {}), secrets.get(name, {}),
                                                  update.get(name) or {}, with_limits=name == "llm")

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

    inet_raw = dict(raw.get("internet", {}))
    sec_inet = dict(secrets.get("internet", {}))
    u_inet = update.get("internet") or {}
    for k in INTERNET_FIELDS:
        if k in u_inet:
            v = u_inet[k]
            if k in ("blocklisten", "gesperrte_netze", "interne_ausnahmen") and isinstance(v, str):
                v = [x.strip() for x in v.splitlines() if x.strip()]
            inet_raw[k] = v
    if str(u_inet.get("suche_key") or "").strip():
        sec_inet["suche_key"] = str(u_inet["suche_key"]).strip()

    for name, fields in HW_SECTIONS.items():
        u = update.get(name) or {}
        if u or name in raw:
            sec_raw = dict(raw.get(name, {}))
            for k in fields:
                if k in u:
                    sec_raw[k] = u[k]
            raw[name] = sec_raw
    if str((update.get("stt") or {}).get("token") or "").strip():
        secrets["stt"] = {**secrets.get("stt", {}), "token": str(update["stt"]["token"]).strip()}

    u_up = update.get("aktualisierung") or {}
    if u_up or "aktualisierung" in raw:
        raw["aktualisierung"] = {**raw.get("aktualisierung", {}), **{k: u_up[k] for k in UPDATE_FIELDS if k in u_up}}
    u_fg = update.get("freigabe") or {}
    if u_fg or "freigabe" in raw:
        raw["freigabe"] = {**raw.get("freigabe", {}), **{k: u_fg[k] for k in FREIGABE_FIELDS if k in u_fg}}
        raw["freigabe"].pop("selbstaenderung_ohne_ablauf", None)   # frühere, doppelte Einstellung

    u_gs = update.get("geist") or {}
    if u_gs or "geist" in raw:
        raw["geist"] = {**raw.get("geist", {}), **{k: u_gs[k] for k in GEIST_FIELDS if k in u_gs}}

    u_sb = update.get("sandbox") or {}
    if u_sb:                       # nur die Limits – benutzer/helfer_* bleiben, wie sie in der Datei stehen
        raw["sandbox"] = {**raw.get("sandbox", {}), **{k: u_sb[k] for k in SANDBOX_FIELDS if k in u_sb}}

    u_si = update.get("sicherung") or {}
    if u_si or "sicherung" in raw:
        raw["sicherung"] = {**raw.get("sicherung", {}), **{k: u_si[k] for k in SICHERUNG_FIELDS if k in u_si}}

    u_sys = update.get("system") or {}
    if "name" in u_sys:
        raw["system"] = {**raw.get("system", {}), "name": str(u_sys["name"] or "").strip()}
    if "name_herkunft" in u_sys:
        from .config import name_herkunft
        raw["system"] = {**raw.get("system", {}), "name_herkunft": name_herkunft(u_sys["name_herkunft"])}
    verbund_raw, sec_verbund = _merge_verbund(raw.get("verbund", {}), secrets.get("verbund", {}),
                                              update.get("verbund") or {})
    if verbund_raw or "verbund" in raw:          # auch leer: sonst bliebe der letzte Partner stehen
        raw["verbund"] = verbund_raw
    if sec_verbund.get("schluessel") or "verbund" in secrets:
        secrets["verbund"] = sec_verbund

    # Erst prüfen (wirft ValueError), dann schreiben.
    from .approvals import FreigabeConfig
    from .config import hardware_from_raw, internet_from_raw
    new_hw = hardware_from_raw(raw, secrets)
    new_fg = FreigabeConfig.aus_raw(raw.get("freigabe", {}))
    from .updater import AktualisierungConfig
    new_up = AktualisierungConfig(**raw.get("aktualisierung", {}))
    new_gs = GeistConfig(**{k: v for k, v in raw.get("geist", {}).items() if k in GEIST_FIELDS})
    if "geist" in raw:
        raw["geist"] = {k: getattr(new_gs, k) for k in GEIST_FIELDS}   # geprüfte Werte (int) speichern
    # Benutzer und Hilfsskripte wie beim Laden (Umgebung, von der Datei überschreibbar), Limits aus raw.
    new_sb = SandboxConfig(**{"benutzer": cfg.sandbox.benutzer, "helfer_start": cfg.sandbox.helfer_start,
                              "helfer_signal": cfg.sandbox.helfer_signal, **raw.get("sandbox", {})})
    if u_sb:
        raw["sandbox"] = {**raw["sandbox"], **{k: getattr(new_sb, k) for k in SANDBOX_FIELDS}}
    new_inet = internet_from_raw(inet_raw, sec_inet)
    new_llm = llm_from_raw(raw.get("llm", {}), secrets.get("llm", {}))
    new_fb = llm_from_raw(raw["llm_fallback"], secrets.get("llm_fallback", {})) if raw.get("llm_fallback") else None
    new_nl = MountConfig(**nl_raw, **{k: v for k, v in sec_nl.items() if k in MOUNT_SECRETS})
    from .config import name_herkunft, system_name
    from .verbund import verbund_from_raw
    new_name = system_name((raw.get("system") or {}).get("name"))
    new_herkunft = name_herkunft((raw.get("system") or {}).get("name_herkunft"))
    new_verbund = verbund_from_raw(raw.get("verbund", {}), secrets.get("verbund", {}))
    if new_name and any(n.lower() == new_name.lower() for n in new_verbund.partner):
        raise ValueError(f"Ein Partner darf nicht so heißen wie diese Installation ({new_name})")
    if not new_name and new_verbund.aktiv and new_verbund.partner:
        # Ohne Namen weist der Verbund jede Anfrage ab – ein leeres Feld (z. B. aus einem
        # veralteten Formular) soll eine laufende Verbindung nicht stillschweigend trennen.
        raise ValueError("Ohne Namen der Installation kann der Verbund nicht arbeiten – "
                         "erst den Verbund abschalten oder die Partner entfernen")

    new_si = sicherung_aus_raw(raw.get("sicherung", {}))
    if new_si.aktiv and new_si.ziel.lower() not in {n.lower() for n in new_verbund.partner}:
        raise ValueError(f"Ziel der Sicherung ist kein Partner im Verbund: {new_si.ziel or 'keines gewählt'}")
    if "sicherung" in raw:
        raw["sicherung"] = {k: getattr(new_si, k) for k in SICHERUNG_FIELDS}

    raw["netzlaufwerk"] = nl_raw
    secrets["netzlaufwerk"] = sec_nl
    if inet_raw:
        raw["internet"] = inet_raw
    if sec_inet:
        secrets["internet"] = sec_inet
    _write(cfg.config_path, raw, "# Lokal, gitignored – NIE committen. Geschrieben vom Controller.", 0o600)
    _write(cfg.secrets_path, secrets, "# Lokal, gitignored – NIE committen.", 0o600)
    return (new_llm, new_fb, new_nl, new_inet, new_hw, new_fg, new_up, new_gs, new_sb, new_si, new_herkunft, new_name,
            new_verbund)


def _merge_verbund(section: dict, sec: dict, update: dict) -> tuple[dict, dict]:
    """``update``: Felder aus VERBUND_FIELDS, ``partner`` {NAME: {url, erlaubt, schluessel}} (leerer Schlüssel =
    unverändert) und ``partner_entfernen`` [NAME, …]."""
    section = {k: (dict(v) if isinstance(v, dict) else v) for k, v in (section or {}).items()}
    partner = {n: dict(p) for n, p in (section.pop("partner", None) or {}).items() if isinstance(p, dict)}
    sec = dict(sec or {})
    schluessel = dict(sec.get("schluessel") or {})
    for k in VERBUND_FIELDS:
        if k in update:
            section[k] = update[k]

    def vorhanden(name: str) -> str | None:
        return next((n for n in partner if n.lower() == name.lower()), None)

    for name in update.get("partner_entfernen") or []:
        if (alt := vorhanden(str(name))):
            partner.pop(alt)
            schluessel.pop(alt, None)
    neu = update.get("partner") or {}
    if not isinstance(neu, dict):
        raise ValueError("partner muss ein Objekt {NAME: {...}} sein")
    for name, werte in neu.items():
        name = gueltiger_name(name, "Partnername")
        werte = werte if isinstance(werte, dict) else {}
        alt = vorhanden(name)
        eintrag = partner.pop(alt, {}) if alt else {}
        if alt and alt != name:
            schluessel[name] = schluessel.pop(alt, "")
        for k in ("url", "erlaubt"):
            if k in werte:
                eintrag[k] = werte[k]
        eintrag.setdefault("erlaubt", True)
        partner[name] = eintrag
        if str(werte.get("schluessel") or "").strip():
            schluessel[name] = str(werte["schluessel"]).strip()
    if partner:
        section["partner"] = partner
    sec["schluessel"] = {n: v for n, v in schluessel.items() if n in partner and v}
    return section, sec
