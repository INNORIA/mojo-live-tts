"""System endpoints, docs, pages, middleware and error envelope."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.conftest import run_app
from tests.helpers import assert_error


async def test_healthz_and_readyz(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.headers.get("x-request-id", "").startswith("req_")
    data = r.json()
    assert data["status"] == "ok"
    assert data["service"] == "mojo-tts"
    assert data["version"] == "1.0.0"

    r = await client.get("/readyz")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "ready"
    assert data["checks"]["database"] == "ok"
    assert data["checks"]["engine"] == "ready"
    assert data["checks"]["catalog"].startswith("ok (4)")


async def test_readyz_503_without_voices(tmp_path: Path) -> None:
    async with run_app(tmp_path, sync_catalog=False) as (app, _mock):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.get("/readyz")
            assert r.status_code == 503, r.text
            data = r.json()
            assert data["status"] == "not_ready"
            assert data["checks"]["catalog"] == "empty"


async def test_request_id_propagation_and_errors(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz", headers={"X-Request-Id": "my-trace_12345678"})
    assert r.headers["x-request-id"] == "my-trace_12345678"

    # invalid incoming id is replaced
    r = await client.get("/healthz", headers={"X-Request-Id": "bad id!"})
    assert r.headers["x-request-id"].startswith("req_")
    assert r.headers["x-request-id"] != "bad id!"

    r = await client.get("/does-not-exist")
    err = assert_error(r, 404, "not_found")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert err["type"] == "not_found_error"

    r = await client.get("/v1/nope", headers={"X-Request-Id": "trace-abc-0001"})
    err = assert_error(r, 404, "not_found")
    assert err["request_id"] == "trace-abc-0001"

    # wrong method -> unified envelope
    r = await client.delete("/healthz")
    assert_error(r, 405, "method_not_allowed")

    # invalid JSON -> 422 invalid_request
    r = await client.post(
        "/v1/tts", content=b"{not json", headers={"content-type": "application/json"}
    )
    assert_error(r, 422, "invalid_request")


async def test_body_size_limit(tmp_path: Path) -> None:
    async with run_app(tmp_path, max_body_bytes=512) as (app, _mock):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            big = b'{"text":"' + b"a" * 1024 + b'"}'
            r = await c.post(
                "/v1/tts", content=big, headers={"content-type": "application/json"}
            )
            assert_error(r, 413, "payload_too_large")


async def test_docs_and_agent_documents(client: httpx.AsyncClient) -> None:
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert spec["info"]["title"] == "Mojo TTS API"
    for path in ("/v1/tts", "/v1/audio/speech", "/v1/voices", "/v1/me", "/api/admin/login"):
        assert path in spec["paths"], path
    assert "bearer" in str(spec.get("components", {})).lower()

    r = await client.get("/docs")
    assert r.status_code == 200
    assert "swagger" in r.text.lower()

    for path in ("/llms.txt", "/agent-guide.md", "/AGENTS.md"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert len(r.text) > 40
        assert "/v1/tts" in r.text or "tts" in r.text.lower()

    r = await client.get("/robots.txt")
    assert r.status_code == 200
    assert "Disallow: /admin" in r.text


async def test_docs_disabled(tmp_path: Path) -> None:
    async with run_app(tmp_path, enable_docs=False) as (app, _mock):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            assert (await c.get("/docs")).status_code == 404
            r = await c.get("/openapi.json")
            assert r.status_code == 404
            assert_error(r, 404, "not_found")


async def test_web_pages_and_static_assets(client: httpx.AsyncClient) -> None:
    r = await client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "/static/user.js" in r.text
    assert "/static/app.css" in r.text
    assert "/static/favicon.svg" in r.text

    r = await client.get("/admin")
    assert r.status_code == 200
    assert "/static/admin.js" in r.text
    assert 'id="login-form"' in r.text
    assert 'id="tab-overview"' in r.text

    for name in ("app.css", "common.js", "user.js", "admin.js", "favicon.svg"):
        r = await client.get(f"/static/{name}")
        assert r.status_code == 200, name
        assert len(r.content) > 100

    r = await client.get("/favicon.ico")
    assert r.status_code == 200
    assert "svg" in r.headers["content-type"] or "icon" in r.headers["content-type"]


async def test_metrics(client: httpx.AsyncClient, app: object) -> None:
    # disabled by default
    r = await client.get("/metrics")
    assert_error(r, 404, "not_found")


async def test_metrics_with_token(client: httpx.AsyncClient, tmp_path: Path) -> None:
    async with run_app(tmp_path, metrics_token="secret-metrics-token") as (app, _mock):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.get("/metrics")
            assert_error(r, 401, "invalid_metrics_token")
            assert r.headers.get("www-authenticate") == "Bearer"

            r = await c.get("/metrics", headers={"Authorization": "Bearer wrong"})
            assert_error(r, 401, "invalid_metrics_token")

            r = await c.get(
                "/metrics", headers={"Authorization": "Bearer secret-metrics-token"}
            )
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/plain")
            assert "mojo_engine_ready 1" in r.text
            assert "mojo_voices_total 4" in r.text
            assert "mojo_requests_total" in r.text
