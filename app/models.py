"""OpenAI-compatible model catalog and alias resolution (TTS · ASR · LLM)."""

from __future__ import annotations

from typing import Any

from app.config import MODEL_ID, VALID_FORMATS
from app.errors import APIError
from app.tts import MODEL_ALIASES

MODEL_CREATED = 1735689600  # 2025-01-01T00:00:00Z (stable id for OpenAPI clients)

# Common OpenAI SDK model names accepted as aliases for the active unit.
ASR_OPENAI_ALIASES = frozenset({"whisper-1", "gpt-4o-transcribe", "gpt-4o-mini-transcribe"})
ASR_ALIASES = ASR_OPENAI_ALIASES | {
    "cohere",
    "cohere-transcribe-2",
    "cohere-transcribe-2.0-vllm",
}
LLM_OPENAI_ALIASES = frozenset(
    {
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-4.1-mini",
        "gpt-4.1-nano",
        "gpt-3.5-turbo",
        "o1",
        "o1-mini",
        "o3",
        "o3-mini",
        "o4-mini",
    }
)
LLM_ALIASES = LLM_OPENAI_ALIASES | {"qwen3-14b-awq", "qwen3-14b", "qwen3"}


def asr_model_id(settings: Any) -> str:
    """Active ASR model id from runtime settings."""
    return str(getattr(settings, "asr_model", "") or "cohere").strip() or "cohere"


def llm_model_id(settings: Any) -> str:
    """Active LLM model id from runtime settings."""
    return (
        str(getattr(settings, "llm_model", "") or "Qwen/Qwen3-14B-AWQ").strip()
        or "Qwen/Qwen3-14B-AWQ"
    )


def model_catalog(settings: Any) -> list[dict[str, Any]]:
    """Return the three active service models in OpenAI `list models` shape."""
    asr_id = asr_model_id(settings)
    llm_id = llm_model_id(settings)
    return [
        {
            "id": MODEL_ID,
            "object": "model",
            "created": MODEL_CREATED,
            "owned_by": "mojo",
            "name": "Mojo TTS 1",
            "description": (
                "OmniVoice-based multilingual TTS with automatic voice, voice design and "
                "voice cloning from the Mojo voice catalog."
            ),
            "service": "tts",
            "endpoint": "/v1/audio/speech",
            "modes": ["auto", "design", "clone"],
            "response_formats": list(VALID_FORMATS),
            "default_format": getattr(settings, "default_format", "mp3"),
            "max_text_chars": getattr(settings, "max_text_chars", 5000),
            "speed_range": [0.5, 1.5],
            "duration_range_seconds": [0.5, 300.0],
            "aliases": sorted(MODEL_ALIASES),
            "capabilities": {
                "tts": True,
                "voice_clone": True,
                "voice_design": True,
                "streaming": True,
                "streaming_endpoint": "/v1/tts/stream",
                "openai_compatible": "/v1/audio/speech",
                "billing_unit": "text_characters",
            },
        },
        {
            "id": asr_id,
            "object": "model",
            "created": MODEL_CREATED,
            "owned_by": "mojo",
            "name": "Mojo ASR (Cohere Transcribe 2.0)",
            "description": (
                "Cohere Transcribe 2.0 speech recognition served on vLLM; accepts the "
                "OpenAI audio transcriptions request/response format."
            ),
            "service": "asr",
            "endpoint": "/v1/audio/transcriptions",
            "response_formats": ["json", "text", "srt", "vtt", "verbose_json"],
            "aliases": sorted({asr_id} | ASR_ALIASES),
            "capabilities": {
                "asr": True,
                "streaming": False,
                "openai_compatible": "/v1/audio/transcriptions",
                "billing_unit": "audio_seconds",
            },
        },
        {
            "id": llm_id,
            "object": "model",
            "created": MODEL_CREATED,
            "owned_by": "mojo",
            "name": "Mojo LLM (Qwen3)",
            "description": (
                "Qwen3 chat completions served on vLLM with OpenAI-compatible JSON and "
                "SSE streaming responses."
            ),
            "service": "llm",
            "endpoint": "/v1/chat/completions",
            "aliases": sorted({llm_id} | LLM_ALIASES),
            "capabilities": {
                "chat": True,
                "streaming": True,
                "openai_compatible": "/v1/chat/completions",
                "billing_unit": "tokens",
            },
        },
    ]


def find_model(model_id: str, settings: Any) -> dict[str, Any] | None:
    """Resolve a model id or alias across all active services."""
    raw = str(model_id or "").strip().strip("/")
    if not raw:
        return None
    low = raw.lower()
    for item in model_catalog(settings):
        if raw == item["id"] or low == item["id"].lower():
            return item
        if low in {alias.lower() for alias in item.get("aliases", [])}:
            return item
    return None


def _resolve_model(value: Any, settings: Any, active: str, aliases: frozenset[str]) -> str:
    raw = str(value or "").strip()
    if not raw:
        return active
    if raw == active or raw.lower() in {active.lower()} | {a.lower() for a in aliases}:
        return active
    available = ", ".join(item["id"] for item in model_catalog(settings))
    raise APIError(
        404,
        "model_not_found",
        f"Model '{value}' does not exist. Available models: {available}.",
        type="not_found_error",
        param="model",
    )


def normalize_asr_model(value: Any, settings: Any) -> str:
    """Map an ASR model alias to the active ASR model, or raise 404."""
    return _resolve_model(value, settings, asr_model_id(settings), ASR_ALIASES)


def normalize_llm_model(value: Any, settings: Any) -> str:
    """Map an LLM model alias to the active LLM model, or raise 404."""
    return _resolve_model(value, settings, llm_model_id(settings), LLM_ALIASES)
