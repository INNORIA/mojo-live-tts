"""API key, session, CSRF, rate-limit and login-throttle helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from fastapi import Request

API_KEY_PREFIX = "mjk_"
ADMIN_COOKIE = "mojo_admin_session"
USER_COOKIE = "mojo_user_session"


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------


def generate_api_key() -> tuple[str, str, str, str]:
    """Return ``(raw, prefix, last4, sha256_hash)`` for a new API key."""
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:12], raw[-4:], hash_api_key(raw)


def hash_api_key(raw: str) -> str:
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def mask_key(prefix: str, last4: str) -> str:
    return f"{prefix}...{last4}"


# ---------------------------------------------------------------------------
# Signed, expiring session tokens (stateless HMAC)
# ---------------------------------------------------------------------------


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class SessionSigner:
    def __init__(self, secret: str) -> None:
        self._key = secret.encode("utf-8")

    def dumps(self, payload: dict[str, Any]) -> str:
        body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        sig = _b64e(hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def loads(self, token: str | None) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        try:
            body, sig = token.split(".", 1)
            expected = _b64e(hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest())
            if not hmac.compare_digest(sig, expected):
                return None
            payload = json.loads(_b64d(body).decode("utf-8"))
            if not isinstance(payload, dict):
                return None
            exp = payload.get("exp")
            if not isinstance(exp, (int, float)) or exp <= time.time():
                return None
            return payload
        except Exception:
            return None


def new_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def create_admin_session(signer: SessionSigner, username: str, ttl_hours: int) -> tuple[str, dict[str, Any]]:
    now = int(time.time())
    payload = {
        "typ": "admin",
        "usr": username,
        "iat": now,
        "exp": now + ttl_hours * 3600,
        "csrf": new_csrf_token(),
    }
    return signer.dumps(payload), payload


def create_user_session(signer: SessionSigner, key_id: str, session_version: int, ttl_hours: int) -> tuple[str, dict[str, Any]]:
    now = int(time.time())
    payload = {
        "typ": "user",
        "kid": key_id,
        "sv": session_version,
        "iat": now,
        "exp": now + ttl_hours * 3600,
        "csrf": new_csrf_token(),
    }
    return signer.dumps(payload), payload


def verify_admin_credentials(settings: Any, username: str, password: str) -> bool:
    user_ok = hmac.compare_digest((username or "").encode("utf-8"), settings.admin_username.encode("utf-8"))
    pass_ok = hmac.compare_digest((password or "").encode("utf-8"), settings.admin_password.encode("utf-8"))
    return bool(user_ok and pass_ok)


# ---------------------------------------------------------------------------
# Rate limiting (in-process, sliding window)
# ---------------------------------------------------------------------------


@dataclass
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_after: int
    retry_after: int


class SlidingWindowLimiter:
    """Sliding-window limiter. Suitable for the single-process service design."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_prune = 0.0

    def reset(self, key: str | None = None) -> None:
        """Clear one bucket (``key``) or every bucket (``key is None``)."""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)

    def _prune(self, now: float, window: float) -> None:
        # Drop empty/expired buckets occasionally to bound memory.
        if now - self._last_prune < 60:
            return
        self._last_prune = now
        for key in list(self._hits):
            bucket = self._hits[key]
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            if not bucket:
                del self._hits[key]

    def check(self, key: str, limit: int, window: float = 60.0) -> RateLimitResult:
        """Check whether *key* may make a request, and record it if allowed."""
        now = time.monotonic()
        with self._lock:
            self._prune(now, window)
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            if len(bucket) >= limit:
                oldest = bucket[0]
                retry_after = max(1, int(oldest + window - now + 0.999))
                return RateLimitResult(False, limit, 0, retry_after, retry_after)
            bucket.append(now)
            remaining = max(0, limit - len(bucket))
            reset_after = max(1, int(bucket[0] + window - now + 0.999))
            return RateLimitResult(True, limit, remaining, reset_after, 0)

    def peek(self, key: str, limit: int, window: float = 60.0) -> tuple[int, int]:
        """Return ``(remaining, reset_after)`` without consuming a hit."""
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.get(key)
            if not bucket:
                return limit, 0
            while bucket and now - bucket[0] >= window:
                bucket.popleft()
            return max(0, limit - len(bucket)), max(0, int((bucket[0] + window - now) if bucket else 0))


class LoginLimiter:
    """Counts failed logins per key (typically IP + scope) and blocks brute force."""

    def __init__(self, max_failures: int = 10, window_seconds: float = 900.0) -> None:
        self.max_failures = max_failures
        self.window = window_seconds
        self._fails: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, bucket: deque[float], now: float) -> None:
        while bucket and now - bucket[0] >= self.window:
            bucket.popleft()

    def blocked(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            bucket = self._fails.get(key)
            if not bucket:
                return False, 0
            self._prune(bucket, now)
            if not bucket:
                self._fails.pop(key, None)
                return False, 0
            if len(bucket) >= self.max_failures:
                return True, max(1, int(bucket[0] + self.window - now + 0.999))
            return False, 0

    def fail(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._fails.setdefault(key, deque())
            self._prune(bucket, now)
            bucket.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------


def client_ip(request: Request, settings: Any) -> str:
    if getattr(settings, "trust_proxy", False):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        real = request.headers.get("x-real-ip")
        if real:
            return real.strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def request_user_agent(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:300]


def extract_bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None
