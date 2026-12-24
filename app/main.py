"""FastAPI application factory for Mojo TTS.

``create_app`` wires routers, middleware, lifespan (database, engine, voice
catalog, background tasks) and the server-rendered web pages.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import secrets
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.templating import Jinja2Templates

from app import __version__
from app.config import MODEL_ID, VALID_FORMATS, Settings
from app.db import APIKey, AuditLog, Database, TTSRequest
from app.deps import get_services
from app.engine import EngineManager
from app.errors import APIError, error_payload, install_error_handlers
from app.metrics import Metrics
from app.prewarm import prewarm_voices
from app.runtimeconfig import apply_config, load_config
from app.routers import admin as admin_router
from app.routers import public as public_router
from app.routers import user as user_router
from app.security import (
    LoginLimiter,
    SessionSigner,
    SlidingWindowLimiter,
    client_ip,
    extract_bearer,
    request_user_agent,
)
from app.services import Services
from app.timeutil import iso_utc, utcnow
from app.tts import TTSService, resolve_audio_path
from app.units import UnitService
from app.voices import VoiceCatalog, VoiceSyncError

logger = logging.getLogger("mojo.main")

ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT_DIR / "templates"
STATIC_DIR = ROOT_DIR / "static"
DOCS_DIR = ROOT_DIR / "docs"

REQUEST_ID_HEADER = "X-Request-Id"
_SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
)
_EXPOSE_HEADERS = [
    REQUEST_ID_HEADER,
    "X-Mojo-Request-Id",
    "X-Mojo-Mode",
    "X-Mojo-Model",
    "X-Mojo-Audio-Duration-Seconds",
    "X-Mojo-Processing-Ms",
    "X-Mojo-Queue-Ms",
    "X-Mojo-Quota-Limit",
    "X-Mojo-Quota-Used",
    "X-Mojo-Quota-Remaining",
    "X-Mojo-Quota-Reset",
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Reset",
    "Idempotent-Replayed",
    "Retry-After",
    "Content-Disposition",
]

_OPENAPI_TAGS = [
    {"name": "public", "description": "OpenAI-compatible API under /v1 (TTS, ASR, LLM, models, catalog, usage)."},
    {"name": "admin", "description": "Admin API under /api/admin (cookie session + CSRF)."},
    {"name": "user", "description": "User studio API under /api/user (API-key cookie session + CSRF)."},
    {"name": "system", "description": "Health, readiness and metrics endpoints."},
]


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": iso_utc(utcnow()),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(settings: Settings) -> None:
    level = getattr(logging, (settings.log_level or "INFO").upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        if settings.log_json:
            handler.setFormatter(JsonLogFormatter())
        else:
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
            )
        root.addHandler(handler)
    root.setLevel(level)


# ---------------------------------------------------------------------------
# Request middleware: X-Request-Id, body-size limit, security headers
# ---------------------------------------------------------------------------


def _valid_request_id(value: str | None) -> Optional[str]:
    if not value:
        return None
    text = value.strip()
    if not (1 <= len(text) <= 64):
        return None
    if not all(ch.isalnum() or ch in "-_.:" for ch in text):
        return None
    return text


def _json_response_bytes(status: int, payload: dict[str, Any], content_type: str = "application/json") -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class RequestContextMiddleware:
    """Pure ASGI middleware adding a request id, limiting body size and
    attaching security headers to every HTTP response (including errors)."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def _send_json(
        self,
        send: Send,
        *,
        status: int,
        payload: dict[str, Any],
        request_id: str,
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        body = _json_response_bytes(status, payload)
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (REQUEST_ID_HEADER.lower().encode("ascii"), request_id.encode("ascii")),
            *_SECURITY_HEADERS,
        ]
        if extra_headers:
            headers.extend(extra_headers)
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        incoming = _valid_request_id(request.headers.get("x-request-id"))
        request_id = incoming or ("req_" + secrets.token_hex(8))
        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        # --- Body-size guard -------------------------------------------
        # ASR uploads are multipart audio and get their own (larger) limit.
        limit = (
            int(self.settings.asr_max_file_bytes)
            if scope["path"] == "/v1/audio/transcriptions"
            else int(self.settings.max_body_bytes)
        )
        content_length = request.headers.get("content-length")
        declared: Optional[int] = None
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = None
        if declared is not None and declared > limit:
            await self._send_json(
                send,
                status=413,
                payload=error_payload(
                    request,
                    "payload_too_large",
                    f"Request body is too large (limit {limit} bytes).",
                ),
                request_id=request_id,
            )
            return

        effective_receive: Receive = receive
        if declared is None and request.method in {"POST", "PUT", "PATCH"}:
            # Transfer-encoding: chunked (no content-length). Buffer up to limit+1.
            chunks: list[bytes] = []
            total = 0
            too_large = False
            disconnected = False
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    disconnected = True
                    break
                if message["type"] != "http.request":
                    continue
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > limit:
                    too_large = True
                    break
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            if too_large:
                await self._send_json(
                    send,
                    status=413,
                    payload=error_payload(
                        request,
                        "payload_too_large",
                        f"Request body is too large (limit {limit} bytes).",
                    ),
                    request_id=request_id,
                )
                return
            body = b"".join(chunks)

            async def replay_receive() -> Message:
                if disconnected:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": body, "more_body": False}

            effective_receive = replay_receive

        # --- Wrap send: add request id + security headers --------------
        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                for key, value in _SECURITY_HEADERS:
                    headers[key.decode("ascii")] = value.decode("ascii")
            await send(message)

        try:
            await self.app(scope, effective_receive, send_wrapper)
        except Exception:
            logger.exception(
                "Unhandled error in middleware for %s %s [%s]",
                request.method,
                request.url.path,
                request_id,
            )
            raise


