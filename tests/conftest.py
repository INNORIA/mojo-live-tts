"""Shared pytest fixtures: isolated app + mock voice catalog over ASGI."""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional

os.environ["MOJO_SKIP_DEFAULT_APP"] = "1"

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "adminpass123"
SECRET_KEY = "test-secret-key-" + "x" * 40
VOICES_URL = "https://voices.test/voice-data/voices.json"
SAMPLE_BYTES = {
    "clone.mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00fake-mp3-sample-bytes",
    "male.wav": b"RIFF$\x00\x00\x00WAVEfmt fake-wav-sample-bytes",
    "asr.mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00fake-asr-sample-bytes",
}
CATALOG_ETAG = '"catalog-v1"'


def _sample(name: str, **extra: Any) -> dict[str, Any]:
    data = SAMPLE_BYTES[name]
    out = {
        "downloadUrl": f"https://voices.test/samples/{name}",
        "playbackUrl": f"https://voices.test/samples/{name}",
        "mediaType": "audio/wav" if name.endswith(".wav") else "audio/mpeg",
        "durationSeconds": 1.25,
        "byteSize": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    out.update(extra)
    return out


def make_catalog() -> dict[str, Any]:
    return {
        "voices": [
            {
                "id": "voice-clone",
                "name": "Ngọc Hân",
                "description": "Giọng nữ miền Bắc ấm áp cho kể chuyện",
                "gender": "female",
                "languages": {"primary": "vi", "additional": ["en"]},
                "accent": {"country": "VN", "region": "hanoi"},
                "styles": ["narration", "conversation"],
                "tags": ["warm", "storytelling"],
                "source": {"provider": "vieneu", "variant": "v1", "externalId": "ext-1"},
                "sample": _sample("clone.mp3", text="Xin chào, tôi là Ngọc Hân."),
                "ranking": {
                    "all": {"rank": 1, "share": 0.42, "delta": 2, "computedAt": "2026-12-01T00:00:00Z"},
                    "7d": {"rank": 3, "share": 0.11, "delta": -1, "computedAt": "2026-12-01T00:00:00Z"},
                },
            },
            {
                "id": "voice-vi-male",
                "name": "Minh Quân",
                "description": "Giọng nam tin tức",
                "gender": "male",
                "languages": {"primary": "vi", "additional": []},
                "accent": {"country": "VN", "region": "saigon"},
                "styles": ["news"],
                "tags": ["calm"],
                "source": {"provider": "vieneu", "variant": "v1", "externalId": "ext-2"},
                "sample": _sample("male.wav", text="Bản tin hôm nay."),
            },
            {
                "id": "voice-asr",
                "name": "Oliver Reed",
                "description": "English storyteller without transcript",
                "gender": "male",
                "languages": {"primary": "en", "additional": []},
                "accent": {"country": "GB", "region": "london"},
                "styles": ["storytelling"],
                "tags": ["deep"],
                "source": {"provider": "elevenlabs", "variant": "v2", "externalId": "ext-3"},
                "sample": _sample("asr.mp3"),
            },
            {
                "id": "voice-design",
                "name": "Aria",
                "description": "Design-only voice (no sample)",
                "gender": "female",
                "languages": {"primary": "en", "additional": []},
                "source": {"provider": "elevenlabs", "variant": "v2", "externalId": "ext-4"},
                "sample": {},
            },
        ]
    }


class CatalogMock:
    """Mutable mock behaviour for the httpx transport."""

    def __init__(self) -> None:
        self.fail_catalog = False
        self.status_code = 200
        self.etag = CATALOG_ETAG
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.catalog = make_catalog()
        self.extra_handler: Optional[Callable[[httpx.Request], Optional[httpx.Response]]] = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((url, dict(request.headers)))
        if self.extra_handler is not None:
            extra = self.extra_handler(request)
            if extra is not None:
                return extra
        if url == VOICES_URL:
            if self.fail_catalog:
                return httpx.Response(500, text="boom")
            if self.status_code != 200:
                return httpx.Response(self.status_code, text="error")
            inm = request.headers.get("if-none-match")
            if inm and inm == self.etag:
                return httpx.Response(304, headers={"ETag": self.etag})
            return httpx.Response(
                200,
                json=self.catalog,
                headers={"ETag": self.etag, "Content-Type": "application/json"},
            )
        if url.startswith("https://voices.test/samples/"):
            name = url.rsplit("/", 1)[-1]
            data = SAMPLE_BYTES.get(name)
            if data is None:
                return httpx.Response(404)
            media = "audio/wav" if name.endswith(".wav") else "audio/mpeg"
            return httpx.Response(200, content=data, headers={"Content-Type": media})
        return httpx.Response(404, json={"error": "not found"})


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    data: dict[str, Any] = dict(
        env="test",
        data_dir=tmp_path / "data",
        admin_username=ADMIN_USERNAME,
        admin_password=ADMIN_PASSWORD,
        secret_key=SECRET_KEY,
        engine="fake",
        voice_data_url=VOICES_URL,
        voice_sync_on_startup=False,
        voice_sync_interval_seconds=3600,
        cleanup_interval_seconds=3600,
        audio_retention_days=14,
        enable_docs=True,
        default_rate_limit_rpm=60,
        public_base_url="",
        log_level="WARNING",
    )
    data.update(overrides)
    return Settings(**data)


@contextlib.asynccontextmanager
async def run_app(
    tmp_path: Path,
    *,
    sync_catalog: bool = True,
    extra_handler: Optional[Callable[[httpx.Request], Optional[httpx.Response]]] = None,
    **overrides: Any,
) -> AsyncIterator[tuple[Any, CatalogMock]]:
    """Start the app with lifespan; optionally sync the mock catalog first."""
    mock = CatalogMock()
    mock.extra_handler = extra_handler
    settings = make_settings(tmp_path, **overrides)
    application = create_app(settings, httpx_transport=httpx.MockTransport(mock))
    async with application.router.lifespan_context(application):
        services = application.state.services
        await services.engine._wait_ready(5.0)
        if sync_catalog:
            await services.catalog.sync(triggered_by="test")
        yield application, mock


@pytest_asyncio.fixture
async def app_env(tmp_path: Path) -> AsyncIterator[tuple[Any, CatalogMock]]:
    async with run_app(tmp_path) as env:
        yield env


@pytest.fixture
def app(app_env: tuple[Any, CatalogMock]) -> Any:
    return app_env[0]


@pytest.fixture
def mock(app_env: tuple[Any, CatalogMock]) -> CatalogMock:
    return app_env[1]


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", follow_redirects=False
    ) as c:
        yield c


@pytest.fixture
def services(app: Any) -> Any:
    return app.state.services


@pytest.fixture
def tmp_data(tmp_path: Path) -> Path:
    return tmp_path / "data"


AdminCall = Callable[..., Any]
