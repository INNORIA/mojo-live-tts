"""TTS orchestration: idempotency, rate limits, quota, engine call and storage."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.audio import (
    EXTENSIONS,
    AudioEncodingError,
    audio_duration_seconds,
    encode_audio,
    write_atomic,
)
from app.db import APIKey, IdempotencyKey, TTSRequest
from app.engine import EngineError, EngineTimeoutError, EngineUnavailableError
from app.errors import APIError
from app.reftext import internal_asr_available, transcribe_reference
from app.schemas import OpenAISpeechIn, TTSRequestIn
from app.security import SlidingWindowLimiter
from app.timeutil import iso_utc, period_bounds, utcnow
from app.usage import quota_snapshot, quota_used
from app.voices import SampleUnavailableError, VoiceCatalog

logger = logging.getLogger("mojo.tts")

MODEL_ID = "mojo-tts-1"
MODEL_ALIASES = {"mojo-tts-1", "mojo-tts", "omnivoice", "tts-1", "tts-1-hd"}
_PLAIN_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def normalize_model(value: str | None) -> str:
    """Map accepted model names to the canonical model id or raise 404."""
    if value is None or not str(value).strip():
        return MODEL_ID
    raw = str(value).strip().lower()
    if raw in MODEL_ALIASES:
        return MODEL_ID
    raise APIError(
        404,
        "model_not_found",
        f"Model '{value}' does not exist. Available models: {MODEL_ID}.",
        type="not_found_error",
        param="model",
    )


def resolve_audio_path(settings: Any, audio_path: str | None) -> Path | None:
    """Resolve a stored relative audio path, refusing path traversal."""
    if not audio_path:
        return None
    root = settings.audio_dir.resolve()
    candidate = (root / audio_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def prompt_cache_key_for(voice: Any) -> str:
    """Stable, filesystem-safe prompt cache key for a catalog voice."""
    sha = (voice.sample_sha256 or "").strip().lower()
    raw = f"voice-{voice.id}" + (f"-{sha[:12]}" if sha else "")
    if len(raw) <= 110 and _PLAIN_PREFIX_RE.match(raw):
        return raw
    digest = hashlib.sha256(
        f"{voice.id}|{voice.sample_url or ''}|{sha}".encode("utf-8")
    ).hexdigest()[:40]
    return f"voice-{digest}"


@dataclass
class TTSJob:
    source: str
    model: str
    text: str
    voice_id: str | None
    instruct: str | None
    language: str | None
    response_format: str
    speed: float
    duration: float | None
    options: dict[str, Any] = field(default_factory=dict)
    mode: str = "auto"
    idempotency_key: str | None = None
    client_ip: str | None = None
    user_agent: str | None = None

    @property
    def text_chars(self) -> int:
        return len(self.text)


def canonical_request_hash(job: TTSJob) -> str:
    """Hash of the semantically relevant payload for idempotency checks."""
    payload = {
        "model": job.model,
        "text": job.text,
        "voice_id": job.voice_id,
        "instruct": job.instruct,
        "language": job.language,
        "response_format": job.response_format,
        "speed": round(float(job.speed), 4),
        "duration": None if job.duration is None else round(float(job.duration), 4),
        "options": job.options,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _check_text_length(text: str, settings: Any) -> None:
    if len(text) > settings.max_text_chars:
        raise APIError(
            422,
            "text_too_long",
            f"text exceeds the maximum length of {settings.max_text_chars} characters "
            f"(got {len(text)}).",
            type="invalid_request_error",
            param="text",
        )


def _clean_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 200:
        raise APIError(
            400,
            "invalid_idempotency_key",
            "Idempotency-Key must be at most 200 characters.",
            param="Idempotency-Key",
        )
    return cleaned


def _mode_for(voice_id: str | None, instruct: str | None) -> str:
    if voice_id:
        return "clone"
    if instruct:
        return "design"
    return "auto"


def _with_default_options(options: dict[str, Any], settings: Any) -> dict[str, Any]:
    step = getattr(settings, "default_num_step", None)
    if step and "num_step" not in options:
        return {"num_step": int(step), **options}
    return options


def _resolve_speed(speed: Optional[float], settings: Any) -> float:
    """Use the explicit request speed, else the admin/env default (1.0 by default)."""
    if speed is not None:
        return float(speed)
    default = getattr(settings, "default_speed", None)
    return float(default) if default is not None else 1.0


def build_native_job(
    payload: TTSRequestIn,
    *,
    settings: Any,
    source: str,
    idempotency_key: str | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
) -> TTSJob:
    model = normalize_model(payload.model)
    _check_text_length(payload.text, settings)
    voice_id = payload.voice_id or None
    instruct = payload.instruct or None
    options = _with_default_options(payload.options.engine_options(), settings)
    return TTSJob(
        source=source,
        model=model,
        text=payload.text,
        voice_id=voice_id,
        instruct=instruct,
        language=payload.language,
        response_format=payload.response_format,
        speed=_resolve_speed(payload.speed, settings),
        duration=None if payload.duration is None else float(payload.duration),
        options=options,
        mode=_mode_for(voice_id, instruct),
        idempotency_key=_clean_idempotency_key(idempotency_key),
        client_ip=client_ip,
        user_agent=user_agent,
    )


def build_openai_job(
    payload: OpenAISpeechIn,
    *,
    settings: Any,
    idempotency_key: str | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
) -> TTSJob:
    model = normalize_model(payload.model)
    _check_text_length(payload.input, settings)

    voice_raw = payload.voice.strip()
    voice_lower = voice_raw.lower()
    instructions = payload.instructions or None
    voice_id: str | None = None
    instruct: str | None = None

    if voice_lower == "auto":
        pass
    elif voice_lower == "design":
        if not instructions:
            raise APIError(
                422,
                "missing_instructions",
                "instructions are required when voice is 'design'. Use 'design:<instruct>' "
                "or set the instructions field.",
                param="instructions",
            )
        instruct = instructions
    elif voice_lower.startswith("design:"):
        inline = voice_raw.split(":", 1)[1].strip()
        instruct = inline or instructions
        if not instruct:
            raise APIError(
                422,
                "missing_instructions",
                "voice 'design:' needs instructions after the colon, e.g. "
                "'design:calm Vietnamese female narrator'.",
                param="voice",
            )
    else:
        voice_id = voice_raw

    options = _with_default_options(payload.options.engine_options(), settings)
    return TTSJob(
        source="openai",
        model=model,
        text=payload.input,
        voice_id=voice_id,
        instruct=instruct,
        language=payload.language,
        response_format=payload.response_format,
        speed=_resolve_speed(payload.speed, settings),
        duration=None if payload.duration is None else float(payload.duration),
        options=options,
        mode=_mode_for(voice_id, instruct),
        idempotency_key=_clean_idempotency_key(idempotency_key),
        client_ip=client_ip,
        user_agent=user_agent,
    )


def _fmt_ms(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def _rate_headers(rate_limit: Any) -> dict[str, str]:
    if rate_limit is None:
        return {}
    return {
        "X-RateLimit-Limit": str(rate_limit.limit),
        "X-RateLimit-Remaining": str(rate_limit.remaining),
        "X-RateLimit-Reset": str(rate_limit.reset_after),
    }


def _quota_headers(quota: dict[str, Any] | None) -> dict[str, str]:
    if not quota:
        return {}
    limit = quota.get("limit")
    remaining = quota.get("remaining")
    return {
        "X-Mojo-Quota-Limit": "unlimited" if quota.get("unlimited") else str(limit),
        "X-Mojo-Quota-Used": str(quota.get("used", 0)),
        "X-Mojo-Quota-Remaining": "unlimited" if quota.get("unlimited") else str(remaining),
        "X-Mojo-Quota-Reset": str(quota.get("resets_at") or ""),
    }


def audio_response_headers(
    *,
    request_id: str,
    mode: str,
    duration_seconds: float,
    processing_ms: Any,
    queue_ms: Any,
    extension: str,
    key: APIKey | None,
    quota: dict[str, Any] | None,
    rate_limit: Any,
    replayed: bool = False,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Content-Disposition": f'inline; filename="{request_id}.{extension}"',
        "Cache-Control": "no-store",
        "X-Mojo-Request-Id": request_id,
        "X-Mojo-Mode": mode,
        "X-Mojo-Audio-Duration-Seconds": f"{float(duration_seconds or 0.0):.3f}",
        "X-Mojo-Processing-Ms": _fmt_ms(processing_ms),
        "X-Mojo-Queue-Ms": _fmt_ms(queue_ms),
        "X-Mojo-Model": MODEL_ID,
    }
    headers.update(_rate_headers(rate_limit))
    headers.update(_quota_headers(quota))
    if replayed:
        headers["Idempotent-Replayed"] = "true"
    return headers


class TTSService:
    """Executes TTS jobs for the public, user-web and admin-playground routes."""

    def __init__(
        self,
        settings: Any,
        db: Any,
        engine: Any,
        catalog: VoiceCatalog,
        limiter: SlidingWindowLimiter,
        metrics: Any,
        http: Any = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.engine = engine
        self.catalog = catalog
        self.limiter = limiter
        self.metrics = metrics
        self.http = http

    # ------------------------------------------------------------------
    # DB helpers (short sessions; never hold one across model inference)
    # ------------------------------------------------------------------
    async def _set_row(self, row_id: str, **fields: Any) -> None:
        try:
            async with self.db.sessionmaker() as session:
                row = await session.get(TTSRequest, row_id)
                if row is None:
                    return
                for key, value in fields.items():
                    setattr(row, key, value)
                await session.commit()
        except Exception:
            logger.exception("Could not update TTS request %s", row_id)

    async def _create_request(
        self, job: TTSJob, key: APIKey | None, idem_key: str | None
    ) -> str:
        row_id = "tts_" + secrets.token_hex(8)
        now = utcnow()
        async with self.db.sessionmaker() as session:
            session.add(
                TTSRequest(
                    id=row_id,
                    api_key_id=key.id if key is not None else None,
                    source=job.source,
                    service="tts",
                    status="queued",
                    mode=job.mode,
                    model=job.model,
                    text=job.text,
                    text_chars=job.text_chars,
                    usage_value=float(job.text_chars),
                    language=job.language,
                    voice_id=job.voice_id,
                    instruct=job.instruct,
                    response_format=job.response_format,
                    speed=job.speed,
                    duration_requested=job.duration,
                    options_json=job.options or None,
                    idempotency_key=idem_key if key is not None else None,
                    client_ip=job.client_ip,
                    user_agent=job.user_agent,
                    created_at=now,
                )
            )
            if idem_key and key is not None:
                idem = (
                    await session.execute(
                        select(IdempotencyKey).where(
                            IdempotencyKey.api_key_id == key.id,
                            IdempotencyKey.key == idem_key,
                        )
                    )
                ).scalar_one_or_none()
                if idem is not None:
                    idem.request_id = row_id
                    idem.status = "in_progress"
                    idem.updated_at = now
            await session.commit()
        return row_id

    async def _complete_idempotency(
        self, session: Any, key_id: str | None, idem_key: str | None
    ) -> None:
        if not idem_key or not key_id:
            return
        idem = (
            await session.execute(
                select(IdempotencyKey).where(
                    IdempotencyKey.api_key_id == key_id,
                    IdempotencyKey.key == idem_key,
                )
            )
        ).scalar_one_or_none()
        if idem is not None:
            idem.status = "completed"
            idem.response_status = 200
            idem.updated_at = utcnow()

    async def _mark_failed(
        self,
        row_id: str,
        job: TTSJob,
        *,
        key: APIKey | None,
        idem_key: str | None,
        code: str,
        message: str,
        http_status: int,
        t0: float,
        started_at: Any = None,
    ) -> None:
        now = utcnow()
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            async with self.db.sessionmaker() as session:
                row = await session.get(TTSRequest, row_id)
                if row is not None and row.status != "failed":
                    if row.status == "succeeded":
                        return
                    row.status = "failed"
                    row.error_code = code[:64]
                    row.error_message = (message or "")[:2000]
                    row.http_status = int(http_status)
                    row.finished_at = now
                    row.total_ms = total_ms
                    if started_at is not None:
                        row.started_at = started_at
                if idem_key and key is not None:
                    idem = (
                        await session.execute(
                            select(IdempotencyKey).where(
                                IdempotencyKey.api_key_id == key.id,
                                IdempotencyKey.key == idem_key,
                            )
                        )
                    ).scalar_one_or_none()
                    if idem is not None and idem.status != "completed":
                        idem.status = "failed"
                        idem.updated_at = now
                await session.commit()
        except Exception:
            logger.exception("Could not mark TTS request %s as failed", row_id)
        try:
            self.metrics.inc(
                "mojo_tts_requests_total",
                status="failed",
                mode=job.mode,
                format=job.response_format,
            )
            self.metrics.inc("mojo_tts_errors_total", code=code)
        except Exception:
            pass

    async def _reserve_idempotency(
        self, key_id: str, idem_key: str, request_hash: str
    ) -> dict[str, Any] | None:
        """Return replay info if this key was already completed, else reserve it."""
        async with self.db.sessionmaker() as session:
            existing = (
                await session.execute(
                    select(IdempotencyKey).where(
                        IdempotencyKey.api_key_id == key_id,
                        IdempotencyKey.key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise APIError(
                        409,
                        "idempotency_conflict",
                        "This Idempotency-Key was already used with a different request payload.",
                        type="invalid_request_error",
                        param="Idempotency-Key",
                    )
                if existing.status == "in_progress":
                    raise APIError(
                        409,
                        "idempotency_in_progress",
                        "A request with this Idempotency-Key is still being processed. "
                        "Retry after a short delay.",
                        type="invalid_request_error",
                        headers={"Retry-After": "1"},
                    )
                if existing.status == "completed":
                    row = (
                        await session.get(TTSRequest, existing.request_id)
                        if existing.request_id
                        else None
                    )
                    path = resolve_audio_path(
                        self.settings, row.audio_path if row is not None else None
                    )
                    if row is None or row.status != "succeeded" or path is None or not path.is_file():
                        raise APIError(
                            409,
                            "idempotency_result_unavailable",
                            "The stored result for this Idempotency-Key is no longer available "
                            "(audio retention may have expired). Retry with a new Idempotency-Key.",
                            type="invalid_request_error",
                        )
                    return {"request": row, "path": path}
                # failed -> allow a retry with the same key and payload
                existing.status = "in_progress"
                existing.request_id = None
                existing.response_status = None
                existing.request_hash = request_hash
                existing.updated_at = utcnow()
                await session.commit()
                return None

            session.add(
                IdempotencyKey(
                    api_key_id=key_id,
                    key=idem_key,
                    request_hash=request_hash,
                    status="in_progress",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise APIError(
                    409,
                    "idempotency_in_progress",
                    "A request with this Idempotency-Key is still being processed. "
                    "Retry after a short delay.",
                    type="invalid_request_error",
                    headers={"Retry-After": "1"},
                )
            return None

    async def _replay(
        self,
        replay: dict[str, Any],
        *,
        job: TTSJob,
        key: APIKey | None,
        rate_limit: Any,
    ) -> Response:
        row: TTSRequest = replay["request"]
        path: Path = replay["path"]
        data = await asyncio.to_thread(path.read_bytes)
        extension = path.suffix.lstrip(".") or EXTENSIONS.get(row.response_format, "mp3")
        quota = await quota_snapshot(self.db, key) if key is not None else None
        headers = audio_response_headers(
            request_id=row.id,
            mode=row.mode or job.mode,
            duration_seconds=float(row.audio_duration_seconds or 0.0),
            processing_ms=row.processing_ms,
            queue_ms=row.queue_ms,
            extension=extension,
            key=key,
            quota=quota,
            rate_limit=rate_limit,
            replayed=True,
        )
        return Response(
            content=data,
            media_type=row.content_type or "application/octet-stream",
            headers=headers,
        )

    async def _check_rate_limit(self, key: APIKey) -> Any:
        rpm = int(key.rate_limit_rpm or self.settings.default_rate_limit_rpm)
        rate_limit = self.limiter.check(f"key:{key.id}", rpm)
        if not rate_limit.allowed:
            headers = {
                "Retry-After": str(rate_limit.retry_after),
                "X-RateLimit-Limit": str(rate_limit.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(rate_limit.retry_after),
            }
            if key.monthly_char_limit is not None:
                try:
                    headers.update(_quota_headers(await quota_snapshot(self.db, key)))
                except Exception:
                    pass
            raise APIError(
                429,
                "rate_limit_exceeded",
                f"Rate limit exceeded ({rpm} requests per minute). "
                f"Retry after {rate_limit.retry_after} seconds.",
                type="rate_limit_error",
                headers=headers,
            )
        return rate_limit

    async def _check_char_quota(self, key: APIKey, chars: int) -> None:
        if key.monthly_char_limit is None:
            return
        now = utcnow()
        period_start, period_end = period_bounds(now)
        async with self.db.sessionmaker() as session:
            used_with_current = await quota_used(session, key.id, period_start, period_end, "tts")
        limit = int(key.monthly_char_limit)
        if used_with_current > limit:
            used_before = max(0, int(round(used_with_current)) - chars)
            retry_after = max(1, int((period_end - now).total_seconds()))
            headers = {
                "Retry-After": str(retry_after),
                "X-Mojo-Quota-Limit": str(limit),
                "X-Mojo-Quota-Used": str(used_before),
                "X-Mojo-Quota-Remaining": str(max(0, limit - used_before)),
                "X-Mojo-Quota-Reset": iso_utc(period_end) or "",
            }
            raise APIError(
                429,
                "quota_exceeded",
                f"Monthly character quota exceeded (limit {limit}, used {used_before}, "
                f"requested {chars}). Quota resets at {iso_utc(period_end)}.",
                type="rate_limit_error",
                headers=headers,
            )

    async def _resolve_voice(
        self, job: TTSJob, row_id: str
    ) -> tuple[str | None, str | None, str | None, str | None, str | None]:
        """Return ``(voice_name, instruct, prompt_cache_key, ref_audio_path, ref_text)``."""
        instruct = job.instruct
        voice_name = None
        prompt_cache_key = None
        ref_audio_path = None
        ref_text = None
        if job.mode == "clone" and job.voice_id:
            voice = await self.catalog.get_voice(job.voice_id, allow_unpublished=True)
            if voice is None:
                raise APIError(
                    404,
                    "voice_not_found",
                    f"Voice '{job.voice_id}' was not found in the catalog. "
                    "List available voices with GET /v1/voices.",
                    type="not_found_error",
                    param="voice_id",
                )
            voice_name = voice.name
            await self._set_row(row_id, voice_name=voice_name)
            instruct = None
            if not voice.sample_url:
                raise APIError(
                    400,
                    "voice_not_cloneable",
                    f"Voice '{voice.id}' has no reference sample and cannot be cloned. "
                    "Use auto mode, voice design, or another catalog voice.",
                    type="invalid_request_error",
                    param="voice_id",
                )
            can_recover_transcript = (
                self.engine.asr_available
                or (internal_asr_available(self.settings) and self.http is not None)
            )
            if not voice.has_transcript and not can_recover_transcript:
                raise APIError(
                    400,
                    "voice_not_cloneable",
                    f"Voice '{voice.id}' has no transcript and ASR is not available on this "
                    "server. Choose a voice with a transcript, or use auto/design mode.",
                    type="invalid_request_error",
                    param="voice_id",
                )
            try:
                sample_path = await self.catalog.sample_path(voice)
            except SampleUnavailableError as exc:
                raise APIError(
                    502,
                    "sample_unavailable",
                    f"Could not load the reference sample for voice '{voice.id}': {exc}",
                    type="api_error",
                ) from exc
            prompt_cache_key = prompt_cache_key_for(voice)
            ref_audio_path = str(sample_path)
            ref_text = voice.sample_text if voice.has_transcript else None
            if not ref_text and not self.engine.asr_available and can_recover_transcript:
                ref_text = await transcribe_reference(
                    self.settings, self.http, voice, sample_path
                )
                if not ref_text:
                    raise APIError(
                        400,
                        "voice_not_cloneable",
                        f"Could not obtain a reference transcript for voice '{voice.id}' "
                        "from the internal ASR service. Choose another voice, or use "
                        "auto/design mode.",
                        type="invalid_request_error",
                        param="voice_id",
                    )
        elif job.mode == "design":
            instruct = (instruct or "").strip() or None
            if not instruct:
                raise APIError(
                    400,
                    "invalid_request",
                    "Voice design mode requires an 'instruct' description.",
                    param="instruct",
                )
        return voice_name, instruct, prompt_cache_key, ref_audio_path, ref_text

    @staticmethod
    def _engine_error(exc: Exception) -> APIError:
        if isinstance(exc, EngineTimeoutError):
            return APIError(
                504,
                "engine_timeout",
                f"The TTS engine did not finish in time: {str(exc)[:200]}",
                type="api_error",
            )
        if isinstance(exc, EngineUnavailableError):
            return APIError(
                503,
                "engine_unavailable",
                f"The TTS engine is not available right now: {str(exc)[:200]}",
                type="api_error",
            )
        if isinstance(exc, ValueError):
            return APIError(
                400,
                "engine_rejected_request",
                f"The TTS engine rejected the request: {str(exc)[:300]}",
                type="invalid_request_error",
            )
        return APIError(
            500,
            "synthesis_failed",
            f"TTS synthesis failed: {str(exc)[:200]}",
            type="api_error",
        )

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------
    async def execute(
        self,
        job: TTSJob,
        *,
        key: APIKey | None,
        enforce_limits: bool = True,
    ) -> Response:
        t0 = time.perf_counter()
        rate_limit = None
        if enforce_limits and key is not None:
            rate_limit = await self._check_rate_limit(key)

        idem_key = job.idempotency_key if key is not None else None
        request_hash = canonical_request_hash(job)
        if enforce_limits and key is not None and idem_key:
            replay = await self._reserve_idempotency(key.id, idem_key, request_hash)
            if replay is not None:
                return await self._replay(replay, job=job, key=key, rate_limit=rate_limit)

        row_id = await self._create_request(job, key, idem_key)

        voice_name: str | None = None
        started_at = None
        try:
            # --- Monthly character quota ---------------------------------
            if enforce_limits and key is not None:
                await self._check_char_quota(key, job.text_chars)

            # --- Resolve mode --------------------------------------------
            prep_started = time.perf_counter()
            voice_name, instruct, prompt_cache_key, ref_audio_path, ref_text = (
                await self._resolve_voice(job, row_id)
            )
            prep_ms = round((time.perf_counter() - prep_started) * 1000.0, 2)
            started_at = utcnow()

            # --- Engine --------------------------------------------------
            try:
                result, queue_ms, processing_ms = await self.engine.synthesize(
                    text=job.text,
                    language=job.language,
                    instruct=instruct,
                    prompt_cache_key=prompt_cache_key,
                    ref_audio_path=ref_audio_path,
                    ref_text=ref_text,
                    speed=job.speed,
                    duration=job.duration,
                    options=job.options or None,
                )
            except APIError:
                raise
            except EngineError as exc:
                raise self._engine_error(exc) from exc
            except Exception as exc:
                logger.exception("Synthesis failed for request %s", row_id)
                raise APIError(
                    500,
                    "synthesis_failed",
                    "TTS synthesis failed. Retry later or contact the administrator with the "
                    "request id.",
                    type="api_error",
                ) from exc

            # --- Encode + store audio ------------------------------------
            mode = getattr(result, "mode", None) or job.mode
            sample_rate = int(getattr(result, "sample_rate", 24000) or 24000)
            waveform = result.waveform
            try:
                encoded = await asyncio.to_thread(
                    encode_audio,
                    waveform,
                    sample_rate,
                    job.response_format,
                    self.settings.ffmpeg_bin,
                )
            except AudioEncodingError as exc:
                raise APIError(
                    500,
                    "audio_encoding_failed",
                    f"Could not encode audio as '{job.response_format}': {str(exc)[:200]}",
                    type="api_error",
                ) from exc
            except Exception as exc:
                logger.exception("Unexpected audio encoding error for %s", row_id)
                raise APIError(
                    500,
                    "audio_encoding_failed",
                    f"Could not encode audio as '{job.response_format}'.",
                    type="api_error",
                ) from exc

            duration_seconds = audio_duration_seconds(waveform, sample_rate)
            finished_at = utcnow()
            rel_path = f"{finished_at:%Y}/{finished_at:%m}/{row_id}.{encoded.extension}"
            abs_path = self.settings.audio_dir / rel_path
            try:
                await asyncio.to_thread(write_atomic, abs_path, encoded.data)
            except Exception as exc:
                logger.exception("Could not store audio for %s", row_id)
                raise APIError(
                    500,
                    "audio_storage_failed",
                    "Could not store the generated audio.",
                    type="api_error",
                ) from exc

            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            timings = getattr(result, "timings_ms", None) or {}
            prompt_ms = timings.get("prompt_ms") if isinstance(timings, dict) else None
            generate_ms = timings.get("generate_ms") if isinstance(timings, dict) else None
            audio_bytes = len(encoded.data)
            audio_sha = hashlib.sha256(encoded.data).hexdigest()

            async with self.db.sessionmaker() as session:
                row = await session.get(TTSRequest, row_id)
                if row is None:
                    raise APIError(500, "internal_error", "Request row disappeared.", type="api_error")
                row.status = "succeeded"
                row.mode = mode
                row.voice_name = voice_name
                row.started_at = started_at
                row.finished_at = finished_at
                row.http_status = 200
                row.error_code = None
                row.error_message = None
                row.sample_rate = sample_rate
                row.audio_duration_seconds = duration_seconds
                row.queue_ms = float(queue_ms)
                row.processing_ms = float(processing_ms)
                row.prep_ms = prep_ms
                row.prompt_ms = float(prompt_ms) if prompt_ms is not None else None
                row.generate_ms = float(generate_ms) if generate_ms is not None else None
                row.total_ms = total_ms
                row.prompt_cache_hit = bool(getattr(result, "prompt_cache_hit", False))
                row.prompt_cache_used = bool(getattr(result, "prompt_cache_used", False))
                row.audio_path = rel_path
                row.audio_bytes = audio_bytes
                row.audio_sha256 = audio_sha
                row.content_type = encoded.content_type
                await self._complete_idempotency(session, key.id if key else None, idem_key)
                await session.commit()

            try:
                self.metrics.inc(
                    "mojo_tts_requests_total",
                    status="succeeded",
                    mode=mode,
                    format=job.response_format,
                )
                self.metrics.inc("mojo_tts_processing_ms_sum", float(processing_ms))
                self.metrics.inc("mojo_tts_queue_ms_sum", float(queue_ms))
                self.metrics.inc("mojo_tts_characters_total", job.text_chars)
                self.metrics.inc("mojo_tts_audio_seconds_total", duration_seconds)
            except Exception:
                pass

            quota = await quota_snapshot(self.db, key) if key is not None else None
            headers = audio_response_headers(
                request_id=row_id,
                mode=mode,
                duration_seconds=duration_seconds,
                processing_ms=processing_ms,
                queue_ms=queue_ms,
                extension=encoded.extension,
                key=key,
                quota=quota,
                rate_limit=rate_limit,
            )
            return Response(content=encoded.data, media_type=encoded.content_type, headers=headers)

        except APIError as exc:
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code=exc.code,
                message=exc.message,
                http_status=exc.status_code,
                t0=t0,
                started_at=started_at,
            )
            raise
        except asyncio.CancelledError:
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code="cancelled",
                message="Request was cancelled before completion.",
                http_status=499,
                t0=t0,
                started_at=started_at,
            )
            raise
        except Exception as exc:
            logger.exception("Unexpected error processing TTS request %s", row_id)
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code="internal_error",
                message=f"{type(exc).__name__}: {exc}",
                http_status=500,
                t0=t0,
                started_at=started_at,
            )
            raise APIError(
                500,
                "internal_error",
                "Unexpected error while processing the TTS request. Retry later.",
                type="api_error",
            ) from exc

    # ------------------------------------------------------------------
    # Streaming TTS (per-sentence NDJSON / SSE)
    # ------------------------------------------------------------------
    async def prepare_stream(
        self,
        job: TTSJob,
        *,
        key: APIKey | None,
        enforce_limits: bool = True,
    ) -> tuple[Optional[Response], Any]:
        """Run all preflight checks for ``/v1/tts/stream``.

        Returns ``(replay_response, session)``: exactly one is non-None. Calls
        that fail preflight raise :class:`APIError` so the router can answer
        with a normal JSON error before the stream starts.
        """
        t0 = time.perf_counter()
        rate_limit = await self._check_rate_limit(key) if enforce_limits and key else None
        idem_key = job.idempotency_key if key is not None else None
        request_hash = canonical_request_hash(job)
        if enforce_limits and key is not None and idem_key:
            replay = await self._reserve_idempotency(key.id, idem_key, request_hash)
            if replay is not None:
                return await self._replay(replay, job=job, key=key, rate_limit=rate_limit), None

        row_id = await self._create_request(job, key, idem_key)
        try:
            if enforce_limits and key is not None:
                await self._check_char_quota(key, job.text_chars)
            voice_name, instruct, prompt_cache_key, ref_audio_path, ref_text = (
                await self._resolve_voice(job, row_id)
            )
        except Exception:
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code="internal_error",
                message="preflight failed",
                http_status=500,
                t0=t0,
            )
            raise
        quota = await quota_snapshot(self.db, key) if key is not None else None
        return None, {
            "job": job,
            "key": key,
            "row_id": row_id,
            "idem_key": idem_key,
            "t0": t0,
            "rate_limit": rate_limit,
            "quota": quota,
            "voice_name": voice_name,
            "instruct": instruct,
            "prompt_cache_key": prompt_cache_key,
            "ref_audio_path": ref_audio_path,
            "ref_text": ref_text,
        }

    async def stream_frames(self, session: dict[str, Any], *, sse: bool = False):
        """Yield NDJSON lines or SSE events for a prepared streaming request."""
        ctx = session
        job: TTSJob = ctx["job"]
        key: APIKey | None = ctx["key"]
        row_id: str = ctx["row_id"]
        idem_key: str | None = ctx["idem_key"]
        t0: float = ctx["t0"]
        started_at = utcnow()

        def _frame(obj: dict[str, Any]) -> str:
            blob = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            if sse:
                return f"event: {obj['type']}\ndata: {blob}\n\n"
            return blob + "\n"

        try:
            await self._set_row(row_id, status="processing", started_at=started_at)
            waveforms: list[np.ndarray] = []
            part_samples = 0
            queue_ms = 0.0
            processing_ms = 0.0
            first_chunk_ms: float | None = None
            mode = job.mode
            sample_rate = 24000
            prompt_cache_hit = False
            prompt_cache_used = False
            chunk_count = 0

            try:
                async for chunk, q_ms, p_ms in self.engine.synthesize_stream(
                    text=job.text,
                    language=job.language,
                    instruct=ctx["instruct"],
                    prompt_cache_key=ctx["prompt_cache_key"],
                    ref_audio_path=ctx["ref_audio_path"],
                    ref_text=ctx["ref_text"],
                    speed=job.speed,
                    duration=job.duration,
                    options=job.options or None,
                ):
                    if first_chunk_ms is None:
                        first_chunk_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    queue_ms = float(q_ms)
                    processing_ms = float(p_ms)
                    mode = getattr(chunk, "mode", None) or mode
                    sample_rate = int(getattr(chunk, "sample_rate", 24000) or 24000)
                    prompt_cache_hit = bool(getattr(chunk, "prompt_cache_hit", False))
                    prompt_cache_used = bool(getattr(chunk, "prompt_cache_used", False))
                    wav = np.asarray(chunk.waveform, dtype=np.float32).reshape(-1)
                    waveforms.append(wav)
                    part_samples += len(wav)
                    text = getattr(chunk, "text", "") or ""
                    pcm16 = np.clip(wav * 32767.0, -32768, 32767).astype("<i2").tobytes()
                    yield _frame(
                        {
                            "type": "chunk",
                            "index": int(getattr(chunk, "index", chunk_count)),
                            "text": text,
                            "audio": base64.b64encode(pcm16).decode("ascii"),
                            "sample_rate": sample_rate,
                            "duration_seconds": round(len(wav) / float(sample_rate), 4),
                        }
                    )
                    chunk_count += 1
            except APIError:
                raise
            except EngineError as exc:
                raise self._engine_error(exc) from exc
            except Exception as exc:
                logger.exception("Streaming synthesis failed for request %s", row_id)
                raise APIError(
                    500,
                    "synthesis_failed",
                    "TTS synthesis failed. Retry later or contact the administrator with the "
                    "request id.",
                    type="api_error",
                ) from exc

            if not waveforms or part_samples <= 0:
                raise APIError(500, "synthesis_failed", "Engine produced no audio.", type="api_error")

            combined = np.concatenate(waveforms)
            try:
                encoded = await asyncio.to_thread(
                    encode_audio,
                    combined,
                    sample_rate,
                    job.response_format,
                    self.settings.ffmpeg_bin,
                )
            except Exception as exc:
                raise APIError(
                    500,
                    "audio_encoding_failed",
                    f"Could not encode audio as '{job.response_format}': {str(exc)[:200]}",
                    type="api_error",
                ) from exc
            duration_seconds = audio_duration_seconds(combined, sample_rate)
            finished_at = utcnow()
            rel_path = f"{finished_at:%Y}/{finished_at:%m}/{row_id}.{encoded.extension}"
            await asyncio.to_thread(write_atomic, self.settings.audio_dir / rel_path, encoded.data)
            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            async with self.db.sessionmaker() as session:
                row = await session.get(TTSRequest, row_id)
                if row is not None and row.status != "failed":
                    row.status = "succeeded"
                    row.mode = mode
                    row.voice_name = ctx["voice_name"]
                    row.started_at = started_at
                    row.finished_at = finished_at
                    row.http_status = 200
                    row.error_code = None
                    row.error_message = None
                    row.sample_rate = sample_rate
                    row.audio_duration_seconds = duration_seconds
                    row.queue_ms = queue_ms
                    row.processing_ms = processing_ms
                    row.prep_ms = first_chunk_ms
                    row.total_ms = total_ms
                    row.prompt_cache_hit = prompt_cache_hit
                    row.prompt_cache_used = prompt_cache_used
                    row.audio_path = rel_path
                    row.audio_bytes = len(encoded.data)
                    row.audio_sha256 = hashlib.sha256(encoded.data).hexdigest()
                    row.content_type = encoded.content_type
                    await self._complete_idempotency(session, key.id if key else None, idem_key)
                    await session.commit()

            try:
                self.metrics.inc(
                    "mojo_tts_requests_total",
                    status="succeeded",
                    mode=mode,
                    format=job.response_format,
                )
                self.metrics.inc("mojo_tts_characters_total", job.text_chars)
                self.metrics.inc("mojo_tts_audio_seconds_total", duration_seconds)
            except Exception:
                pass

            quota = await quota_snapshot(self.db, key) if key is not None else None
            yield _frame(
                {
                    "type": "done",
                    "request_id": row_id,
                    "mode": mode,
                    "chunks": chunk_count,
                    "text_chars": job.text_chars,
                    "duration_seconds": round(duration_seconds, 3),
                    "ttfa_ms": first_chunk_ms,
                    "queue_ms": queue_ms,
                    "processing_ms": processing_ms,
                    "total_ms": total_ms,
                    "audio_url": f"/v1/usage/requests/{row_id}/audio",
                    "quota": quota,
                }
            )
        except asyncio.CancelledError:
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code="cancelled",
                message="Stream was cancelled before completion.",
                http_status=499,
                t0=t0,
                started_at=started_at,
            )
            raise
        except APIError as exc:
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code=exc.code,
                message=exc.message,
                http_status=exc.status_code,
                t0=t0,
                started_at=started_at,
            )
            yield _frame(
                {"type": "error", "code": exc.code, "message": exc.message, "request_id": row_id}
            )
        except Exception as exc:
            logger.exception("Unexpected error streaming TTS request %s", row_id)
            await self._mark_failed(
                row_id,
                job,
                key=key,
                idem_key=idem_key,
                code="internal_error",
                message=f"{type(exc).__name__}: {exc}",
                http_status=500,
                t0=t0,
                started_at=started_at,
            )
            yield _frame(
                {
                    "type": "error",
                    "code": "internal_error",
                    "message": "Unexpected error while streaming the TTS request.",
                    "request_id": row_id,
                }
            )
