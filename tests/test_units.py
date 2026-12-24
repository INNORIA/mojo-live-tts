"""Tests for the ASR / LLM service units and startup voice prewarming."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json

import httpx
import numpy as np
import pytest
import soundfile as sf

from tests.conftest import run_app
from tests.helpers import assert_error, bearer, make_key


def _wav_bytes(seconds: float = 2.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.zeros(int(seconds * rate), dtype="float32"), rate, format="WAV")
    return buf.getvalue()


def _make_handler(*, asr_text: str = "Xin chào", completion: str = "Chào bạn!"):
    seen = {"asr": [], "llm": []}

    def handler(request: httpx.Request) -> httpx.Response | None:
        url = str(request.url)
        if url.startswith("http://asr.test"):
            seen["asr"].append(request)
            return httpx.Response(
                200,
                json={"text": asr_text, "language": "vi"},
                headers={"Content-Type": "application/json"},
            )
        if url.startswith("http://llm.test"):
            seen["llm"].append(request)
            body = json.loads(request.content)
            if body.get("stream"):
                chunks = [
                    {"id": "c1", "object": "chat.completion.chunk", "choices": [{"delta": {"content": "Chào "}, "index": 0}]},
                    {"id": "c1", "object": "chat.completion.chunk", "choices": [{"delta": {"content": "bạn!"}, "index": 0}]},
                    {"id": "c1", "object": "chat.completion.chunk", "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}},
                ]
                lines = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                return httpx.Response(200, content=lines.encode(), headers={"Content-Type": "text/event-stream"})
            return httpx.Response(
                200,
                json={
                    "id": "c1",
                    "object": "chat.completion",
                    "choices": [{"message": {"role": "assistant", "content": completion}, "index": 0}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
                },
                headers={"Content-Type": "application/json"},
            )
        return None

    return seen, handler


@contextlib.asynccontextmanager
async def _env(tmp_path, **overrides):
    seen, handler = _make_handler(**{
        k: overrides.pop(k)
        for k in list(overrides)
        if k in {"asr_text", "completion"}
    })
    async with run_app(
        tmp_path,
        asr_base_url="http://asr.test/v1",
        llm_base_url="http://llm.test/v1",
        extra_handler=handler,
        **overrides,
    ) as (application, _):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application),
            base_url="http://testserver",
            follow_redirects=False,
        ) as client:
            yield client, seen


@pytest.mark.asyncio
async def test_asr_transcription_meters_seconds_and_quota(tmp_path) -> None:
    async with _env(tmp_path, asr_text="Xin chào") as (client, seen):
        raw = await make_key(client, name="asr", monthly_asr_seconds_limit=5)
        h = bearer(raw)

        r = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(2.0), "audio/wav")},
            data={"model": "cohere", "language": "vi", "response_format": "json"},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert r.json()["text"] == "Xin chào"
        assert float(r.headers["x-mojo-usage-value"]) == 2.0
        assert r.headers["x-mojo-quota-limit"] == "5"
        assert seen["asr"][0].url.path == "/v1/audio/transcriptions"

        requests = await client.get("/v1/usage/requests?service=asr", headers=h)
        assert requests.status_code == 200
        row = requests.json()["data"][0]
        assert row["service"] == "asr"
        assert row["usage_value"] == 2.0

        me = await client.get("/v1/me", headers=h)
        assert me.json()["quotas"]["asr"]["used"] == 2
        assert me.json()["quotas"]["asr"]["unit"] == "audio_seconds"
        assert me.json()["quotas"]["tts"]["used"] == 0

        # A 4-second clip exceeds the remaining 3 seconds of ASR quota.
        over = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("long.wav", _wav_bytes(4.0), "audio/wav")},
            headers=h,
        )
        assert_error(over, 429, "quota_exceeded")
        assert over.headers["x-mojo-quota-used"] == "2"


@pytest.mark.asyncio
async def test_llm_completions_json_and_sse_meter_tokens(tmp_path) -> None:
    async with _env(tmp_path) as (client, seen):
        raw = await make_key(client, name="llm", monthly_llm_tokens_limit=40)
        h = bearer(raw)

        r = await client.post(
            "/v1/chat/completions",
            json={"model": "Qwen/Qwen3-14B-AWQ", "messages": [{"role": "user", "content": "Xin chào"}]},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert r.headers["x-mojo-usage-value"] == "15"
        assert r.json()["choices"][0]["message"]["content"] == "Chào bạn!"

        stream = await client.post(
            "/v1/chat/completions",
            json={
                "messages": [
                    {"role": "user", "content": "Xin chào"},
                    {"role": "assistant", "content": "Chào bạn!"},
                ],
                "stream": True,
            },
            headers=h,
        )
        assert stream.status_code == 200, stream.text
        assert stream.headers["content-type"].startswith("text/event-stream")
        sent = json.loads(seen["llm"][-1].content)
        assert sent["stream_options"]["include_usage"] is True
        assert "data: [DONE]" in stream.text

        rows = await client.get("/v1/usage/requests?service=llm", headers=h)
        assert rows.status_code == 200
        assert [x["usage_value"] for x in rows.json()["data"]] == [15, 15]

        me = await client.get("/v1/me", headers=h)
        assert me.json()["quotas"]["llm"]["used"] == 30
        assert me.json()["quotas"]["llm"]["remaining"] == 10

        over = await client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "Một câu hỏi dài hơn thế này để vượt hạn mức token." * 2}]},
            headers=h,
        )
        assert_error(over, 429, "quota_exceeded")


@pytest.mark.asyncio
async def test_openai_model_aliases_resolve_and_unknown_404(tmp_path) -> None:
    async with _env(tmp_path) as (client, seen):
        h = bearer(await make_key(client, name="aliases"))
        models = (await client.get("/v1/models")).json()["data"]
        assert [m["id"] for m in models] == ["mojo-tts-1", "cohere", "Qwen/Qwen3-14B-AWQ"]

        r = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(1.0), "audio/wav")},
            data={"model": "whisper-1"},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert b'name="model"\r\n\r\ncohere\r\n' in seen["asr"][0].content

        r = await client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Xin chào"}]},
            headers=h,
        )
        assert r.status_code == 200, r.text
        assert json.loads(seen["llm"][0].content)["model"] == "Qwen/Qwen3-14B-AWQ"

        bad_asr = await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(1.0), "audio/wav")},
            data={"model": "nope-asr"},
            headers=h,
        )
        assert_error(bad_asr, 404, "model_not_found", param="model")

        bad_llm = await client.post(
            "/v1/chat/completions",
            json={"model": "nope-llm", "messages": [{"role": "user", "content": "Xin chào"}]},
            headers=h,
        )
        assert_error(bad_llm, 404, "model_not_found", param="model")
        assert len(seen["asr"]) == 1
        assert len(seen["llm"]) == 1


@pytest.mark.asyncio
async def test_usage_summary_breaks_down_services(tmp_path) -> None:
    async with _env(tmp_path) as (client, _):
        raw = await make_key(
            client,
            name="all",
            monthly_char_limit=500,
            monthly_asr_seconds_limit=20,
            monthly_llm_tokens_limit=100,
        )
        h = bearer(raw)
        assert (await client.post("/v1/tts", json={"text": "Xin chào."}, headers=h)).status_code == 200
        assert (await client.post(
            "/v1/audio/transcriptions",
            files={"file": ("a.wav", _wav_bytes(1.5), "audio/wav")},
            headers=h,
        )).status_code == 200
        assert (await client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "hi"}]},
            headers=h,
        )).status_code == 200

        summary = await client.get("/v1/usage/summary", headers=h)
        assert summary.status_code == 200
        data = summary.json()
        assert data["summary"]["characters"] == 9
        assert data["summary"]["asr_seconds"] == 1.5
        assert data["summary"]["llm_tokens"] == 15
        by_service = {x["service"]: x for x in data["by_service"]}
        assert set(by_service) == {"tts", "asr", "llm"}
        assert data["quotas"]["asr"]["unit"] == "audio_seconds"
        assert data["quotas"]["llm"]["unit"] == "tokens"


@pytest.mark.asyncio
async def test_startup_prewarm_creates_prompt_cache(tmp_path) -> None:
    from app.prewarm import prewarm_voices

    seen, handler = _make_handler(asr_text="Sample transcript")
    async with run_app(
        tmp_path,
        prewarm_voice_ids=["voice-clone", "voice-asr"],
        voice_sync_on_startup=True,
        asr_base_url="http://asr.test/v1",
        internal_ai_key="internal-secret",
        extra_handler=handler,
    ) as (application, _):
        services = application.state.services
        for _ in range(100):
            if len(services.engine.engine._prompts) == 2:
                break
            await asyncio.sleep(0.02)
        assert len(services.engine.engine._prompts) == 2
        assert seen["asr"] and seen["asr"][0].headers["authorization"] == "Bearer internal-secret"
        assert await prewarm_voices(services) == {"warmed": 0, "skipped": 2, "failed": 0}
