"""User web API under ``/api/user`` (cookie session obtained with an API key)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select

from app.config import MODEL_ID, VALID_FORMATS
from app.db import APIKey, TTSRequest
from app.deps import (
    _touch_key_last_used,
    get_services,
    require_user,
    require_user_write,
    write_audit,
)
from app.errors import APIError
from app.routers._shared import expiry_iso, query_requests, serve_request_audio
from app.schemas import LoginOut, TTSRequestIn, UserLoginIn
from app.security import (
    USER_COOKIE,
    client_ip,
    create_user_session,
    hash_api_key,
    request_user_agent,
)
from app.services import Services
from app.tts import build_native_job
from app.usage import (
    key_info,
    key_usage_stats,
    quota_snapshot,
    serialize_request,
    usage_summary_for_key,
)

router = APIRouter(prefix="/api/user", tags=["user"])


def _cookie_kwargs(services: Services) -> dict[str, Any]:
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": bool(services.settings.cookie_secure),
        "path": "/",
    }


@router.post("/login", response_model=LoginOut, summary="Log in to the user studio with an API key")
async def user_login(payload: UserLoginIn, request: Request, response: Response) -> dict:
    services = get_services(request)
    ip = client_ip(request, services.settings)
    limiter_key = f"user:{ip}"
    blocked, retry_after = services.login_limiter.blocked(limiter_key)
    if blocked:
        raise APIError(
            429,
            "too_many_attempts",
            f"Too many failed login attempts. Retry after {retry_after} seconds.",
            type="rate_limit_error",
            headers={"Retry-After": str(retry_after)},
        )

    raw = payload.api_key.strip()
    digest = hash_api_key(raw)
    async with services.db.sessionmaker() as session:
        key = (
            await session.execute(select(APIKey).where(APIKey.key_hash == digest))
        ).scalar_one_or_none()

    if key is None or key.status() != "active":
        services.login_limiter.fail(limiter_key)
        raise APIError(
            401,
            "invalid_api_key",
            "Invalid API key, or the key is revoked/expired. Check the key or ask the "
            "administrator for a new one.",
            type="authentication_error",
        )

    services.login_limiter.reset(limiter_key)
    token, session_payload = create_user_session(
        services.signer, key.id, int(key.session_version or 0), services.settings.session_ttl_hours
    )
    response.set_cookie(
        USER_COOKIE,
        token,
        max_age=services.settings.session_ttl_hours * 3600,
        **_cookie_kwargs(services),
    )
    await _touch_key_last_used(services, key)

    info = key_info(key)
    await write_audit(
        services,
        request,
        actor=f"key:{key.id}",
        action="user.login",
        target_type="api_key",
        target_id=key.id,
        detail={"key_prefix": key.key_prefix, "ip": ip},
    )
    return {
        "ok": True,
        "csrf_token": session_payload["csrf"],
        "expires_at": expiry_iso(session_payload) or "",
        "user": info,
    }


@router.post("/logout", summary="Log out of the user studio")
async def user_logout(request: Request, response: Response) -> dict:
    services = get_services(request)
    token = request.cookies.get(USER_COOKIE)
    payload = services.signer.loads(token) if token else None
    if payload and payload.get("typ") == "user" and payload.get("kid"):
        await write_audit(
            services,
            request,
            actor=f"key:{payload['kid']}",
            action="user.logout",
            target_type="api_key",
            target_id=str(payload["kid"]),
        )
    response.delete_cookie(USER_COOKIE, **_cookie_kwargs(services))
    return {"ok": True}


@router.get("/me", summary="Current user session, key info, quota and limits")
async def user_me(
    request: Request,
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user),
) -> dict:
    services = get_services(request)
    key, payload = session
    usage = await key_usage_stats(services.db, key)
    quota = await quota_snapshot(services.db, key)
    rpm = int(key.rate_limit_rpm or services.settings.default_rate_limit_rpm)
    remaining, reset_after = services.limiter.peek(f"key:{key.id}", rpm)
    return {
        "authenticated": True,
        "csrf_token": payload.get("csrf"),
        "expires_at": expiry_iso(payload) or "",
        "user": key_info(key),
        "key": key_info(key, include_usage=True, usage=usage),
        "quota": quota,
        "rate_limit": {
            "limit_rpm": rpm,
            "remaining": remaining,
            "reset_after_seconds": reset_after,
        },
        "model": MODEL_ID,
        "limits": {
            "max_text_chars": services.settings.max_text_chars,
            "response_formats": list(VALID_FORMATS),
            "default_format": services.settings.default_format,
            "speed": {"min": 0.5, "max": 1.5, "default": 1.0},
            "duration_seconds": {"min": 0.5, "max": 300.0},
        },
        "server": {
            "engine": services.settings.engine,
            "engine_status": services.engine.status,
            "asr_available": services.engine.asr_available,
        },
    }


@router.post(
    "/tts",
    summary="Synthesize speech from the user studio (cookie + CSRF)",
    response_class=Response,
)
async def user_tts(
    payload: TTSRequestIn,
    request: Request,
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user_write),
) -> Response:
    services = get_services(request)
    key, _ = session
    job = build_native_job(
        payload,
        settings=services.settings,
        source="user",
        idempotency_key=request.headers.get("idempotency-key"),
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )
    return await services.tts.execute(job, key=key)


@router.get("/usage/summary", summary="Usage summary for the logged-in key")
async def user_usage_summary(
    request: Request,
    days: int = Query(14, ge=1, le=90),
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user),
) -> dict:
    services = get_services(request)
    key, _ = session
    return await usage_summary_for_key(
        services.db, services.settings, services.limiter, key, days=days
    )


@router.get("/requests", summary="Request history for the logged-in key")
async def user_requests(
    request: Request,
    status: Optional[Literal["queued", "processing", "succeeded", "failed"]] = Query(None),
    mode: Optional[Literal["auto", "design", "clone"]] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user),
) -> dict:
    services = get_services(request)
    key, _ = session
    conditions = [TTSRequest.api_key_id == key.id]
    if status:
        conditions.append(TTSRequest.status == status)
    if mode:
        conditions.append(TTSRequest.mode == mode)
    return await query_requests(
        services,
        conditions=conditions,
        limit=limit,
        offset=offset,
        audio_route="user",
        key_lookup={key.id: (key.name, key.key_prefix)},
    )


async def _own_row(services: Services, key: APIKey, request_id: str) -> TTSRequest:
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


@router.get("/requests/{request_id}", summary="Request detail for the logged-in key")
async def user_request_detail(
    request_id: str,
    request: Request,
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user),
) -> dict:
    services = get_services(request)
    key, _ = session
    row = await _own_row(services, key, request_id)
    return serialize_request(
        row,
        detail=True,
        key_name=key.name,
        key_prefix=key.key_prefix,
        audio_route="user",
    )


@router.get(
    "/requests/{request_id}/audio",
    summary="Download stored audio for the logged-in key",
    response_class=Response,
)
async def user_request_audio(
    request_id: str,
    request: Request,
    download: bool = Query(False),
    session: tuple[APIKey, dict[str, Any]] = Depends(require_user),
) -> Response:
    services = get_services(request)
    key, _ = session
    row = await _own_row(services, key, request_id)
    return await serve_request_audio(
        services, row, download=download, cache_control="private, max-age=3600"
    )
