"""FastAPI dependencies: admin/user sessions, CSRF, bearer API keys, audit."""

from __future__ import annotations

import hmac
import logging
from typing import Any, Optional

from fastapi import Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.db import APIKey, AuditLog
from app.errors import APIError
from app.security import (
    ADMIN_COOKIE,
    USER_COOKIE,
    client_ip,
    extract_bearer,
    hash_api_key,
)
from app.services import Services
from app.timeutil import utcnow

logger = logging.getLogger("mojo.deps")

# Declared so OpenAPI documents the Bearer scheme; auto_error=False lets us
# raise the unified error envelope instead of FastAPI's default 403.
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="API key issued from the admin panel. Send `Authorization: Bearer mjk_...`.",
)


def get_services(request: Request) -> Services:
    return request.app.state.services


# ---------------------------------------------------------------------------
# Admin session
# ---------------------------------------------------------------------------


def _admin_payload(request: Request) -> dict[str, Any] | None:
    services = get_services(request)
    token = request.cookies.get(ADMIN_COOKIE)
    payload = services.signer.loads(token) if token else None
    if not payload or payload.get("typ") != "admin":
        return None
    if payload.get("usr") != services.settings.admin_username:
        return None
    return payload


def require_admin(request: Request) -> dict[str, Any]:
    payload = _admin_payload(request)
    if payload is None:
        raise APIError(
            401,
            "admin_auth_required",
            "Admin login required. POST /api/admin/login with username and password.",
            type="authentication_error",
        )
    return payload


def check_csrf(request: Request, payload: dict[str, Any]) -> None:
    header = request.headers.get("x-csrf-token") or ""
    expected = str(payload.get("csrf") or "")
    if not header or not expected or not hmac.compare_digest(header, expected):
        raise APIError(
            403,
            "csrf_failed",
            "Missing or invalid CSRF token. Read csrf_token from /api/admin/me or "
            "/api/user/me and send it as X-CSRF-Token.",
            type="permission_error",
        )


def require_admin_write(request: Request) -> dict[str, Any]:
    payload = require_admin(request)
    check_csrf(request, payload)
    return payload


# ---------------------------------------------------------------------------
# User web session (cookie referencing an API key)
# ---------------------------------------------------------------------------


async def _touch_key_last_used(services: Services, key: APIKey) -> None:
    now = utcnow()
    last = key.last_used_at
    if last is not None and (now - last).total_seconds() < 30:
        return
    try:
        async with services.db.sessionmaker() as session:
            db_key = await session.get(APIKey, key.id)
            if db_key is not None:
                db_key.last_used_at = now
                await session.commit()
        key.last_used_at = now
    except Exception:
        logger.debug("Could not update last_used_at", exc_info=True)


async def _user_session(request: Request) -> tuple[APIKey, dict[str, Any]]:
    services = get_services(request)
    token = request.cookies.get(USER_COOKIE)
    payload = services.signer.loads(token) if token else None
    if not payload or payload.get("typ") != "user" or not payload.get("kid"):
        raise APIError(
            401,
            "user_session_invalid",
            "User session is missing or expired. Log in again with your API key.",
            type="authentication_error",
        )
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, payload["kid"])
    if key is None:
        raise APIError(
            401,
            "user_session_invalid",
            "The API key for this session no longer exists. Log in again.",
            type="authentication_error",
        )
    if int(payload.get("sv") or 0) != int(key.session_version or 0):
        raise APIError(
            401,
            "user_session_invalid",
            "This session was invalidated because the API key was rotated. Log in again.",
            type="authentication_error",
        )
    status = key.status()
    if status == "revoked":
        raise APIError(
            401,
            "key_revoked",
            "This API key has been revoked.",
            type="authentication_error",
        )
    if status == "expired":
        raise APIError(
            401,
            "key_expired",
            "This API key has expired.",
            type="authentication_error",
        )
    await _touch_key_last_used(services, key)
    return key, payload


async def require_user(request: Request) -> tuple[APIKey, dict[str, Any]]:
    return await _user_session(request)


async def require_user_write(request: Request) -> tuple[APIKey, dict[str, Any]]:
    key, payload = await _user_session(request)
    check_csrf(request, payload)
    return key, payload


# ---------------------------------------------------------------------------
# Bearer API key
# ---------------------------------------------------------------------------


def _key_auth_error(status: str) -> APIError:
    if status == "revoked":
        return APIError(
            401,
            "key_revoked",
            "This API key has been revoked.",
            type="authentication_error",
        )
    if status == "expired":
        return APIError(
            401,
            "key_expired",
            "This API key has expired.",
            type="authentication_error",
        )
    return APIError(401, "invalid_api_key", "Invalid API key.", type="authentication_error")


async def authenticate_api_key(services: Services, raw_key: str) -> APIKey:
    digest = hash_api_key(raw_key)
    async with services.db.sessionmaker() as session:
        result = await session.execute(select(APIKey).where(APIKey.key_hash == digest))
        key = result.scalar_one_or_none()
    if key is None:
        raise APIError(
            401,
            "invalid_api_key",
            "Invalid API key. Check the key or ask an administrator to issue a new one.",
            type="authentication_error",
        )
    status = key.status()
    if status != "active":
        raise _key_auth_error(status)
    await _touch_key_last_used(services, key)
    return key


async def require_bearer(
    request: Request,
    _scheme: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> APIKey:
    services = get_services(request)
    raw = extract_bearer(request)
    if not raw:
        raise APIError(
            401,
            "unauthenticated",
            "Missing API key. Send 'Authorization: Bearer <api_key>'.",
            type="authentication_error",
        )
    return await authenticate_api_key(services, raw.strip())


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


async def write_audit(
    services: Services,
    request: Request,
    *,
    actor: str,
    action: str,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    """Append an audit log entry. Never pass secrets in *detail*."""
    try:
        async with services.db.sessionmaker() as session:
            session.add(
                AuditLog(
                    actor=(actor or "system")[:120],
                    action=action[:80],
                    target_type=target_type[:40] if target_type else None,
                    target_id=str(target_id)[:80] if target_id is not None else None,
                    detail_json=detail,
                    ip=(ip or client_ip(request, services.settings))[:64],
                    request_id=getattr(request.state, "request_id", None),
                    created_at=utcnow(),
                )
            )
            await session.commit()
    except Exception:
        logger.exception("Could not write audit log (action=%s)", action)
