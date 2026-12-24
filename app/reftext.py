"""Reference-transcript resolution via the internal ASR service.

Some catalog providers (e.g. ElevenLabs voice-library) ship a reference sample
without a transcript. With ``MOJO_OMNIVOICE_ENABLE_ASR=0`` the local engine ASR
is disabled, but a unified deployment still has the internal Cohere ASR service
configured through ``MOJO_ASR_BASE_URL``. That service can transcribe the
reference sample once; the result is cached on disk so each voice/sample pair
is transcribed at most once.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any, Optional

from app.audio import write_atomic

logger = logging.getLogger("mojo.reftext")


def internal_asr_available(settings: Any) -> bool:
    """True when an internal ASR endpoint is configured for transcript recovery."""
    return bool((getattr(settings, "asr_base_url", "") or "").strip())


def transcript_cache_key(voice: Any) -> str:
    raw = f"{voice.id}|{voice.sample_sha256 or ''}|{voice.sample_url or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def transcript_cache_path(settings: Any, voice: Any) -> Path:
    return Path(settings.audio_dir) / "transcripts" / f"{transcript_cache_key(voice)}.txt"


async def read_cached_transcript(settings: Any, voice: Any) -> Optional[str]:
    path = transcript_cache_path(settings, voice)
    try:
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        return text.strip() or None
    except FileNotFoundError:
        return None
    except Exception as exc:
        logger.warning("Could not read cached transcript %s: %s", path.name, exc)
        return None


async def request_transcript(
    settings: Any, http: Any, sample_path: Path, language: Optional[str]
) -> Optional[str]:
    """Ask the configured internal ASR endpoint to transcribe one reference sample."""
    base_url = (settings.asr_base_url or "").rstrip("/")
    if not base_url or http is None:
        return None
    headers: dict[str, str] = {}
    if getattr(settings, "internal_ai_key", None):
        headers["Authorization"] = f"Bearer {settings.internal_ai_key}"
    raw = await asyncio.to_thread(sample_path.read_bytes)
    url = base_url if base_url.endswith("/transcriptions") else f"{base_url}/audio/transcriptions"

    async def _post(lang: Optional[str]) -> Optional[str]:
        files = {"file": (sample_path.name or "sample.mp3", raw, "application/octet-stream")}
        data: dict[str, Any] = {"model": settings.asr_model}
        if lang:
            data["language"] = lang
        response = await http.post(url, files=files, data=data, headers=headers)
        response.raise_for_status()
        text = str((response.json() or {}).get("text") or "").strip()
        return text or None

    try:
        return await _post(language)
    except Exception as exc:
        # Some ASR backends reject certain language codes (e.g. Cohere has no 'hi').
        # Retry once with auto-detection before giving up.
        if language:
            logger.info(
                "Internal ASR rejected language %s for %s (%s); retrying with auto-detect",
                language,
                sample_path.name,
                exc,
            )
            try:
                return await _post(None)
            except Exception as exc2:
                logger.warning("Internal ASR transcript failed for %s: %s", sample_path.name, exc2)
                return None
        logger.warning("Internal ASR transcript failed for %s: %s", sample_path.name, exc)
        return None


async def transcribe_reference(
    settings: Any,
    http: Any,
    voice: Any,
    sample_path: Path,
    *,
    language: Optional[str] = None,
) -> Optional[str]:
    """Return a reference transcript, using the on-disk cache when available."""
    cached = await read_cached_transcript(settings, voice)
    if cached:
        return cached
    text = await request_transcript(settings, http, sample_path, language or voice.language_primary)
    if not text:
        return None
    path = transcript_cache_path(settings, voice)
    try:
        await asyncio.to_thread(write_atomic, path, text.encode("utf-8"))
    except Exception as exc:
        logger.warning("Could not cache transcript %s: %s", path.name, exc)
    return text
