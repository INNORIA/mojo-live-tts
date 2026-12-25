"""Curated publish manifest: featured/default voices and hidden catalog entries."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from tests.conftest import run_app
from tests.helpers import admin_headers, assert_error, bearer, make_key


@contextlib.asynccontextmanager
async def _client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", follow_redirects=False
    ) as c:
        yield c


@contextlib.asynccontextmanager
async def _app_client(tmp_path: Path, **overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with run_app(tmp_path, **overrides) as (app, _mock):
        async with _client(app) as client:
            yield client


def test_load_publish_config_env_wins(tmp_path: Path) -> None:
    from app.config import Settings
    from app.voices import load_publish_config

    manifest = tmp_path / "published.json"
    manifest.write_text(
        json.dumps(
            {
                "default_voice_id": "voice-clone",
                "featured_voice_ids": ["voice-vi-male", "voice-asr"],
                "published_voice_ids": ["voice-clone", "voice-vi-male", "voice-asr"],
            }
        ),
        encoding="utf-8",
    )
    cfg = load_publish_config(Settings(voice_publish_file=str(manifest), default_voice_id="voice-vi-male"))
    assert cfg.default_voice_id == "voice-vi-male"
    assert cfg.featured_voice_ids == ("voice-vi-male", "voice-asr")
    assert cfg.published_ids == frozenset({"voice-clone", "voice-vi-male", "voice-asr"})


async def test_publish_manifest_filters_and_orders(tmp_path: Path) -> None:
    manifest = tmp_path / "published.json"
    manifest.write_text(
        json.dumps(
            {
                "default_voice_id": "voice-vi-male",
                "featured_voice_ids": ["voice-vi-male", "voice-asr"],
                "published_voice_ids": ["voice-vi-male", "voice-asr", "voice-clone"],
            }
        ),
        encoding="utf-8",
    )
    async with _app_client(tmp_path, voice_publish_file=str(manifest)) as client:
        r = await client.get("/v1/voices")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 3
        assert body["default_voice_id"] == "voice-vi-male"
        assert [v["id"] for v in body["data"]][:2] == ["voice-vi-male", "voice-asr"]

        facets = (await client.get("/v1/voices/facets")).json()
        assert facets["total"] == 3
        assert facets["cloneable"] == 3

        # Unpublished voice is invisible in catalog, sample and TTS clone mode.
        assert_error(await client.get("/v1/voices/voice-design"), 404, "voice_not_found")
        assert_error(await client.get("/v1/voices/voice-design/sample"), 404, "voice_not_found")
        raw = await make_key(client)
        assert_error(
            await client.post(
                "/v1/tts",
                json={"text": "Xin chào", "voice_id": "voice-design"},
                headers=bearer(raw),
            ),
            404,
            "voice_not_found",
        )

        status = await client.get("/api/admin/voices/status", headers=await admin_headers(client))
        assert status.status_code == 200, status.text
        assert status.json()["published_count"] == 3
        assert status.json()["catalog_count"] == 4


async def test_publish_manifest_hot_reload(tmp_path: Path) -> None:
    manifest = tmp_path / "published.json"
    manifest.write_text(
        json.dumps({"default_voice_id": "voice-clone", "published_voice_ids": ["voice-clone"]}),
        encoding="utf-8",
    )
    async with _app_client(tmp_path, voice_publish_file=str(manifest)) as client:
        assert (await client.get("/v1/voices")).json()["total"] == 1
        manifest.write_text(
            json.dumps(
                {
                    "default_voice_id": "voice-asr",
                    "featured_voice_ids": ["voice-asr"],
                    "published_voice_ids": ["voice-clone", "voice-vi-male", "voice-asr"],
                }
            ),
            encoding="utf-8",
        )
        r = await client.get("/v1/voices")
        assert r.json()["total"] == 3
        assert r.json()["data"][0]["id"] == "voice-asr"
        assert r.json()["default_voice_id"] == "voice-asr"


async def test_without_manifest_full_catalog(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/voices")
    assert r.status_code == 200
    assert r.json()["total"] == 4
    assert r.json()["default_voice_id"] is None


async def test_allow_unpublished_ids_opt_in_for_tts_only(tmp_path: Path) -> None:
    """With the opt-in flag, TTS accepts any known DB voice ID while the public catalog stays curated."""
    from app.config import Settings

    assert Settings().voice_allow_unpublished_ids is False

    manifest = tmp_path / "published.json"
    manifest.write_text(
        json.dumps(
            {
                "default_voice_id": "voice-vi-male",
                "featured_voice_ids": ["voice-vi-male"],
                "published_voice_ids": ["voice-vi-male"],
            }
        ),
        encoding="utf-8",
    )
    async with _app_client(
        tmp_path,
        voice_publish_file=str(manifest),
        voice_allow_unpublished_ids=True,
    ) as client:
        raw = await make_key(client)
        headers = bearer(raw)

        # Public catalog, details, samples and facets still expose only the manifest.
        assert (await client.get("/v1/voices")).json()["total"] == 1
        assert (await client.get("/v1/voices/facets")).json()["total"] == 1
        assert_error(await client.get("/v1/voices/voice-clone"), 404, "voice_not_found")
        assert_error(await client.get("/v1/voices/voice-clone/sample"), 404, "voice_not_found")

        # All three TTS entry points accept an unpublished-but-known DB ID.
        r = await client.post(
            "/v1/tts", json={"text": "Xin chào", "voice_id": "voice-clone"}, headers=headers
        )
        assert r.status_code == 200, r.text
        assert r.content

        r = await client.post(
            "/v1/audio/speech",
            json={"input": "Xin chào", "voice": "voice-clone"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.content

        r = await client.post(
            "/v1/tts/stream",
            json={"text": "Xin chào.", "voice_id": "voice-clone"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert '"type":"done"' in r.text

        # Publish bypass does not skip cloneability/DB existence checks.
        assert_error(
            await client.post(
                "/v1/tts", json={"text": "Xin chào", "voice_id": "voice-design"}, headers=headers
            ),
            400,
            "voice_not_cloneable",
        )
        assert_error(
            await client.post(
                "/v1/tts", json={"text": "Xin chào", "voice_id": "does-not-exist"}, headers=headers
            ),
            404,
            "voice_not_found",
        )
