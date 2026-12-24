"""Rate limiting, monthly character quota and idempotency in-progress handling."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
from sqlalchemy import select

from app.db import APIKey, IdempotencyKey
from app.timeutil import utcnow
from tests.conftest import run_app
from tests.helpers import ADMIN_CREDS, assert_error, bearer, create_key, login_admin, make_key


async def _issue(client: httpx.AsyncClient, **payload: object) -> tuple[str, str]:
    csrf = await login_admin(client)
    data = await create_key(client, csrf, **payload)
    return data["api_key"], data["key"]["id"]


async def test_rate_limit_per_key(client: httpx.AsyncClient) -> None:
    raw, key_id = await _issue(client, name="limited", rate_limit_rpm=3)
    h = bearer(raw)

    for i in range(3):
        r = await client.post(
            "/v1/tts", json={"text": f"câu {i}", "response_format": "wav"}, headers=h
        )
        assert r.status_code == 200, r.text
        assert r.headers["x-ratelimit-limit"] == "3"
        assert r.headers["x-ratelimit-remaining"] == str(2 - i)
        assert int(r.headers["x-ratelimit-reset"]) >= 1

    r = await client.post("/v1/tts", json={"text": "câu 4", "response_format": "wav"}, headers=h)
    err = assert_error(r, 429, "rate_limit_exceeded")
    assert err["type"] == "rate_limit_error"
    assert int(r.headers["retry-after"]) >= 1
    assert r.headers["x-ratelimit-remaining"] == "0"
    assert r.headers["x-ratelimit-limit"] == "3"

    # rejected request is not stored
    me = (await client.get("/v1/me", headers=h)).json()
    assert me["quota"]["used"] == 15
    rows = (await client.get("/v1/usage/requests", headers=h)).json()
    assert rows["total"] == 3

    # other keys have their own buckets
    raw2 = await make_key(client, name="unlimited")
    r = await client.post("/v1/tts", json={"text": "ok", "response_format": "wav"}, headers=bearer(raw2))
    assert r.status_code == 200

    # admin can reset by updating the key limits and the limiter is cleared on rotate
    csrf = await login_admin(client)
    r = await client.post(f"/api/admin/keys/{key_id}/rotate", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    new_raw = r.json()["api_key"]
    r = await client.post("/v1/tts", json={"text": "after rotate", "response_format": "wav"}, headers=bearer(new_raw))
    assert r.status_code == 200, r.text


async def test_monthly_quota_exact_and_over(client: httpx.AsyncClient) -> None:
    raw, _key_id = await _issue(client, name="quota", monthly_char_limit=10, rate_limit_rpm=100)
    h = bearer(raw)

    r = await client.post("/v1/tts", json={"text": "123456", "response_format": "wav"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-quota-limit"] == "10"
    # the response header reports usage after this request completed
    assert r.headers["x-mojo-quota-used"] == "6"
    assert r.headers["x-mojo-quota-remaining"] == "4"

    me = (await client.get("/v1/me", headers=h)).json()
    assert me["quota"]["limit"] == 10
    assert me["quota"]["used"] == 6
    assert me["quota"]["remaining"] == 4
    assert me["quota"]["unlimited"] is False
    assert me["quota"]["period_start"].endswith("Z")

    # exactly fills remaining quota
    r = await client.post("/v1/tts", json={"text": "1234", "response_format": "wav"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-quota-used"] == "10"
    assert r.headers["x-mojo-quota-remaining"] == "0"

    # over quota → 429 with helpful headers; the attempt is recorded as failed
    r = await client.post("/v1/tts", json={"text": "1", "response_format": "wav"}, headers=h)
    err = assert_error(r, 429, "quota_exceeded")
    assert err["type"] == "rate_limit_error"
    assert r.headers["x-mojo-quota-limit"] == "10"
    assert r.headers["x-mojo-quota-used"] == "10"
    assert r.headers["x-mojo-quota-remaining"] == "0"
    assert r.headers["x-mojo-quota-reset"]
    assert int(r.headers["retry-after"]) >= 1

    rows = (await client.get("/v1/usage/requests", headers=h)).json()
    assert rows["total"] == 3
    ok_rows = (await client.get("/v1/usage/requests", params={"status": "succeeded"}, headers=h)).json()
    failed_rows = (await client.get("/v1/usage/requests", params={"status": "failed"}, headers=h)).json()
    assert ok_rows["total"] == 2
    assert failed_rows["total"] == 1
    assert failed_rows["data"][0]["error_code"] == "quota_exceeded"
    assert failed_rows["data"][0]["http_status"] == 429
    assert not failed_rows["data"][0]["audio_bytes"]
    assert failed_rows["data"][0]["has_audio"] is False
    summary = (await client.get("/v1/usage/summary", headers=h)).json()
    assert summary["quota"]["used"] == 10
    assert summary["quota"]["remaining"] == 0
    assert summary["summary"]["succeeded"] == 2
    assert summary["summary"]["failed"] == 1
    assert summary["summary"]["characters"] == 10

    # request exceeding the limit alone is also rejected
    r = await client.post("/v1/tts", json={"text": "x" * 11, "response_format": "wav"}, headers=h)
    assert_error(r, 429, "quota_exceeded")


async def test_quota_unlimited_when_null(client: httpx.AsyncClient) -> None:
    raw = await make_key(client, name="no-quota")
    h = bearer(raw)
    r = await client.post("/v1/tts", json={"text": "a" * 50, "response_format": "wav"}, headers=h)
    assert r.status_code == 200
    assert r.headers["x-mojo-quota-limit"] == "unlimited"
    assert r.headers["x-mojo-quota-used"] == "50"
    assert r.headers["x-mojo-quota-remaining"] == "unlimited"


async def test_quota_counts_across_modes_and_failed_not_counted(
    client: httpx.AsyncClient, services: object
) -> None:
    raw, _ = await _issue(client, name="quota-mixed", monthly_char_limit=20, rate_limit_rpm=100)
    h = bearer(raw)

    # clone
    r = await client.post("/v1/tts", json={"text": "12345", "voice_id": "voice-clone", "response_format": "wav"}, headers=h)
    assert r.status_code == 200
    # design
    r = await client.post("/v1/tts", json={"text": "6789", "instruct": "calm", "response_format": "wav"}, headers=h)
    assert r.status_code == 200
    # auto via OpenAI endpoint
    r = await client.post("/v1/audio/speech", json={"input": "abc", "voice": "auto", "response_format": "wav"}, headers=h)
    assert r.status_code == 200

    me = (await client.get("/v1/me", headers=h)).json()
    assert me["quota"]["used"] == 12

    # a failed synthesis must not consume quota
    original = services.engine.engine
    boom = _BoomEngine(original)
    services.engine.engine = boom
    try:
        r = await client.post("/v1/tts", json={"text": "12345678", "response_format": "wav"}, headers=h)
        assert_error(r, 500, "synthesis_failed")
    finally:
        services.engine.engine = original

    me = (await client.get("/v1/me", headers=h)).json()
    assert me["quota"]["used"] == 12
    # remaining 8 fits a 7-char request but not a 9-char one
    r = await client.post("/v1/tts", json={"text": "1234567", "response_format": "wav"}, headers=h)
    assert r.status_code == 200, r.text


class _BoomEngine:
    def __init__(self, wrapped: object) -> None:
        self._wrapped = wrapped

    @property
    def asr_available(self) -> bool:
        return True

    def synthesize(self, *args: object, **kwargs: object) -> object:
        from app.engine import EngineError

        raise EngineError("boom")


async def test_idempotency_in_progress_409(client: httpx.AsyncClient, services: object) -> None:
    raw = await make_key(client)
    h = {**bearer(raw), "Idempotency-Key": "in-flight-1"}
    body = {"text": "Đang xử lý.", "response_format": "wav"}

    r = await client.post("/v1/tts", json=body, headers=h)
    assert r.status_code == 200
    rid = r.headers["x-mojo-request-id"]

    # force the stored idempotency record back to in_progress (simulating a concurrent retry)
    import hashlib as _hashlib

    key_hash = _hashlib.sha256(raw.encode()).hexdigest()
    from app.tts import canonical_request_hash, build_native_job
    from tests.helpers import ADMIN_CREDS as _creds  # noqa: F401
    from app.schemas import TTSRequestIn

    settings = services.settings
    job = build_native_job(TTSRequestIn(**body), settings=settings, source="api")
    req_hash = canonical_request_hash(job)

    async with services.db.sessionmaker() as session:
        key = (await session.execute(select(APIKey).where(APIKey.key_hash == key_hash))).scalar_one()
        row = (
            await session.execute(
                select(IdempotencyKey).where(
                    IdempotencyKey.api_key_id == key.id, IdempotencyKey.key == "in-flight-1"
                )
            )
        ).scalar_one()
        assert row.request_hash == req_hash
        assert row.request_id == rid
        row.status = "in_progress"
        await session.commit()

    r = await client.post("/v1/tts", json=body, headers=h)
    assert_error(r, 409, "idempotency_in_progress")
    assert r.headers.get("retry-after") == "1"

    # restore completed; replay works again
    async with services.db.sessionmaker() as session:
        row = (
            await session.execute(
                select(IdempotencyKey).where(IdempotencyKey.key == "in-flight-1")
            )
        ).scalar_one()
        row.status = "completed"
        await session.commit()
    r = await client.post("/v1/tts", json=body, headers=h)
    assert r.status_code == 200
    assert r.headers.get("idempotent-replayed") == "true"


async def test_idempotency_result_expired_or_missing(client: httpx.AsyncClient, services: object) -> None:
    raw = await make_key(client)
    h = {**bearer(raw), "Idempotency-Key": "gone-1"}
    r = await client.post("/v1/tts", json={"text": "Mất file.", "response_format": "wav"}, headers=h)
    assert r.status_code == 200
    rid = r.headers["x-mojo-request-id"]

    # delete the audio file (like retention would)
    rows = (await client.get("/v1/usage/requests", headers=bearer(raw))).json()["data"]
    assert rows[0]["id"] == rid
    detail = (await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))).json()
    created = detail["created_at"]
    audio_file = services.settings.resolved_data_dir / "audio" / created[:4] / created[5:7] / f"{rid}.wav"
    assert audio_file.is_file()
    audio_file.unlink()

    r = await client.post("/v1/tts", json={"text": "Mất file.", "response_format": "wav"}, headers=h)
    err = assert_error(r, 409, "idempotency_result_unavailable")
    assert "new Idempotency-Key" in err["message"]


async def test_slow_engine_records_queue_and_processing() -> None:
    # separate app with an artificial engine delay so queue/processing are measurable
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        async with run_app(Path(tmp), fake_engine_delay_ms=40) as (app, _mock):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                raw = await make_key(c)
                results = await asyncio.gather(
                    *[
                        c.post("/v1/tts", json={"text": f"c {i}", "response_format": "wav"}, headers=bearer(raw))
                        for i in range(3)
                    ]
                )
                assert all(r.status_code == 200 for r in results)
                for r in results:
                    assert float(r.headers["x-mojo-processing-ms"]) >= 30
                rows = (await c.get("/v1/usage/requests", headers=bearer(raw))).json()
                assert rows["total"] == 3
                assert all(row["processing_ms"] >= 30 for row in rows["data"])
                assert all(row["queue_ms"] >= 0 for row in rows["data"])
                assert all(row["total_ms"] >= row["processing_ms"] for row in rows["data"])
