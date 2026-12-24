"""TTS synthesis: formats, modes, OpenAI compatibility, idempotency, validation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from app.audio import CONTENT_TYPES
from tests.helpers import assert_error, bearer, make_key


def _is_mp3(data: bytes) -> bool:
    return data.startswith(b"ID3") or (len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)


def _is_aac(data: bytes) -> bool:
    return len(data) > 1 and data[0] == 0xFF and (data[1] & 0xF0) == 0xF0


MAGIC = {
    "mp3": _is_mp3,
    "wav": lambda d: d[:4] == b"RIFF" and d[8:12] == b"WAVE",
    "flac": lambda d: d[:4] == b"fLaC",
    "opus": lambda d: d[:4] == b"OggS",
    "aac": _is_aac,
    "pcm": lambda d: len(d) > 100 and len(d) % 2 == 0,
}


@pytest.mark.parametrize("fmt", ["mp3", "wav", "flac", "opus", "aac", "pcm"])
async def test_all_response_formats(client: httpx.AsyncClient, fmt: str) -> None:
    raw = await make_key(client)
    body = {"text": "Mojo xin chào thế giới.", "voice_id": "voice-clone", "response_format": fmt}
    r = await client.post("/v1/tts", json=body, headers=bearer(raw))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == CONTENT_TYPES[fmt]
    assert MAGIC[fmt](r.content), (fmt, r.content[:24])
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-mojo-model"] == "mojo-tts-1"
    assert r.headers["x-mojo-mode"] == "clone"
    assert r.headers["x-mojo-request-id"].startswith("tts_")
    assert float(r.headers["x-mojo-audio-duration-seconds"]) > 0
    assert "filename=" in r.headers["content-disposition"]
    assert f".{fmt}" in r.headers["content-disposition"]


async def test_clone_mode_with_catalog_voice(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    body = {"text": "Câu chuyện buổi tối.", "voice_id": "voice-clone", "language": "vi", "speed": 1.1}
    r = await client.post("/v1/tts", json=body, headers=bearer(raw))
    assert r.status_code == 200, r.text
    rid = r.headers["x-mojo-request-id"]

    r2 = await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))
    assert r2.status_code == 200, r2.text
    row = r2.json()
    assert row["id"] == rid
    assert row["status"] == "succeeded"
    assert row["mode"] == "clone"
    assert row["voice_id"] == "voice-clone"
    assert row["voice_name"] == "Ngọc Hân"
    assert row["text_chars"] == len("Câu chuyện buổi tối.")
    assert row["response_format"] == "mp3"
    assert row["model"] == "mojo-tts-1"
    assert row["source"] == "api"
    assert row["speed"] == 1.1
    assert row["audio_duration_seconds"] > 0
    assert row["audio_bytes"] > 0
    assert row["processing_ms"] is not None
    assert row["prompt_cache_hit"] is False
    assert row["has_audio"] is True

    # audio download matches
    r3 = await client.get(f"/v1/usage/requests/{rid}/audio", headers=bearer(raw))
    assert r3.status_code == 200
    assert r3.headers["content-type"] == "audio/mpeg"
    assert r3.content[:4] == b"ID3" or r3.content[0] == 0xFF

    # second request for the same voice should hit the prompt cache
    r4 = await client.post("/v1/tts", json=body, headers=bearer(raw))
    assert r4.status_code == 200
    rid2 = r4.headers["x-mojo-request-id"]
    detail = (await client.get(f"/v1/usage/requests/{rid2}", headers=bearer(raw))).json()
    assert detail["prompt_cache_hit"] is True


async def test_design_mode_and_auto_mode(client: httpx.AsyncClient, mock: object) -> None:
    raw = await make_key(client)
    r = await client.post(
        "/v1/tts",
        json={"text": "Giọng kể chuyện trầm ấm.", "instruct": "calm Vietnamese male narrator", "response_format": "wav"},
        headers=bearer(raw),
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-mode"] == "design"

    r = await client.post(
        "/v1/tts", json={"text": "Xin chào.", "response_format": "wav"}, headers=bearer(raw)
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-mode"] == "auto"


async def test_voice_without_sample_uses_design_or_auto(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    # voice-design has no sample -> explicit 400 with a helpful message
    r = await client.post(
        "/v1/tts",
        json={"text": "A voice with no sample.", "voice_id": "voice-design", "response_format": "wav"},
        headers=bearer(raw),
    )
    err = assert_error(r, 400, "voice_not_cloneable", param="voice_id")
    assert "auto" in err["message"].lower() and "design" in err["message"].lower()


async def test_unknown_voice_404(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    r = await client.post(
        "/v1/tts", json={"text": "Xin chào.", "voice_id": "no-such-voice"}, headers=bearer(raw)
    )
    err = assert_error(r, 404, "voice_not_found")
    assert err["param"] == "voice_id"


async def test_validation_errors(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    h = bearer(raw)

    # empty text
    r = await client.post("/v1/tts", json={"text": "   "}, headers=h)
    assert r.status_code == 422

    # voice_id + instruct
    r = await client.post(
        "/v1/tts",
        json={"text": "hi", "voice_id": "voice-clone", "instruct": "calm"},
        headers=h,
    )
    assert r.status_code == 422

    # bad format
    r = await client.post("/v1/tts", json={"text": "hi", "response_format": "ogg"}, headers=h)
    assert r.status_code == 422

    # speed out of range
    r = await client.post("/v1/tts", json={"text": "hi", "speed": 2.0}, headers=h)
    assert r.status_code == 422

    # unknown model
    r = await client.post("/v1/tts", json={"text": "hi", "model": "gpt-9"}, headers=h)
    assert_error(r, 404, "model_not_found", param="model")

    # too long text
    r = await client.post("/v1/tts", json={"text": "a" * 5001}, headers=h)
    err = assert_error(r, 422, "text_too_long")
    assert err["param"] == "text"

    # extra field forbidden on native endpoint
    r = await client.post("/v1/tts", json={"text": "hi", "bogus": 1}, headers=h)
    assert r.status_code == 422

    # no API key
    r = await client.post("/v1/tts", json={"text": "hi"})
    assert_error(r, 401, "unauthenticated")


async def test_idempotency_key_replay_and_conflict(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    h = {**bearer(raw), "Idempotency-Key": "order-123"}
    body = {"text": "Một lần duy nhất.", "response_format": "wav"}

    r1 = await client.post("/v1/tts", json=body, headers=h)
    assert r1.status_code == 200, r1.text
    assert "idempotent-replayed" not in r1.headers
    rid = r1.headers["x-mojo-request-id"]

    r2 = await client.post("/v1/tts", json=body, headers=h)
    assert r2.status_code == 200
    assert r2.headers.get("idempotent-replayed") == "true"
    assert r2.headers["x-mojo-request-id"] == rid
    assert r2.content == r1.content

    # usage only counted once
    summary = (await client.get("/v1/usage/summary", headers=bearer(raw))).json()
    assert summary["summary"]["succeeded"] == 1
    assert summary["summary"]["characters"] == len(body["text"])

    # same key, different payload -> 409
    r3 = await client.post("/v1/tts", json={"text": "Khác hẳn.", "response_format": "wav"}, headers=h)
    assert_error(r3, 409, "idempotency_conflict")

    # different key -> separate request
    r4 = await client.post(
        "/v1/tts", json=body, headers={**bearer(raw), "Idempotency-Key": "order-124"}
    )
    assert r4.status_code == 200
    assert "idempotent-replayed" not in r4.headers
    assert r4.headers["x-mojo-request-id"] != rid

    # keys are scoped per API key
    raw2 = await make_key(client, name="second")
    r5 = await client.post("/v1/tts", json=body, headers={**bearer(raw2), "Idempotency-Key": "order-123"})
    assert r5.status_code == 200
    assert "idempotent-replayed" not in r5.headers


async def test_openai_compatible_speech(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    h = bearer(raw)

    # auto voice
    r = await client.post(
        "/v1/audio/speech",
        json={"model": "tts-1", "input": "Hello from Mojo TTS.", "voice": "auto", "response_format": "mp3"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.headers["x-mojo-mode"] == "auto"
    assert "x-ratelimit-limit" in r.headers
    assert "x-mojo-quota-used" in r.headers

    # catalog voice id
    r = await client.post(
        "/v1/audio/speech",
        json={"input": "Giọng Ngọc Hân.", "voice": "voice-clone", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-mode"] == "clone"

    # design with instructions
    r = await client.post(
        "/v1/audio/speech",
        json={"input": "A calm voice.", "voice": "design", "instructions": "calm narrator", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-mode"] == "design"

    # design:<instruct>
    r = await client.post(
        "/v1/audio/speech",
        json={"input": "An excited voice.", "voice": "design:excited young female", "response_format": "wav"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-mojo-mode"] == "design"

    # design without instructions -> 422
    r = await client.post(
        "/v1/audio/speech", json={"input": "Hello", "voice": "design"}, headers=h
    )
    err = assert_error(r, 422, "missing_instructions")
    assert err["param"] == "instructions"

    # design: without instruct -> 422
    r = await client.post(
        "/v1/audio/speech", json={"input": "Hello", "voice": "design:"}, headers=h
    )
    assert_error(r, 422, "missing_instructions", param="voice")

    # extra fields are ignored (OpenAI SDK sends unknown params sometimes)
    r = await client.post(
        "/v1/audio/speech",
        json={"input": "Hello", "voice": "auto", "response_format": "wav", "future_param": True},
        headers=h,
    )
    assert r.status_code == 200, r.text

    # source recorded as openai
    rows = (await client.get("/v1/usage/requests", headers=h)).json()
    assert rows["total"] == 5
    assert all(item["source"] == "openai" for item in rows["data"])

    # idempotency on OpenAI endpoint too
    r1 = await client.post(
        "/v1/audio/speech",
        json={"input": "Once.", "voice": "auto", "response_format": "wav"},
        headers={**h, "Idempotency-Key": "oai-1"},
    )
    r2 = await client.post(
        "/v1/audio/speech",
        json={"input": "Once.", "voice": "auto", "response_format": "wav"},
        headers={**h, "Idempotency-Key": "oai-1"},
    )
    assert r2.headers.get("idempotent-replayed") == "true"
    assert r2.content == r1.content


async def test_invalid_idempotency_key(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    r = await client.post(
        "/v1/tts",
        json={"text": "hi"},
        headers={**bearer(raw), "Idempotency-Key": "x" * 201},
    )
    assert_error(r, 400, "invalid_idempotency_key", param="Idempotency-Key")


async def test_usage_summary_and_request_isolation(client: httpx.AsyncClient) -> None:
    raw1 = await make_key(client, name="k1")
    raw2 = await make_key(client, name="k2")

    for text in ("một", "hai hai", "ba ba ba"):
        r = await client.post(
            "/v1/tts", json={"text": text, "response_format": "wav"}, headers=bearer(raw1)
        )
        assert r.status_code == 200

    r = await client.post(
        "/v1/tts", json={"text": "bốn", "response_format": "wav"}, headers=bearer(raw2)
    )
    assert r.status_code == 200
    rid2 = r.headers["x-mojo-request-id"]

    s1 = (await client.get("/v1/usage/summary", headers=bearer(raw1))).json()
    assert s1["object"] == "usage.summary"
    assert s1["key"]["name"] == "k1"
    assert s1["summary"]["requests"] == 3
    assert s1["summary"]["succeeded"] == 3
    assert s1["summary"]["failed"] == 0
    assert s1["summary"]["characters"] == 3 + 7 + 8
    assert s1["summary"]["audio_seconds"] > 0
    assert s1["summary"]["audio_bytes"] > 0
    assert s1["summary"]["success_rate"] == 1.0
    assert len(s1["daily"]) == 14
    assert s1["daily"][-1]["succeeded"] == 3
    assert len(s1["by_format"]) == 1
    assert s1["by_format"][0]["value"] == "wav"
    assert s1["by_mode"][0]["value"] == "auto"
    assert s1["by_source"][0]["value"] == "api"
    assert s1["quota"]["unlimited"] is True
    assert s1["rate_limit"]["limit_rpm"] == 60

    # key 1 cannot read key 2's requests
    r = await client.get(f"/v1/usage/requests/{rid2}", headers=bearer(raw1))
    assert_error(r, 404, "request_not_found")
    r = await client.get(f"/v1/usage/requests/{rid2}/audio", headers=bearer(raw1))
    assert_error(r, 404, "request_not_found")

    # key 2 sees one request
    rows = (await client.get("/v1/usage/requests", headers=bearer(raw2))).json()
    assert rows["total"] == 1
    assert rows["data"][0]["id"] == rid2
    assert rows["data"][0]["text_preview"].startswith("bốn")


async def test_pagination_and_filters_on_usage_requests(client: httpx.AsyncClient) -> None:
    raw = await make_key(client)
    h = bearer(raw)
    for i in range(5):
        r = await client.post(
            "/v1/tts",
            json={"text": f"câu {i}", "response_format": "wav" if i % 2 == 0 else "mp3"},
            headers=h,
        )
        assert r.status_code == 200

    page1 = (await client.get("/v1/usage/requests", params={"limit": 2, "offset": 0}, headers=h)).json()
    page2 = (await client.get("/v1/usage/requests", params={"limit": 2, "offset": 2}, headers=h)).json()
    assert page1["total"] == 5
    assert len(page1["data"]) == 2
    assert len(page2["data"]) == 2
    assert {x["id"] for x in page1["data"]}.isdisjoint({x["id"] for x in page2["data"]})
    # newest first
    assert page1["data"][0]["created_at"] >= page1["data"][1]["created_at"]

    wav_only = (await client.get("/v1/usage/requests", params={"format": "wav"}, headers=h)).json()
    assert wav_only["total"] == 3
    assert all(x["response_format"] == "wav" for x in wav_only["data"])
    assert wav_only["has_more"] is False
    wav_page = (await client.get("/v1/usage/requests", params={"format": "wav", "limit": 2}, headers=h)).json()
    assert wav_page["total"] == 3 and wav_page["has_more"] is True and len(wav_page["data"]) == 2

    mode_only = (await client.get("/v1/usage/requests", params={"mode": "auto"}, headers=h)).json()
    assert mode_only["total"] == 5
    none_failed = (await client.get("/v1/usage/requests", params={"status": "failed"}, headers=h)).json()
    assert none_failed["total"] == 0


async def test_audio_file_disk_layout(client: httpx.AsyncClient, tmp_data: Path) -> None:
    raw = await make_key(client)
    r = await client.post(
        "/v1/tts", json={"text": "Lưu file.", "response_format": "mp3"}, headers=bearer(raw)
    )
    rid = r.headers["x-mojo-request-id"]
    detail = (await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))).json()
    detail2 = (await client.get(f"/v1/usage/requests/{rid}", headers=bearer(raw))).json()
    assert detail["audio_url"] == f"/v1/usage/requests/{rid}/audio"
    assert detail["has_audio"] is True
    assert detail["audio_sha256"] == hashlib.sha256(r.content).hexdigest()
    assert detail["text"] == "Lưu file."
    created = detail2["created_at"] or detail["created_at"]
    year, month = created[:4], created[5:7]
    full = tmp_data / "audio" / year / month / f"{rid}.mp3"
    assert full.is_file()
    assert full.read_bytes() == r.content

    # download=true returns attachment
    r2 = await client.get(f"/v1/usage/requests/{rid}/audio", params={"download": "true"}, headers=bearer(raw))
    assert r2.status_code == 200
    assert "attachment" in r2.headers.get("content-disposition", "")
    assert r2.content == r.content


async def test_failed_request_recorded(client: httpx.AsyncClient, services: object) -> None:
    """Engine failure is recorded on the request row and surfaced to usage."""
    raw = await make_key(client)
    engine = services.engine
    original = engine.engine

    class Boom:
        asr_available = True
        sample_rate = 24000

        def describe(self) -> dict:
            return original.describe()

        def synthesize(self, *args: object, **kwargs: object) -> object:
            from app.engine import EngineError

            raise EngineError("boom")

    engine.engine = Boom()
    try:
        r = await client.post(
            "/v1/tts", json={"text": "Sẽ lỗi.", "response_format": "wav"}, headers=bearer(raw)
        )
        err = assert_error(r, 500, "synthesis_failed")
        assert err["type"] == "api_error"
    finally:
        engine.engine = original

    rows = (await client.get("/v1/usage/requests", params={"status": "failed"}, headers=bearer(raw))).json()
    assert rows["total"] == 1
    row = rows["data"][0]
    assert row["status"] == "failed"
    assert row["error_code"] == "synthesis_failed"
    assert "boom" in row["error_message"]
    assert row["http_status"] == 500
    assert row["has_audio"] is False

    summary = (await client.get("/v1/usage/summary", headers=bearer(raw))).json()
    assert summary["summary"]["requests"] == 1
    assert summary["summary"]["failed"] == 1
    assert summary["summary"]["succeeded"] == 0
    assert summary["summary"]["characters"] == 0

    # failed requests don't consume quota
    r = await client.get("/v1/me", headers=bearer(raw))
    assert r.json()["quota"]["used"] == 0
