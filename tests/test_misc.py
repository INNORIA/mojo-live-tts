"""Models endpoint, error envelope edge cases and misc HTTP behaviour."""

from __future__ import annotations

import tempfile
from pathlib import Path

import httpx

from tests.conftest import run_app
from tests.helpers import assert_error, bearer, make_key


async def test_models_endpoint(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/models")
    assert r.status_code == 200
    data = r.json()
    assert data["object"] == "list"
    assert [m["id"] for m in data["data"]] == [
        "mojo-tts-1",
        "cohere",
        "Qwen/Qwen3-14B-AWQ",
    ]
    m = data["data"][0]
    assert m["object"] == "model"
    assert m["owned_by"] == "mojo"
    assert m["service"] == "tts"
    assert m["modes"] == ["auto", "design", "clone"]
    assert set(m["response_formats"]) == {"mp3", "wav", "flac", "opus", "aac", "pcm"}
    assert m["capabilities"]["tts"] is True
    assert m["capabilities"]["streaming"] is True
    assert m["capabilities"]["streaming_endpoint"] == "/v1/tts/stream"
    assert m["capabilities"]["openai_compatible"] == "/v1/audio/speech"
    assert data["data"][1]["service"] == "asr"
    assert data["data"][1]["endpoint"] == "/v1/audio/transcriptions"
    assert data["data"][1]["capabilities"]["billing_unit"] == "audio_seconds"
    assert data["data"][2]["service"] == "llm"
    assert data["data"][2]["endpoint"] == "/v1/chat/completions"
    assert data["data"][2]["capabilities"]["billing_unit"] == "tokens"
    assert all(item["object"] == "model" and item["created"] > 0 for item in data["data"])

    for name in ("mojo-tts-1", "mojo-tts", "OMNIVOICE", "tts-1", "tts-1-hd"):
        r = await client.get(f"/v1/models/{name}")
        assert r.status_code == 200, name
        assert r.json()["id"] == "mojo-tts-1"
    for name in ("cohere", "whisper-1", "gpt-4o-transcribe"):
        r = await client.get(f"/v1/models/{name}")
        assert r.status_code == 200, name
        assert r.json()["id"] == "cohere"
    for name in ("Qwen/Qwen3-14B-AWQ", "qwen3-14b", "gpt-4o", "gpt-4o-mini"):
        r = await client.get(f"/v1/models/{name}")
        assert r.status_code == 200, name
        assert r.json()["id"] == "Qwen/Qwen3-14B-AWQ"

    r = await client.get("/v1/models/nope")
    err = assert_error(r, 404, "model_not_found", param="model")
    assert all(item in err["message"] for item in ("mojo-tts-1", "cohere", "Qwen/Qwen3-14B-AWQ"))


async def test_unknown_model_is_rejected_on_tts(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    r = await client.post(
        "/v1/tts",
        json={"text": "hi", "model": "gpt-4o-mini-tts", "response_format": "wav"},
        headers=bearer(raw),
    )
    err = assert_error(r, 404, "model_not_found", param="model")
    assert err["type"] == "not_found_error"

    r = await client.post(
        "/v1/audio/speech",
        json={"input": "hi", "model": "nope", "voice": "auto", "response_format": "wav"},
        headers=bearer(raw),
    )
    assert_error(r, 404, "model_not_found", param="model")


async def test_request_id_is_echoed_and_generated(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz", headers={"X-Request-Id": "my-trace-123"})
    assert r.status_code == 200
    assert r.headers["x-request-id"] == "my-trace-123"
    r = await client.get("/healthz")
    assert r.headers["x-request-id"].startswith("req_")
    r = await client.get("/v1/nope")
    err = assert_error(r, 404, "not_found")
    assert err["request_id"] == r.headers["x-request-id"]


async def test_unhandled_exception_envelope() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        async with run_app(Path(tmp)) as (app, _mock):

            async def boom() -> None:  # pragma: no cover - always raises
                raise RuntimeError("unexpected boom")

            app.add_api_route("/__boom", boom, methods=["GET"])
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as c:
                r = await c.get("/__boom", headers={"X-Request-Id": "trace-boom"})
                assert r.status_code == 500, r.text
                body = r.json()
                assert body["error"]["code"] == "internal_error"
                assert body["error"]["type"] == "api_error"
                assert body["error"]["request_id"] == "trace-boom"
                assert r.headers["x-request-id"] == "trace-boom"
                assert "boom" not in body["error"]["message"]

                r = await c.get("/__boom")
                assert r.status_code == 500
                assert r.headers["x-request-id"].startswith("req_")
                assert r.json()["error"]["request_id"] == r.headers["x-request-id"]


async def test_bearer_token_formats(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)

    # lowercase bearer scheme accepted, extra whitespace tolerated
    r = await client.get("/v1/me", headers={"Authorization": f"bearer   {raw}  "})
    assert r.status_code == 200, r.text

    for bad in ("Basic abc", "Bearer", "Bearer   "):
        r = await client.get("/v1/me", headers={"Authorization": bad})
        assert_error(r, 401, "unauthenticated")

    r = await client.get("/v1/me", headers={"Authorization": "Bearer mjk_wrong"})
    assert_error(r, 401, "invalid_api_key")

    r = await client.get("/v1/me")
    assert_error(r, 401, "unauthenticated")

    # GET /v1/me shape
    me = (await client.get("/v1/me", headers=bearer(raw))).json()
    assert me["object"] == "api_key"
    assert me["name"] == "test key"
    assert me["id"].startswith("key_")
    assert "key_hash" not in str(me)
    assert raw not in str(me)
    assert me["usage"]["total_requests"] == 0
    assert me["quota"]["unlimited"] is True
    assert me["rate_limit"]["limit_rpm"] == 60
    assert me["model"] == "mojo-tts-1"


async def test_audio_content_types_and_headers(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    h = bearer(raw)
    expected = {
        "mp3": "audio/mpeg",
        "wav": "audio/wav",
        "flac": "audio/flac",
        "opus": "audio/ogg",
        "aac": "audio/aac",
        "pcm": "audio/pcm",
    }
    for fmt, media in expected.items():
        r = await client.post(
            "/v1/tts",
            json={"text": f"Kiểm tra {fmt}", "response_format": fmt},
            headers=h,
        )
        assert r.status_code == 200, (fmt, r.text)
        assert r.headers["content-type"].split(";")[0] == media, fmt
        assert r.headers["cache-control"] == "no-store"
        assert f".{fmt}" in r.headers["content-disposition"]
        assert float(r.headers["x-mojo-audio-duration-seconds"]) > 0
        assert float(r.headers["x-mojo-processing-ms"]) >= 0
        assert float(r.headers["x-mojo-queue-ms"]) >= 0
        assert r.headers["x-mojo-model"] == "mojo-tts-1"
        assert r.headers["x-mojo-request-id"].startswith("tts_")
        assert r.headers["x-ratelimit-limit"] == "60"
        assert r.headers["x-mojo-quota-limit"] == "unlimited"
        assert len(r.content) > 0
