"""Manifest eines Skripts: ``life-space/<name>/skript.yaml``.

Beispiel::

    einstiegspunkt: main.py      # relativ zum Skriptverzeichnis, .py oder .sh
    ziel: Begrüßt die Welt
    messwert: Anzahl erfolgreicher Läufe
    autostart: true              # beim Start des Controllers mitstarten
    zeitplan: "*/15 * * * *"     # Cron-Ausdruck: startet das Skript zu diesen Zeiten
    neustart: bei_fehler         # nie | bei_fehler | immer
    max_neustarts: 5             # innerhalb von 10 Minuten, danach Abbruch
    ausloeser: [sensor.*]        # Ereignisse, die das Skript starten, wenn es nicht läuft
    test: test.py                # Bewertung einer Selbständerung (Exit 0 = bestanden);
                                 # letzte Ausgabezeile {"messwert": <Zahl>} = gemessener Wert
    messwert_richtung: hoch      # hoch | niedrig – was als besser gilt
    messwert_abstand: 0.05       # so viel besser muss eine Änderung messen (gegen Messrauschen), Standard 0
    test_timeout: 300            # Sekunden
    limits: {ram_mb: 512, cpu_s: 0, prozesse: 64, dateigroesse_mb: 100, nice: 15}
                                 # nur strenger als die globalen Limits des Controllers

Ohne Manifest gilt: Einstiegspunkt ``main.py`` oder ``main.sh``, kein Autostart, kein Neustart.
"""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

MANIFEST_FILE = "skript.yaml"
DEFAULT_ENTRYPOINTS = ("main.py", "main.sh")
RESTART_POLICIES = ("nie", "bei_fehler", "immer")
# „controller“ und „admin“ sind Absender des Controllers bzw. des Menschen (Chat) – kein Skript darf so heißen
NAME_RE = re.compile(r"^(?!(?:controller|admin)$)[A-Za-z0-9][A-Za-z0-9_.\-]*$", re.IGNORECASE)
_KNOWN = {"einstiegspunkt", "ziel", "messwert", "autostart", "zeitplan", "neustart",
          "max_neustarts", "ausloeser", "test", "messwert_richtung", "messwert_abstand", "test_timeout", "limits"}
LIMIT_KEYS = ("ram_mb", "cpu_s", "prozesse", "dateigroesse_mb", "nice")
DIRECTIONS = ("hoch", "niedrig")


def leeres_programm(code: str) -> bool:
    """Gültiges Python, das nichts tut: leer, nur Kommentare, Docstring oder ``pass``."""
    try:
        return all(isinstance(k, ast.Pass) or isinstance(k, ast.Expr) and isinstance(k.value, ast.Constant)
                   for k in ast.parse(code).body)
    except (SyntaxError, ValueError):
        return False                     # Syntaxfehler melden andere Prüfungen


class ManifestError(Exception):
    pass


@dataclass
class Manifest:
    name: str
    einstiegspunkt: str
    ziel: str = ""
    messwert: str = ""
    autostart: bool = False
    zeitplan: str = ""
    neustart: str = "nie"
    max_neustarts: int = 5
    ausloeser: list[str] = field(default_factory=list)
    test: str = ""
    messwert_richtung: str = "hoch"
    messwert_abstand: float = 0.0
    test_timeout: int = 300
    limits: dict = field(default_factory=dict)
    hat_manifest: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def _entry_ok(folder: Path, rel: str) -> Path:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel:
        raise ManifestError(f"einstiegspunkt muss ein relativer Pfad im Skriptverzeichnis sein: {rel!r}")
    if p.suffix not in (".py", ".sh"):
        raise ManifestError(f"einstiegspunkt muss auf .py oder .sh enden: {rel!r}")
    full = folder / p
    if not full.is_file():
        raise ManifestError(f"einstiegspunkt {rel!r} existiert nicht")
    return full


