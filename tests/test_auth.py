"""Admin/user session auth, CSRF, login throttling, bearer API key auth."""

from __future__ import annotations

from datetime import timedelta

import httpx

from app.db import APIKey
from app.timeutil import utcnow
from tests.helpers import ADMIN_CREDS, assert_error, bearer, create_key, make_key


async def test_admin_login_me_logout(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/admin/me")
    assert_error(r, 401, "admin_auth_required")

    # wrong password
    r = await client.post(
        "/api/admin/login", json={"username": "admin", "password": "wrong-password"}
    )
    assert_error(r, 401, "invalid_credentials")

    r = await client.post("/api/admin/login", json=ADMIN_CREDS)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["user"] == {"username": "admin", "role": "admin"}
    assert len(data["csrf_token"]) >= 16
    assert data["expires_at"]
    set_cookie = r.headers.get("set-cookie", "")
    assert "mojo_admin_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.lower() or "samesite=lax" in set_cookie.lower()

    r = await client.get("/api/admin/me")
    assert r.status_code == 200
    me = r.json()
    assert me["authenticated"] is True
    assert me["username"] == "admin"
    assert me["role"] == "admin"
    assert me["csrf_token"] == data["csrf_token"]
    assert me["server"]["engine_status"] == "ready"
    assert me["server"]["engine_ready"] is True
    assert me["server"]["model"] == "mojo-tts-1"
    assert me["server"]["version"] == "1.0.0"

    # admin session alone is not enough for bearer endpoints
    r = await client.get("/v1/me")
    assert_error(r, 401, "unauthenticated")

    r = await client.post("/api/admin/logout")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    r = await client.get("/api/admin/me")
    assert_error(r, 401, "admin_auth_required")


async def test_admin_login_audit_and_rate_limit(client: httpx.AsyncClient) -> None:
    for _ in range(10):
        r = await client.post(
            "/api/admin/login", json={"username": "admin", "password": "wrong-password"}
        )
        assert_error(r, 401, "invalid_credentials")

    # blocked even with correct credentials
    r = await client.post("/api/admin/login", json=ADMIN_CREDS)
    err = assert_error(r, 429, "too_many_attempts")
    assert int(r.headers.get("retry-after", "0")) >= 1
    assert "retry" in err["message"].lower()

    # a different client IP is not blocked (trust_proxy disabled -> same client, so
    # verify the audit trail from the DB instead)
    services = client._transport.app.state.services  # type: ignore[attr-defined]
    from sqlalchemy import select
    from app.db import AuditLog

    async with services.db.sessionmaker() as session:
        actions = (
            await session.execute(
                select(AuditLog.action).where(AuditLog.action == "admin.login_failed")
            )
        ).scalars().all()
    assert len(actions) == 10


async def test_csrf_required_for_admin_writes(client: httpx.AsyncClient) -> None:
    csrf = (await client.post("/api/admin/login", json=ADMIN_CREDS)).json()["csrf_token"]

    # create without CSRF
    r = await client.post("/api/admin/keys", json={"name": "no csrf"})
    assert_error(r, 403, "csrf_failed")

    r = await client.post(
        "/api/admin/keys",
        json={"name": "bad csrf"},
        headers={"X-CSRF-Token": "wrong-token"},
    )
    assert_error(r, 403, "csrf_failed")

    r = await client.post(
        "/api/admin/keys", json={"name": "good csrf"}, headers={"X-CSRF-Token": csrf}
    )
    assert r.status_code == 201, r.text


async def test_user_login_session_csrf_and_logout(client: httpx.AsyncClient) -> None:
    raw = await make_key(client, name="user web key")

    # login with bad key
    r = await client.post("/api/user/login", json={"api_key": "mjk_not-a-real-key"})
    assert_error(r, 401, "invalid_api_key")

    # unauthenticated user API
    r = await client.get("/api/user/me")
    assert_error(r, 401, "user_session_invalid")

    r = await client.post("/api/user/login", json={"api_key": raw})
    assert r.status_code == 200, r.text
    login = r.json()
    assert login["ok"] is True
    assert login["user"]["name"] == "user web key"
    assert login["csrf_token"]
    set_cookie = r.headers.get("set-cookie", "")
    assert "mojo_user_session=" in set_cookie
    assert "HttpOnly" in set_cookie

    r = await client.get("/api/user/me")
    assert r.status_code == 200
    me = r.json()
    assert me["authenticated"] is True
    assert me["user"]["name"] == "user web key"
    assert me["csrf_token"] == login["csrf_token"]
    assert me["model"] == "mojo-tts-1"
    assert me["limits"]["max_text_chars"] == 5000
    assert "quota" in me and "rate_limit" in me
    assert me["server"]["engine_status"] == "ready"

    body = {"text": "Xin chào từ giao diện người dùng.", "voice_id": "voice-clone", "response_format": "wav"}

    # CSRF missing -> 403
    r = await client.post("/api/user/tts", json=body)
    assert_error(r, 403, "csrf_failed")

    r = await client.post(
        "/api/user/tts", json=body, headers={"X-CSRF-Token": login["csrf_token"]}
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["x-mojo-mode"] == "clone"
    request_id = r.headers["x-mojo-request-id"]
    audio = r.content
    assert len(audio) > 100

    r = await client.get("/api/user/requests")
    assert r.status_code == 200
    rows = r.json()
    assert rows["total"] == 1
    assert rows["data"][0]["id"] == request_id
    assert rows["data"][0]["source"] == "user"

    r = await client.get(f"/api/user/requests/{request_id}/audio")
    assert r.status_code == 200
    assert r.content == audio
    r = await client.get(f"/api/user/requests/{request_id}/audio", params={"download": "true"})
    assert r.status_code == 200
    assert "attachment" in r.headers.get("content-disposition", "")
    r = await client.get(f"/api/user/requests/{request_id}")
    assert r.status_code == 200
    assert r.json()["id"] == request_id

    r = await client.post("/api/user/logout")
    assert r.json() == {"ok": True}
    r = await client.get("/api/user/me")
    assert_error(r, 401, "user_session_invalid")


async def test_user_session_revoked_key_and_rotation(
    client: httpx.AsyncClient, services: object
) -> None:
    raw = await make_key(client, name="revoke me")
    r = await client.post("/api/user/login", json={"api_key": raw})
    assert r.status_code == 200
    key_id = r.json()["user"]["id"]

    # admin rotates the key -> old session invalidated
    csrf = (await client.post("/api/admin/login", json=ADMIN_CREDS)).json()["csrf_token"]
    r = await client.post(
        f"/api/admin/keys/{key_id}/rotate", headers={"X-CSRF-Token": csrf}
    )
    assert r.status_code == 200, r.text
    new_raw = r.json()["api_key"]
    assert new_raw != raw
    r = await client.get("/api/user/me")
    assert_error(r, 401, "user_session_invalid")

    # old bearer secret no longer works, new one does
    r = await client.get("/v1/me", headers=bearer(raw))
    assert_error(r, 401, "invalid_api_key")
    r = await client.get("/v1/me", headers=bearer(new_raw))
    assert r.status_code == 200

    # new login, then revoke directly in the DB without bumping session_version
    # -> the session reports the key as revoked
    r = await client.post("/api/user/login", json={"api_key": new_raw})
    assert r.status_code == 200
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        key.revoked_at = utcnow()
        await session.commit()
    r = await client.get("/api/user/me")
    assert_error(r, 401, "key_revoked")


async def test_user_login_throttle(client: httpx.AsyncClient) -> None:
    for _ in range(10):
        r = await client.post("/api/user/login", json={"api_key": "mjk_wrongwrongwrong"})
        assert_error(r, 401, "invalid_api_key")
    r = await client.post("/api/user/login", json={"api_key": "mjk_wrongwrongwrong"})
    assert_error(r, 429, "too_many_attempts")


async def test_bearer_auth_errors(client: httpx.AsyncClient, services: object) -> None:
    # missing
    r = await client.get("/v1/me")
    assert_error(r, 401, "unauthenticated")

    # garbage
    r = await client.get("/v1/me", headers={"Authorization": "Basic abc"})
    assert_error(r, 401, "unauthenticated")

    r = await client.get("/v1/me", headers=bearer("mjk_does-not-exist"))
    assert_error(r, 401, "invalid_api_key")

    raw = await make_key(client, name="expiring")
    key_id = (await client.get("/v1/me", headers=bearer(raw))).json()["id"]

    # expire the key directly in the DB
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        key.expires_at = utcnow() - timedelta(minutes=1)
        await session.commit()

    r = await client.get("/v1/me", headers=bearer(raw))
    err = assert_error(r, 401, "key_expired")
    assert err["type"] == "authentication_error"

    # user web login with expired key
    r = await client.post("/api/user/login", json={"api_key": raw})
    assert_error(r, 401, "invalid_api_key")


async def test_v1_me_shape(client: httpx.AsyncClient) -> None:
    csrf = (await client.post("/api/admin/login", json=ADMIN_CREDS)).json()["csrf_token"]
    created = await create_key(
        client, csrf, name="me key", rate_limit_rpm=42, monthly_char_limit=1234, notes="hello"
    )
    raw = created["api_key"]
    r = await client.get("/v1/me", headers=bearer(raw))
    assert r.status_code == 200
    me = r.json()
    assert me["object"] == "api_key"
    assert me["name"] == "me key"
    assert me["status"] == "active"
    assert me["rate_limit_rpm"] == 42
    assert me["monthly_char_limit"] == 1234
    assert me["rate_limit"]["limit_rpm"] == 42
    assert me["quota"]["limit"] == 1234
    assert me["quota"]["used"] == 0
    assert me["model"] == "mojo-tts-1"
    assert "key_hash" not in me
    assert "api_key" not in me
