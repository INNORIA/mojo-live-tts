"""Reference transcript recovery through the internal ASR endpoint."""

from __future__ import annotations

import httpx
import pytest

from app.main import create_app
from tests.conftest import CatalogMock, make_settings
from tests.helpers import bearer, make_key


@pytest.mark.asyncio
async def test_internal_asr_unlocks_transcriptless_voice(tmp_path) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request):
        if str(request.url).startswith("https://asr.test/v1/audio/transcriptions"):
            calls.append(request)
            return httpx.Response(200, json={"text": "Hello from internal ASR."})
        return None

    mock = CatalogMock()
    mock.extra_handler = handler
    settings = make_settings(
        tmp_path,
        asr_base_url="https://asr.test/v1",
        asr_model="cohere",
        internal_ai_key="test-internal-key",
    )
    app = create_app(settings, httpx_transport=httpx.MockTransport(mock))
    async with app.router.lifespan_context(app):
        await app.state.services.engine._wait_ready(5.0)
        # Simulate MOJO_OMNIVOICE_ENABLE_ASR=0 on the real engine.
        app.state.services.engine.info = {"asr_available": False}
        await app.state.services.catalog.sync(triggered_by="test")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            raw = await make_key(client)

            r = await client.get("/v1/voices?cloneable=true")
            assert r.status_code == 200
            assert "voice-asr" in {v["id"] for v in r.json()["data"]}

            r = await client.get("/v1/voices/voice-asr")
            assert r.status_code == 200
            assert r.json()["cloneable"] is True

            facets = (await client.get("/v1/voices/facets")).json()
            assert facets["cloneable"] == 3

            r = await client.post(
                "/v1/tts",
                json={
                    "text": "Xin chào, thử giọng không transcript.",
                    "voice_id": "voice-asr",
                    "response_format": "wav",
                },
                headers=bearer(raw),
            )
            assert r.status_code == 200, r.text
            assert r.headers["x-mojo-mode"] == "clone"
            assert len(calls) == 1
            assert calls[0].headers.get("authorization") == "Bearer test-internal-key"

            # Second synthesis with different text reuses the cached transcript.
            r = await client.post(
                "/v1/tts",
                json={
                    "text": "Lần hai vẫn dùng được giọng này.",
                    "voice_id": "voice-asr",
                    "response_format": "wav",
                },
                headers=bearer(raw),
            )
            assert r.status_code == 200, r.text
            assert len(calls) == 1


@pytest.mark.asyncio
async def test_internal_asr_retries_without_unsupported_language(tmp_path) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request):
        if str(request.url).startswith("https://asr.test/v1/audio/transcriptions"):
            calls.append(request)
            body = request.content.decode("utf-8", "replace")
            if 'name="language"' in body:
                return httpx.Response(400, json={"error": {"code": "invalid_language"}})
            return httpx.Response(200, json={"text": "Auto-detected transcript."})
        return None

    mock = CatalogMock()
    mock.extra_handler = handler
    settings = make_settings(
        tmp_path, asr_base_url="https://asr.test/v1", asr_model="cohere"
    )
    app = create_app(settings, httpx_transport=httpx.MockTransport(mock))
    async with app.router.lifespan_context(app):
        await app.state.services.engine._wait_ready(5.0)
        app.state.services.engine.info = {"asr_available": False}
        await app.state.services.catalog.sync(triggered_by="test")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            raw = await make_key(client)
            r = await client.post(
                "/v1/tts",
                json={
                    "text": "Xin chào, thử giọng không transcript.",
                    "voice_id": "voice-asr",
                    "response_format": "wav",
                },
                headers=bearer(raw),
            )
            assert r.status_code == 200, r.text
            assert len(calls) == 2
            assert 'name="language"' not in calls[1].content.decode("utf-8", "replace")
