"""Admin API under ``/api/admin`` (cookie session + CSRF)."""

from __future__ import annotations

import os
import platform
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select

from app import __version__
from app.config import MODEL_ID
from app.db import APIKey, AuditLog, TTSRequest, Voice
from app.deps import (
    get_services,
    require_admin,
    require_admin_write,
    write_audit,
)
from app.engine import EngineError
from app.errors import APIError
from app.routers._shared import (
    expiry_iso,
    load_key_lookup,
    query_requests,
    serve_request_audio,
)
from app.runtimeconfig import (
    ASR_PRESETS,
    LLM_PRESETS,
    apply_config,
    load_config,
    save_config,
    trigger_deploy,
    validate_config,
)
from app.schemas import (
    AdminLoginIn,
    KeyCreateIn,
    KeyRevokeIn,
    KeyUpdateIn,
    LoginOut,
    RuntimeConfigIn,
    TTSRequestIn,
)
from app.security import (
    ADMIN_COOKIE,
    client_ip,
    create_admin_session,
    generate_api_key,
    request_user_agent,
    verify_admin_credentials,
)
from app.services import Services
from app.timeutil import iso_utc, parse_date_param, period_bounds, utcnow
from app.tts import build_native_job
from app.usage import (
    SERVICES,
    aggregate_rows,
    key_info,
    key_usage_stats,
    quota_snapshot,
    serialize_request,
)
from app.voices import VoiceSyncError

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cookie_kwargs(services: Services) -> dict[str, Any]:
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": bool(services.settings.cookie_secure),
        "path": "/",
    }


async def _get_key_or_404(services: Services, key_id: str) -> APIKey:
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
    if key is None:
        raise APIError(
            404,
            "key_not_found",
            f"API key '{key_id}' was not found.",
            type="not_found_error",
        )
    return key


def _empty_usage() -> dict[str, Any]:
    return {
        "total_requests": 0,
        "succeeded": 0,
        "failed": 0,
        "characters": 0,
        "audio_seconds": 0.0,
        "month_requests": 0,
        "month_characters": 0,
    }


