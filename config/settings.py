"""Settings: defaults from config/settings.toml, personal overrides from
config/local_settings.toml (not committed). Unknown keys are rejected so typos
surface immediately instead of being silently ignored."""

from __future__ import annotations

import tomllib
from pathlib import Path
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
    num_ctx: int = Field(4096, ge=512, le=32768)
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
    max_rounds: int = Field(3, ge=1, le=6)        # model calls per request
    history_turns: int = Field(10, ge=1, le=50)   # past exchanges kept in context


class PcHelperSettings(_Strict):
    install_dir: str = "~/Jarvis"                 # where the old Jarvis (and its helper) is installed
    port: int = Field(8765, ge=1024, le=65535)
    timeout: float = Field(20.0, gt=0)
    start_if_missing: bool = True

    @property
    def install_path(self) -> Path:
        return Path(self.install_dir).expanduser()


class Paths(_Strict):
    root: Path = ROOT
    data: Path = ROOT / "data"
    logs: Path = ROOT / "data" / "logs"


class Settings(_Strict):
    ollama: OllamaSettings = OllamaSettings()
    assistant: AssistantSettings = AssistantSettings()
    agent: AgentSettings = AgentSettings()
    pc_helper: PcHelperSettings = PcHelperSettings()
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
    text = path.read_text(encoding="utf-8-sig")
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
