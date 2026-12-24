"""Pydantic request/response schemas."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.timeutil import to_utc_naive

ResponseFormat = Literal["mp3", "wav", "flac", "opus", "aac", "pcm"]
_LANGUAGE_RE = re.compile(r"^[A-Za-z][A-Za-z _-]{1,31}$")


class GenerationOptions(BaseModel):
    """Optional OmniVoice generation overrides (see docs/generation-parameters.md)."""

    model_config = ConfigDict(extra="forbid")

    num_step: Optional[int] = Field(None, ge=1, le=200, description="Diffusion steps (default 32; lower = faster).")
    guidance_scale: Optional[float] = Field(None, ge=0.0, le=20.0, description="Classifier-free guidance (default 2.0).")
    t_shift: Optional[float] = Field(None, ge=0.0, le=2.0, description="Time-step shift (default 0.1).")
    layer_penalty_factor: Optional[float] = Field(None, ge=0.0, le=50.0)
    position_temperature: Optional[float] = Field(None, ge=0.0, le=50.0)
    class_temperature: Optional[float] = Field(None, ge=0.0, le=50.0)
    denoise: Optional[bool] = Field(None, description="Enable reference-audio denoising (default true).")
    preprocess_prompt: Optional[bool] = None
    postprocess_output: Optional[bool] = None
    audio_chunk_duration: Optional[float] = Field(None, ge=1.0, le=60.0)
    audio_chunk_threshold: Optional[float] = Field(None, ge=1.0, le=600.0)
    pad_duration: Optional[float] = Field(None, ge=0.0, le=5.0)
    fade_duration: Optional[float] = Field(None, ge=0.0, le=5.0)
    normalize_text: Optional[bool] = Field(
        None,
        description="Text normalization (numbers, dates, units). Enabled by default; set false to read raw text.",
    )

    def engine_options(self) -> dict[str, Any]:
        data = self.model_dump(exclude_none=True)
        return data


def _strip_required(value: str, name: str) -> str:
    text = (value or "").replace("\x00", " ").strip()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


def _clean_optional(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = value.replace("\x00", " ").strip()
    return text or None


def _clean_language(value: Optional[str]) -> Optional[str]:
    text = _clean_optional(value)
    if text is None or text.lower() == "auto":
        return None
    if not _LANGUAGE_RE.match(text):
        raise ValueError("language must be a language code like 'vi', 'en' or a full name like 'Vietnamese'")
    return text


class TTSRequestIn(BaseModel):
    """Native Mojo TTS request (`POST /v1/tts`, `/api/user/tts`, `/api/admin/playground/tts`)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "model": "mojo-tts-1",
                "text": "Xin chào, đây là Mojo TTS.",
                "voice_id": "000ed103-4f38-56bf-a455-76e33ca09484",
                "language": "vi",
                "response_format": "mp3",
                "speed": 1.0,
            }
        },
    )

    model: str = Field("mojo-tts-1", description="Model id; `mojo-tts-1` (aliases: `omnivoice`, `tts-1`, `tts-1-hd`).")
    text: str = Field(..., description="Text to synthesize (1..MOJO_MAX_TEXT_CHARS characters).")
    voice_id: Optional[str] = Field(None, description="Catalog voice id. Mutually exclusive with `instruct`.")
    instruct: Optional[str] = Field(None, max_length=500, description="Voice design description. Mutually exclusive with `voice_id`.")
    language: Optional[str] = Field(None, description="Language code or name (e.g. `vi`, `en`, `Vietnamese`). Omit for `auto`.")
    response_format: ResponseFormat = Field("mp3", description="Audio container/codec.")
    speed: Optional[float] = Field(None, ge=0.5, le=1.5, description="Speaking speed (0.5..1.5); omitted uses the server default (1.0 unless configured). Ignored when `duration` is set.")
    duration: Optional[float] = Field(None, ge=0.5, le=300.0, description="Target duration in seconds (takes precedence over speed).")
    options: GenerationOptions = Field(default_factory=GenerationOptions, description="Advanced OmniVoice generation overrides.")

    @field_validator("text")
    @classmethod
    def _v_text(cls, value: str) -> str:
        return _strip_required(value, "text")

    @field_validator("voice_id")
    @classmethod
    def _v_voice_id(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)

    @field_validator("instruct")
    @classmethod
    def _v_instruct(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)

    @field_validator("language")
    @classmethod
    def _v_language(cls, value: Optional[str]) -> Optional[str]:
        return _clean_language(value)

    @field_validator("model")
    @classmethod
    def _v_model(cls, value: str) -> str:
        return _strip_required(value, "model")

    @model_validator(mode="after")
    def _v_modes(self) -> "TTSRequestIn":
        if self.voice_id and self.instruct:
            raise ValueError("voice_id and instruct are mutually exclusive")
        return self