async def _usage_map(services: Services, key_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Aggregate all-time and current-month usage for a set of keys (few queries)."""
    if not key_ids:
        return {}
    now = utcnow()
    month_start, month_end = period_bounds(now)
    result = {kid: _empty_usage() for kid in key_ids}

    async with services.db.sessionmaker() as session:
        all_rows = (
            await session.execute(
                select(
                    TTSRequest.api_key_id,
                    TTSRequest.status,
                    func.count(TTSRequest.id),
                    func.coalesce(func.sum(TTSRequest.text_chars), 0),
                    func.coalesce(func.sum(TTSRequest.audio_duration_seconds), 0.0),
                )
                .where(TTSRequest.api_key_id.in_(key_ids))
                .group_by(TTSRequest.api_key_id, TTSRequest.status)
            )
        ).all()
        month_rows = (
            await session.execute(
                select(
                    TTSRequest.api_key_id,
                    TTSRequest.status,
                    func.count(TTSRequest.id),
                    func.coalesce(func.sum(TTSRequest.text_chars), 0),
                )
                .where(
                    TTSRequest.api_key_id.in_(key_ids),
                    TTSRequest.created_at >= month_start,
                    TTSRequest.created_at < month_end,
                )
                .group_by(TTSRequest.api_key_id, TTSRequest.status)
            )
        ).all()

    for row in all_rows:
        kid, status, count, chars, audio = row
        if kid not in result:
            continue
        entry = result[kid]
        entry["total_requests"] += int(count or 0)
        if status == "succeeded":
            entry["succeeded"] += int(count or 0)
            entry["characters"] += int(chars or 0)
            entry["audio_seconds"] += float(audio or 0.0)
        elif status == "failed":
            entry["failed"] += int(count or 0)
    for row in month_rows:
        kid, status, count, chars = row
        if kid in result and status == "succeeded":
            result[kid]["month_requests"] += int(count or 0)
            result[kid]["month_characters"] += int(chars or 0)
    for entry in result.values():
        entry["audio_seconds"] = round(entry["audio_seconds"], 3)
    return result


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


@router.post("/login", response_model=LoginOut, summary="Admin login")
async def admin_login(payload: AdminLoginIn, request: Request, response: Response) -> dict:
    services = get_services(request)
    ip = client_ip(request, services.settings)
    limiter_key = f"admin:{ip}"
    blocked, retry_after = services.login_limiter.blocked(limiter_key)
    if blocked:
        raise APIError(
            429,
            "too_many_attempts",
            f"Too many failed login attempts. Retry after {retry_after} seconds.",
            type="rate_limit_error",
            headers={"Retry-After": str(retry_after)},
        )
    if not verify_admin_credentials(services.settings, payload.username, payload.password):
        services.login_limiter.fail(limiter_key)
        await write_audit(
            services,
            request,
            actor=payload.username or "unknown",
            action="admin.login_failed",
            target_type="admin",
            detail={"username": payload.username[:120]},
            ip=ip,
        )
        raise APIError(
            401,
            "invalid_credentials",
            "Invalid username or password.",
            type="authentication_error",
        )

    services.login_limiter.reset(limiter_key)
    token, session_payload = create_admin_session(
        services.signer, services.settings.admin_username, services.settings.session_ttl_hours
    )
    response.set_cookie(
        ADMIN_COOKIE,
        token,
        max_age=services.settings.session_ttl_hours * 3600,
        **_cookie_kwargs(services),
    )
    await write_audit(
        services,
        request,
        actor=services.settings.admin_username,
        action="admin.login",
        target_type="admin",
        target_id=services.settings.admin_username,
        ip=ip,
    )
    return {
        "ok": True,
        "csrf_token": session_payload["csrf"],
        "expires_at": expiry_iso(session_payload) or "",
        "user": {"username": services.settings.admin_username, "role": "admin"},
    }


@router.post("/logout", summary="Admin logout")
async def admin_logout(request: Request, response: Response) -> dict:
    services = get_services(request)
    token = request.cookies.get(ADMIN_COOKIE)
    payload = services.signer.loads(token) if token else None
    if payload and payload.get("typ") == "admin":
        await write_audit(
            services,
            request,
            actor=str(payload.get("usr") or "admin"),
            action="admin.logout",
            target_type="admin",
            target_id=str(payload.get("usr") or "admin"),
        )
    response.delete_cookie(ADMIN_COOKIE, **_cookie_kwargs(services))
    return {"ok": True}


@router.get("/me", summary="Current admin session")
async def admin_me(
    request: Request,
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    return {
        "authenticated": True,
        "username": payload.get("usr"),
        "role": "admin",
        "csrf_token": payload.get("csrf"),
        "expires_at": expiry_iso(payload) or "",
        "user": {"username": payload.get("usr"), "role": "admin"},
        "server": {
            "version": __version__,
            "engine_status": services.engine.status,
            "engine_ready": services.engine.ready,
            "model": MODEL_ID,
        },
    }


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


@router.get("/overview", summary="Dashboard KPIs, series, top voices/keys, errors and status")
async def admin_overview(
    request: Request,
    days: int = Query(14, ge=1, le=90),
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    now = utcnow()
    start_date = now.date() - timedelta(days=days - 1)
    start_dt = datetime.combine(start_date, datetime.min.time())

    columns = (
        TTSRequest.id,
        TTSRequest.created_at,
        TTSRequest.status,
        TTSRequest.service,
        TTSRequest.usage_value,
        TTSRequest.text_chars,
        TTSRequest.audio_duration_seconds,
        TTSRequest.audio_bytes,
        TTSRequest.processing_ms,
        TTSRequest.voice_id,
        TTSRequest.voice_name,
        TTSRequest.response_format,
        TTSRequest.mode,
        TTSRequest.source,
        TTSRequest.api_key_id,
    )
    async with services.db.sessionmaker() as session:
        rows = (
            await session.execute(
                select(*columns)
                .where(TTSRequest.created_at >= start_dt)
                .order_by(TTSRequest.created_at.asc())
            )
        ).all()
        keys = (await session.execute(select(APIKey))).scalars().all()
        error_rows = (
            await session.execute(
                select(TTSRequest)
                .where(TTSRequest.status == "failed")
                .order_by(TTSRequest.created_at.desc(), TTSRequest.id.desc())
                .limit(10)
            )
        ).scalars().all()
        recent_rows = (
            await session.execute(
                select(TTSRequest)
                .order_by(TTSRequest.created_at.desc(), TTSRequest.id.desc())
                .limit(15)
            )
        ).scalars().all()

        key_lookup = {k.id: (k.name, k.key_prefix) for k in keys}
        stats = aggregate_rows(rows, start_date, days, today=now.date())

        # Top keys within the period
        per_key: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not row.api_key_id or row.status in ("queued", "processing"):
                continue
            entry = per_key.setdefault(
                row.api_key_id,
                {
                    "api_key_id": row.api_key_id,
                    "key_name": key_lookup.get(row.api_key_id, (row.api_key_id, ""))[0],
                    "key_prefix": key_lookup.get(row.api_key_id, ("", ""))[1],
                    "requests": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "characters": 0,
                    "audio_seconds": 0.0,
                },
            )
            entry["requests"] += 1
            if row.status == "succeeded":
                entry["succeeded"] += 1
                entry["characters"] += int(row.text_chars or 0)
                entry["audio_seconds"] += float(row.audio_duration_seconds or 0.0)
            elif row.status == "failed":
                entry["failed"] += 1
        top_keys = sorted(
            per_key.values(),
            key=lambda k: (-k["requests"], -k["characters"], str(k["key_name"])),
        )[:10]
        for item in top_keys:
            item["audio_seconds"] = round(item["audio_seconds"], 3)

        recent_errors = [
            serialize_request(
                row,
                key_name=key_lookup.get(row.api_key_id, (None, None))[0] if row.api_key_id else None,
                key_prefix=key_lookup.get(row.api_key_id, (None, None))[1] if row.api_key_id else None,
                audio_route="admin",
            )
            for row in error_rows
        ]
        recent_requests = [
            serialize_request(
                row,
                key_name=key_lookup.get(row.api_key_id, (None, None))[0] if row.api_key_id else None,
                key_prefix=key_lookup.get(row.api_key_id, (None, None))[1] if row.api_key_id else None,
                audio_route="admin",
            )
            for row in recent_rows
        ]

    keys_summary = {"total": len(keys), "active": 0, "revoked": 0, "expired": 0}
    for key in keys:
        keys_summary[key.status(now)] = keys_summary.get(key.status(now), 0) + 1

    engine = services.engine.describe()
    catalog = await services.catalog.status()
    sync_runs = await services.catalog.recent_runs(limit=5)

    return {
        "object": "admin.overview",
        "generated_at": iso_utc(now),
        "period": {
            "days": days,
            "start": iso_utc(start_dt),
            "end": iso_utc(now),
            "timezone": "UTC",
        },
        "summary": stats["summary"],
        "daily": stats["daily"],
        "top_voices": stats["top_voices"],
        "by_format": stats["by_format"],
        "by_mode": stats["by_mode"],
        "by_source": stats["by_source"],
        "by_service": stats["by_service"],
        "top_keys": top_keys,
        "keys_summary": keys_summary,
        "recent_errors": recent_errors,
        "recent_requests": recent_requests,
        "engine": engine,
        "catalog": catalog,
        "voice_sync_runs": sync_runs,
        "retention": {"audio_retention_days": services.settings.audio_retention_days},
    }


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------


@router.get("/keys", summary="List API keys")
async def list_keys(
    request: Request,
    status: Optional[Literal["active", "revoked", "expired"]] = Query(None),
    q: Optional[str] = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    async with services.db.sessionmaker() as session:
        keys = (
            await session.execute(
                select(APIKey).order_by(APIKey.created_at.desc(), APIKey.id.desc())
            )
        ).scalars().all()
    now = utcnow()
    filtered = list(keys)
    if status:
        filtered = [k for k in filtered if k.status(now) == status]
    if q and q.strip():
        needle = q.strip().lower()
        filtered = [
            k
            for k in filtered
            if needle in (k.name or "").lower()
            or needle in (k.key_prefix or "").lower()
            or needle in (k.notes or "").lower()
            or needle in k.id.lower()
            or needle in k.masked_key.lower()
        ]
    total = len(filtered)
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    page = filtered[offset : offset + limit]
    usage = await _usage_map(services, [k.id for k in page])
    data = [
        key_info(k, include_usage=True, usage=usage.get(k.id, _empty_usage()))
        for k in page
    ]
    return {
        "object": "list",
        "data": data,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(data) < total,
    }


@router.post("/keys", status_code=201, summary="Issue a new API key")
async def create_key(
    payload: KeyCreateIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    settings = services.settings
    now = utcnow()
    expires_at = payload.expires_at
    if payload.expires_in_days is not None:
        expires_at = now + timedelta(days=payload.expires_in_days)
    if expires_at is not None and expires_at <= now:
        raise APIError(
            422,
            "invalid_expiry",
            "expires_at must be in the future.",
            param="expires_at",
        )

    raw, prefix, last4, digest = generate_api_key()
    key_id = "key_" + secrets.token_hex(8)
    key = APIKey(
        id=key_id,
        name=payload.name,
        key_prefix=prefix,
        key_last4=last4,
        key_hash=digest,
        created_at=now,
        created_by=str(admin.get("usr") or "admin"),
        expires_at=expires_at,
        rate_limit_rpm=int(payload.rate_limit_rpm or settings.default_rate_limit_rpm),
        monthly_char_limit=(
            payload.monthly_char_limit
            if payload.monthly_char_limit is not None
            else settings.default_monthly_char_limit
        ),
        monthly_asr_seconds_limit=(
            payload.monthly_asr_seconds_limit
            if payload.monthly_asr_seconds_limit is not None
            else settings.default_monthly_asr_seconds_limit
        ),
        monthly_llm_tokens_limit=(
            payload.monthly_llm_tokens_limit
            if payload.monthly_llm_tokens_limit is not None
            else settings.default_monthly_llm_tokens_limit
        ),
        notes=payload.notes,
        session_version=1,
    )
    async with services.db.sessionmaker() as session:
        session.add(key)
        await session.commit()

    await write_audit(
        services,
        request,
        actor=str(admin.get("usr") or "admin"),
        action="key.create",
        target_type="api_key",
        target_id=key_id,
        detail={
            "name": key.name,
            "key_prefix": prefix,
            "key_last4": last4,
            "expires_at": iso_utc(expires_at),
            "rate_limit_rpm": key.rate_limit_rpm,
            "monthly_char_limit": key.monthly_char_limit,
            "monthly_asr_seconds_limit": key.monthly_asr_seconds_limit,
            "monthly_llm_tokens_limit": key.monthly_llm_tokens_limit,
        },
    )
    return {
        "object": "api_key",
        "api_key": raw,
        "key": key_info(key),
        "quota": await quota_snapshot(services.db, key),
        "quotas": {svc: await quota_snapshot(services.db, key, None, svc) for svc in SERVICES},
        "warning": "Store this API key now — it is shown only once.",
    }


@router.get("/keys/{key_id}", summary="API key details, usage, recent requests")
async def get_key(
    key_id: str,
    request: Request,
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    key = await _get_key_or_404(services, key_id)
    usage = await key_usage_stats(services.db, key)
    quota = await quota_snapshot(services.db, key)
    rpm = int(key.rate_limit_rpm or services.settings.default_rate_limit_rpm)
    remaining, reset_after = services.limiter.peek(f"key:{key.id}", rpm)
    recent = await query_requests(
        services,
        conditions=[TTSRequest.api_key_id == key.id],
        limit=10,
        offset=0,
        audio_route="admin",
        key_lookup={key.id: (key.name, key.key_prefix)},
    )
    return {
        "object": "api_key",
        "key": key_info(key, include_usage=True, usage=usage),
        "usage": usage,
        "quota": quota,
        "quotas": {svc: await quota_snapshot(services.db, key, None, svc) for svc in SERVICES},
        "rate_limit": {
            "limit_rpm": rpm,
            "remaining": remaining,
            "reset_after_seconds": reset_after,
        },
        "recent_requests": recent["data"],
    }


@router.patch("/keys/{key_id}", summary="Update an API key")
async def update_key(
    key_id: str,
    payload: KeyUpdateIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    data = payload.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    now = utcnow()
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        if key is None:
            raise APIError(
                404,
                "key_not_found",
                f"API key '{key_id}' was not found.",
                type="not_found_error",
            )
        if "name" in data:
            if data["name"] is None:
                raise APIError(422, "invalid_request", "name cannot be null.", param="name")
            key.name = str(data["name"])
            changes["name"] = key.name
        if "expires_at" in data:
            value = data["expires_at"]
            if value is not None and value <= now:
                raise APIError(
                    422, "invalid_expiry", "expires_at must be in the future.", param="expires_at"
                )
            key.expires_at = value
            changes["expires_at"] = iso_utc(value)
        if "rate_limit_rpm" in data and data["rate_limit_rpm"] is not None:
            key.rate_limit_rpm = int(data["rate_limit_rpm"])
            changes["rate_limit_rpm"] = key.rate_limit_rpm
        for field in ("monthly_char_limit", "monthly_asr_seconds_limit", "monthly_llm_tokens_limit"):
            if field in data:
                value = data[field]
                setattr(key, field, int(value) if value is not None else None)
                changes[field] = getattr(key, field)
        if "notes" in data:
            key.notes = data["notes"]
            changes["notes"] = key.notes
        await session.commit()
        info = key_info(key)

    await write_audit(
        services,
        request,
        actor=str(admin.get("usr") or "admin"),
        action="key.update",
        target_type="api_key",
        target_id=key_id,
        detail={"changes": changes},
    )
    return {
        "object": "api_key",
        "key": info,
        "quota": await quota_snapshot(services.db, key),
        "quotas": {svc: await quota_snapshot(services.db, key, None, svc) for svc in SERVICES},
    }


@router.post("/keys/{key_id}/revoke", summary="Revoke an API key")
async def revoke_key(
    key_id: str,
    request: Request,
    payload: Optional[KeyRevokeIn] = None,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        if key is None:
            raise APIError(
                404,
                "key_not_found",
                f"API key '{key_id}' was not found.",
                type="not_found_error",
            )
        if key.revoked_at is not None:
            raise APIError(
                409,
                "key_already_revoked",
                f"API key '{key_id}' is already revoked.",
                type="invalid_request_error",
            )
        reason = (payload.reason if payload and payload.reason else "Revoked by admin")[:300]
        key.revoked_at = utcnow()
        key.revoked_reason = reason
        key.session_version = int(key.session_version or 0) + 1
        await session.commit()
        info = key_info(key)

    await write_audit(
        services,
        request,
        actor=str(admin.get("usr") or "admin"),
        action="key.revoke",
        target_type="api_key",
        target_id=key_id,
        detail={"reason": reason, "key_prefix": info["key_prefix"]},
    )
    services.limiter.reset(f"key:{key_id}")
    return {"object": "api_key", "key": info, "quota": await quota_snapshot(services.db, key)}


@router.post("/keys/{key_id}/rotate", summary="Rotate an API key (new secret, same settings)")
async def rotate_key(
    key_id: str,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        if key is None:
            raise APIError(
                404,
                "key_not_found",
                f"API key '{key_id}' was not found.",
                type="not_found_error",
            )
        if key.revoked_at is not None:
            raise APIError(
                409,
                "key_revoked",
                "Revoked keys cannot be rotated. Create a new key instead.",
                type="invalid_request_error",
            )
        old_prefix = key.key_prefix
        raw, prefix, last4, digest = generate_api_key()
        key.key_hash = digest
        key.key_prefix = prefix
        key.key_last4 = last4
        key.session_version = int(key.session_version or 0) + 1
        await session.commit()
        info = key_info(key)

    await write_audit(
        services,
        request,
        actor=str(admin.get("usr") or "admin"),
        action="key.rotate",
        target_type="api_key",
        target_id=key_id,
        detail={"old_prefix": old_prefix, "new_prefix": info["key_prefix"], "name": info["name"]},
    )
    services.limiter.reset(f"key:{key_id}")
    return {
        "object": "api_key",
        "api_key": raw,
        "key": info,
        "quota": await quota_snapshot(services.db, key),
        "warning": "Store this API key now — it is shown only once. The previous secret no longer works.",
    }


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


@router.get("/requests", summary="All TTS requests")
async def list_all_requests(
    request: Request,
    key_id: Optional[str] = Query(None, max_length=64),
    status: Optional[Literal["queued", "processing", "succeeded", "failed"]] = Query(None),
    mode: Optional[Literal["auto", "design", "clone"]] = Query(None),
    response_format: Optional[str] = Query(None, alias="format", max_length=16),
    source: Optional[str] = Query(None, max_length=24),
    voice_id: Optional[str] = Query(None, max_length=64),
    q: Optional[str] = Query(None, max_length=200),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD (UTC)"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD (UTC)"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    conditions: list[Any] = []
    if key_id:
        conditions.append(TTSRequest.api_key_id == key_id)
    if status:
        conditions.append(TTSRequest.status == status)
    if mode:
        conditions.append(TTSRequest.mode == mode)
    if response_format:
        conditions.append(TTSRequest.response_format == response_format.lower())
    if source:
        conditions.append(TTSRequest.source == source)
    if voice_id:
        conditions.append(TTSRequest.voice_id == voice_id)
    if q and q.strip():
        conditions.append(TTSRequest.text.contains(q.strip()[:200], autoescape=True))
    if start_date:
        try:
            start_dt = parse_date_param(start_date)
        except ValueError as exc:
            raise APIError(422, "invalid_date", str(exc), param="start_date") from exc
        if start_dt is not None:
            conditions.append(TTSRequest.created_at >= start_dt)
    if end_date:
        try:
            end_dt = parse_date_param(end_date, end_of_day=True)
        except ValueError as exc:
            raise APIError(422, "invalid_date", str(exc), param="end_date") from exc
        if end_dt is not None:
            conditions.append(TTSRequest.created_at <= end_dt)
    key_lookup = await load_key_lookup(services.db)
    return await query_requests(
        services,
        conditions=conditions,
        limit=limit,
        offset=offset,
        audio_route="admin",
        key_lookup=key_lookup,
    )


async def _get_request_or_404(services: Services, request_id: str) -> TTSRequest:
    async with services.db.sessionmaker() as session:
        row = await session.get(TTSRequest, request_id)
    if row is None:
        raise APIError(
            404,
            "request_not_found",
            f"Request '{request_id}' was not found.",
            type="not_found_error",
        )
    return row


@router.get("/requests/{request_id}", summary="Request detail")
async def get_request_detail(
    request_id: str,
    request: Request,
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    row = await _get_request_or_404(services, request_id)
    key_name = key_prefix = None
    if row.api_key_id:
        key_name, key_prefix = (await load_key_lookup(services.db)).get(
            row.api_key_id, (None, None)
        )
    return serialize_request(
        row,
        detail=True,
        key_name=key_name,
        key_prefix=key_prefix,
        audio_route="admin",
    )


@router.get("/requests/{request_id}/audio", summary="Stored audio for a request", response_class=Response)
async def get_request_audio(
    request_id: str,
    request: Request,
    download: bool = Query(False),
    payload: dict[str, Any] = Depends(require_admin),
) -> Response:
    services = get_services(request)
    row = await _get_request_or_404(services, request_id)
    return await serve_request_audio(
        services, row, download=download, cache_control="private, max-age=3600"
    )


# ---------------------------------------------------------------------------
# Voice catalog administration
# ---------------------------------------------------------------------------


@router.get("/voices/status", summary="Voice catalog status and sync history")
async def voices_status(
    request: Request,
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    status = await services.catalog.status()
    runs = await services.catalog.recent_runs(10)
    return {"object": "voices.status", **status, "recent_runs": runs}


@router.post("/voices/sync", summary="Trigger a voice catalog sync")
async def voices_sync(
    request: Request,
    force: bool = Query(False, description="Ignore ETag and re-download the whole catalog."),
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    actor = str(admin.get("usr") or "admin")
    try:
        result = await services.catalog.sync(force=force, triggered_by=f"admin:{actor}")
    except VoiceSyncError as exc:
        await write_audit(
            services,
            request,
            actor=actor,
            action="voices.sync",
            target_type="catalog",
            detail={"ok": False, "force": force, "error": str(exc)[:500]},
        )
        raise APIError(
            502,
            "voices_sync_failed",
            f"Voice catalog sync failed: {str(exc)[:300]}",
            type="api_error",
        ) from exc
    await write_audit(
        services,
        request,
        actor=actor,
        action="voices.sync",
        target_type="catalog",
        detail={
            "ok": True,
            "force": force,
            "voice_count": result.get("voice_count"),
            "not_modified": result.get("not_modified"),
            "duration_ms": result.get("duration_ms"),
        },
    )
    return {
        "object": "voices.sync",
        "result": result,
        "status": await services.catalog.status(),
    }


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


@router.get("/audit", summary="Audit log")
async def list_audit(
    request: Request,
    actor: Optional[str] = Query(None, max_length=120),
    action: Optional[str] = Query(None, max_length=80),
    target_id: Optional[str] = Query(None, max_length=80),
    days: Optional[int] = Query(None, ge=1, le=365),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    conditions: list[Any] = []
    if actor:
        conditions.append(AuditLog.actor == actor)
    if action:
        conditions.append(AuditLog.action == action)
    if target_id:
        conditions.append(AuditLog.target_id == target_id)
    if days:
        conditions.append(AuditLog.created_at >= utcnow() - timedelta(days=days))
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    async with services.db.sessionmaker() as session:
        total = int(
            (
                await session.execute(
                    select(func.count()).select_from(AuditLog).where(*conditions)
                )
            ).scalar_one()
        )
        rows = (
            await session.execute(
                select(AuditLog)
                .where(*conditions)
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        items = [
            {
                "id": row.id,
                "actor": row.actor,
                "action": row.action,
                "target_type": row.target_type,
                "target_id": row.target_id,
                "detail": row.detail_json,
                "ip": row.ip,
                "request_id": row.request_id,
                "created_at": iso_utc(row.created_at),
            }
            for row in rows
        ]
    return {
        "object": "list",
        "data": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


# ---------------------------------------------------------------------------
# System / engine
# ---------------------------------------------------------------------------


@router.get("/system", summary="System, engine, storage and configuration status")
async def system_info(
    request: Request,
    payload: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    settings = services.settings
    now = utcnow()
    db_ok = await services.db.ping()

    async with services.db.sessionmaker() as session:
        key_count = int(
            (await session.execute(select(func.count()).select_from(APIKey))).scalar_one()
        )
        request_count = int(
            (await session.execute(select(func.count()).select_from(TTSRequest))).scalar_one()
        )
        voice_count = int(
            (await session.execute(select(func.count()).select_from(Voice))).scalar_one()
        )
        audit_count = int(
            (await session.execute(select(func.count()).select_from(AuditLog))).scalar_one()
        )
        status_rows = (
            await session.execute(
                select(TTSRequest.status, func.count(TTSRequest.id)).group_by(TTSRequest.status)
            )
        ).all()
        stored_audio_bytes = (
            await session.execute(
                select(func.coalesce(func.sum(TTSRequest.audio_bytes), 0)).where(
                    TTSRequest.audio_path.is_not(None)
                )
            )
        ).scalar_one()

    requests_by_status = {str(status): int(count) for status, count in status_rows}

    disk: dict[str, Any] | None = None
    try:
        usage = shutil.disk_usage(settings.resolved_data_dir)
        disk = {
            "total_bytes": int(usage.total),
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
        }
    except OSError:
        disk = None

    process_info: dict[str, Any] = {}
    try:
        import psutil  # optional

        proc = psutil.Process()
        with proc.oneshot():
            process_info = {
                "pid": proc.pid,
                "rss_bytes": int(proc.memory_info().rss),
                "cpu_percent": float(proc.cpu_percent(interval=None)),
                "threads": int(proc.num_threads()),
            }
    except Exception:
        process_info = {}

    load_avg: list[float] | None = None
    try:
        if hasattr(os, "getloadavg"):
            load_avg = [round(v, 2) for v in os.getloadavg()]
    except OSError:
        load_avg = None

    sqlalchemy_url = settings.sqlalchemy_url
    if sqlalchemy_url.startswith("sqlite"):
        db_backend = "sqlite"
        db_path = sqlalchemy_url.rsplit("///", 1)[-1]
        db_info: dict[str, Any] = {"backend": db_backend, "path": db_path, "ok": db_ok}
    else:
        db_info = {"backend": sqlalchemy_url.split(":", 1)[0], "ok": db_ok}

    return {
        "object": "system",
        "version": __version__,
        "generated_at": iso_utc(now),
        "environment": settings.env,
        "uptime_seconds": round((now - services.started_at).total_seconds(), 1),
        "database": {
            **db_info,
            "counts": {
                "api_keys": key_count,
                "requests": request_count,
                "voices": voice_count,
                "audit_logs": audit_count,
            },
            "requests_by_status": requests_by_status,
        },
        "engine": services.engine.describe(),
        "catalog": await services.catalog.status(),
        "storage": {
            "data_dir": str(settings.resolved_data_dir),
            "disk": disk,
            "stored_audio_bytes": int(stored_audio_bytes or 0),
            "audio_retention_days": settings.audio_retention_days,
        },
        "process": process_info,
        "host": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "load_avg": load_avg,
        },
        "settings": {
            "engine": settings.engine,
            "omnivoice_model": settings.omnivoice_model,
            "omnivoice_device": settings.omnivoice_device,
            "omnivoice_dtype": settings.omnivoice_dtype,
            "omnivoice_enable_asr": settings.omnivoice_enable_asr,
            "omnivoice_asr_model": settings.omnivoice_asr_model,
            "admin_username": settings.admin_username,
            "max_text_chars": settings.max_text_chars,
            "default_format": settings.default_format,
            "default_rate_limit_rpm": settings.default_rate_limit_rpm,
            "default_monthly_char_limit": settings.default_monthly_char_limit,
            "voice_data_url": settings.voice_data_url,
            "voice_sync_interval_seconds": settings.voice_sync_interval_seconds,
            "voice_sync_on_startup": settings.voice_sync_on_startup,
            "audio_retention_days": settings.audio_retention_days,
            "cleanup_interval_seconds": settings.cleanup_interval_seconds,
            "session_ttl_hours": settings.session_ttl_hours,
            "cookie_secure": settings.cookie_secure,
            "trust_proxy": settings.trust_proxy,
            "cors_origins": settings.cors_origins,
            "enable_docs": settings.enable_docs,
            "metrics_enabled": bool(settings.metrics_token),
            "log_level": settings.log_level,
            "log_json": settings.log_json,
            "max_body_bytes": settings.max_body_bytes,
            "public_base_url": settings.public_base_url,
            "tts_queue_timeout_seconds": settings.tts_queue_timeout_seconds,
            "default_num_step": settings.default_num_step,
            "default_speed": settings.default_speed,
        },
        "runtime_config": await load_config(services.db),
    }


@router.get("/runtime-config", summary="Active ASR/LLM model settings and presets")
async def get_runtime_config(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin),
) -> dict:
    services = get_services(request)
    config = await load_config(services.db)
    return {
        "object": "runtime_config",
        "config": config,
        "presets": {"llm": LLM_PRESETS, "asr": ASR_PRESETS},
        "deploy": {
            "configured": bool(services.settings.deploy_github_token),
            "repo": services.settings.deploy_github_repo,
            "workflow": services.settings.deploy_github_workflow,
        },
    }


@router.put("/runtime-config", summary="Update ASR/LLM model settings and optionally trigger deploy")
async def update_runtime_config(
    payload: RuntimeConfigIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    actor = str(admin.get("usr") or "admin")
    current = await load_config(services.db)
    patch = payload.model_dump(exclude={"deploy"}, exclude_unset=True)
    config = validate_config(patch, base=current)
    await save_config(services.db, config, actor)
    apply_config(services, config)

    deploy_info: dict[str, Any] | None = None
    if payload.deploy and config["llm_mode"] == "local":
        deploy_info = await trigger_deploy(services, config, actor)
    await write_audit(
        services,
        request,
        actor=actor,
        action="runtime_config.update",
        target_type="runtime_config",
        target_id="service_units",
        detail={"config": config, "deploy_dispatched": bool(deploy_info)},
    )
    return {
        "object": "runtime_config",
        "config": config,
        "deploy": deploy_info,
    }


@router.post("/engine/reload", summary="Reload the engine (only allowed when stopped/error)")
async def engine_reload(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> dict:
    services = get_services(request)
    actor = str(admin.get("usr") or "admin")
    engine = services.engine
    try:
        await engine.reload()
    except EngineError as exc:
        await write_audit(
            services,
            request,
            actor=actor,
            action="engine.reload",
            target_type="engine",
            detail={"ok": False, "error": str(exc)[:300]},
        )
        raise APIError(
            409,
            "engine_reload_not_allowed",
            f"Cannot reload the engine now: {exc}",
            type="invalid_request_error",
        ) from exc
    desc = engine.describe()
    ok = bool(engine.ready)
    await write_audit(
        services,
        request,
        actor=actor,
        action="engine.reload",
        target_type="engine",
        detail={"ok": ok, "status": desc.get("status"), "error": desc.get("error")},
    )
    if not ok:
        raise APIError(
            500,
            "engine_reload_failed",
            f"Engine reload failed: {str(desc.get('error') or 'unknown error')[:300]}",
            type="api_error",
        )
    return {"object": "engine", "engine": desc}


# ---------------------------------------------------------------------------
# Admin playground
# ---------------------------------------------------------------------------


@router.post(
    "/playground/tts",
    summary="Test TTS with the admin session (not billed to any key)",
    response_class=Response,
)
async def playground_tts(
    payload: TTSRequestIn,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_write),
) -> Response:
    services = get_services(request)
    job = build_native_job(
        payload,
        settings=services.settings,
        source="playground",
        client_ip=client_ip(request, services.settings),
        user_agent=request_user_agent(request),
    )
    response = await services.tts.execute(job, key=None, enforce_limits=False)
    await write_audit(
        services,
        request,
        actor=str(admin.get("usr") or "admin"),
        action="playground.tts",
        target_type="tts_request",
        target_id=response.headers.get("X-Mojo-Request-Id"),
        detail={
            "mode": job.mode,
            "voice_id": job.voice_id,
            "response_format": job.response_format,
            "text_chars": len(job.text),
        },
    )
    return response
