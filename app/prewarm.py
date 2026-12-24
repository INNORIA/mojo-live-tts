"""Startup prewarming of voice-clone prompts for ``MOJO_PREWARM_VOICE_IDS``.

A ``VoiceClonePrompt`` takes ~0.5–1s to build on the first use of a voice.
Creating those prompt files at startup (once, persisted in ``/data/prompts``)
removes that cold-start penalty from the first real TTS request.

Voices without a catalog transcript can optionally be transcribed through the
internal Cohere ASR service (``MOJO_ASR_BASE_URL``) when available.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.tts import prompt_cache_key_for
from app.voices import SampleUnavailableError

logger = logging.getLogger("mojo.prewarm")


async def _transcribe_sample(services: Any, path: Any, language: str | None) -> str | None:
    """Ask the internal ASR service for a reference transcript, best effort."""
    settings = services.settings
    base_url = (settings.asr_base_url or "").rstrip("/")
    if not base_url:
        return None
    headers = {}
    if settings.internal_ai_key:
        headers["Authorization"] = f"Bearer {settings.internal_ai_key}"
    try:
        raw = await asyncio.to_thread(path.read_bytes)
        files = {"file": (path.name or "sample.mp3", raw, "application/octet-stream")}
        data: dict[str, Any] = {"model": settings.asr_model}
        if language:
            data["language"] = language
        url = base_url if base_url.endswith("/transcriptions") else f"{base_url}/audio/transcriptions"
        response = await services.http.post(url, files=files, data=data, headers=headers)
        response.raise_for_status()
        text = str((response.json() or {}).get("text") or "").strip()
        return text or None
    except Exception as exc:
        logger.warning("Prewarm ASR transcript failed for %s: %s", path.name, exc)
        return None


async def prewarm_voices(services: Any) -> dict[str, Any]:
    """Prebuild cached clone prompts for configured voice ids.

    Returns counters ``{warmed, skipped, failed}``. Never raises: prewarming is
    an optimization and must not prevent the service from starting.
    """
    settings = services.settings
    voice_ids = list(settings.prewarm_voice_ids or [])
    if not voice_ids:
        return {"warmed": 0, "skipped": 0, "failed": 0}

    engine = services.engine
    stats = {"warmed": 0, "skipped": 0, "failed": 0}

    try:
        await asyncio.wait_for(
            engine._load_done.wait(), timeout=max(1.0, float(settings.tts_queue_timeout_seconds))
        )
    except asyncio.TimeoutError:
        logger.warning("Prewarm skipped: engine did not become ready in time")
        return stats

    if not engine.ready or not hasattr(engine.engine, "prewarm_prompt"):
        logger.info("Prewarm skipped: engine is not ready (%s)", engine.status)
        return stats

    for voice_id in voice_ids:
        voice_id = voice_id.strip()
        if not voice_id:
            continue
        try:
            voice = await services.catalog.get_voice(voice_id)
            if voice is None:
                logger.warning("Prewarm: voice %s not found in catalog", voice_id)
                stats["failed"] += 1
                continue
            if not voice.sample_url:
                logger.warning("Prewarm: voice %s has no reference sample", voice_id)
                stats["failed"] += 1
                continue
            try:
                sample_path = await services.catalog.sample_path(voice)
            except SampleUnavailableError as exc:
                logger.warning("Prewarm: sample unavailable for %s: %s", voice_id, exc)
                stats["failed"] += 1
                continue
            ref_text = voice.sample_text if voice.has_transcript else None
            if not ref_text and settings.asr_base_url:
                ref_text = await _transcribe_sample(
                    services, sample_path, voice.language_primary
                )
            key = prompt_cache_key_for(voice)
            created = await asyncio.to_thread(
                engine.engine.prewarm_prompt,
                prompt_cache_key=key,
                ref_audio_path=str(sample_path),
                ref_text=ref_text,
            )
            if created:
                stats["warmed"] += 1
            else:
                stats["skipped"] += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            stats["failed"] += 1
            logger.warning("Prewarm failed for voice %s: %s", voice_id, exc)

    logger.info("Prewarm finished: %s", stats)
    return stats
