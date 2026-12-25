"""Konfiguration: config/controller.toml (+ config/secrets.toml, gitignored)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import HOME, ROOT
from .approvals import FreigabeConfig
from .updater import AktualisierungConfig
from .hardware import HardwareConfig, KameraConfig, LautsprecherConfig, MikrofonConfig, STTConfig
from .tts import TTSConfig
from .vision import VisionConfig
from .internet import InternetConfig
from .mount import MountConfig
from .sicherung import SicherungConfig, aus_raw as sicherung_aus_raw
from .verbund import VerbundConfig, gueltiger_name, verbund_from_raw


@dataclass
class LLMLimits:
    requests_per_minute: int = 0
    requests_per_hour: int = 0
    requests_per_day: int = 0
    tokens_per_minute: int = 0
    tokens_per_hour: int = 0
    tokens_per_day: int = 0


PROVIDERS = ("openai_compatible", "openrouter", "anthropic", "google", "fake")
PROVIDER_ALIASES = {"openai": "openai_compatible"}
DEFAULT_URLS = {
    "openai_compatible": "http://localhost:11434/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai",
    "anthropic": "",
    "fake": "",
}
REASONING_EFFORT_VALUES = ("", "off", "low", "medium", "high", "max")
TEMPERATURE_AUTO = "auto"


def valid_effort(value) -> str:
    """Unbekannte Stufen werden zu "" (Anbieter-Standard)."""
    s = str(value or "").strip().lower()
    return s if s in REASONING_EFFORT_VALUES else ""


def valid_temperature(value):
    """ "auto" (Parameter nicht senden) oder eine Zahl in 0.0..2.0."""
    if value is None:
        return TEMPERATURE_AUTO
    if isinstance(value, str):
        s = value.strip().lower()
        if not s or s == TEMPERATURE_AUTO:
            return TEMPERATURE_AUTO
        value = s.replace(",", ".")
    try:
        return max(0.0, min(float(value), 2.0))
    except (TypeError, ValueError):
        return TEMPERATURE_AUTO


@dataclass
class LLMConfig:
    """Eine LLM-Konfiguration (Default oder Fallback; Funktionsumfang wie ein jarvis-LLM-Profil)."""

    provider: str = "fake"
    aktiv: bool = True           # [llm]: Hauptschalter für das ganze LLM; [llm_fallback]: Fallback nutzen
    model: str = ""              # leer oder abweichend: bietet der Anbieter nur ein Modell, wird es genommen
    api_url: str = ""            # leer = Standard-URL des Anbieters
    api_key: str = ""            # aus config/secrets.toml
    system_prompt: str = ""
    reasoning_effort: str = ""   # "" | off | low | medium | high | max
    temperature: float | str = TEMPERATURE_AUTO  # "auto" = nicht senden
    prompt_tool_calling: bool = False  # Tools per Prompt statt Tool-API
    max_tokens: int = 16000
    timeout: float = 180.0
    cert_file: str = ""          # PEM-Anker: nur dieses Zertifikat wird akzeptiert
    cert_check_hostname: bool = True
    anthropic_fallbacks: bool = True
    bei_kontingent: bool = True  # nur [llm_fallback]: auch einspringen, wenn das Kontingent des Default-LLM erschöpft ist
    limits: LLMLimits = field(default_factory=LLMLimits)

    def __post_init__(self):
        prov = str(self.provider or "fake").strip().lower()
        prov = PROVIDER_ALIASES.get(prov, prov)
        if prov not in PROVIDERS:
            raise ValueError(f"Unbekannter LLM-Anbieter: {self.provider!r} (erlaubt: {', '.join(PROVIDERS)})")
        self.provider = prov
        self.api_url = (self.api_url or "").strip() or DEFAULT_URLS[prov]
        self.model = (self.model or "").strip()
        self.api_key = (self.api_key or "").strip()
        self.reasoning_effort = valid_effort(self.reasoning_effort)
        self.temperature = valid_temperature(self.temperature)
        self.max_tokens = max(256, min(int(self.max_tokens or 16000), 131072))
        self.timeout = max(10.0, min(float(self.timeout or 180), 1800.0))


LIMIT_KEYS = ("ram_mb", "cpu_s", "prozesse", "dateigroesse_mb", "nice")
SANDBOX_FIELDS = LIMIT_KEYS + ("selbst_max",)      # in der Oberfläche einstellbar (Konfiguration → System → Skripte)


@dataclass
class SandboxConfig:
    """Kernel-Limits je Skript (0 = unbegrenzt) und optional ein eigener Benutzer für die Skripte."""
    benutzer: str = ""             # "" = gleicher Benutzer wie der Controller; im Container "skript"
    ram_mb: int = 2048             # Adressraum je Prozess
    cpu_s: int = 0                 # CPU-Sekunden je Prozess (0 = unbegrenzt – Dauerläufer!)
    prozesse: int = 256            # Prozesse/Threads (nur mit eigenem Benutzer wirksam, gilt für alle Skripte)
    dateigroesse_mb: int = 1024    # größte schreibbare Datei
    nice: int = 10                 # CPU-Priorität (0 … 19, höher = nachrangiger)
    selbst_max: int = 100          # Notbremse: höchstens so viele selbst entwickelte Skripte (0 = keine Grenze)
    helfer_start: str = "/usr/local/sbin/ai-life-space-run"
    helfer_signal: str = "/usr/local/sbin/ai-life-space-signal"

    def __post_init__(self):
        for k in SANDBOX_FIELDS:
            v = getattr(self, k)
            if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).strip().lstrip("-").isdigit():
                raise ValueError(f"[sandbox] {k} muss eine ganze Zahl ≥ 0 sein, nicht {v!r}")
            setattr(self, k, max(0, int(v)))
        self.nice = min(self.nice, 19)


GEIST_FIELDS = ("eigene_ziele_pro_tag", "semantische_suche", "innensicht", "erzieher", "erzieher_sitzungen_pro_tag",
                "erzieher_wechsel", "vertretung", "vertretung_pro_tag")


@dataclass
class GeistConfig:
    """Grenzen der kognitiven Skripte. Durchgesetzt im Controller (``memory.erhoehen``), nicht im SDK –
    ein Skript kann sie weder umgehen noch selbst hochsetzen."""
    eigene_ziele_pro_tag: int = 10        # selbst gesetzte Ziele je Tag (Schutz vor Rückkopplungsschleifen)
    semantische_suche: bool = True        # Gedächtnissuche auch nach Bedeutung (lokales Einbettungsmodell, ~135 MB)
    innensicht: bool = False              # Innensicht-Kern (Qwen2.5-0.5B, ~1 GB Modell + ~1 GB Umgebung, ~1,3 GB RAM)
    erzieher: bool = False                # KI-Erzieher übernimmt die Bezugsperson-Rolle, wenn kein Mensch da ist
    erzieher_sitzungen_pro_tag: int = 2
    erzieher_wechsel: int = 5             # Nachrichten des Erziehers je Sitzung
    vertretung: bool | None = None        # KI-Vertretung des Menschen im Gespräch; nicht gesetzt = wie ``erzieher``
    vertretung_pro_tag: int = 4           # Gespräche der Vertretung je Tag

    def __post_init__(self):
        for feld, lo, hi in (("erzieher_sitzungen_pro_tag", 0, 12), ("erzieher_wechsel", 1, 12), ("vertretung_pro_tag", 0, 12)):
            try:
                wert = int(getattr(self, feld))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{feld} muss eine ganze Zahl sein") from exc
            if not lo <= wert <= hi:
                raise ValueError(f"{feld} muss zwischen {lo} und {hi} liegen")
            setattr(self, feld, wert)
        if self.vertretung is None:
            self.vertretung = self.erzieher
        for feld in ("semantische_suche", "innensicht", "erzieher", "vertretung"):
            wert = getattr(self, feld)
            if isinstance(wert, str):
                wert = wert.strip().lower() in ("1", "true", "ja", "an", "on")
            setattr(self, feld, bool(wert))
        try:
            self.eigene_ziele_pro_tag = int(self.eigene_ziele_pro_tag)
        except (TypeError, ValueError) as exc:
            raise ValueError("eigene_ziele_pro_tag muss eine ganze Zahl sein") from exc
        if not 0 <= self.eigene_ziele_pro_tag <= 200:
            raise ValueError("eigene_ziele_pro_tag muss zwischen 0 und 200 liegen")


NAME_HERKUNFT_MAX = 600


def name_herkunft(value) -> str:
    """Woher der Name kommt ([system] name_herkunft) – vom Menschen gepflegt, der Geist kennt es als festen Teil
    seiner Identität (nicht vom Gedächtnisabruf abhängig)."""
    return " ".join(str(value or "").split())[:NAME_HERKUNFT_MAX]


def system_name(value) -> str:
    """Name dieser Installation ([system] name, z. B. „KYMA“) – leer = ohne Namen."""
    return gueltiger_name(value, "Name der Installation") if str(value or "").strip() else ""


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8080


@dataclass
class Config:
    root: Path = ROOT
    life_space_dir: Path = HOME / "life-space"
    data_dir: Path = HOME / "data"
    runtime_dir: Path | None = None
    examples_dir: Path = ROOT / "examples"
    sdk_dir: Path = ROOT / "sdk"
    allow_unidentified: bool = False  # nur für Tests: IPC ohne Skript-Zuordnung erlauben
    llm: LLMConfig = field(default_factory=LLMConfig)
    llm_fallback: LLMConfig | None = None
    netzlaufwerk: MountConfig = field(default_factory=MountConfig)
    internet: InternetConfig = field(default_factory=InternetConfig)
    hardware: HardwareConfig = field(default_factory=HardwareConfig)
    freigabe: FreigabeConfig = field(default_factory=FreigabeConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    aktualisierung: AktualisierungConfig = field(default_factory=AktualisierungConfig)
    geist: GeistConfig = field(default_factory=GeistConfig)
    name: str = ""                    # [system] name: Name dieser Installation (Titel, Geist, Verbund)
    name_herkunft: str = ""           # [system] name_herkunft: woher der Name kommt (fester Teil der Identität)
    verbund: VerbundConfig = field(default_factory=VerbundConfig)
    sicherung: SicherungConfig = field(default_factory=SicherungConfig)
    web: WebConfig = field(default_factory=WebConfig)
    config_path: Path = HOME / "config" / "controller.toml"
    secrets_path: Path = HOME / "config" / "secrets.toml"

    def __post_init__(self):
        if self.runtime_dir is None:
            self.runtime_dir = default_runtime_dir()

    @property
    def venv_dir(self) -> Path:
        return self.data_dir / "venv"

    @property
    def git_dir(self) -> Path:
        return self.data_dir / "life-space.git"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "controller.sqlite"

    @property
    def ipc_dir(self) -> Path:
        # Eigenes Unterverzeichnis: nur dieses wird in die Sandbox gemountet.
        return self.runtime_dir / "ipc"

    @property
    def ipc_socket(self) -> Path:
        return self.ipc_dir / "ipc.sock"

    @property
    def admin_socket(self) -> Path:
        return self.runtime_dir / "admin.sock"


def default_runtime_dir() -> Path:
    system = Path("/run/ai-life-space")
    if system.is_dir() and os.access(system, os.W_OK):
        return system
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "ai-life-space"
    return Path("/tmp") / f"ai-life-space-{os.getuid()}"


def _path(value: str | None, default: Path) -> Path:
    if not value:
        return default
    p = Path(value).expanduser()
    return p if p.is_absolute() else HOME / p


def hardware_from_raw(raw: dict, secrets: dict) -> HardwareConfig:
    stt = dict(raw.get("stt", {}))
    stt["token"] = (secrets.get("stt") or {}).get("token", "") or stt.get("token", "")
    if stt.get("cert_file"):
        stt["cert_file"] = str(_path(stt["cert_file"], HOME))
    return HardwareConfig(mikrofon=MikrofonConfig(**raw.get("mikrofon", {})),
                          kamera=KameraConfig(**raw.get("kamera", {})),
                          lautsprecher=LautsprecherConfig(**raw.get("lautsprecher", {})),
                          stt=STTConfig(**stt), tts=TTSConfig(**raw.get("tts", {})),
                          vision=VisionConfig(**raw.get("vision", {})))


def internet_from_raw(section: dict, secrets: dict) -> InternetConfig:
    raw = dict(section or {})
    raw["suche_key"] = (secrets or {}).get("suche_key", "") or raw.get("suche_key", "")
    return InternetConfig(**raw)


def llm_from_raw(section: dict, secrets: dict) -> LLMConfig:
    raw = dict(section or {})
    if "base_url" in raw:  # alter Name
        raw.setdefault("api_url", raw.pop("base_url"))
    limits = LLMLimits(**raw.pop("limits", {}))
    raw["api_key"] = (secrets or {}).get("api_key", "") or raw.get("api_key", "")
    if raw.get("cert_file"):
        raw["cert_file"] = str(_path(raw["cert_file"], HOME))
    return LLMConfig(**raw, limits=limits)


def load(config_path: Path | None = None, secrets_path: Path | None = None) -> Config:
    config_path = config_path or HOME / "config" / "controller.toml"
    target_config = config_path
    if not config_path.exists() and config_path == HOME / "config" / "controller.toml":
        config_path = ROOT / "config" / "controller.example.toml"
    secrets_path = secrets_path or HOME / "config" / "secrets.toml"
    raw = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
    secrets = tomllib.loads(secrets_path.read_text()) if secrets_path.exists() else {}

    paths = raw.get("paths", {})
    llm = llm_from_raw(raw.get("llm", {}), secrets.get("llm", {}))
    fb_raw = raw.get("llm_fallback")
    llm_fallback = llm_from_raw(fb_raw, secrets.get("llm_fallback", {})) if fb_raw else None

    nl = dict(raw.get("netzlaufwerk", {}))
    nl.update({k: v for k, v in secrets.get("netzlaufwerk", {}).items()
               if k in ("benutzer", "passwort", "domain")})
    web = raw.get("web", {})

    return Config(
        life_space_dir=_path(paths.get("life_space"), HOME / "life-space"),
        data_dir=_path(paths.get("data"), HOME / "data"),
        runtime_dir=_path(paths.get("runtime"), default_runtime_dir()),
        llm=llm,
        llm_fallback=llm_fallback,
        netzlaufwerk=MountConfig(**nl),
        internet=internet_from_raw(raw.get("internet", {}), secrets.get("internet", {})),
        hardware=hardware_from_raw(raw, secrets),
        freigabe=FreigabeConfig.aus_raw(raw.get("freigabe", {})),
        aktualisierung=AktualisierungConfig(**raw.get("aktualisierung", {})),
        geist=GeistConfig(**{k: v for k, v in raw.get("geist", {}).items() if k in GEIST_FIELDS}),
        name=system_name((raw.get("system") or {}).get("name")),
        name_herkunft=name_herkunft((raw.get("system") or {}).get("name_herkunft")),
        verbund=verbund_from_raw(raw.get("verbund", {}), secrets.get("verbund", {})),
        sicherung=sicherung_aus_raw(raw.get("sicherung", {})),
        sandbox=SandboxConfig(**{"benutzer": os.environ.get("LIFESPACE_SANDBOX_BENUTZER", ""),
                                 **raw.get("sandbox", {})}),
        web=WebConfig(host=os.environ.get("LIFESPACE_WEB_HOST", web.get("host", "127.0.0.1")),
                      port=int(os.environ.get("LIFESPACE_WEB_PORT", web.get("port", 8080)))),
        config_path=target_config,
        secrets_path=secrets_path,
    )