# ---------------------------------------------------------------------------
# AUDIO retention cleanup & background loops
# ---------------------------------------------------------------------------


async def cleanup_expired_audio(services: Services, *, now: Any = None, limit: int = 500) -> dict[str, Any]:
    """Delete stored audio files older than the retention window.

    Rows keep their metadata but ``audio_path`` becomes NULL so the UI shows
    the audio as no longer available.
    """
    settings = services.settings
    days = int(settings.audio_retention_days or 0)
    if days <= 0:
        return {"deleted": 0, "freed_bytes": 0, "kept": True}
    now = now or utcnow()
    cutoff = now - timedelta(days=days)
    deleted = 0
    freed = 0
    async with services.db.sessionmaker() as session:
        rows = (
            await session.execute(
                TTSRequest.__table__.select()
                .with_only_columns(
                    TTSRequest.id, TTSRequest.audio_path
                )
                .where(
                    TTSRequest.audio_path.is_not(None),
                    TTSRequest.created_at < cutoff,
                )
                .order_by(TTSRequest.created_at.asc())
                .limit(limit)
            )
        ).all()
        for row in rows:
            row_id, audio_path = row[0], row[1]
            path = resolve_audio_path(settings, audio_path)
            try:
                if path is not None and path.is_file():
                    size = path.stat().st_size
                    await asyncio.to_thread(path.unlink)
                    freed += int(size)
            except OSError:
                logger.warning("Could not delete expired audio file %s", path, exc_info=True)
                continue
            record = await session.get(TTSRequest, row_id)
            if record is not None:
                record.audio_path = None
            deleted += 1
        if deleted:
            await session.commit()
    if deleted:
        logger.info("Retention cleanup removed %d audio files (%d bytes)", deleted, freed)
    return {"deleted": deleted, "freed_bytes": freed, "kept": False}


async def _system_audit(
    services: Services,
    *,
    action: str,
    detail: dict[str, Any] | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
) -> None:
    try:
        async with services.db.sessionmaker() as session:
            session.add(
                AuditLog(
                    actor="system",
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    detail_json=detail,
                    ip=None,
                    request_id=None,
                    created_at=utcnow(),
                )
            )
            await session.commit()
    except Exception:  # pragma: no cover - best effort
        logger.debug("Could not write system audit log", exc_info=True)


