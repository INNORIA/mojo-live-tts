"""Admin API: key lifecycle, dashboard, request explorer, audit, system, playground."""

from __future__ import annotations

from datetime import timedelta

import httpx

from app.timeutil import utcnow
from tests.helpers import (
    ADMIN_CREDS,
    assert_error,
    bearer,
    create_key,
    login_admin,
    make_key,
)


async def test_admin_endpoints_require_login(client: httpx.AsyncClient) -> None:
    for method, path in [
        ("get", "/api/admin/me"),
        ("get", "/api/admin/overview"),
        ("get", "/api/admin/keys"),
        ("post", "/api/admin/keys"),
        ("get", "/api/admin/requests"),
        ("get", "/api/admin/audit"),
        ("get", "/api/admin/system"),
        ("get", "/api/admin/voices/status"),
        ("post", "/api/admin/voices/sync"),
        ("post", "/api/admin/playground/tts"),
        ("post", "/api/admin/engine/reload"),
    ]:
        r = await getattr(client, method)(path)
        assert r.status_code == 401, (method, path, r.status_code, r.text)
        assert_error(r, 401, "admin_auth_required")


async def test_key_create_validation_and_one_time_secret(client: httpx.AsyncClient) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}

    r = await client.post("/api/admin/keys", json={"name": "  "}, headers=h)
    assert r.status_code == 422
    r = await client.post("/api/admin/keys", json={"name": "x", "bogus": 1}, headers=h)
    assert r.status_code == 422
    r = await client.post("/api/admin/keys", json={"name": "x", "rate_limit_rpm": 0}, headers=h)
    assert r.status_code == 422
    r = await client.post("/api/admin/keys", json={"name": "x", "monthly_char_limit": 0}, headers=h)
    assert r.status_code == 422

    # expiry in the past
    past = (utcnow() - timedelta(hours=1)).isoformat()
    r = await client.post("/api/admin/keys", json={"name": "past", "expires_at": past}, headers=h)
    assert_error(r, 422, "invalid_expiry", param="expires_at")

    # both expiry styles
    future = (utcnow() + timedelta(days=10)).isoformat()
    r = await client.post(
        "/api/admin/keys",
        json={"name": "both", "expires_at": future, "expires_in_days": 5},
        headers=h,
    )
    assert r.status_code == 422

    # valid creation
    r = await client.post(
        "/api/admin/keys",
        json={
            "name": "  Key một  ",
            "expires_in_days": 30,
            "rate_limit_rpm": 25,
            "monthly_char_limit": 500,
            "notes": "cho nhóm nội dung",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    data = r.json()
    raw = data["api_key"]
    assert raw.startswith("mjk_")
    assert len(raw) > 30
    assert data["object"] == "api_key"
    assert "shown only once" in data["warning"]
    key = data["key"]
    assert key["id"].startswith("key_")
    assert key["name"] == "Key một"
    assert key["key_prefix"] == raw[:12]
    assert key["key_last4"] == raw[-4:]
    assert key["masked_key"] == f"{raw[:12]}...{raw[-4:]}"
    assert key["status"] == "active"
    assert key["rate_limit_rpm"] == 25
    assert key["monthly_char_limit"] == 500
    assert key["notes"] == "cho nhóm nội dung"
    assert key["created_by"] == "admin"
    assert key["expires_at"] is not None
    assert key["created_at"].endswith("Z")
    assert "key_hash" not in key
    assert raw not in str(key)
    assert data["quota"]["limit"] == 500 and data["quota"]["used"] == 0

    # default rate limit from server settings
    r = await client.post("/api/admin/keys", json={"name": "defaults"}, headers=h)
    d2 = r.json()
    assert d2["key"]["rate_limit_rpm"] == 60
    assert d2["key"]["monthly_char_limit"] is None
    assert d2["key"]["expires_at"] is None

    # listing never exposes the raw secret or hash
    r = await client.get("/api/admin/keys")
    listing = r.json()
    assert listing["total"] == 2
    text = r.text
    assert raw not in text
    assert "key_hash" not in text
    assert "api_key" not in text
    item = [k for k in listing["data"] if k["id"] == key["id"]][0]
    assert item["usage"]["total_requests"] == 0
    assert item["usage"]["succeeded"] == 0

    # search and status filters
    assert (await client.get("/api/admin/keys", params={"q": "một"})).json()["total"] == 1
    assert (await client.get("/api/admin/keys", params={"q": raw[:12]})).json()["total"] == 1
    assert (await client.get("/api/admin/keys", params={"q": key["id"]})).json()["total"] == 1
    assert (await client.get("/api/admin/keys", params={"q": "zzzz"})).json()["total"] == 0
    assert (await client.get("/api/admin/keys", params={"status": "revoked"})).json()["total"] == 0
    assert (await client.get("/api/admin/keys", params={"status": "active"})).json()["total"] == 2
    page = (await client.get("/api/admin/keys", params={"limit": 1, "offset": 0})).json()
    assert page["total"] == 2 and len(page["data"]) == 1 and page["has_more"] is True

    # create is audited
    r = await client.get("/api/admin/audit", params={"action": "key.create"})
    items = r.json()["data"]
    assert len(items) == 2
    assert items[0]["target_id"] == d2["key"]["id"]
    assert items[0]["target_type"] == "api_key"
    assert items[0]["detail"]["name"] == "defaults"


async def test_key_update_usage_revoke_rotate(client: httpx.AsyncClient) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}

    created = await create_key(
        client, csrf, name="sẽ đổi tên", rate_limit_rpm=50, monthly_char_limit=100
    )
    raw = created["api_key"]
    key_id = created["key"]["id"]

    # missing key
    r = await client.get("/api/admin/keys/key_doesnotexist")
    assert_error(r, 404, "key_not_found")
    r = await client.patch("/api/admin/keys/key_doesnotexist", json={"name": "x"}, headers=h)
    assert_error(r, 404, "key_not_found")

    # update
    r = await client.patch(
        f"/api/admin/keys/{key_id}",
        json={"name": "Tên mới", "rate_limit_rpm": 80, "monthly_char_limit": None, "notes": "updated"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    key = r.json()["key"]
    assert key["name"] == "Tên mới"
    assert key["rate_limit_rpm"] == 80
    assert key["monthly_char_limit"] is None
    assert key["notes"] == "updated"

    # update validation
    r = await client.patch(f"/api/admin/keys/{key_id}", json={"name": None}, headers=h)
    assert_error(r, 422, "invalid_request", param="name")
    r = await client.patch(
        f"/api/admin/keys/{key_id}",
        json={"expires_at": (utcnow() - timedelta(days=1)).isoformat()},
        headers=h,
    )
    assert_error(r, 422, "invalid_expiry", param="expires_at")

    # CSRF still required for patch
    r = await client.patch(f"/api/admin/keys/{key_id}", json={"name": "x"})
    assert_error(r, 403, "csrf_failed")

    # generate some usage
    for i in range(3):
        r = await client.post(
            "/v1/tts",
            json={"text": f"nội dung {i}", "voice_id": "voice-clone", "response_format": "wav"},
            headers=bearer(raw),
        )
        assert r.status_code == 200, r.text

    listed = [k for k in (await client.get("/api/admin/keys")).json()["data"] if k["id"] == key_id][0]
    assert listed["usage"]["total_requests"] == 3
    assert listed["usage"]["succeeded"] == 3
    assert listed["usage"]["characters"] == sum(len(f"nội dung {i}") for i in range(3))
    assert listed["usage"]["month_requests"] == 3
    assert listed["usage"]["audio_seconds"] > 0
    assert listed["last_used_at"] is not None

    r = await client.get(f"/api/admin/keys/{key_id}")
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["object"] == "api_key"
    assert detail["usage"]["total_requests"] == 3
    assert detail["quota"]["unlimited"] is True
    assert detail["rate_limit"]["limit_rpm"] == 80
    assert len(detail["recent_requests"]) == 3
    assert all(x["audio_url"].startswith("/api/admin/requests/") for x in detail["recent_requests"])

    # rotate → new secret, old invalid immediately
    r = await client.post(f"/api/admin/keys/{key_id}/rotate", headers=h)
    assert r.status_code == 200, r.text
    new_raw = r.json()["api_key"]
    assert new_raw != raw
    assert r.json()["key"]["key_prefix"] == new_raw[:12]
    r = await client.get("/v1/me", headers=bearer(raw))
    assert_error(r, 401, "invalid_api_key")
    r = await client.get("/v1/me", headers=bearer(new_raw))
    assert r.status_code == 200
    # usage is preserved across rotation (same key id)
    assert r.json()["id"] == key_id

    # revoke
    r = await client.post(
        f"/api/admin/keys/{key_id}/revoke", json={"reason": "hết dự án"}, headers=h
    )
    assert r.status_code == 200, r.text
    revoked = r.json()["key"]
    assert revoked["status"] == "revoked"
    assert revoked["revoked_at"] is not None
    assert revoked["revoked_reason"] == "hết dự án"

    r = await client.get("/v1/me", headers=bearer(new_raw))
    err = assert_error(r, 401, "key_revoked")
    assert err["type"] == "authentication_error"
    r = await client.post("/v1/tts", json={"text": "hi"}, headers=bearer(new_raw))
    assert_error(r, 401, "key_revoked")

    # second revoke → 409, rotate → 409
    r = await client.post(f"/api/admin/keys/{key_id}/revoke", headers=h)
    assert_error(r, 409, "key_already_revoked")
    r = await client.post(f"/api/admin/keys/{key_id}/rotate", headers=h)
    assert_error(r, 409, "key_revoked")

    # list filtered by revoked
    revoked_list = (await client.get("/api/admin/keys", params={"status": "revoked"})).json()
    assert revoked_list["total"] == 1
    assert revoked_list["data"][0]["id"] == key_id

    # audit trail for update/rotate/revoke
    actions = [
        item["action"]
        for item in (await client.get("/api/admin/audit", params={"target_id": key_id})).json()["data"]
    ]
    assert actions.count("key.update") == 1
    assert actions.count("key.rotate") == 1
    assert actions.count("key.revoke") == 1


async def test_expired_key_status(client: httpx.AsyncClient, services: object) -> None:
    from app.db import APIKey

    csrf = await login_admin(client)
    created = await create_key(client, csrf, name="expiring")
    key_id = created["key"]["id"]
    async with services.db.sessionmaker() as session:
        key = await session.get(APIKey, key_id)
        key.expires_at = utcnow() - timedelta(minutes=5)
        await session.commit()

    r = await client.get("/v1/me", headers=bearer(created["api_key"]))
    assert_error(r, 401, "key_expired")
    r = await client.get("/api/admin/keys", params={"status": "expired"})
    assert r.json()["total"] == 1
    r = await client.get(f"/api/admin/keys/{key_id}")
    assert r.json()["key"]["status"] == "expired"


async def test_overview_and_request_explorer(client: httpx.AsyncClient, services: object) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}
    k1 = await create_key(client, csrf, name="key one")
    k2 = await create_key(client, csrf, name="key two")
    raw1, raw2 = k1["api_key"], k2["api_key"]

    r = await client.post(
        "/v1/tts",
        json={"text": "Xin chào admin.", "voice_id": "voice-clone", "response_format": "wav"},
        headers=bearer(raw1),
    )
    assert r.status_code == 200
    rid1 = r.headers["x-mojo-request-id"]
    r = await client.post(
        "/v1/audio/speech",
        json={"input": "OpenAI style", "voice": "auto", "response_format": "mp3"},
        headers=bearer(raw2),
    )
    assert r.status_code == 200
    r = await client.post(
        "/v1/tts",
        json={"text": "Thiết kế giọng.", "instruct": "calm narrator", "response_format": "mp3"},
        headers=bearer(raw1),
    )
    assert r.status_code == 200
    r = await client.post(
        "/api/admin/playground/tts",
        json={"text": "Playground test.", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200
    rid_pg = r.headers["x-mojo-request-id"]

    # overview
    r = await client.get("/api/admin/overview", params={"days": 7})
    assert r.status_code == 200, r.text
    ov = r.json()
    assert ov["object"] == "admin.overview"
    assert ov["period"]["days"] == 7
    assert len(ov["daily"]) == 7
    s = ov["summary"]
    assert s["requests"] == 4
    assert s["succeeded"] == 4
    assert s["failed"] == 0
    assert s["success_rate"] == 1.0
    assert s["characters"] == len("Xin chào admin.") + len("OpenAI style") + len("Thiết kế giọng.") + len("Playground test.")
    assert s["audio_seconds"] > 0
    assert s["audio_bytes"] > 0
    assert s["avg_processing_ms"] is not None
    assert s["p95_processing_ms"] is not None
    assert ov["keys_summary"] == {"total": 2, "active": 2, "revoked": 0, "expired": 0}
    assert len(ov["top_keys"]) == 2
    assert ov["top_keys"][0]["requests"] == 2
    assert any(x["value"] == "wav" and x["requests"] == 2 for x in ov["by_format"])
    assert {x["value"] for x in ov["by_mode"]} == {"auto", "clone", "design"}
    assert {x["value"] for x in ov["by_source"]} == {"api", "openai", "playground"}
    assert len(ov["top_voices"]) >= 3
    assert ov["engine"]["status"] == "ready"
    assert ov["engine"]["ready"] is True
    assert ov["catalog"]["count"] == 4
    assert len(ov["voice_sync_runs"]) == 1
    assert ov["voice_sync_runs"][0]["status"] == "succeeded"
    assert ov["retention"]["audio_retention_days"] == 14
    assert len(ov["recent_requests"]) == 4
    assert ov["recent_requests"][0]["id"] == rid_pg
    assert ov["recent_requests"][0]["source"] == "playground"
    assert isinstance(ov["recent_errors"], list)

    # days validation
    r = await client.get("/api/admin/overview", params={"days": 0})
    assert r.status_code == 422
    r = await client.get("/api/admin/overview", params={"days": 91})
    assert r.status_code == 422

    # request explorer
    all_rows = (await client.get("/api/admin/requests")).json()
    assert all_rows["total"] == 4
    assert all_rows["data"][0]["id"] == rid_pg
    assert all_rows["data"][0]["audio_url"].startswith("/api/admin/requests/")

    by_key = (await client.get("/api/admin/requests", params={"key_id": k1["key"]["id"]})).json()
    assert by_key["total"] == 2
    assert all(x["key_name"] == "key one" for x in by_key["data"])

    by_source = (await client.get("/api/admin/requests", params={"source": "openai"})).json()
    assert by_source["total"] == 1 and by_source["data"][0]["mode"] == "auto"

    by_format = (await client.get("/api/admin/requests", params={"format": "wav"})).json()
    assert by_format["total"] == 2

    by_mode = (await client.get("/api/admin/requests", params={"mode": "design"})).json()
    assert by_mode["total"] == 1 and by_mode["data"][0]["text_preview"] == "Thiết kế giọng."

    by_voice = (await client.get("/api/admin/requests", params={"voice_id": "voice-clone"})).json()
    assert by_voice["total"] == 1 and by_voice["data"][0]["id"] == rid1

    by_q = (await client.get("/api/admin/requests", params={"q": "openai"})).json()
    assert by_q["total"] == 1

    today = utcnow().date().isoformat()
    by_date = (
        await client.get("/api/admin/requests", params={"start_date": today, "end_date": today})
    ).json()
    assert by_date["total"] == 4

    by_future = (await client.get("/api/admin/requests", params={"start_date": "2099-01-01"})).json()
    assert by_future["total"] == 0

    r = await client.get("/api/admin/requests", params={"start_date": "not-a-date"})
    assert_error(r, 422, "invalid_date", param="start_date")

    # request detail includes full text, key info and timings
    r = await client.get(f"/api/admin/requests/{rid1}")
    assert r.status_code == 200
    detail = r.json()
    assert detail["id"] == rid1
    assert detail["text"] == "Xin chào admin."
    assert detail["key_name"] == "key one"
    assert detail["key_prefix"] == raw1[:12]
    assert detail["audio_sha256"]
    assert detail["sample_rate"] == 24000
    assert detail["timings"]["total_ms"] >= detail["timings"]["processing_ms"]
    assert detail["audio_url"] == f"/api/admin/requests/{rid1}/audio"

    # admin can fetch any audio with or without download
    r = await client.get(f"/api/admin/requests/{rid1}/audio")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"
    r = await client.get(f"/api/admin/requests/{rid1}/audio", params={"download": "true"})
    assert "attachment" in r.headers.get("content-disposition", "")

    r = await client.get("/api/admin/requests/tts_nope")
    assert_error(r, 404, "request_not_found")
    r = await client.get("/api/admin/requests/tts_nope/audio")
    assert_error(r, 404, "request_not_found")

    # audit log
    audit = (await client.get("/api/admin/audit")).json()
    assert audit["total"] >= 3  # login + 2 key.create
    actions = [x["action"] for x in audit["data"]]
    assert "key.create" in actions
    assert "admin.login" in actions
    assert "playground.tts" in actions

    only_play = (await client.get("/api/admin/audit", params={"action": "playground.tts"})).json()
    assert only_play["total"] == 1
    assert only_play["data"][0]["target_id"] == rid_pg
    assert only_play["data"][0]["detail"]["mode"] == "auto"
    assert only_play["data"][0]["request_id"]

    by_actor = (await client.get("/api/admin/audit", params={"actor": "admin"})).json()
    assert by_actor["total"] == audit["total"]
    assert (await client.get("/api/admin/audit", params={"actor": "nobody"})).json()["total"] == 0
    paged = (await client.get("/api/admin/audit", params={"limit": 1, "offset": 0})).json()
    assert len(paged["data"]) == 1 and paged["has_more"] is True


async def test_system_info_and_playground_and_reload(client: httpx.AsyncClient) -> None:
    csrf = await login_admin(client)
    h = {"X-CSRF-Token": csrf}

    r = await client.get("/api/admin/system")
    assert r.status_code == 200, r.text
    sysinfo = r.json()
    assert sysinfo["object"] == "system"
    assert sysinfo["version"] == "1.0.0"
    assert sysinfo["environment"] == "test"
    assert sysinfo["uptime_seconds"] >= 0
    assert sysinfo["database"]["backend"] == "sqlite"
    assert sysinfo["database"]["ok"] is True
    assert sysinfo["database"]["counts"]["voices"] == 4
    assert sysinfo["database"]["counts"]["api_keys"] == 0
    assert sysinfo["engine"]["status"] == "ready"
    assert sysinfo["engine"]["engine"] == "fake"
    assert sysinfo["engine"]["details"]["fake"] is True
    assert sysinfo["catalog"]["count"] == 4
    assert sysinfo["storage"]["audio_retention_days"] == 14
    assert sysinfo["settings"]["engine"] == "fake"
    assert sysinfo["settings"]["metrics_enabled"] is False
    assert "host" in sysinfo
    text = r.text
    assert "adminpass123" not in text
    assert "test-secret-key" not in text

    # playground: CSRF required, success, not billed to any key, audited
    r = await client.post("/api/admin/playground/tts", json={"text": "Thử giọng.", "response_format": "wav"})
    assert_error(r, 403, "csrf_failed")
    r = await client.post(
        "/api/admin/playground/tts",
        json={"text": "Thử giọng.", "voice_id": "voice-clone", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav"
    assert r.headers["x-mojo-mode"] == "clone"
    pg_id = r.headers["x-mojo-request-id"]
    detail = (await client.get(f"/api/admin/requests/{pg_id}")).json()
    assert detail["source"] == "playground"
    assert detail["api_key_id"] is None

    # system info reflects the new request
    sysinfo = (await client.get("/api/admin/system")).json()
    assert sysinfo["database"]["counts"]["requests"] == 1
    assert sysinfo["database"]["requests_by_status"] == {"succeeded": 1}
    assert sysinfo["storage"]["stored_audio_bytes"] > 0

    # engine reload is refused while the engine is ready
    r = await client.post("/api/admin/engine/reload", headers=h)
    assert_error(r, 409, "engine_reload_not_allowed")
    audit = (await client.get("/api/admin/audit", params={"action": "engine.reload"})).json()
    assert audit["total"] == 1
    assert audit["data"][0]["detail"]["ok"] is False

    # simulate a failed engine, then reload it
    engine = client._transport.app.state.services.engine  # type: ignore[attr-defined]
    engine.status = "error"
    engine.error = "simulated failure"
    engine.engine = None

    r = await client.get("/readyz")
    assert r.status_code == 503
    r = await client.post("/api/admin/engine/reload", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "engine"
    assert body["engine"]["status"] == "ready"
    assert body["engine"]["ready"] is True
    r = await client.get("/readyz")
    assert r.status_code == 200

    audit = (await client.get("/api/admin/audit", params={"action": "engine.reload"})).json()
    assert audit["total"] == 2
    assert audit["data"][0]["detail"]["ok"] is True
