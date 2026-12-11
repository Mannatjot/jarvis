"""Settings: defaults from config/settings.toml, personal overrides from
config/local_settings.toml (not committed). Unknown keys are rejected so typos
surface immediately instead of being silently ignored."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
DEFAULT_FILE = CONFIG_DIR / "settings.toml"
LOCAL_FILE = CONFIG_DIR / "local_settings.toml"

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OllamaSettings(_Strict):
    url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:7b"
    num_ctx: int = Field(8192, ge=512, le=32768)
    temperature: float = Field(0.3, ge=0.0, le=2.0)
    keep_alive: str = "10m"
    connect_timeout: float = Field(3.0, gt=0)
    read_timeout: float = Field(120.0, gt=0)
    allow_remote: bool = False

    @model_validator(mode="after")
    def _local_only(self) -> "OllamaSettings":
        parsed = urlparse(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"ollama.url is not a valid http URL: {self.url!r}")
        if parsed.hostname not in LOCAL_HOSTS and not self.allow_remote:
            raise ValueError(
                f"ollama.url points to {parsed.hostname!r}, which is not this PC. "
                "Set ollama.allow_remote = true only if you really mean it."
            )
        return self


class AssistantSettings(_Strict):
    name: str = "JARVIS"


class AgentSettings(_Strict):
    max_rounds: int = Field(4, ge=1, le=6)        # model calls per request
    history_turns: int = Field(10, ge=1, le=50)   # past exchanges kept in context


class PcHelperSettings(_Strict):
    install_dir: str = "~/Jarvis"                 # where the old Jarvis (and its helper) is installed
    port: int = Field(8765, ge=1024, le=65535)
    timeout: float = Field(20.0, gt=0)
    start_if_missing: bool = True

    @property
    def install_path(self) -> Path:
        return Path(self.install_dir).expanduser()


class VoiceSettings(_Strict):
    # whisper: a sentence starting with "Jarvis" wakes it (works with any accent; costs CPU while people talk).
    # openwakeword: the "hey_jarvis" model below (cheapest, but it scored the user's voice 0.00-0.15).
    wake_engine: Literal["whisper", "openwakeword"] = "whisper"
    wake_whisper_model: str = "base"               # the model that checks the first words of each sentence
    wake_whisper_threads: int = Field(1, ge=1, le=16)  # 1 thread: ~1.1 CPU-seconds a check; 4 threads: ~3.6
    wake_window: float = Field(1.5, ge=0.5, le=4.0)   # seconds of a sentence checked for "Jarvis"
    wake_model: str = "hey_jarvis_v0.1"            # file in models/openwakeword (.onnx)
    wake_enabled: bool = True                      # off: summon with the tray icon or the hotkey instead
    wake_threshold: float = Field(0.5, gt=0, lt=1)
    wake_confirm: float = Field(0.3, ge=0, lt=1)   # scores from here up to wake_threshold: Whisper checks (0 = off)
    wake_threshold_busy: float = Field(0.5, gt=0, lt=1)  # to interrupt while JARVIS talks or thinks
    whisper_model: str = "small"                   # "base" is ~3x faster, a bit less accurate
    whisper_language: str = "en"                   # "" = auto-detect (slower)
    whisper_threads: int = Field(4, ge=1, le=16)
    whisper_beam_size: int = Field(1, ge=1, le=5)
    tts_voice: str = "en/en_GB/alan/medium/en_GB-alan-medium.onnx"   # under models/piper
    tts_speed: float = Field(1.0, ge=0.5, le=2.0)  # >1 is faster
    listen_timeout: float = Field(6.0, gt=0)       # seconds to start talking after the wake word
    follow_up: float = Field(5.0, ge=0)            # seconds to listen for a follow-up without the wake word
    end_silence: float = Field(0.8, gt=0)          # this much silence ends what you're saying
    max_utterance: float = Field(15.0, gt=0)
    earcons: bool = True                           # short tones when JARVIS starts/stops listening
    input_device: str | int | None = None          # None = the Windows default microphone
    output_device: str | int | None = None


class DesktopSettings(_Strict):
    emergency_hotkey: str = "ctrl+alt+q"     # stops whatever JARVIS is doing, from any app


class N8nSettings(_Strict):
    enabled: bool = True
    url: str = "http://127.0.0.1:5678"
    container: str = "n8n"                   # Docker container, used by scripts/setup_n8n.py
    token_file: str = "data/secrets/n8n_token"   # shared secret for webhooks both ways; never committed
    inbox_port: int = Field(8766, ge=1024, le=65535)   # n8n -> JARVIS notifications, on 127.0.0.1 only
    timeout: float = Field(30.0, gt=0)
    allow_remote: bool = False
    home_place: str = ""                     # your city, for "what's the weather" and the briefing
    country: str = ""                        # news region, e.g. IN; "" = from Windows' region setting
    currency: str = ""                       # e.g. INR; "" = from the country
    briefing_time: str = Field("", pattern=r"^$|^([01]?\d|2[0-3]):[0-5]\d$")   # "07:30" = spoken briefing daily
    phone: bool = False                      # push notifications to your phone through ntfy.sh
    mail_alerts: bool = True                 # tell you when new important Gmail arrives (once Google is connected)
    event_reminder_minutes: int = Field(10, ge=0, le=120)   # warn before calendar events; 0 = off

    @model_validator(mode="after")
    def _local_only(self) -> "N8nSettings":
        parsed = urlparse(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"n8n.url {self.url!r} is not an http(s) address")
        if parsed.hostname not in LOCAL_HOSTS and not self.allow_remote:
            raise ValueError(f"n8n.url points to {parsed.hostname!r}, which is not this PC. "
                             "Set n8n.allow_remote = true only if you really mean it.")
        return self

    def token_path(self, root: Path) -> Path:
        p = Path(self.token_file).expanduser()
        return p if p.is_absolute() else root / p


class SearchSettings(_Strict):
    engine: Literal["searxng", "bing"] = "searxng"   # searxng: private, on this PC; Bing in the browser is the fallback
    url: str = "http://127.0.0.1:8888"
    container: str = "searxng"
    config_dir: str = "data/searxng"         # settings.yml with its secret key; never committed
    timeout: float = Field(12.0, gt=0)
    allow_remote: bool = False

    @model_validator(mode="after")
    def _local_only(self) -> "SearchSettings":
        parsed = urlparse(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"search.url {self.url!r} is not an http(s) address")
        if parsed.hostname not in LOCAL_HOSTS and not self.allow_remote:
            raise ValueError(f"search.url points to {parsed.hostname!r}, which is not this PC. "
                             "Set search.allow_remote = true only if you really mean it.")
        return self

    def config_path(self, root: Path) -> Path:
        p = Path(self.config_dir).expanduser()
        return p if p.is_absolute() else root / p


class BrowserSettings(_Strict):
    browser: Literal["brave", "chrome", "edge", "chromium"] = "brave"   # falls back to Chrome if not installed
    executable: str = ""                     # full path to the browser, if it isn't found automatically
    show_window: bool = True                 # see what JARVIS does in its browser
    profile_dir: str = "data/browser-profile"   # relative to the project folder; NOT your Chrome profile
    downloads_dir: str = "~/Downloads/JARVIS"
    max_read_chars: int = Field(2500, ge=500, le=20000)   # page text given to the model at once
    nav_timeout: float = Field(25.0, gt=0)
    allow_local_pages: bool = False          # let the AI open localhost / home-network pages (tests only)

    def profile_path(self, root: Path) -> Path:
        p = Path(self.profile_dir).expanduser()
        return p if p.is_absolute() else root / p

    def downloads_path(self) -> Path:
        return Path(self.downloads_dir).expanduser()


class UiSettings(_Strict):
    """The floating orb (main.py background)."""
    hide_after: float = Field(10, ge=2)            # seconds idle before the orb fades out
    summon_hotkey: str = "ctrl+alt+j"              # "" = none
    speak_typed_replies: bool = False              # typed commands get a written answer only
    avatar_size: int = Field(96, ge=48, le=240)


class MemorySettings(_Strict):
    enabled: bool = True
    file: str = ""                           # "" = memory.db in the data folder; never leaves this PC
    log_conversations: bool = True           # keep every exchange (secrets hidden) for "what did we do yesterday"
    prompt_chars: int = Field(1200, ge=0, le=4000)   # how much of it the AI sees in every request

    def path(self, root: Path, data: Path) -> Path:
        if not self.file:
            return data / "memory.db"
        p = Path(self.file).expanduser()
        return p if p.is_absolute() else root / p


class Paths(_Strict):
    root: Path = ROOT
    data: Path = ROOT / "data"
    logs: Path = ROOT / "data" / "logs"
    models: Path = ROOT / "models"


class Settings(_Strict):
    ollama: OllamaSettings = OllamaSettings()
    assistant: AssistantSettings = AssistantSettings()
    agent: AgentSettings = AgentSettings()
    pc_helper: PcHelperSettings = PcHelperSettings()
    voice: VoiceSettings = VoiceSettings()
    desktop: DesktopSettings = DesktopSettings()
    browser: BrowserSettings = BrowserSettings()
    search: SearchSettings = SearchSettings()
    n8n: N8nSettings = N8nSettings()
    memory: MemorySettings = MemorySettings()
    ui: UiSettings = UiSettings()
    paths: Paths = Paths()


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class SettingsError(ValueError):
    """A settings file can't be read or has invalid values. The message is user-readable."""


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    # utf-8-sig: accept files saved with a byte-order mark (PowerShell, some editors)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:     # e.g. saved as ANSI by an old editor
        raise SettingsError(f"{path} can't be read (save it as UTF-8): {e}") from e
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{path} is not valid TOML: {e}") from e


def load_settings(default_file: Path = DEFAULT_FILE, local_file: Path = LOCAL_FILE) -> Settings:
    """Load settings. Raises SettingsError with a readable message on a bad file or value."""
    data = _merge(_read(default_file), _read(local_file))
    try:
        return Settings.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
        raise SettingsError(f"Invalid settings ({default_file.name} / {local_file.name}): {problems}") from e
