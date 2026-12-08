"""Typed configuration loader for NUVOS."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
DATA_DIR = ROOT_DIR / "data"
LOGS_DIR = ROOT_DIR / "logs"
VENDOR_MCP_DIR = ROOT_DIR / "vendor" / "Windows-MCP"
MACROS_FILE = CONFIG_DIR / "macros.json"
MEMORY_DB = DATA_DIR / "nuvos_memory.db"


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _as_float(value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


@dataclass
class NuvosSettings:
    """Runtime settings for NUVOS loaded from environment and .env."""

    root_dir: Path = ROOT_DIR
    config_dir: Path = CONFIG_DIR
    data_dir: Path = DATA_DIR
    logs_dir: Path = LOGS_DIR
    vendor_mcp_dir: Path = VENDOR_MCP_DIR
    macros_file: Path = MACROS_FILE
    memory_db: Path = MEMORY_DB

    # LLM Router
    llm_provider: Literal["gemini", "ollama"] = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash"
    gemini_fallback_models: tuple[str, ...] = (
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.1-flash-lite",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-4-carbon",
    )
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"

    # Windows-MCP Backend
    windows_mcp_transport: Literal["stdio", "streamable-http"] = "stdio"
    windows_mcp_http_url: str = "http://localhost:8000/mcp/"
    windows_mcp_control: bool = False

    # STT (faster-whisper)
    stt_model: str = "base"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"

    # TTS (edge-tts)
    tts_voice: str = "en-US-AndrewMultilingualNeural"
    barge_in_enabled: bool = True

    # Wake word & hotkeys
    wake_word_enabled: bool = True
    wake_word_phrase: str = "nuvos"
    wake_word_engine: Literal["auto", "openwakeword", "whisper"] = "auto"
    wake_word_model_path: str = ""

    # Safety & Logging
    safety_confirm_timeout: float = 8.0
    log_level: str = "INFO"

    # Phone-Call Voice Engine (Gemini Live + Twilio)
    owner_name: str = "Abdullah"
    owner_phone_number: str = ""
    gemini_live_model: str = "gemini-4-live"
    gemini_live_voice: str = "Puck"
    phone_vad_prefix_padding_ms: int = 80
    phone_vad_silence_ms: int = 500
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    twilio_public_url: str = ""
    phone_bridge_host: str = "0.0.0.0"
    phone_bridge_port: int = 8080
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str = ""

    # Extra runtime limits
    max_tool_steps: int = 10
    history_turns: int = 12
    env_loaded_from: Path | None = field(default=None)

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir.mkdir(parents=True, exist_ok=True)

    @property
    def windows_mcp_executable(self) -> Path:
        return self.vendor_mcp_dir / ".venv" / "Scripts" / "windows-mcp.exe"

    @property
    def cloudflared_executable(self) -> Path:
        return self.root_dir / "vendor" / "cloudflared.exe"


def reload_settings() -> NuvosSettings:
    """Reload settings from .env and process environment."""
    env_path = ROOT_DIR / ".env"
    loaded_from: Path | None = None
    if env_path.exists():
        load_dotenv(env_path, override=True)
        loaded_from = env_path

    provider_raw = (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()
    provider: Literal["gemini", "ollama"] = "ollama" if provider_raw == "ollama" else "gemini"

    transport_raw = (os.getenv("WINDOWS_MCP_TRANSPORT") or "stdio").strip().lower()
    transport: Literal["stdio", "streamable-http"] = (
        "streamable-http" if transport_raw == "streamable-http" else "stdio"
    )

    wake_engine_raw = (os.getenv("WAKE_WORD_ENGINE") or "auto").strip().lower()
    wake_engine: Literal["auto", "openwakeword", "whisper"] = (
        wake_engine_raw if wake_engine_raw in {"auto", "openwakeword", "whisper"} else "auto"
    )

    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    raw_fallbacks = os.getenv("GEMINI_FALLBACK_MODELS")
    if raw_fallbacks is not None and raw_fallbacks.strip():
        fallback_models = tuple(m.strip() for m in raw_fallbacks.split(",") if m.strip())
    else:
        fallback_models = (
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.1-flash-lite",
            "gemini-4-hydrogen",
            "gemini-4-neon",
            "gemini-4-carbon",
        )

    settings = NuvosSettings(
        llm_provider=provider,
        gemini_api_key=gemini_key,
        gemini_model=(os.getenv("GEMINI_MODEL") or "gemini-3.5-flash").strip(),
        gemini_fallback_models=fallback_models,
        ollama_base_url=(os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434").strip().rstrip("/"),
        ollama_model=(os.getenv("OLLAMA_MODEL") or "qwen2.5:7b").strip(),
        windows_mcp_transport=transport,
        windows_mcp_http_url=(os.getenv("WINDOWS_MCP_HTTP_URL") or "http://localhost:8000/mcp/").strip(),
        windows_mcp_control=_as_bool(os.getenv("WINDOWS_MCP_CONTROL"), False),
        stt_model=(os.getenv("STT_MODEL") or "base").strip(),
        stt_device=(os.getenv("STT_DEVICE") or "cpu").strip(),
        stt_compute_type=(os.getenv("STT_COMPUTE_TYPE") or "int8").strip(),
        tts_voice=(os.getenv("TTS_VOICE") or "en-US-AndrewMultilingualNeural").strip(),
        barge_in_enabled=_as_bool(os.getenv("BARGE_IN_ENABLED"), True),
        wake_word_enabled=_as_bool(os.getenv("WAKE_WORD_ENABLED"), True),
        wake_word_phrase=(os.getenv("WAKE_WORD_PHRASE") or "nuvos").strip().lower(),
        wake_word_engine=wake_engine,
        wake_word_model_path=(os.getenv("WAKE_WORD_MODEL_PATH") or "").strip(),
        safety_confirm_timeout=_as_float(os.getenv("SAFETY_CONFIRM_TIMEOUT"), 8.0),
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        owner_name=(os.getenv("OWNER_NAME") or "Abdullah").strip(),
        owner_phone_number=(os.getenv("OWNER_PHONE_NUMBER") or "").strip(),
        gemini_live_model=(os.getenv("GEMINI_LIVE_MODEL") or "gemini-4-live").strip(),
        gemini_live_voice=(os.getenv("GEMINI_LIVE_VOICE") or "Puck").strip(),
        phone_vad_prefix_padding_ms=_as_int(os.getenv("PHONE_VAD_PREFIX_PADDING_MS"), 80),
        phone_vad_silence_ms=_as_int(os.getenv("PHONE_VAD_SILENCE_MS"), 500),
        twilio_account_sid=(os.getenv("TWILIO_ACCOUNT_SID") or "").strip(),
        twilio_auth_token=(os.getenv("TWILIO_AUTH_TOKEN") or "").strip(),
        twilio_from_number=(os.getenv("TWILIO_FROM_NUMBER") or "").strip(),
        twilio_public_url=(os.getenv("TWILIO_PUBLIC_URL") or "").strip().rstrip("/"),
        phone_bridge_host=(os.getenv("PHONE_BRIDGE_HOST") or "0.0.0.0").strip(),
        phone_bridge_port=_as_int(os.getenv("PHONE_BRIDGE_PORT"), 8080),
        ntfy_server=(os.getenv("NTFY_SERVER") or "https://ntfy.sh").strip().rstrip("/"),
        ntfy_topic=(os.getenv("NTFY_TOPIC") or "").strip(),
        env_loaded_from=loaded_from,
    )
    settings.ensure_directories()
    return settings


@lru_cache(maxsize=1)
def get_settings() -> NuvosSettings:
    """Return cached settings singleton."""
    return reload_settings()