async def _voice_sync_once(services: Services, *, triggered_by: str, force: bool = False) -> None:
    try:
        result = await services.catalog.sync(force=force, triggered_by=triggered_by)
        logger.info(
            "Voice catalog sync (%s): count=%s not_modified=%s duration_ms=%s",
            triggered_by,
            result.get("voice_count"),
            result.get("not_modified"),
            result.get("duration_ms"),
        )
    except VoiceSyncError as exc:
        logger.warning("Voice catalog sync failed (%s): %s", triggered_by, exc)
        await _system_audit(
            services,
            action="voices.sync_failed",
            target_type="catalog",
            detail={"triggered_by": triggered_by, "error": str(exc)[:500]},
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Unexpected voice sync error")
        await _system_audit(
            services,
            action="voices.sync_failed",
            target_type="catalog",
            detail={"triggered_by": triggered_by, "error": f"{type(exc).__name__}: {exc}"[:500]},
        )


async def _catalog_sync_loop(services: Services, *, initial: bool) -> None:
    if initial:
        await _voice_sync_once(services, triggered_by="startup")
    interval = max(30, int(services.settings.voice_sync_interval_seconds))
    while True:
        await asyncio.sleep(interval)
        await _voice_sync_once(services, triggered_by="schedule")


async def _cleanup_loop(services: Services) -> None:
    interval = max(30, int(services.settings.cleanup_interval_seconds))
    while True:
        try:
            await cleanup_expired_audio(services)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            logger.exception("Retention cleanup failed")
        await asyncio.sleep(interval)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


def _make_lifespan(httpx_transport: Optional[httpx.AsyncBaseTransport]):
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        settings: Settings = app.state.settings
        settings.ensure_dirs()
        logger.info(
            "Starting Mojo TTS %s (env=%s, engine=%s, data_dir=%s)",
            __version__,
            settings.env,
            settings.engine,
            settings.resolved_data_dir,
        )

        db = Database(settings.sqlalchemy_url)
        await db.create_all()
        saved_runtime = await load_config(db)

        client_kwargs: dict[str, Any] = {
            "follow_redirects": True,
            "timeout": httpx.Timeout(
                max(5.0, float(settings.voice_fetch_timeout_seconds)),
                connect=min(10.0, max(2.0, float(settings.voice_fetch_timeout_seconds))),
            ),
        }
        if httpx_transport is not None:
            client_kwargs["transport"] = httpx_transport
        http = httpx.AsyncClient(**client_kwargs)

        # Created inside the running loop: EngineManager owns an asyncio.Event.
        engine = EngineManager(settings)
        metrics = Metrics()
        limiter = SlidingWindowLimiter()
        login_limiter = LoginLimiter()
        signer = SessionSigner(settings.secret_key)
        catalog = VoiceCatalog(settings, db, http, engine)
        tts = TTSService(settings, db, engine, catalog, limiter, metrics, http=http)
        services = Services(
            settings=settings,
            db=db,
            engine=engine,
            catalog=catalog,
            http=http,
            limiter=limiter,
            login_limiter=login_limiter,
            tts=tts,
            units=None,
            signer=signer,
            metrics=metrics,
            started_at=utcnow(),
        )
        services.units = UnitService(services)
        apply_config(services, saved_runtime)
        app.state.services = services
        app.state.tasks = []

        tasks: list[asyncio.Task[Any]] = app.state.tasks

        async def _startup_voice_seed_and_sync() -> None:
            try:
                if await catalog.count() == 0:
                    imported = await catalog.import_cached_raw(triggered_by="cache")
                    if imported:
                        logger.info("Seeded %d voices from raw cache", imported)
            except Exception:  # pragma: no cover - defensive
                logger.exception("Could not import cached voices")
            if settings.voice_sync_on_startup:
                await _voice_sync_once(services, triggered_by="startup")
            try:
                await prewarm_voices(services)
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - defensive
                logger.exception("Unexpected prewarm error")
            if not settings.voice_sync_on_startup:
                return
            await _catalog_sync_loop(services, initial=False)

        tasks.append(
            asyncio.create_task(
                _startup_voice_seed_and_sync(), name="mojo-voices-startup-and-sync"
            )
        )
        tasks.append(asyncio.create_task(_cleanup_loop(services), name="mojo-cleanup"))
        engine.start_loading()

        try:
            yield
        finally:
            logger.info("Shutting down Mojo TTS")
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            app.state.tasks = []
            engine.shutdown()
            with contextlib.suppress(Exception):
                await http.aclose()
            with contextlib.suppress(Exception):
                await db.dispose()
            with contextlib.suppress(AttributeError):
                app.state.services = None

    return lifespan


# ---------------------------------------------------------------------------
# Helpers for pages & docs
# ---------------------------------------------------------------------------


def _read_project_text(relative: str) -> Optional[str]:
    path = ROOT_DIR / relative
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _fallback_llms_txt(settings: Settings) -> str:
    return (
        "# Mojo (TTS · ASR · LLM)\n\n"
        "> Self-hosted OpenAI-compatible speech & chat API on one GPU (OmniVoice TTS, "
        "Cohere Transcribe 2.0 ASR, Qwen3 LLM).\n\n"
        f"- Models: `GET /v1/models` (TTS `{MODEL_ID}`, ASR `cohere`, LLM `Qwen/Qwen3-14B-AWQ`)\n"
        f"- Base URL: {settings.public_base or 'http://localhost:8000'}\n"
        "- Auth: `Authorization: Bearer mjk_...` (issue keys in the admin panel at /admin)\n"
        "- TTS: `POST /v1/audio/speech` (OpenAI) or `POST /v1/tts` / `/v1/tts/stream` (native)\n"
        "- ASR: `POST /v1/audio/transcriptions` (multipart `file`, billed in audio seconds)\n"
        "- LLM: `POST /v1/chat/completions` (JSON or SSE, billed in tokens)\n"
        "- Catalog: `GET /v1/voices`, `GET /v1/voices/facets`, `GET /v1/voices/{id}`\n"
        "- OpenAPI: `/openapi.json`, Swagger UI: `/docs`\n"
        "- Full agent guide: `/agent-guide.md` (also in repository: docs/AGENT_GUIDE.md)\n"
        "- Usage: `GET /v1/me`, `GET /v1/usage/summary`, `GET /v1/usage/requests`\n"
    )


def _fallback_agent_guide() -> str:
    return (
        "# Mojo (TTS · ASR · LLM) — Agent guide\n\n"
        "See `/openapi.json` for the complete schema. Quick reference:\n\n"
        "1. Authenticate with `Authorization: Bearer mjk_...`; one key works for all 3 services.\n"
        "2. Discover models with `GET /v1/models` and voices with `GET /v1/voices`.\n"
        "3. TTS: `POST /v1/audio/speech` with `{model?, input, voice, response_format?, speed?}` "
        "(OpenAI), or `POST /v1/tts` / `/v1/tts/stream` (native).\n"
        "4. ASR: `POST /v1/audio/transcriptions` with multipart `file` (billed in audio seconds).\n"
        "5. LLM: `POST /v1/chat/completions` with `{model?, messages, stream?}` (billed in tokens).\n"
        "6. Errors use `{\"error\":{\"code\",\"message\",\"type\",\"param\",\"request_id\"}}`.\n"
        "7. Send `Idempotency-Key` on TTS calls to make retries safe.\n"
    )


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------


def create_app(
    settings: Optional[Settings] = None,
    *,
    httpx_transport: Optional[httpx.AsyncBaseTransport] = None,
) -> FastAPI:
    """Build the FastAPI application.

    Parameters
    ----------
    settings:
        Explicit settings (tests); defaults to ``Settings.from_env()``.
    httpx_transport:
        Optional httpx transport (e.g. ``httpx.MockTransport``) for the voice
        catalog client.
    """
    if settings is None:
        settings = Settings.from_env()
    else:
        # Keep ad-hoc Settings usable in tests without weakening production.
        if not settings.secret_key:
            settings.secret_key = secrets.token_urlsafe(48)

    configure_logging(settings)

    docs_enabled = bool(settings.enable_docs)
    app = FastAPI(
        title="Mojo TTS API",
        version=__version__,
        description=(
            "Mojo — OpenAI-compatible TTS, ASR and LLM API on one GPU: OmniVoice "
            "speech synthesis (`/v1/audio/speech`, `/v1/tts`, `/v1/tts/stream`), "
            "Cohere Transcribe 2.0 (`/v1/audio/transcriptions`) and Qwen3 chat "
            "completions (`/v1/chat/completions`), with a curated 200-voice catalog, "
            "three independent quotas and per-key usage metering. Agent docs: "
            "`/agent-guide.md`, `llms.txt`, `AGENTS.md`."
        ),
        docs_url=None,  # custom Swagger route below so it can be toggled
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
        openapi_tags=_OPENAPI_TAGS,
        contact={"name": "Mojo TTS"},
        license_info={"name": "MIT"},
        lifespan=_make_lifespan(httpx_transport),
    )
    app.state.settings = settings
    app.state.services = None
    app.state.tasks = []

    install_error_handlers(app)

    # --- Middleware ----------------------------------------------------
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "X-CSRF-Token",
                "X-Request-Id",
            ],
            expose_headers=_EXPOSE_HEADERS,
            max_age=600,
        )
    app.add_middleware(RequestContextMiddleware, settings=settings)

    # --- API routers ---------------------------------------------------
    app.include_router(public_router.router)
    app.include_router(admin_router.router)
    app.include_router(user_router.router)

    # --- Static files --------------------------------------------------
    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    templates: Optional[Jinja2Templates] = None
    if TEMPLATES_DIR.is_dir():
        templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    def _page_context(request: Request, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        context: dict[str, Any] = {
            "request": request,
            "version": __version__,
            "model_id": MODEL_ID,
            "default_format": settings.default_format,
            "max_text_chars": settings.max_text_chars,
            "valid_formats": list(VALID_FORMATS),
            "public_base": settings.public_base,
            "docs_enabled": docs_enabled,
        }
        if extra:
            context.update(extra)
        return context

    # --- System endpoints ----------------------------------------------
    @app.get("/healthz", tags=["system"], summary="Liveness probe")
    async def healthz(request: Request) -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "mojo-tts",
            "version": __version__,
            "time": iso_utc(utcnow()),
        }

    @app.get("/readyz", tags=["system"], summary="Readiness probe (DB + engine + catalog)")
    async def readyz(request: Request) -> JSONResponse:
        services: Optional[Services] = getattr(request.app.state, "services", None)
        checks = {
            "database": False,
            "engine": False,
            "catalog": False,
        }
        engine_status = "stopped"
        voice_count = 0
        if services is not None:
            with contextlib.suppress(Exception):
                checks["database"] = await services.db.ping()
            engine_status = services.engine.status
            checks["engine"] = bool(services.engine.ready)
            try:
                voice_count = await services.catalog.count()
                checks["catalog"] = voice_count > 0
            except Exception:
                checks["catalog"] = False
        ready = all(checks.values())
        payload: dict[str, Any] = {
            "status": "ready" if ready else "not_ready",
            "version": __version__,
            "time": iso_utc(utcnow()),
            "checks": {
                "database": "ok" if checks["database"] else "error",
                "engine": engine_status if checks["engine"] else engine_status or "not_ready",
                "catalog": f"ok ({voice_count})" if checks["catalog"] else "empty",
            },
        }
        if not ready:
            payload["detail"] = (
                "Service is not ready: "
                + ", ".join(name for name, ok in checks.items() if not ok)
                + " not ready."
            )
        return JSONResponse(status_code=200 if ready else 503, content=payload)

    @app.get("/metrics", tags=["system"], summary="Prometheus metrics (requires MOJO_METRICS_TOKEN)")
    async def metrics_endpoint(request: Request) -> Response:
        token = (settings.metrics_token or "").strip()
        if not token:
            raise APIError(
                404,
                "not_found",
                "Metrics are disabled on this server.",
                type="not_found_error",
            )
        supplied = extract_bearer(request) or ""
        import hmac as _hmac

        if not supplied or not _hmac.compare_digest(supplied, token):
            raise APIError(
                401,
                "invalid_metrics_token",
                "Metrics require 'Authorization: Bearer <MOJO_METRICS_TOKEN>'.",
                type="authentication_error",
                headers={"WWW-Authenticate": "Bearer"},
            )
        services: Optional[Services] = getattr(request.app.state, "services", None)
        metrics: Metrics = services.metrics if services is not None else Metrics()
        gauges: list[str] = []
        uptime_seconds = 0.0
        inflight = 0
        engine_ready = 0
        voice_count = 0
        key_count = request_count = 0
        if services is not None:
            uptime_seconds = max(0.0, (utcnow() - services.started_at).total_seconds())
            inflight = int(services.engine.inflight)
            engine_ready = 1 if services.engine.ready else 0
            with contextlib.suppress(Exception):
                voice_count = await services.catalog.count()
            try:
                from sqlalchemy import func, select

                async with services.db.sessionmaker() as session:
                    key_count = int(
                        (
                            await session.execute(select(func.count()).select_from(APIKey))
                        ).scalar_one()
                    )
                    request_count = int(
                        (
                            await session.execute(select(func.count()).select_from(TTSRequest))
                        ).scalar_one()
                    )
            except Exception:
                pass
        gauges.extend(
            [
                "# HELP mojo_engine_ready Whether the TTS engine is loaded and ready (1/0).",
                "# TYPE mojo_engine_ready gauge",
                f"mojo_engine_ready {engine_ready}",
                "# HELP mojo_engine_inflight Number of inference tasks currently in the engine.",
                "# TYPE mojo_engine_inflight gauge",
                f"mojo_engine_inflight {inflight}",
                "# HELP mojo_voices_total Number of voices in the catalog database.",
                "# TYPE mojo_voices_total gauge",
                f"mojo_voices_total {voice_count}",
                "# HELP mojo_api_keys_total Number of issued API keys.",
                "# TYPE mojo_api_keys_total gauge",
                f"mojo_api_keys_total {key_count}",
                "# HELP mojo_requests_total Number of stored TTS request records.",
                "# TYPE mojo_requests_total gauge",
                f"mojo_requests_total {request_count}",
                "# HELP mojo_uptime_seconds Process uptime in seconds.",
                "# TYPE mojo_uptime_seconds gauge",
                f"mojo_uptime_seconds {uptime_seconds:.1f}",
            ]
        )
        body = metrics.render(gauges=gauges)
        return Response(body, media_type="text/plain; version=0.0.4; charset=utf-8")

    # --- Docs & agent-facing documents ---------------------------------
    @app.get("/docs", include_in_schema=False)
    async def swagger_ui() -> Response:
        if not docs_enabled:
            raise APIError(404, "not_found", "API docs are disabled on this server.", type="not_found_error")
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title="Mojo TTS API — Swagger UI",
            swagger_ui_parameters={
                "persistAuthorization": True,
                "displayRequestDuration": True,
                "docExpansion": "list",
                "filter": True,
            },
        )

    @app.get("/llms.txt", include_in_schema=False)
    async def llms_txt() -> Response:
        text = _read_project_text("llms.txt") or _fallback_llms_txt(settings)
        return PlainTextResponse(text, media_type="text/plain; charset=utf-8")

    @app.get("/agent-guide.md", include_in_schema=False)
    async def agent_guide() -> Response:
        text = _read_project_text("docs/AGENT_GUIDE.md") or _fallback_agent_guide()
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")

    @app.get("/AGENTS.md", include_in_schema=False)
    async def agents_md() -> Response:
        text = _read_project_text("AGENTS.md") or _fallback_agent_guide()
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")

    # --- Web pages ------------------------------------------------------
    @app.get("/", include_in_schema=False)
    async def user_page(request: Request) -> Response:
        if templates is None:
            return HTMLResponse("<h1>Mojo TTS</h1><p>templates/ directory is missing.</p>")
        return templates.TemplateResponse(
            request, "user.html", _page_context(request, {"page": "user"})
        )

    @app.get("/admin", include_in_schema=False)
    async def admin_page(request: Request) -> Response:
        if templates is None:
            return HTMLResponse("<h1>Mojo TTS Admin</h1><p>templates/ directory is missing.</p>")
        return templates.TemplateResponse(
            request, "admin.html", _page_context(request, {"page": "admin"})
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        for candidate in ("favicon.ico", "favicon.svg"):
            path = STATIC_DIR / candidate
            if path.is_file():
                media_type = mimetypes.guess_type(path.name)[0] or "image/x-icon"
                return FileResponse(path, media_type=media_type)
        return Response(status_code=204)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> Response:
        return PlainTextResponse("User-agent: *\nDisallow: /admin\nDisallow: /api/\n")

    return app


# ---------------------------------------------------------------------------
# Module-level ASGI app for `uvicorn app.main:app`
# ---------------------------------------------------------------------------


def _create_default_app() -> FastAPI:
    try:
        from app.config import Settings as _Settings

        return create_app(_Settings.from_env())
    except Exception as exc:  # pragma: no cover - configuration errors surface on startup
        logger.error("Could not initialise Mojo TTS from environment: %s", exc)
        raise


app = _create_default_app() if os.environ.get("MOJO_SKIP_DEFAULT_APP") != "1" else None  # type: ignore[assignment]
