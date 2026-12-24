"""Voice catalog: search, filters, facets, samples, sync and admin status."""

from __future__ import annotations

import httpx
import pytest

from tests.conftest import VOICES_URL
from tests.helpers import ADMIN_CREDS, assert_error


async def _admin_csrf(client: httpx.AsyncClient) -> str:
    r = await client.post("/api/admin/login", json=ADMIN_CREDS)
    assert r.status_code == 200
    return r.json()["csrf_token"]


async def test_voices_list_default_and_shape(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/voices")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["object"] == "list"
    assert data["total"] == 4
    assert data["limit"] == 24
    assert data["offset"] == 0
    assert data["has_more"] is False
    # recommended: ranked voice first
    assert data["data"][0]["id"] == "voice-clone"

    v = data["data"][0]
    assert v["name"] == "Ngọc Hân"
    assert v["language"] == "vi"
    assert v["languages"] == {"primary": "vi", "additional": ["en"]}
    assert v["gender"] == "female"
    assert v["accent"] == {"country": "VN", "region": "hanoi"}
    assert v["provider"] == "vieneu"
    assert v["provider_variant"] == "v1"
    assert v["styles"] == ["narration", "conversation"]
    assert v["tags"] == ["warm", "storytelling"]
    assert v["sample"]["preview_url"] == "/v1/voices/voice-clone/sample"
    assert v["sample"]["has_transcript"] is True
    assert v["sample"]["media_type"] == "audio/mpeg"
    assert v["sample"]["duration_seconds"] == 1.25
    assert v["cloneable"] is True
    assert v["ranking"]["all"]["rank"] == 1
    assert v["ranking"]["7d"]["rank"] == 3


async def test_voices_search_and_filters(client: httpx.AsyncClient) -> None:
    async def ids(**params: object) -> list[str]:
        r = await client.get("/v1/voices", params=params)
        assert r.status_code == 200, r.text
        return [v["id"] for v in r.json()["data"]]

    # accent-insensitive free-text search
    assert await ids(q="ngoc han") == ["voice-clone"]
    assert await ids(q="kể chuyện") == ["voice-clone"]
    assert set(await ids(q="tin tức")) == {"voice-vi-male"}
    assert await ids(q="no-such-term") == []

    assert set(await ids(language="vi")) == {"voice-clone", "voice-vi-male"}
    assert set(await ids(gender="male")) == {"voice-vi-male", "voice-asr"}
    assert set(await ids(provider="elevenlabs")) == {"voice-asr", "voice-design"}
    assert await ids(accent="saigon") == ["voice-vi-male"]
    assert await ids(accent="vn") == ["voice-clone", "voice-vi-male"]
    assert await ids(tag="calm") == ["voice-vi-male"]
    assert await ids(style="news") == ["voice-vi-male"]
    assert set(await ids(cloneable="true")) == {"voice-clone", "voice-vi-male", "voice-asr"}
    assert await ids(cloneable="false") == ["voice-design"]
    # combined
    assert await ids(language="vi", gender="female", cloneable="true") == ["voice-clone"]

    # sorting
    assert await ids(sort="name") == ["voice-design", "voice-vi-male", "voice-clone", "voice-asr"]
    popular = await ids(sort="popular")
    assert popular[0] == "voice-clone"  # has 7d rank, others do not


async def test_voices_pagination(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/voices", params={"limit": 2, "offset": 0})
    p1 = r.json()
    assert p1["total"] == 4 and len(p1["data"]) == 2 and p1["has_more"] is True
    r = await client.get("/v1/voices", params={"limit": 2, "offset": 2})
    p2 = r.json()
    assert len(p2["data"]) == 2 and p2["has_more"] is False
    assert {v["id"] for v in p1["data"]}.isdisjoint({v["id"] for v in p2["data"]})

    r = await client.get("/v1/voices", params={"limit": 0})
    assert r.status_code == 422


async def test_voice_facets(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/voices/facets")
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["total"] == 4
    assert f["cloneable"] == 3
    langs = {x["value"]: x["count"] for x in f["languages"]}
    assert langs == {"vi": 2, "en": 2}
    genders = {x["value"]: x["count"] for x in f["genders"]}
    assert genders == {"female": 2, "male": 2}
    providers = {x["value"]: x["count"] for x in f["providers"]}
    assert providers == {"elevenlabs": 2, "vieneu": 2}
    assert len(f["accents"]) == 3
    assert {a["region"] for a in f["accents"]} == {"hanoi", "saigon", "london"}
    styles = {x["value"]: x["count"] for x in f["styles"]}
    assert styles == {"news": 1, "narration": 1, "conversation": 1, "storytelling": 1}
    tags = {x["value"] for x in f["tags"]}
    assert tags == {"warm", "storytelling", "calm", "deep"}


async def test_voice_detail_and_404(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/voices/voice-clone")
    assert r.status_code == 200
    assert r.json()["id"] == "voice-clone"

    r = await client.get("/v1/voices/nope")
    err = assert_error(r, 404, "voice_not_found")
    assert err["param"] == "voice_id"


async def test_voice_samples_cached_and_etag(client: httpx.AsyncClient, mock: object) -> None:
    r = await client.get("/v1/voices/voice-clone/sample")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.content.startswith(b"ID3")
    assert "public, max-age=86400" == r.headers["cache-control"]
    etag = r.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert "inline" in r.headers["content-disposition"]

    sample_fetches = [u for u, _ in mock.requests if "/samples/" in u]
    assert len(sample_fetches) == 1

    # second call served from local cache (no new upstream fetch)
    r2 = await client.get("/v1/voices/voice-clone/sample")
    assert r2.status_code == 200 and r2.content == r.content
    assert len([u for u, _ in mock.requests if "/samples/" in u]) == 1

    # conditional request → 304
    r3 = await client.get("/v1/voices/voice-clone/sample", headers={"If-None-Match": etag})
    assert r3.status_code == 304
    assert r3.content == b""

    # refresh forces refetch
    r4 = await client.get("/v1/voices/voice-clone/sample", params={"refresh": "true"})
    assert r4.status_code == 200
    assert len([u for u, _ in mock.requests if "/samples/" in u]) == 2

    # wav sample
    r = await client.get("/v1/voices/voice-vi-male/sample")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"

    # no sample → 502
    r = await client.get("/v1/voices/voice-design/sample")
    assert_error(r, 502, "sample_unavailable")

    # unknown voice → 404
    r = await client.get("/v1/voices/nope/sample")
    assert_error(r, 404, "voice_not_found")


async def test_voice_sample_download_failure(client: httpx.AsyncClient, mock: object) -> None:
    mock.catalog["voices"][0]["sample"]["downloadUrl"] = "https://voices.test/samples/missing.mp3"
    mock.catalog["voices"][0]["sample"]["playbackUrl"] = "https://voices.test/samples/missing.mp3"
    r = await client.post("/api/admin/voices/sync", params={"force": "true"}, headers={"X-CSRF-Token": await _admin_csrf(client)})
    assert r.status_code == 200, r.text
    r = await client.get("/v1/voices/voice-clone/sample")
    assert_error(r, 502, "sample_unavailable")


async def test_admin_voices_status_and_sync(client: httpx.AsyncClient, mock: object) -> None:
    # unauthenticated
    r = await client.get("/api/admin/voices/status")
    assert_error(r, 401, "admin_auth_required")

    csrf = await _admin_csrf(client)

    r = await client.get("/api/admin/voices/status")
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["object"] == "voices.status"
    assert st["count"] == 4
    assert st["cloneable_count"] == 3
    assert st["syncing"] is False
    assert st["source_url"] == VOICES_URL
    assert st["asr_available"] is True
    assert st["raw_cache_present"] is True
    assert st["etag"] == '"catalog-v1"'
    assert st["latest_run"]["status"] == "succeeded"
    assert len(st["recent_runs"]) == 1
    assert st["latest_run"]["triggered_by"] == "test"

    requests_before = len([u for u, _ in mock.requests if u == VOICES_URL])

    # without CSRF → 403
    r = await client.post("/api/admin/voices/sync")
    assert_error(r, 403, "csrf_failed")

    # revalidation hits ETag → 304 not_modified, still "succeeded"
    r = await client.post("/api/admin/voices/sync", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["object"] == "voices.sync"
    assert data["result"]["status"] == "succeeded"
    assert data["result"]["not_modified"] is True
    assert data["result"]["voice_count"] == 4
    assert data["result"]["triggered_by"] == "admin:admin"
    assert data["status"]["latest_run"]["not_modified"] is True
    assert data["status"]["latest_run"]["status"] == "succeeded"
    assert data["status"]["latest_run"]["triggered_by"] == "admin:admin"
    assert mock.requests[-1][1].get("if-none-match") == '"catalog-v1"'

    # force ignores ETag and downloads everything
    r = await client.post(
        "/api/admin/voices/sync", params={"force": "true"}, headers={"X-CSRF-Token": csrf}
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["result"]["not_modified"] is False
    assert data["result"]["status"] == "succeeded"
    assert "if-none-match" not in mock.requests[-1][1]

    # upstream ETag changed → new catalog ingested
    mock.catalog["voices"][1]["name"] = "Minh Quân Mới"
    mock.etag = '"catalog-v2"'
    r = await client.post("/api/admin/voices/sync", headers={"X-CSRF-Token": csrf})
    data = r.json()
    assert data["result"]["not_modified"] is False
    r = await client.get("/v1/voices/voice-vi-male")
    assert r.json()["name"] == "Minh Quân Mới"

    # upstream failure → 502, failed run recorded, audit includes failure
    mock.fail_catalog = True
    r = await client.post("/api/admin/voices/sync", headers={"X-CSRF-Token": csrf})
    err = assert_error(r, 502, "voices_sync_failed")
    assert "500" in err["message"]
    r = await client.get("/api/admin/voices/status")
    st = r.json()
    assert st["latest_run"]["status"] == "failed"
    assert st["latest_run"]["error"]
    # existing voices are preserved on failure
    assert st["count"] == 4

    # audit log recorded both ok and failed sync attempts
    r = await client.get("/api/admin/audit", params={"action": "voices.sync"})
    items = r.json()["data"]
    assert len(items) == 4
    assert any(i["detail"]["ok"] is True for i in items)
    assert any(i["detail"]["ok"] is False for i in items)


async def test_catalog_page_bounds(client: httpx.AsyncClient) -> None:
    # limit over max is rejected by validation
    r = await client.get("/v1/voices", params={"limit": 101})
    assert r.status_code == 422
    # offset beyond total yields empty page
    r = await client.get("/v1/voices", params={"offset": 99})
    data = r.json()
    assert data["data"] == [] and data["total"] == 4 and data["has_more"] is False
