"""Tests for /v1/tts/stream (NDJSON and SSE)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from tests.helpers import assert_error, bearer, make_key


def _ndjson(text: str) -> list[dict]:
    return [json.loads(line) for line in text.strip().splitlines() if line.strip()]


def _sse(text: str) -> list[dict]:
    return [
        json.loads(block.split("data: ", 1)[1])
        for block in text.strip().split("\n\n")
        if block.startswith("event: ")
    ]


async def _issue(client: httpx.AsyncClient, **kwargs) -> str:
    return await make_key(client, name="stream", rate_limit_rpm=100, **kwargs)


@pytest.mark.asyncio
async def test_stream_ndjson_chunks_and_audio(client: httpx.AsyncClient) -> None:
    raw = await _issue(client, monthly_char_limit=1000)
    h = bearer(raw)
    text = "Chào bạn. Hôm nay thời tiết rất đẹp. Hẹn gặp lại ngày mai nhé."
    r = await client.post(
        "/v1/tts/stream",
        json={"text": text, "response_format": "wav"},
        headers={**h, "Accept": "application/x-ndjson", "Idempotency-Key": "stream-1"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert r.headers["x-mojo-request-id"].startswith("tts_")
    assert r.headers["x-mojo-quota-used"] == str(len(text))
    frames = _ndjson(r.text)
    chunks = [f for f in frames if f["type"] == "chunk"]
    done = [f for f in frames if f["type"] == "done"]
    assert len(chunks) >= 3
    assert [c["index"] for c in chunks] == list(range(len(chunks)))
    assert "".join(c["text"] for c in chunks).replace(" ", "") == text.replace(" ", "")
    assert chunks[0]["sample_rate"] == 24000
    assert chunks[0]["duration_seconds"] > 0
    pcm = base64.b64decode(chunks[0]["audio"])
    assert len(pcm) % 2 == 0 and len(pcm) > 100
    assert len(done) == 1
    assert done[0]["chunks"] == len(chunks)
    assert done[0]["ttfa_ms"] is not None
    assert done[0]["text_chars"] == len(text)
    request_id = done[0]["request_id"]

    # Combined audio is stored and served like any other request.
    audio = await client.get(f"/v1/usage/requests/{request_id}/audio", headers=h)
    assert audio.status_code == 200
    assert audio.content[:4] == b"RIFF"

    detail = await client.get(f"/v1/usage/requests/{request_id}", headers=h)
    assert detail.status_code == 200
    assert detail.json()["service"] == "tts"
    assert detail.json()["usage_value"] == len(text)

    # Idempotency replay returns the stored full audio.
    replay = await client.post(
        "/v1/tts/stream",
        json={"text": text, "response_format": "wav"},
        headers={**h, "Idempotency-Key": "stream-1"},
    )
    assert replay.status_code == 200
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.content == audio.content


@pytest.mark.asyncio
async def test_stream_sse_and_clone(client: httpx.AsyncClient) -> None:
    raw = await _issue(client)
    r = await client.post(
        "/v1/tts/stream",
        json={"text": "Xin chào. Chúc một ngày tốt lành.", "voice_id": "voice-clone", "response_format": "wav"},
        headers={**bearer(raw), "Accept": "text/event-stream"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "\r\n" not in r.text
    frames = _sse(r.text)
    assert frames[0]["type"] == "chunk"
    assert frames[-1]["type"] == "done"
    assert frames[-1]["mode"] == "clone"


@pytest.mark.asyncio
async def test_stream_preflight_errors(client: httpx.AsyncClient) -> None:
    raw = await _issue(client, monthly_char_limit=5)
    h = bearer(raw)
    assert_error(
        await client.post("/v1/tts/stream", json={"text": "123456"}, headers=h),
        429,
        "quota_exceeded",
    )
    other = bearer(await _issue(client))
    assert_error(
        await client.post("/v1/tts/stream", json={"text": "Xin chào.", "voice_id": "missing"}, headers=other),
        404,
        "voice_not_found",
    )
