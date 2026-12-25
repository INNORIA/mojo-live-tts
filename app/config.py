"""Application configuration (environment variables, prefix ``MOJO_``)."""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_VOICE_DATA_URL = "https://s3.iz.io.vn/voice-data/voices.json"
DEFAULT_MODEL = "k2-fsa/OmniVoice"
DEFAULT_ASR_MODEL = "openai/whisper-large-v3-turbo"
MODEL_ID = "mojo-tts-1"
VALID_FORMATS = ("mp3", "wav", "flac", "opus", "aac", "pcm")


class ConfigError(RuntimeError):
    """Raised when configuration is invalid for the current environment."""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _load_dotenv_if_present() -> None:
    try:
        from dotenv import load_dotenv
    except Exception:  # pragma: no cover - optional dependency
        return
    # Do not override variables that were explicitly exported (important for
    # tests and process managers).
    load_dotenv(override=False)


@dataclass
class Settings:
    """Runtime settings.

    Tests can build this dataclass directly; production uses :meth:`from_env`.
    """

    env: str = "development"
    data_dir: Path = field(default_factory=lambda: Path("./data"))
    database_url: str | None = None

    secret_key: str = ""
    admin_username: str = "admin"
    admin_password: str = ""
    session_ttl_hours: int = 12
    cookie_secure: bool = False
    trust_proxy: bool = False
    cors_origins: list[str] = field(default_factory=list)

    engine: str = "omnivoice"
    omnivoice_model: str = DEFAULT_MODEL
    omnivoice_device: str | None = None
    omnivoice_dtype: str = "auto"
    omnivoice_enable_asr: bool = True
    omnivoice_asr_model: str = DEFAULT_ASR_MODEL
    omnivoice_asr_device: str | None = None
    fake_engine_delay_ms: int = 0

    max_text_chars: int = 5000
    default_format: str = "mp3"
    default_num_step: int | None = None
    default_speed: float | None = None
    tts_queue_timeout_seconds: float = 300.0
    ffmpeg_bin: str = "ffmpeg"

    voice_data_url: str = DEFAULT_VOICE_DATA_URL
    voice_sync_interval_seconds: int = 6 * 3600
    voice_sync_on_startup: bool = True
    voice_fetch_timeout_seconds: float = 60.0
    default_voice_id: str = ""
    voice_publish_file: str = ""
    voice_allow_unpublished_ids: bool = False

    audio_retention_days: int = 14
    cleanup_interval_seconds: int = 3600

    default_rate_limit_rpm: int = 60
    default_monthly_char_limit: int | None = None
    default_monthly_asr_seconds_limit: int | None = None
    default_monthly_llm_tokens_limit: int | None = None

    prewarm_voice_ids: list[str] = field(default_factory=list)
    asr_base_url: str = ""
    asr_model: str = "cohere"
    asr_max_file_bytes: int = 50 * 1024 * 1024
    llm_base_url: str = ""
    llm_model: str = "Qwen/Qwen3-14B-AWQ"
    internal_ai_key: str = ""
    ai_timeout_seconds: float = 120.0
    deploy_github_token: str = ""
    deploy_github_repo: str = "INNORIA/mojo-live-tts"
    deploy_github_workflow: str = "deploy.yml"

    metrics_token: str = ""
    enable_docs: bool = True
    log_level: str = "INFO"
    log_json: bool = False
    max_body_bytes: int = 128 * 1024
    public_base_url: str = ""

    @property
    def is_production(self) -> bool:
        return self.env.lower() in {"production", "prod"}

    # -- derived paths ---------------------------------------------------
    @property
    def resolved_data_dir(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()

    @property
    def audio_dir(self) -> Path:
        return self.resolved_data_dir / "audio"

    @property
    def cache_dir(self) -> Path:
        return self.resolved_data_dir / "cache"

    @property
    def voices_cache_dir(self) -> Path:
        return self.cache_dir / "voices"

    @property
    def raw_voices_file(self) -> Path:
        return self.cache_dir / "voices.json"

    @property
    def prompts_dir(self) -> Path:
        return self.resolved_data_dir / "prompts"

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite+aiosqlite:///{self.resolved_data_dir / 'mojo.db'}"

    @property
    def public_base(self) -> str:
        return self.public_base_url.rstrip("/")

    def ensure_dirs(self) -> None:
        for path in (
            self.resolved_data_dir,
            self.audio_dir,
            self.cache_dir,
            self.voices_cache_dir,
            self.prompts_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        if not self.admin_password:
            raise ConfigError(
                "MOJO_ADMIN_PASSWORD is required. Run ./scripts/dev.sh to generate a "
                "local .env, or set it explicitly."
            )
        if len(self.admin_password) < 8:
            raise ConfigError("MOJO_ADMIN_PASSWORD must be at least 8 characters")
        if self.is_production and not self.secret_key:
            raise ConfigError("MOJO_SECRET_KEY is required when MOJO_ENV=production")
        if not self.secret_key:
            self.secret_key = secrets.token_urlsafe(48)
            logger.warning(
                "MOJO_SECRET_KEY is not set; using an ephemeral key (sessions reset on restart)"
            )
        if len(self.secret_key) < 32:
            raise ConfigError("MOJO_SECRET_KEY must be at least 32 characters")
        if self.engine not in {"omnivoice", "fake"}:
            raise ConfigError("MOJO_ENGINE must be 'omnivoice' or 'fake'")
        if self.default_format not in VALID_FORMATS:
            raise ConfigError(f"MOJO_DEFAULT_FORMAT must be one of {VALID_FORMATS}")
        if not (100 <= self.max_text_chars <= 50000):
            raise ConfigError("MOJO_MAX_TEXT_CHARS must be between 100 and 50000")
        if self.tts_queue_timeout_seconds <= 0:
            raise ConfigError("MOJO_TTS_QUEUE_TIMEOUT_SECONDS must be positive")
        if self.default_num_step is not None and not 1 <= self.default_num_step <= 200:
            raise ConfigError("MOJO_DEFAULT_NUM_STEP must be between 1 and 200 or empty")
        if self.default_speed is not None and not 0.5 <= self.default_speed <= 1.5:
            raise ConfigError("MOJO_DEFAULT_SPEED must be between 0.5 and 1.5 or empty")
        if self.audio_retention_days < 0:
            raise ConfigError("MOJO_AUDIO_RETENTION_DAYS must be >= 0 (0 keeps audio forever)")
        if self.default_rate_limit_rpm < 1:
            raise ConfigError("MOJO_DEFAULT_RATE_LIMIT_RPM must be >= 1")
        if self.default_monthly_char_limit is not None and self.default_monthly_char_limit < 0:
            raise ConfigError("MOJO_DEFAULT_MONTHLY_CHAR_LIMIT must be >= 0 or empty")
        if self.default_monthly_asr_seconds_limit is not None and self.default_monthly_asr_seconds_limit < 0:
            raise ConfigError("MOJO_DEFAULT_MONTHLY_ASR_SECONDS_LIMIT must be >= 0 or empty")
        if self.default_monthly_llm_tokens_limit is not None and self.default_monthly_llm_tokens_limit < 0:
            raise ConfigError("MOJO_DEFAULT_MONTHLY_LLM_TOKENS_LIMIT must be >= 0 or empty")
        if self.asr_max_file_bytes < 1024:
            raise ConfigError("MOJO_ASR_MAX_FILE_BYTES must be >= 1024")
        if self.ai_timeout_seconds <= 0:
            raise ConfigError("MOJO_AI_TIMEOUT_SECONDS must be positive")
        if self.voice_sync_interval_seconds < 30:
            raise ConfigError("MOJO_VOICE_SYNC_INTERVAL_SECONDS must be >= 30")
        if self.session_ttl_hours < 1:
            raise ConfigError("MOJO_SESSION_TTL_HOURS must be >= 1")

    @classmethod
    def from_env(cls) -> "Settings":
        _load_dotenv_if_present()
        def _optional_int(name: str) -> int | None:
            raw = _env(name)
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} must be an integer or empty") from exc

        def _optional_float(name: str) -> float | None:
            raw = _env(name)
            if raw is None:
                return None
            try:
                return float(raw)
            except ValueError as exc:
                raise ConfigError(f"{name} must be a number or empty") from exc

        monthly_limit = _optional_int("MOJO_DEFAULT_MONTHLY_CHAR_LIMIT")
        asr_seconds_limit = _optional_int("MOJO_DEFAULT_MONTHLY_ASR_SECONDS_LIMIT")
        llm_tokens_limit = _optional_int("MOJO_DEFAULT_MONTHLY_LLM_TOKENS_LIMIT")
        default_num_step = _optional_int("MOJO_DEFAULT_NUM_STEP")
        default_speed = _optional_float("MOJO_DEFAULT_SPEED")
        data_dir = Path(_env("MOJO_DATA_DIR", "./data") or "./data")
        settings = cls(
            env=_env("MOJO_ENV", "development") or "development",
            data_dir=data_dir,
            database_url=_env("MOJO_DATABASE_URL"),
            secret_key=_env("MOJO_SECRET_KEY", "") or "",
            admin_username=_env("MOJO_ADMIN_USERNAME", "admin") or "admin",
            admin_password=_env("MOJO_ADMIN_PASSWORD", "") or "",
            session_ttl_hours=_env_int("MOJO_SESSION_TTL_HOURS", 12),
            cookie_secure=_env_bool("MOJO_COOKIE_SECURE", False),
            trust_proxy=_env_bool("MOJO_TRUST_PROXY", False),
            cors_origins=[
                origin.strip()
                for origin in (_env("MOJO_CORS_ORIGINS", "") or "").split(",")
                if origin.strip()
            ],
            engine=(_env("MOJO_ENGINE", "omnivoice") or "omnivoice").lower(),
            omnivoice_model=_env("MOJO_OMNIVOICE_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL,
            omnivoice_device=_env("MOJO_OMNIVOICE_DEVICE"),
            omnivoice_dtype=_env("MOJO_OMNIVOICE_DTYPE", "auto") or "auto",
            omnivoice_enable_asr=_env_bool("MOJO_OMNIVOICE_ENABLE_ASR", True),
            omnivoice_asr_model=_env("MOJO_OMNIVOICE_ASR_MODEL", DEFAULT_ASR_MODEL)
            or DEFAULT_ASR_MODEL,
            omnivoice_asr_device=_env("MOJO_OMNIVOICE_ASR_DEVICE"),
            fake_engine_delay_ms=_env_int("MOJO_FAKE_ENGINE_DELAY_MS", 0),
            max_text_chars=_env_int("MOJO_MAX_TEXT_CHARS", 5000),
            default_format=(_env("MOJO_DEFAULT_FORMAT", "mp3") or "mp3").lower(),
            default_num_step=default_num_step,
            default_speed=default_speed,
            tts_queue_timeout_seconds=_env_float("MOJO_TTS_QUEUE_TIMEOUT_SECONDS", 300.0),
            ffmpeg_bin=_env("MOJO_FFMPEG_BIN", "ffmpeg") or "ffmpeg",
            voice_data_url=_env("MOJO_VOICE_DATA_URL", DEFAULT_VOICE_DATA_URL)
            or DEFAULT_VOICE_DATA_URL,
            voice_sync_interval_seconds=_env_int("MOJO_VOICE_SYNC_INTERVAL_SECONDS", 6 * 3600),
            voice_sync_on_startup=_env_bool("MOJO_VOICE_SYNC_ON_STARTUP", True),
            voice_fetch_timeout_seconds=_env_float("MOJO_VOICE_FETCH_TIMEOUT_SECONDS", 60.0),
            default_voice_id=(_env("MOJO_DEFAULT_VOICE_ID", "") or "").strip(),
            voice_publish_file=(_env("MOJO_VOICE_PUBLISH_FILE", "") or "").strip(),
            voice_allow_unpublished_ids=_env_bool("MOJO_VOICE_ALLOW_UNPUBLISHED_ID", False),
            audio_retention_days=_env_int("MOJO_AUDIO_RETENTION_DAYS", 14),
            cleanup_interval_seconds=_env_int("MOJO_CLEANUP_INTERVAL_SECONDS", 3600),
            default_rate_limit_rpm=_env_int("MOJO_DEFAULT_RATE_LIMIT_RPM", 60),
            default_monthly_char_limit=monthly_limit,
            default_monthly_asr_seconds_limit=asr_seconds_limit,
            default_monthly_llm_tokens_limit=llm_tokens_limit,
            prewarm_voice_ids=[
                v.strip()
                for v in (_env("MOJO_PREWARM_VOICE_IDS", "") or "").split(",")
                if v.strip()
            ],
            asr_base_url=(_env("MOJO_ASR_BASE_URL", "") or "").rstrip("/"),
            asr_model=_env("MOJO_ASR_MODEL", "cohere") or "cohere",
            asr_max_file_bytes=_env_int("MOJO_ASR_MAX_FILE_BYTES", 50 * 1024 * 1024),
            llm_base_url=(_env("MOJO_LLM_BASE_URL", "") or "").rstrip("/"),
            llm_model=_env("MOJO_LLM_MODEL", "Qwen/Qwen3-14B-AWQ") or "Qwen/Qwen3-14B-AWQ",
            internal_ai_key=_env("MOJO_INTERNAL_AI_KEY", "") or "",
            ai_timeout_seconds=_env_float("MOJO_AI_TIMEOUT_SECONDS", 120.0),
            deploy_github_token=_env("MOJO_DEPLOY_GITHUB_TOKEN", "") or "",
            deploy_github_repo=_env("MOJO_DEPLOY_GITHUB_REPO", "INNORIA/mojo-live-tts")
            or "INNORIA/mojo-live-tts",
            deploy_github_workflow=_env("MOJO_DEPLOY_GITHUB_WORKFLOW", "deploy.yml")
            or "deploy.yml",
            metrics_token=_env("MOJO_METRICS_TOKEN", "") or "",
            enable_docs=_env_bool("MOJO_ENABLE_DOCS", True),
            log_level=(_env("MOJO_LOG_LEVEL", "INFO") or "INFO").upper(),
            log_json=_env_bool("MOJO_LOG_JSON", False),
            max_body_bytes=_env_int("MOJO_MAX_BODY_BYTES", 128 * 1024),
            public_base_url=_env("MOJO_PUBLIC_BASE_URL", "") or "",
        )
        settings.validate()
        return settings