def load(folder: Path) -> Manifest:
    name = folder.name
    if not NAME_RE.match(name):
        raise ManifestError(f"Ungültiger Skriptname: {name!r}")
    mf = folder / MANIFEST_FILE
    if not mf.is_file():
        for ep in DEFAULT_ENTRYPOINTS:
            if (folder / ep).is_file():
                return Manifest(name=name, einstiegspunkt=ep)
        raise ManifestError(f"Skript {name!r} hat weder {MANIFEST_FILE} noch "
                            f"{' oder '.join(DEFAULT_ENTRYPOINTS)}")
    try:
        raw = yaml.safe_load(mf.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ManifestError(f"{MANIFEST_FILE} von {name!r} ist kein gültiges YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ManifestError(f"{MANIFEST_FILE} von {name!r} muss ein Objekt sein")
    unknown = set(raw) - _KNOWN
    if unknown:
        raise ManifestError(f"Unbekannte Felder in {MANIFEST_FILE} von {name!r}: {', '.join(sorted(unknown))}")

    entry = str(raw.get("einstiegspunkt") or "")
    if not entry:
        entry = next((ep for ep in DEFAULT_ENTRYPOINTS if (folder / ep).is_file()), "")
    _entry_ok(folder, entry)

    neustart = str(raw.get("neustart") or "nie").strip().lower()
    if neustart not in RESTART_POLICIES:
        raise ManifestError(f"neustart muss {', '.join(RESTART_POLICIES)} sein, nicht {neustart!r}")
    try:
        max_neustarts = int(raw.get("max_neustarts", 5))
    except (TypeError, ValueError) as exc:
        raise ManifestError("max_neustarts muss eine Zahl sein") from exc
    ausloeser = raw.get("ausloeser") or []
    if not isinstance(ausloeser, list) or not all(isinstance(a, str) for a in ausloeser):
        raise ManifestError("ausloeser muss eine Liste von Texten sein")
    autostart = raw.get("autostart", False)
    if not isinstance(autostart, bool):
        raise ManifestError("autostart muss true oder false sein")

    zeitplan = str(raw.get("zeitplan") or "").strip()
    if zeitplan:
        from .cron import CronError, parse as parse_cron
        try:
            parse_cron(zeitplan)
        except CronError as exc:
            raise ManifestError(f"zeitplan von {name!r}: {exc}") from exc
    test = str(raw.get("test") or "")
    if test:
        _entry_ok(folder, test)
    richtung = str(raw.get("messwert_richtung") or "hoch").strip().lower()
    if richtung not in DIRECTIONS:
        raise ManifestError("messwert_richtung muss hoch oder niedrig sein")
    try:
        abstand = float(raw.get("messwert_abstand") or 0)
    except (TypeError, ValueError) as exc:
        raise ManifestError("messwert_abstand muss eine Zahl sein") from exc
    if not 0 <= abstand < 1e9:
        raise ManifestError("messwert_abstand darf nicht negativ sein")
    try:
        test_timeout = max(5, int(raw.get("test_timeout", 300)))
    except (TypeError, ValueError) as exc:
        raise ManifestError("test_timeout muss eine Zahl sein") from exc

    limits = raw.get("limits") or {}
    if not isinstance(limits, dict) or set(limits) - set(LIMIT_KEYS) \
            or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in limits.values()):
        raise ManifestError(f"limits muss ein Objekt mit {', '.join(LIMIT_KEYS)} (ganze Zahlen ≥ 0) sein")

    return Manifest(
        name=name,
        einstiegspunkt=entry,
        ziel=str(raw.get("ziel") or ""),
        messwert=str(raw.get("messwert") or ""),
        autostart=autostart,
        zeitplan=zeitplan,
        neustart=neustart,
        max_neustarts=max(0, max_neustarts),
        ausloeser=ausloeser,
        test=test,
        messwert_richtung=richtung,
        messwert_abstand=abstand,
        test_timeout=test_timeout,
        limits=limits,
        hat_manifest=True,
    )
