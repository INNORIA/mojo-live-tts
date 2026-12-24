"""ASR and LLM service orchestration: rate limits, per-service quota, usage
metering and OpenAI-compatible proxying to the internal model servers.

Both services record rows in ``tts_requests`` with ``service='asr'`` /
``service='llm'`` and ``usage_value`` in their own unit (audio seconds /
input+output tokens), so quotas stay independent from TTS characters.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from typing import Any, AsyncIterator, Optional

import httpx
from fastapi.responses import Response, StreamingResponse

from app.audio import probe_audio_bytes_duration
from app.db import APIKey, TTSRequest
from app.errors import APIError
from app.models import normalize_asr_model, normalize_llm_model
from app.security import SlidingWindowLimiter
from app.timeutil import iso_utc, period_bounds, utcnow
from app.tts import _quota_headers, _rate_headers
from app.usage import SERVICE_UNITS, quota_snapshot, quota_used

logger = logging.getLogger("mojo.units")


def estimate_tokens(text: str) -> int:
    """Rough token estimate when upstream does not report usage."""
    if not text:
        return 0
    return max(1, int(len(text) / 3.2 + 0.999))


def _upstream_headers(settings: Any) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if settings.internal_ai_key:
        headers["Authorization"] = f"Bearer {settings.internal_ai_key}"
    return headers


class UnitService:
    """Shared request accounting for the ASR and LLM endpoints."""

    def __init__(self, services: Any) -> None:
        self.services = services

    @property
    def db(self) -> Any:
        return self.services.db

    @property
    def settings(self) -> Any:
        return self.services.settings

    @property
    def limiter(self) -> SlidingWindowLimiter:
        return self.services.limiter

    async def check_rate_limit(self, key: APIKey) -> Any:
        return await self.services.tts._check_rate_limit(key)

    async def check_quota(self, key: APIKey, service: str, value: float) -> None:
        """Fail with 429 when the projected usage exceeds the monthly quota."""
        limit = (
            key.monthly_asr_seconds_limit
            if service == "asr"
            else key.monthly_llm_tokens_limit if service == "llm" else key.monthly_char_limit
        )
        if limit is None:
            return
        now = utcnow()
        start, end = period_bounds(now)
        async with self.db.sessionmaker() as session:
            used_with_current = await quota_used(session, key.id, start, end, service)
        limit_int = int(limit)
        used_before = round(float(used_with_current), 3)
        if used_before + float(value) > limit_int:
            unit = SERVICE_UNITS.get(service, "units")
            headers = {
                "Retry-After": str(max(1, int((end - now).total_seconds()))),
                "X-Mojo-Quota-Limit": str(limit_int),
                "X-Mojo-Quota-Used": f"{used_before:g}",
                "X-Mojo-Quota-Remaining": str(max(0, limit_int - used_before)),
                "X-Mojo-Quota-Reset": iso_utc(end) or "",
            }
            raise APIError(
                429,
                "quota_exceeded",
                f"Monthly {service} quota exceeded (limit {limit_int} {unit}, "
                f"used {used_before}, requested {round(float(value), 3)}). "
                f"Quota resets at {iso_utc(end)}.",
                type="rate_limit_error",
                headers=headers,
            )

    async def create_request(
        self,
        service: str,
        key: APIKey,
        *,
        model: str,
        text: str,
        usage_value: float,
        response_format: str = "json",
        client_ip: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        row_id = "req_" + secrets.token_hex(8)
        async with self.db.sessionmaker() as session:
            session.add(
                TTSRequest(
                    id=row_id,
                    api_key_id=key.id,
                    source="api",
                    service=service,
                    status="queued",
                    model=model[:64],
                    text=(text or "")[:10000],
                    text_chars=len(text or ""),
                    usage_value=max(0.0, float(usage_value)),
                    response_format=response_format[:16],
                    client_ip=client_ip,
                    user_agent=user_agent,
                    created_at=utcnow(),
                )
            )
            await session.commit()
        return row_id

    async def set_status(self, row_id: str, status: str, **fields: Any) -> None:
        try:
            async with self.db.sessionmaker() as session:
                row = await session.get(TTSRequest, row_id)
                if row is None or row.status == "succeeded":
                    return
                row.status = status
                for name, value in fields.items():
                    setattr(row, name, value)
                await session.commit()
        except Exception:
            logger.exception("Could not update %s request %s", status, row_id)

    async def fail(
        self,
        row_id: str,
        *,
        code: str,
        message: str,
        http_status: int,
        t0: float,
        started_at: Any = None,
    ) -> None:
        await self.set_status(
            row_id,
            "failed",
            error_code=code[:64],
            error_message=(message or "")[:2000],
            http_status=int(http_status),
            finished_at=utcnow(),
            total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            started_at=started_at,
        )
        try:
            self.services.metrics.inc("mojo_tts_errors_total", code=code)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # ASR: POST /v1/audio/transcriptions
    # ------------------------------------------------------------------
    async def transcribe(
        self,
        *,
        file_bytes: bytes,
        filename: str,
        content_type: str,
        form: dict[str, Any],
        key: APIKey,
        client_ip: Optional[str],
        user_agent: Optional[str],
    ) -> Response:
        t0 = time.perf_counter()
        settings = self.settings
        base_url = (settings.asr_base_url or "").rstrip("/")
        model = normalize_asr_model(form.get("model"), settings)
        response_format = str(form.get("response_format") or "json")
        started_at = None
        if not base_url:
            raise APIError(
                503,
                "asr_unavailable",
                "ASR service is not configured on this server (MOJO_ASR_BASE_URL is empty).",
                type="api_error",
            )
        if not file_bytes:
            raise APIError(400, "empty_audio", "Uploaded audio file is empty.", param="file")
        if len(file_bytes) > int(settings.asr_max_file_bytes):
            raise APIError(
                413,
                "payload_too_large",
                f"Audio file exceeds the limit of {settings.asr_max_file_bytes} bytes.",
                type="invalid_request_error",
                param="file",
            )

        rate_limit = await self.check_rate_limit(key)
        duration = probe_audio_bytes_duration(file_bytes, filename)
        if duration is None:
            duration = max(0.1, len(file_bytes) / 16000.0)
        duration = round(max(0.01, float(duration)), 3)
        await self.check_quota(key, "asr", duration)

        row_id = await self.create_request(
            "asr",
            key,
            model=model,
            text=f"[audio] {filename}"[:1000],
            usage_value=duration,
            response_format=response_format,
            client_ip=client_ip,
            user_agent=user_agent,
        )
        started_at = utcnow()
        await self.set_status(row_id, "processing", started_at=started_at)
        try:
            headers = _upstream_headers(settings)
            headers.pop("Content-Type", None)
            upstream_data: dict[str, Any] = {"model": model, "response_format": response_format}
            for field in ("language", "prompt", "temperature", "timestamp_granularities"):
                if form.get(field) not in (None, "", []):
                    upstream_data[field] = form[field]
            url = base_url if base_url.endswith("/transcriptions") else f"{base_url}/audio/transcriptions"
            timeout = httpx.Timeout(max(10.0, float(settings.ai_timeout_seconds)), connect=10.0)
            upstream = await self.services.http.post(
                url,
                files={"file": (filename or "audio", file_bytes, content_type or "application/octet-stream")},
                data=upstream_data,
                headers=headers,
                timeout=timeout,
            )
            processing_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if upstream.status_code >= 500:
                raise APIError(
                    503,
                    "asr_unavailable",
                    f"ASR engine unavailable (upstream {upstream.status_code}).",
                    type="api_error",
                )
            if upstream.status_code >= 400:
                detail = upstream.text[:300]
                raise APIError(
                    400,
                    "asr_failed",
                    f"ASR request rejected (upstream {upstream.status_code}): {detail}",
                    type="invalid_request_error",
                )
            transcript = ""
            if "json" in response_format or not upstream.headers.get("content-type", "").startswith("text/"):
                try:
                    body = upstream.json()
                    transcript = str(body.get("text") or "") if isinstance(body, dict) else ""
                except Exception:
                    transcript = upstream.text[:1000]
            else:
                transcript = upstream.text[:1000]
            await self.set_status(
                row_id,
                "succeeded",
                text=(transcript or f"[audio] {filename}")[:10000],
                text_chars=len(transcript),
                usage_value=duration,
                audio_duration_seconds=duration,
                http_status=200,
                error_code=None,
                error_message=None,
                processing_ms=processing_ms,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                finished_at=utcnow(),
            )
            quota = await quota_snapshot(self.db, key, None, "asr")
            out_headers = {
                "X-Mojo-Request-Id": row_id,
                "X-Mojo-Processing-Ms": f"{processing_ms:.2f}",
                "X-Mojo-Usage-Value": f"{duration:.3f}",
                "Cache-Control": "no-store",
                **_rate_headers(rate_limit),
                **_quota_headers(quota),
            }
            return Response(
                content=upstream.content,
                media_type=upstream.headers.get("content-type")
                or ("text/plain; charset=utf-8" if response_format in {"text", "srt", "vtt"} else "application/json"),
                headers=out_headers,
            )
        except APIError as exc:
            await self.fail(row_id, code=exc.code, message=exc.message, http_status=exc.status_code, t0=t0, started_at=started_at)
            raise
        except httpx.HTTPError as exc:
            message = f"Could not reach the ASR service: {str(exc)[:200]}"
            await self.fail(row_id, code="asr_unavailable", message=message, http_status=503, t0=t0, started_at=started_at)
            raise APIError(503, "asr_unavailable", message, type="api_error") from exc
        except asyncio.CancelledError:
            await self.fail(row_id, code="cancelled", message="Request cancelled.", http_status=499, t0=t0, started_at=started_at)
            raise
        except Exception as exc:
            logger.exception("Unexpected ASR error for %s", row_id)
            await self.fail(row_id, code="internal_error", message=str(exc)[:200], http_status=500, t0=t0, started_at=started_at)
            raise APIError(500, "internal_error", "Unexpected ASR error.", type="api_error") from exc

    # ------------------------------------------------------------------
    # LLM: POST /v1/chat/completions
    # ------------------------------------------------------------------
    async def chat_completions(
        self,
        *,
        body: dict[str, Any],
        key: APIKey,
        client_ip: Optional[str],
        user_agent: Optional[str],
    ) -> Response:
        t0 = time.perf_counter()
        settings = self.settings
        base_url = (settings.llm_base_url or "").rstrip("/")
        if not base_url:
            raise APIError(
                503,
                "llm_unavailable",
                "LLM service is not configured on this server (MOJO_LLM_BASE_URL is empty).",
                type="api_error",
            )
        model = normalize_llm_model(body.get("model"), settings)
        body["model"] = model
        stream = bool(body.get("stream"))
        input_text = _messages_text(body.get("messages") or [])
        predicted = estimate_tokens(input_text)
        rate_limit = await self.check_rate_limit(key)
        await self.check_quota(key, "llm", predicted)

        row_id = await self.create_request(
            "llm",
            key,
            model=model,
            text=input_text[-4000:],
            usage_value=predicted,
            response_format="sse" if stream else "json",
            client_ip=client_ip,
            user_agent=user_agent,
        )
        started_at = utcnow()
        await self.set_status(row_id, "processing", started_at=started_at)
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = _upstream_headers(settings)
        timeout = httpx.Timeout(max(10.0, float(settings.ai_timeout_seconds)), connect=10.0)

        async def _finish(usage_value: float, output_text: str = "") -> dict[str, str]:
            processing_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            await self.set_status(
                row_id,
                "succeeded",
                text=(input_text[-4000:] + ("\n" + output_text[-2000:] if output_text else ""))[:10000],
                usage_value=max(0.0, round(float(usage_value), 3)),
                http_status=200,
                error_code=None,
                error_message=None,
                processing_ms=processing_ms,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                finished_at=utcnow(),
            )
            quota = await quota_snapshot(self.db, key, None, "llm")
            return {
                "X-Mojo-Request-Id": row_id,
                "X-Mojo-Processing-Ms": f"{processing_ms:.2f}",
                "X-Mojo-Usage-Value": f"{float(usage_value):.0f}",
                "Cache-Control": "no-store",
                **_rate_headers(rate_limit),
                **_quota_headers(quota),
            }

        try:
            if not stream:
                upstream = await self.services.http.post(url, json=body, headers=headers, timeout=timeout)
                if upstream.status_code >= 500:
                    raise APIError(503, "llm_unavailable", f"LLM engine unavailable (upstream {upstream.status_code}).", type="api_error")
                if upstream.status_code >= 400:
                    raise APIError(400, "llm_failed", f"LLM request rejected: {upstream.text[:300]}", type="invalid_request_error")
                payload = upstream.json() if "json" in upstream.headers.get("content-type", "application/json") else {}
                usage = payload.get("usage") if isinstance(payload, dict) else None
                total = _usage_tokens(usage) if isinstance(usage, dict) else 0
                if total <= 0:
                    out_text = _completion_text(payload)
                    total = estimate_tokens(input_text) + estimate_tokens(out_text)
                out_headers = await _finish(total)
                return Response(
                    content=upstream.content,
                    media_type=upstream.headers.get("content-type") or "application/json",
                    headers=out_headers,
                )

            # --- SSE streaming proxy -------------------------------------
            # Force include_usage so exact token counts are recorded for quotas.
            opts = dict(body.get("stream_options") or {})
            opts["include_usage"] = True
            body["stream_options"] = opts
            request = self.services.http.build_request("POST", url, json=body, headers=headers, timeout=timeout)
            upstream = await self.services.http.send(request, stream=True)
            if upstream.status_code >= 400:
                err_body = (await upstream.aread()).decode("utf-8", "replace")[:300]
                await upstream.aclose()
                if upstream.status_code >= 500:
                    raise APIError(503, "llm_unavailable", f"LLM engine unavailable (upstream {upstream.status_code}).", type="api_error")
                raise APIError(400, "llm_failed", f"LLM request rejected: {err_body}", type="invalid_request_error")

            async def _stream() -> AsyncIterator[bytes]:
                output_parts: list[str] = []
                final_usage = 0
                try:
                    async for line in upstream.aiter_lines():
                        if line.startswith("data:"):
                            data = line[5:].strip()
                            if data and data != "[DONE]":
                                try:
                                    obj = json.loads(data)
                                except Exception:
                                    obj = {}
                                if isinstance(obj, dict):
                                    if isinstance(obj.get("usage"), dict):
                                        final_usage = _usage_tokens(obj["usage"]) or final_usage
                                    piece = _delta_text(obj)
                                    if piece:
                                        output_parts.append(piece)
                        yield (line + "\n").encode("utf-8")
                except httpx.HTTPError as exc:
                    logger.warning("LLM stream interrupted for %s: %s", row_id, exc)
                finally:
                    await upstream.aclose()
                    out_text = "".join(output_parts)
                    total = final_usage or (estimate_tokens(input_text) + estimate_tokens(out_text))
                    try:
                        await _finish(total, out_text)
                    except Exception:
                        logger.exception("Could not finalize LLM usage for %s", row_id)

            return StreamingResponse(
                _stream(),
                media_type="text/event-stream",
                headers={
                    "X-Mojo-Request-Id": row_id,
                    "Cache-Control": "no-store",
                    "X-Accel-Buffering": "no",
                    **_rate_headers(rate_limit),
                },
            )
        except APIError as exc:
            await self.fail(row_id, code=exc.code, message=exc.message, http_status=exc.status_code, t0=t0, started_at=started_at)
            raise
        except httpx.HTTPError as exc:
            message = f"Could not reach the LLM service: {str(exc)[:200]}"
            await self.fail(row_id, code="llm_unavailable", message=message, http_status=503, t0=t0, started_at=started_at)
            raise APIError(503, "llm_unavailable", message, type="api_error") from exc
        except asyncio.CancelledError:
            await self.fail(row_id, code="cancelled", message="Request cancelled.", http_status=499, t0=t0, started_at=started_at)
            raise
        except Exception as exc:
            logger.exception("Unexpected LLM error for %s", row_id)
            await self.fail(row_id, code="internal_error", message=str(exc)[:200], http_status=500, t0=t0, started_at=started_at)
            raise APIError(500, "internal_error", "Unexpected LLM error.", type="api_error") from exc


def _messages_text(messages: Any) -> str:
    parts: list[str] = []
    if not isinstance(messages, list):
        return ""
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
    return "\n".join(parts)


def _usage_tokens(usage: Optional[dict[str, Any]]) -> int:
    if not isinstance(usage, dict):
        return 0
    if usage.get("total_tokens") is not None:
        try:
            return max(0, int(usage["total_tokens"]))
        except (TypeError, ValueError):
            pass
    prompt = _as_int(usage.get("prompt_tokens") or usage.get("input_tokens"))
    completion = _as_int(usage.get("completion_tokens") or usage.get("output_tokens"))
    return prompt + completion


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _delta_text(obj: dict[str, Any]) -> str:
    choices = obj.get("choices") or []
    if not isinstance(choices, list) or not choices:
        return ""
    delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
    if isinstance(delta, dict) and isinstance(delta.get("content"), str):
        return delta["content"]
    return ""


def _completion_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            return msg["content"]
    return ""
