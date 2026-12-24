"""Public, versioned API under ``/v1`` (catalog, TTS, usage)."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from datetime import timedelta
from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from app.config import MODEL_ID, VALID_FORMATS
from app.db import APIKey, TTSRequest
from app.deps import get_services, require_bearer
from app.errors import APIError
from app.routers._shared import query_requests, serve_request_audio
from app.schemas import (
    OpenAISpeechIn,
    TTSRequestIn,
    VoiceFacetsOut,
    VoiceListOut,
    VoiceOut,
)
from app.security import client_ip, request_user_agent
from app.services import Services
from app.timeutil import utcnow
from app.tts import MODEL_ALIASES, build_native_job, build_openai_job
from app.usage import (
    key_info,
    key_usage_stats,
    quota_snapshot,
    serialize_request,
    usage_summary_for_key,
)
from app.voices import (
    SampleUnavailableError,
    VoiceNotFoundError,
    serialize_voice,
)
from app.reftext import internal_asr_available

router = APIRouter(prefix="/v1", tags=["public"])

_MODEL_CREATED = 1735689600  # 2025-01-01T00:00:00Z (stable id for OpenAPI clients)

_AUDIO_POST_RESPONSES = {
    200: {
        "description": "Generated audio in the requested format.",
        "content": {
            "audio/mpeg": {"schema": {"type": "string", "format": "binary"}},
            "audio/wav": {"schema": {"type": "string", "format": "binary"}},
            "audio/flac": {"schema": {"type": "string", "format": "binary"}},
            "audio/ogg": {"schema": {"type": "string", "format": "binary"}},
            "audio/aac": {"schema": {"type": "string", "format": "binary"}},
            "audio/pcm": {"schema": {"type": "string", "format": "binary"}},
        },
    },
    400: {"description": "Invalid request (error envelope)."},
    401: {"description": "Missing or invalid API key."},
    404: {"description": "unknown_model / voice_not_found"},
    409: {"description": "Idempotency conflict or request still in progress."},
    422: {"description": "Validation error."},
    429: {"description": "Rate limit or monthly character quota exceeded."},
    500: {"description": "Synthesis or encoding failure."},
    503: {"description": "Engine unavailable."},
    504: {"description": "Engine timeout."},
}


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def _model_payload(settings: object) -> dict:
    return {
        "id": MODEL_ID,
        "object": "model",
        "created": _MODEL_CREATED,
        "owned_by": "mojo",
        "name": "Mojo TTS 1",
        "description": (
            "OmniVoice-based multilingual TTS with automatic voice, voice design and "
            "voice cloning from the Mojo voice catalog."
        ),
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
        },
    }


@router.get("/models", summary="List available models")
async def list_models(request: Request) -> dict:
    services = get_services(request)
    return {"object": "list", "data": [_model_payload(services.settings)]}


@router.get("/models/{model_id}", summary="Get one model")
async def get_model(model_id: str, request: Request) -> dict:
    if model_id != MODEL_ID and model_id.lower() not in MODEL_ALIASES:
        raise APIError(
            404,
            "model_not_found",
            f"Model '{model_id}' does not exist. Available models: {MODEL_ID}.",
            type="not_found_error",
            param="model",
        )
    services = get_services(request)
    return _model_payload(services.settings)


# ---------------------------------------------------------------------------
# Voice catalog
# ---------------------------------------------------------------------------


@router.get("/voices", response_model=VoiceListOut, summary="Search and list catalog voices")
async def list_voices(
    request: Request,
    q: Optional[str] = Query(None, max_length=200, description="Free-text search (name, description, language, tags, …)."),
    language: Optional[str] = Query(None, max_length=32, description="Primary language code, e.g. `vi`, `en`."),
    gender: Optional[str] = Query(None, max_length=16, description="`male` or `female`."),
    provider: Optional[str] = Query(None, max_length=32, description="Catalog provider, e.g. `vieneu`, `elevenlabs`."),
    accent: Optional[str] = Query(None, max_length=64, description="Accent country or region."),
    tag: Optional[str] = Query(None, max_length=64, description="Exact tag match."),
    style: Optional[str] = Query(None, max_length=64, description="Exact style match."),
    cloneable: Optional[bool] = Query(None, description="Only voices usable with `voice_id` cloning."),
    sort: Literal["recommended", "name", "popular"] = Query("recommended"),
    limit: int = Query(24, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> dict:
    services = get_services(request)
    return await services.catalog.query_voices(
        q=q,
        language=language,
        gender=gender,
        provider=provider,
        accent=accent,
        tag=tag,
        style=style,
        cloneable=cloneable,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@router.get("/voices/facets", response_model=VoiceFacetsOut, summary="Facet counts for catalog filters")
async def voice_facets(request: Request) -> dict:
    services = get_services(request)
    return await services.catalog.facets()


@router.get("/voices/{voice_id}", response_model=VoiceOut, summary="Voice details")
async def get_voice(voice_id: str, request: Request) -> dict:
    services = get_services(request)
    voice = await services.catalog.get_voice(voice_id)
    if voice is None:
        raise APIError(
            404,
            "voice_not_found",
            f"Voice '{voice_id}' was not found. List voices with GET /v1/voices.",
            type="not_found_error",
            param="voice_id",
        )
    return serialize_voice(
        voice,
        asr_available=services.engine.asr_available,
        internal_asr=internal_asr_available(services.settings),
    )


@router.get(
    "/voices/{voice_id}/sample",
    summary="Voice sample audio (proxied and cached)",
    response_class=Response,
    responses={200: {"description": "Sample audio bytes."}, 404: {"description": "voice_not_found"}, 502: {"description": "sample_unavailable"}},
)
async def get_voice_sample(
    voice_id: str,
    request: Request,
    refresh: bool = Query(False, include_in_schema=False),
):
    services = get_services(request)
    try:
        voice, path = await services.catalog.sample_and_path(voice_id, refresh=refresh)
    except VoiceNotFoundError as exc:
        raise APIError(
            404,
            "voice_not_found",
            f"Voice '{voice_id}' was not found.",
            type="not_found_error",
            param="voice_id",
        ) from exc
    except SampleUnavailableError as exc:
        raise APIError(
            502,
            "sample_unavailable",
            f"Could not load the sample for voice '{voice_id}': {exc}",
            type="api_error",
        ) from exc

    data = await asyncio.to_thread(path.read_bytes)
    etag = voice.sample_sha256 or hashlib.sha256(data).hexdigest()
    cache_control = "public, max-age=86400"
    headers = {"ETag": f'"{etag}"', "Cache-Control": cache_control}
    inm = (request.headers.get("if-none-match") or "").strip()
    if inm and (inm == "*" or f'"{etag}"' in [part.strip() for part in inm.split(",")] or inm == etag):
        return Response(status_code=304, headers=headers)
    media_type = voice.sample_media_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    headers["Content-Disposition"] = f'inline; filename="voice-{voice.id}{path.suffix}"'
    return Response(content=data, media_type=media_type, headers=headers)


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------


@router.post(
    "/tts",
    summary="Synthesize speech (native Mojo TTS)",
    response_class=Response,
    responses=_AUDIO_POST_RESPONSES,
)
async def synthesize(
    payload: TTSRequestIn,
    request: Request,
    key: APIKey = Depends(require_bearer),
) -> Response:
    services = get_services(request)
    job = build_native_job(
        payload,
        settings=services.settings,
        source="api",
        idempotency_key=request.headers.get("idempotency-key"),
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )
    return await services.tts.execute(job, key=key)


@router.post(
    "/tts/stream",
    summary="Synthesize speech as per-sentence streamed audio (NDJSON or SSE)",
    responses={
        200: {"description": "NDJSON lines or SSE events with base64 PCM16 audio chunks."},
        400: {"description": "Invalid request (error envelope)."},
        401: {"description": "Missing or invalid API key."},
        404: {"description": "unknown_model / voice_not_found"},
        409: {"description": "Idempotency conflict or request still in progress."},
        422: {"description": "Validation error."},
        429: {"description": "Rate limit or monthly character quota exceeded."},
    },
)
async def synthesize_stream(
    payload: TTSRequestIn,
    request: Request,
    key: APIKey = Depends(require_bearer),
):
    services = get_services(request)
    job = build_native_job(
        payload,
        settings=services.settings,
        source="api",
        idempotency_key=request.headers.get("idempotency-key"),
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )
    replay, session = await services.tts.prepare_stream(job, key=key)
    if replay is not None:
        return replay

    accept = (request.headers.get("accept") or "").lower()
    sse = "text/event-stream" in accept
    media_type = "text/event-stream" if sse else "application/x-ndjson"
    headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
        "X-Mojo-Request-Id": session["row_id"],
        "X-Mojo-Mode": job.mode,
    }
    rate_limit = session["rate_limit"]
    if rate_limit is not None:
        headers["X-RateLimit-Limit"] = str(rate_limit.limit)
        headers["X-RateLimit-Remaining"] = str(rate_limit.remaining)
        headers["X-RateLimit-Reset"] = str(rate_limit.reset_after)
    quota = session["quota"]
    if quota:
        limit = quota.get("limit")
        remaining = quota.get("remaining")
        headers["X-Mojo-Quota-Limit"] = "unlimited" if quota.get("unlimited") else str(limit)
        headers["X-Mojo-Quota-Used"] = str(quota.get("used", 0))
        headers["X-Mojo-Quota-Remaining"] = "unlimited" if quota.get("unlimited") else str(remaining)
        headers["X-Mojo-Quota-Reset"] = str(quota.get("resets_at") or "")
    return StreamingResponse(
        services.tts.stream_frames(session, sse=sse),
        media_type=media_type,
        headers=headers,
    )


@router.post(
    "/audio/speech",
    summary="Synthesize speech (OpenAI-compatible)",
    response_class=Response,
    responses=_AUDIO_POST_RESPONSES,
)
async def openai_speech(
    payload: OpenAISpeechIn,
    request: Request,
    key: APIKey = Depends(require_bearer),
) -> Response:
    services = get_services(request)
    job = build_openai_job(
        payload,
        settings=services.settings,
        idempotency_key=request.headers.get("idempotency-key"),
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )
    return await services.tts.execute(job, key=key)


# ---------------------------------------------------------------------------
# ASR + LLM (OpenAI-compatible, separately metered service units)
# ---------------------------------------------------------------------------


@router.post(
    "/audio/transcriptions",
    summary="Transcribe audio (OpenAI-compatible, billed in audio seconds)",
    responses={
        200: {"description": "Transcription JSON or plain text (response_format)."},
        400: {"description": "Invalid audio or upstream rejection."},
        401: {"description": "Missing or invalid API key."},
        413: {"description": "Audio file exceeds the size limit."},
        429: {"description": "Rate limit or monthly ASR seconds quota exceeded."},
        503: {"description": "ASR service unavailable."},
    },
)
async def audio_transcriptions(
    request: Request,
    file: UploadFile = File(..., description="Audio file (mp3, wav, flac, ogg, webm, m4a, …)."),
    model: Optional[str] = Form(None, description="ASR model id (defaults to the server model)."),
    language: Optional[str] = Form(None, description="ISO language hint, e.g. `vi`."),
    response_format: Literal["json", "text", "srt", "vtt", "verbose_json"] = Form("json"),
    prompt: Optional[str] = Form(None, description="Optional context / hotwords."),
    temperature: Optional[float] = Form(None, ge=0.0, le=1.0),
    timestamp_granularities: Optional[list[str]] = Form(None, description="`word` and/or `segment` (verbose_json)."),
    key: APIKey = Depends(require_bearer),
) -> Response:
    services = get_services(request)
    file_bytes = await file.read()
    form: dict[str, Any] = {
        "model": model,
        "language": language,
        "response_format": response_format,
        "prompt": prompt,
        "temperature": temperature,
        "timestamp_granularities": timestamp_granularities,
    }
    return await services.units.transcribe(
        file_bytes=file_bytes,
        filename=file.filename or "audio",
        content_type=file.content_type or "application/octet-stream",
        form=form,
        key=key,
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )


@router.post(
    "/chat/completions",
    summary="Chat completions (OpenAI-compatible, billed in input+output tokens)",
    responses={
        200: {"description": "Completion JSON, or SSE stream when `stream: true`."},
        400: {"description": "Invalid request or upstream rejection."},
        401: {"description": "Missing or invalid API key."},
        429: {"description": "Rate limit or monthly LLM token quota exceeded."},
        503: {"description": "LLM service unavailable."},
    },
)
async def chat_completions(
    request: Request,
    body: dict[str, Any] = Body(..., description="OpenAI chat completions request body."),
    key: APIKey = Depends(require_bearer),
) -> Response:
    services = get_services(request)
    return await services.units.chat_completions(
        body=body,
        key=key,
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )


# ---------------------------------------------------------------------------
# Key introspection + usage
# ---------------------------------------------------------------------------


async def _me_payload(services: Services, key: APIKey) -> dict:
    usage = await key_usage_stats(services.db, key)
    quota = await quota_snapshot(services.db, key)
    rpm = int(key.rate_limit_rpm or services.settings.default_rate_limit_rpm)
    remaining, reset_after = services.limiter.peek(f"key:{key.id}", rpm)
    return {
        "object": "api_key",
        **key_info(key, include_usage=True, usage=usage),
        "quota": quota,
        "quotas": {svc: await quota_snapshot(services.db, key, None, svc) for svc in ("tts", "asr", "llm")},
        "rate_limit": {"limit_rpm": rpm, "remaining": remaining, "reset_after_seconds": reset_after},
        "model": MODEL_ID,
    }


@router.get("/me", summary="API key info, usage totals, quota and rate limit")
async def me(request: Request, key: APIKey = Depends(require_bearer)) -> dict:
    services = get_services(request)
    return await _me_payload(services, key)


@router.get("/usage/summary", summary="Usage summary for the current API key")
async def usage_summary(
    request: Request,
    days: int = Query(14, ge=1, le=90),
    key: APIKey = Depends(require_bearer),
) -> dict:
    services = get_services(request)
    return await usage_summary_for_key(
        services.db, services.settings, services.limiter, key, days=days
    )


@router.get("/usage/requests", summary="Request history for the current API key")
async def usage_requests(
    request: Request,
    status: Optional[Literal["queued", "processing", "succeeded", "failed"]] = Query(None),
    service: Optional[Literal["tts", "asr", "llm"]] = Query(None, description="Filter by service unit."),
    mode: Optional[Literal["auto", "design", "clone"]] = Query(None),
    response_format: Optional[str] = Query(None, alias="format", description="Filter by output format."),
    voice_id: Optional[str] = Query(None, max_length=64),
    days: Optional[int] = Query(None, ge=1, le=365, description="Only requests from the last N days."),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    key: APIKey = Depends(require_bearer),
) -> dict:
    services = get_services(request)
    conditions = [TTSRequest.api_key_id == key.id]
    if status:
        conditions.append(TTSRequest.status == status)
    if service:
        conditions.append(TTSRequest.service == service)
    if mode:
        conditions.append(TTSRequest.mode == mode)
    if response_format:
        conditions.append(TTSRequest.response_format == response_format.lower())
    if voice_id:
        conditions.append(TTSRequest.voice_id == voice_id)
    if days:
        conditions.append(TTSRequest.created_at >= utcnow() - timedelta(days=days))
    return await query_requests(
        services,
        conditions=conditions,
        limit=limit,
        offset=offset,
        audio_route="v1",
        key_lookup={key.id: (key.name, key.key_prefix)},
    )


async def _get_own_request(services: Services, key: APIKey, request_id: str) -> TTSRequest:
    async with services.db.sessionmaker() as session:
        row = await session.get(TTSRequest, request_id)
    if row is None or row.api_key_id != key.id:
        raise APIError(
            404,
            "request_not_found",
            f"Request '{request_id}' was not found for this API key.",
            type="not_found_error",
        )
    return row


@router.get("/usage/requests/{request_id}", summary="Request detail for the current API key")
async def usage_request_detail(
    request_id: str,
    request: Request,
    key: APIKey = Depends(require_bearer),
) -> dict:
    services = get_services(request)
    row = await _get_own_request(services, key, request_id)
    return serialize_request(
        row,
        detail=True,
        key_name=key.name,
        key_prefix=key.key_prefix,
        audio_route="v1",
    )


@router.get(
    "/usage/requests/{request_id}/audio",
    summary="Download stored audio for a request",
    response_class=Response,
    responses={200: {"description": "Audio bytes."}, 404: {"description": "request_not_found / audio_not_available"}},
)
async def usage_request_audio(
    request_id: str,
    request: Request,
    download: bool = Query(False, description="Send as attachment."),
    key: APIKey = Depends(require_bearer),
) -> Response:
    services = get_services(request)
    row = await _get_own_request(services, key, request_id)
    return await serve_request_audio(
        services, row, download=download, cache_control="private, max-age=3600"
    )