class OpenAISpeechIn(BaseModel):
    """OpenAI-compatible speech request (`POST /v1/audio/speech`)."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "example": {
                "model": "mojo-tts-1",
                "input": "Hello from Mojo TTS.",
                "voice": "auto",
                "response_format": "mp3",
                "speed": 1.0,
            }
        },
    )

    model: Optional[str] = Field(None, description="Optional model name (OpenAI aliases accepted).")
    input: str = Field(..., description="Text to synthesize.")
    voice: str = Field("auto", max_length=600, description="`auto`, `design`, `design:<instruct>`, or a catalog `voice_id`.")
    response_format: ResponseFormat = Field("mp3")
    speed: Optional[float] = Field(None, ge=0.5, le=1.5)
    instructions: Optional[str] = Field(None, max_length=500, description="Voice design instructions (used with `voice=design` / `design:...`).")
    language: Optional[str] = Field(None)
    duration: Optional[float] = Field(None, ge=0.5, le=300.0)
    options: GenerationOptions = Field(default_factory=GenerationOptions)

    @field_validator("input")
    @classmethod
    def _v_input(cls, value: str) -> str:
        return _strip_required(value, "input")

    @field_validator("voice")
    @classmethod
    def _v_voice(cls, value: str) -> str:
        return _strip_required(value, "voice")

    @field_validator("instructions")
    @classmethod
    def _v_instructions(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)

    @field_validator("language")
    @classmethod
    def _v_language(cls, value: Optional[str]) -> Optional[str]:
        return _clean_language(value)


# ---------------------------------------------------------------------------
# Voice catalog
# ---------------------------------------------------------------------------


class VoiceSampleOut(BaseModel):
    url: Optional[str] = None
    playback_url: Optional[str] = None
    preview_url: Optional[str] = None
    media_type: Optional[str] = None
    duration_seconds: Optional[float] = None
    byte_size: Optional[int] = None
    has_transcript: bool = False
    sha256: Optional[str] = None


class VoiceRankingEntryOut(BaseModel):
    rank: Optional[int] = None
    share: Optional[float] = None
    delta: Optional[int] = None
    computed_at: Optional[str] = None


class VoiceRankingOut(BaseModel):
    all: Optional[VoiceRankingEntryOut] = None
    d7: Optional[VoiceRankingEntryOut] = Field(None, alias="7d")
    model_config = ConfigDict(populate_by_name=True)


class VoiceOut(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    language: Optional[str] = None
    languages: dict[str, Any] = Field(default_factory=dict)
    gender: Optional[str] = None
    accent: Optional[dict[str, Any]] = None
    provider: Optional[str] = None
    provider_variant: Optional[str] = None
    styles: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    sample: VoiceSampleOut
    cloneable: bool
    ranking: VoiceRankingOut = Field(default_factory=VoiceRankingOut)


class VoiceListOut(BaseModel):
    object: Literal["list"] = "list"
    data: list[VoiceOut]
    total: int
    limit: int
    offset: int
    has_more: bool
    default_voice_id: Optional[str] = None


class FacetValueOut(BaseModel):
    value: str
    count: int


class AccentFacetOut(BaseModel):
    country: Optional[str] = None
    region: Optional[str] = None
    count: int


class VoiceFacetsOut(BaseModel):
    total: int
    cloneable: int
    languages: list[FacetValueOut]
    genders: list[FacetValueOut]
    providers: list[FacetValueOut]
    accents: list[AccentFacetOut]
    styles: list[FacetValueOut]
    tags: list[FacetValueOut]


# ---------------------------------------------------------------------------
# Auth / admin / user
# ---------------------------------------------------------------------------


class AdminLoginIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)


class UserLoginIn(BaseModel):
    api_key: str = Field(..., min_length=8, max_length=200)


class KeyCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=100)
    expires_at: Optional[datetime] = Field(None, description="ISO-8601 expiry (UTC if no timezone).")
    expires_in_days: Optional[int] = Field(None, ge=1, le=3650, description="Alternative to expires_at.")
    rate_limit_rpm: Optional[int] = Field(None, ge=1, le=100000, description="Requests per minute (default from server).")
    monthly_char_limit: Optional[int] = Field(None, ge=1, description="TTS characters per UTC month; null = unlimited.")
    monthly_asr_seconds_limit: Optional[int] = Field(None, ge=1, description="ASR audio seconds per UTC month; null = unlimited.")
    monthly_llm_tokens_limit: Optional[int] = Field(None, ge=1, description="LLM input+output tokens per UTC month; null = unlimited.")
    notes: Optional[str] = Field(None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _v_name(cls, value: str) -> str:
        return _strip_required(value, "name")

    @field_validator("expires_at")
    @classmethod
    def _v_expires(cls, value: Optional[datetime]) -> Optional[datetime]:
        return to_utc_naive(value)

    @field_validator("notes")
    @classmethod
    def _v_notes(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)

    @model_validator(mode="after")
    def _v_expiry(self) -> "KeyCreateIn":
        if self.expires_at is not None and self.expires_in_days is not None:
            raise ValueError("provide either expires_at or expires_in_days, not both")
        return self


class RuntimeConfigIn(BaseModel):
    """Admin patch for ASR/LLM service units and TTS default speed knobs."""

    model_config = ConfigDict(extra="forbid")

    llm_mode: Optional[Literal["local", "external"]] = None
    llm_model: Optional[str] = Field(None, max_length=150)
    llm_external_base_url: Optional[str] = Field(None, max_length=500)
    asr_model: Optional[str] = Field(None, max_length=150)
    llm_gpu_utilization: Optional[float] = Field(None, ge=0.05, le=0.95)
    asr_gpu_utilization: Optional[float] = Field(None, ge=0.05, le=0.95)
    default_num_step: Optional[int] = Field(None, ge=1, le=200)
    default_speed: Optional[float] = Field(None, ge=0.5, le=1.5)
    deploy: bool = Field(
        False,
        description="Dispatch GitHub Actions to recreate local ASR/LLM containers with the new models.",
    )


class KeyUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, min_length=1, max_length=100)
    expires_at: Optional[datetime] = None
    rate_limit_rpm: Optional[int] = Field(None, ge=1, le=100000)
    monthly_char_limit: Optional[int] = Field(None, ge=1)
    monthly_asr_seconds_limit: Optional[int] = Field(None, ge=1)
    monthly_llm_tokens_limit: Optional[int] = Field(None, ge=1)
    notes: Optional[str] = Field(None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _v_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _strip_required(value, "name")

    @field_validator("expires_at")
    @classmethod
    def _v_expires(cls, value: Optional[datetime]) -> Optional[datetime]:
        return to_utc_naive(value)

    @field_validator("notes")
    @classmethod
    def _v_notes(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)


class KeyRevokeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(None, max_length=300)

    @field_validator("reason")
    @classmethod
    def _v_reason(cls, value: Optional[str]) -> Optional[str]:
        return _clean_optional(value)


class LoginOut(BaseModel):
    ok: bool = True
    csrf_token: str
    expires_at: str
    user: dict[str, Any]


class ErrorBody(BaseModel):
    code: str
    message: str
    type: str
    param: Optional[str] = None
    request_id: str


class ErrorEnvelope(BaseModel):
    error: ErrorBody
