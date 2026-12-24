"""User studio API (cookie session established with an API key)."""

from __future__ import annotations

import httpx

from app.main import cleanup_expired_audio
from app.timeutil import utcnow
from tests.helpers import assert_error, bearer, create_key, login_admin, make_key


async def _login(client: httpx.AsyncClient, raw: str) -> str:
    r = await client.post("/api/user/login", json={"api_key": raw})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True
    assert data["expires_at"].endswith("Z")
    return data["csrf_token"]


async def test_user_studio_flow(client: httpx.AsyncClient) -> None:
    csrf_admin = await login_admin(client)
    created = await create_key(
        client,
        csrf_admin,
        name="studio",
        rate_limit_rpm=30,
        monthly_char_limit=100,
    )
    raw = created["api_key"]
    key_id = created["key"]["id"]

    csrf = await _login(client, raw)

    r = await client.get("/api/user/me")
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["authenticated"] is True
    assert me["csrf_token"] == csrf
    assert me["user"]["id"] == key_id
    assert me["key"]["name"] == "studio"
    assert me["quota"]["limit"] == 100
    assert me["quota"]["used"] == 0
    assert me["rate_limit"]["limit_rpm"] == 30
    assert me["rate_limit"]["remaining"] == 30
    assert me["model"] == "mojo-tts-1"
    assert me["limits"]["max_text_chars"] >= 100
    assert "mp3" in me["limits"]["response_formats"]
    assert me["server"]["engine"] == "fake"
    assert me["server"]["engine_status"] == "ready"
    assert me["server"]["asr_available"] is True

    # CSRF is required on write
    r = await client.post("/api/user/tts", json={"text": "Xin chào studio.", "response_format": "wav"})
    assert_error(r, 403, "csrf_failed")

    h = {"X-CSRF-Token": csrf}
    r = await client.post(
        "/api/user/tts",
        json={"text": "Xin chào studio.", "voice_id": "voice-clone", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    rid1 = r.headers["x-mojo-request-id"]
    assert r.content[:4] == b"RIFF"
    r = await client.post(
        "/api/user/tts",
        json={"text": "Thiết kế giọng mới.", "instruct": "female calm", "response_format": "mp3"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    rid2 = r.headers["x-mojo-request-id"]

    # usage summary (scoped to this key)
    r = await client.get("/api/user/usage/summary")
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["object"] == "usage.summary"
    assert summary["summary"]["requests"] == 2
    assert summary["summary"]["succeeded"] == 2
    assert summary["summary"]["characters"] == len("Xin chào studio.") + len("Thiết kế giọng mới.")
    assert summary["quota"]["limit"] == 100

    # request history
    r = await client.get("/api/user/requests")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert rows["total"] == 2
    assert rows["data"][0]["id"] == rid2
    assert rows["data"][1]["id"] == rid1
    assert rows["data"][0]["audio_url"] == f"/api/user/requests/{rid2}/audio"
    assert rows["data"][0]["voice_id"] is None
    assert rows["data"][1]["voice_id"] == "voice-clone"

    by_mode = (await client.get("/api/user/requests", params={"mode": "clone"})).json()
    assert by_mode["total"] == 1 and by_mode["data"][0]["id"] == rid1
    by_status = (await client.get("/api/user/requests", params={"status": "failed"})).json()
    assert by_status["total"] == 0

    # request detail and audio
    r = await client.get(f"/api/user/requests/{rid1}")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["text"] == "Xin chào studio."
    assert detail["audio_url"] == f"/api/user/requests/{rid1}/audio"
    assert detail["has_audio"] is True
    r = await client.get(f"/api/user/requests/{rid1}/audio")
    assert r.status_code == 200
    assert r.content[:4] == b"RIFF"
    assert r.headers["cache-control"] == "private, max-age=3600"
    r = await client.get(f"/api/user/requests/{rid1}/audio", params={"download": "true"})
    assert "attachment" in r.headers.get("content-disposition", "")

    # another key's requests are invisible
    raw2 = await make_key(client, name="other")
    r = await client.post("/v1/tts", json={"text": "Người khác.", "response_format": "wav"}, headers=bearer(raw2))
    other_rid = r.headers["x-mojo-request-id"]
    assert_error(await client.get(f"/api/user/requests/{other_rid}"), 404, "request_not_found")
    assert_error(await client.get(f"/api/user/requests/{other_rid}/audio"), 404, "request_not_found")
    assert_error(await client.get("/api/user/requests/nope"), 404, "request_not_found")
    assert (await client.get("/api/user/requests")).json()["total"] == 2

    # logout clears the session and audits
    r = await client.post("/api/user/logout")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert_error(await client.get("/api/user/me"), 401, "user_session_invalid")

    csrf_admin = await login_admin(client)
    audit = (
        await client.get("/api/admin/audit", params={"action": "user.login", "target_id": key_id})
    ).json()
    assert audit["total"] == 1
    assert audit["data"][0]["actor"] == f"key:{key_id}"
    audit_out = (
        await client.get("/api/admin/audit", params={"action": "user.logout", "target_id": key_id})
    ).json()
    assert audit_out["total"] == 1


async def test_user_studio_days_bounds_and_validation(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    await _login(client, raw)
    r = await client.get("/api/user/usage/summary", params={"days": 0})
    assert r.status_code == 422
    r = await client.get("/api/user/usage/summary", params={"days": 91})
    assert r.status_code == 422
    r = await client.get("/api/user/requests", params={"limit": 0})
    assert r.status_code == 422
    r = await client.get("/api/user/requests", params={"limit": 101})
    assert r.status_code == 422
    r = await client.get("/api/user/requests", params={"status": "bogus"})
    assert r.status_code == 422


async def test_cleanup_expired_audio_retention(
    client: httpx.AsyncClient, services: object
) -> None:
    raw = await make_key(client)
    r = await client.post("/v1/tts", json={"text": "Lưu lâu.", "response_format": "wav"}, headers=bearer(raw))
    assert r.status_code == 200, r.text
    rid = r.headers["x-mojo-request-id"]
    detail = (await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))).json()
    created = detail["created_at"]
    path = (
        services.settings.resolved_data_dir
        / "audio"
        / created[:4]
        / created[5:7]
        / f"{rid}.wav"
    )
    assert path.is_file()

    # default retention is 14 days, so a fresh file stays
    result = await cleanup_expired_audio(services)
    assert result["deleted"] == 0
    assert path.is_file()

    # move the cutoff forward: file is now expired
    result = await cleanup_expired_audio(services, now=utcnow() + __import__("datetime").timedelta(days=15))
    assert result["deleted"] == 1
    assert result["freed_bytes"] == len(r.content)
    assert not path.exists()

    detail = (await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))).json()
    assert detail["has_audio"] is False
    assert detail["audio_url"] is None
    r = await client.get(f"/v1/usage/requests/{rid}/audio", headers=bearer(raw))
    assert_error(r, 404, "audio_not_available")

    # metadata survives cleanup
    rows = (await client.get("/v1/usage/requests", headers=bearer(raw))).json()
    assert rows["total"] == 1
    assert rows["data"][0]["status"] == "succeeded"

    # a second pass is a no-op
    result = await cleanup_expired_audio(services, now=utcnow() + __import__("datetime").timedelta(days=15))
    assert result["deleted"] == 0


async def test_cleanup_disabled_when_retention_zero() -> None:
    import tempfile
    from pathlib import Path

    from tests.conftest import run_app

    with tempfile.TemporaryDirectory() as tmp:
        async with run_app(Path(tmp), audio_retention_days=0) as (app, _mock):
            services = app.state.services
            result = await cleanup_expired_audio(services, now=utcnow() + __import__("datetime").timedelta(days=999))
            assert result == {"deleted": 0, "freed_bytes": 0, "kept": True}
