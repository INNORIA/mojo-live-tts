"""Usage aggregation, quota snapshots and request serialization."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import APIKey, Database, TTSRequest
from app.timeutil import iso_utc, period_bounds, utcnow

INFLIGHT_STATUSES = ("queued", "processing")
BILLABLE_STATUSES = ("succeeded", "queued", "processing")
SERVICES = ("tts", "asr", "llm")
SERVICE_UNITS = {"tts": "characters", "asr": "audio_seconds", "llm": "tokens"}


def service_limit(key: APIKey, service: str) -> int | None:
    if service == "asr":
        return key.monthly_asr_seconds_limit
    if service == "llm":
        return key.monthly_llm_tokens_limit
    return key.monthly_char_limit


async def quota_used(
    session: AsyncSession,
    api_key_id: str,
    start: datetime,
    end: datetime,
    service: str = "tts",
) -> float:
    """Usage reserved this period for one service: succeeded + in-flight requests."""
    value = (
        await session.execute(
            select(func.coalesce(func.sum(TTSRequest.usage_value), 0)).where(
                TTSRequest.api_key_id == api_key_id,
                TTSRequest.service == service,
                TTSRequest.status.in_(BILLABLE_STATUSES),
                TTSRequest.created_at >= start,
                TTSRequest.created_at < end,
            )
        )
    ).scalar_one()
    return float(value or 0.0)


async def quota_snapshot(
    db: Database, key: APIKey, now: datetime | None = None, service: str = "tts"
) -> dict[str, Any]:
    now = now or utcnow()
    start, end = period_bounds(now)
    async with db.sessionmaker() as session:
        used = await quota_used(session, key.id, start, end, service)
    limit = service_limit(key, service)
    used_int = int(round(used))
    remaining = None if limit is None else max(0, limit - used_int)
    return {
        "service": service,
        "unit": SERVICE_UNITS.get(service, "characters"),
        "limit": limit,
        "unlimited": limit is None,
        "used": used_int,
        "remaining": remaining,
        "period_start": iso_utc(start),
        "period_end": iso_utc(end),
        "resets_at": iso_utc(end),
    }


def key_info(key: APIKey, *, include_usage: bool = False, usage: dict[str, Any] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": key.id,
        "name": key.name,
        "key_prefix": key.key_prefix,
        "key_last4": key.key_last4,
        "masked_key": key.masked_key,
        "status": key.status(),
        "created_at": iso_utc(key.created_at),
        "created_by": key.created_by,
        "expires_at": iso_utc(key.expires_at),
        "revoked_at": iso_utc(key.revoked_at),
        "revoked_reason": key.revoked_reason,
        "last_used_at": iso_utc(key.last_used_at),
        "rate_limit_rpm": key.rate_limit_rpm,
        "monthly_char_limit": key.monthly_char_limit,
        "monthly_asr_seconds_limit": key.monthly_asr_seconds_limit,
        "monthly_llm_tokens_limit": key.monthly_llm_tokens_limit,
        "notes": key.notes,
    }
    if include_usage and usage is not None:
        data["usage"] = usage
    return data


def serialize_request(
    row: Any,
    *,
    detail: bool = False,
    key_name: str | None = None,
    key_prefix: str | None = None,
    audio_route: str | None = "admin",
) -> dict[str, Any]:
    """Serialize a TTSRequest. ``audio_route`` picks the URL prefix for audio
    downloads: ``"v1"``, ``"user"``, ``"admin"`` or ``None`` for no URL."""
    text = row.text or ""
    audio_url: str | None = None
    if row.audio_path:
        if audio_route == "v1":
            audio_url = f"/v1/usage/requests/{row.id}/audio"
        elif audio_route == "user":
            audio_url = f"/api/user/requests/{row.id}/audio"
        elif audio_route == "admin":
            audio_url = f"/api/admin/requests/{row.id}/audio"
    data: dict[str, Any] = {
        "id": row.id,
        "source": row.source,
        "service": getattr(row, "service", None) or "tts",
        "usage_value": getattr(row, "usage_value", None) or 0,
        "status": row.status,
        "mode": row.mode,
        "model": row.model,
        "language": row.language,
        "voice_id": row.voice_id,
        "voice_name": row.voice_name,
        "response_format": row.response_format,
        "speed": row.speed,
        "duration_requested": row.duration_requested,
        "text_chars": row.text_chars,
        "text_preview": text if len(text) <= 160 else text[:160] + "…",
        "audio_duration_seconds": row.audio_duration_seconds,
        "audio_bytes": row.audio_bytes,
        "content_type": row.content_type,
        "error_code": row.error_code,
        "error_message": row.error_message,
        "http_status": row.http_status,
        "queue_ms": row.queue_ms,
        "processing_ms": row.processing_ms,
        "total_ms": row.total_ms,
        "prompt_cache_hit": bool(row.prompt_cache_hit),
        "prompt_cache_used": bool(row.prompt_cache_used),
        "idempotency_key": row.idempotency_key,
        "api_key_id": row.api_key_id,
        "key_name": key_name,
        "key_prefix": key_prefix,
        "has_audio": bool(row.audio_path),
        "audio_url": audio_url,
        "created_at": iso_utc(row.created_at),
        "started_at": iso_utc(row.started_at),
        "finished_at": iso_utc(row.finished_at),
    }
    if detail:
        data.update(
            {
                "text": text,
                "instruct": row.instruct,
                "options": row.options_json,
                "sample_rate": row.sample_rate,
                "audio_sha256": row.audio_sha256,
                "prep_ms": row.prep_ms,
                "prompt_ms": row.prompt_ms,
                "generate_ms": row.generate_ms,
                "client_ip": row.client_ip,
                "user_agent": row.user_agent,
                "timings": {
                    "queue_ms": row.queue_ms,
                    "prep_ms": row.prep_ms,
                    "processing_ms": row.processing_ms,
                    "prompt_ms": row.prompt_ms,
                    "generate_ms": row.generate_ms,
                    "total_ms": row.total_ms,
                },
            }
        )
    return data


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), digits)


def _empty_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "succeeded": 0,
        "failed": 0,
        "characters": 0,
        "audio_seconds": 0.0,
        "asr_seconds": 0.0,
        "llm_tokens": 0,
        "audio_bytes": 0,
        "_processing_sum": 0.0,
        "_processing_n": 0,
    }


def _finish_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    n = bucket.pop("_processing_n")
    s = bucket.pop("_processing_sum")
    bucket["audio_seconds"] = round(bucket["audio_seconds"], 3)
    bucket["asr_seconds"] = round(bucket["asr_seconds"], 3)
    bucket["avg_processing_ms"] = round(s / n, 2) if n else None
    return bucket


def aggregate_rows(rows: Iterable[Any], start_date: date, days: int, today: date | None = None) -> dict[str, Any]:
    """Aggregate request rows (ORM objects or column tuples) into dashboard stats."""
    today = today or utcnow().date()
    dates = [start_date + timedelta(days=i) for i in range(days)]
    daily = {d.isoformat(): _empty_bucket() for d in dates}

    summary = {
        "requests": 0,
        "succeeded": 0,
        "failed": 0,
        "in_flight": 0,
        "characters": 0,
        "audio_seconds": 0.0,
        "asr_seconds": 0.0,
        "llm_tokens": 0,
        "audio_bytes": 0,
        "processing_ms_values": [],
    }
    top_voices: dict[str, dict[str, Any]] = {}
    by_format: dict[str, dict[str, Any]] = {}
    by_mode: dict[str, dict[str, Any]] = {}
    by_source: dict[str, dict[str, Any]] = {}
    by_service: dict[str, dict[str, Any]] = {}
    chars_by_day: dict[str, int] = defaultdict(int)

    for row in rows:
        status = row.status
        if status in INFLIGHT_STATUSES:
            summary["in_flight"] += 1
            continue
        created = row.created_at
        day_key = created.date().isoformat()
        bucket = daily.get(day_key)
        if bucket is None:
            continue
        bucket["requests"] += 1
        summary["requests"] += 1

        succeeded = status == "succeeded"
        svc = getattr(row, "service", None) or "tts"
        if succeeded:
            chars = int(row.text_chars or 0)
            usage_value = getattr(row, "usage_value", None)
            usage_value = float(usage_value) if usage_value is not None else float(chars)
            audio_s = float(row.audio_duration_seconds or 0.0)
            audio_b = int(row.audio_bytes or 0)
            proc = row.processing_ms
            bucket["succeeded"] += 1
            summary["succeeded"] += 1
            svc_entry = by_service.setdefault(
                svc, {"service": svc, "requests": 0, "usage_value": 0.0, "characters": 0}
            )
            svc_entry["requests"] += 1
            svc_entry["usage_value"] += usage_value
            if svc == "tts":
                bucket["characters"] += chars
                summary["characters"] += chars
                bucket["audio_seconds"] += audio_s
                summary["audio_seconds"] += audio_s
                svc_entry["characters"] += chars
            elif svc == "asr":
                bucket["asr_seconds"] += usage_value
                summary["asr_seconds"] += usage_value
            elif svc == "llm":
                summary["llm_tokens"] += int(round(usage_value))
            bucket["audio_bytes"] += audio_b
            summary["audio_bytes"] += audio_b
            chars_by_day[day_key] += chars
            if proc is not None:
                bucket["_processing_sum"] += float(proc)
                bucket["_processing_n"] += 1
                summary["processing_ms_values"].append(float(proc))

            # top voices (catalog voice or auto/design pseudo entry)
            if svc != "tts":
                continue
            if row.voice_id:
                vkey = f"voice:{row.voice_id}"
                vdata = top_voices.setdefault(
                    vkey,
                    {"voice_id": row.voice_id, "voice_name": row.voice_name or row.voice_id, "requests": 0, "characters": 0, "audio_seconds": 0.0},
                )
            else:
                mode = row.mode or "auto"
                label = "Voice design" if mode == "design" else "Auto voice"
                vkey = f"mode:{mode}"
                vdata = top_voices.setdefault(
                    vkey,
                    {"voice_id": None, "voice_name": label, "requests": 0, "characters": 0, "audio_seconds": 0.0},
                )
            vdata["requests"] += 1
            vdata["characters"] += chars
            vdata["audio_seconds"] += audio_s

            for mapping, value in ((by_format, row.response_format or "mp3"), (by_mode, row.mode or "auto"), (by_source, row.source or "api")):
                entry = mapping.setdefault(value, {"value": value, "requests": 0, "characters": 0, "audio_seconds": 0.0})
                entry["requests"] += 1
                entry["characters"] += chars
                entry["audio_seconds"] += audio_s
        elif status == "failed":
            bucket["failed"] += 1
            summary["failed"] += 1

    daily_list = []
    for d in dates:
        b = daily[d.isoformat()]
        b["date"] = d.isoformat()
        b = _finish_bucket(b)
        daily_list.append(b)

    proc_values = sorted(summary.pop("processing_ms_values"))
    avg_processing = round(sum(proc_values) / len(proc_values), 2) if proc_values else None
    p95 = None
    if proc_values:
        idx = min(len(proc_values) - 1, int(0.95 * (len(proc_values) - 1) + 0.999999))
        p95 = round(proc_values[idx], 2)

    summary["audio_seconds"] = round(summary["audio_seconds"], 3)
    summary["asr_seconds"] = round(summary["asr_seconds"], 3)
    summary["avg_processing_ms"] = avg_processing
    summary["p95_processing_ms"] = p95
    summary["success_rate"] = round(summary["succeeded"] / summary["requests"], 4) if summary["requests"] else 0.0
    summary["requests_per_day"] = round(summary["requests"] / days, 2) if days else 0.0

    top_voice_list = sorted(top_voices.values(), key=lambda v: (-v["requests"], -v["characters"], v["voice_name"]))
    for v in top_voice_list:
        v["audio_seconds"] = round(v["audio_seconds"], 3)
    top_voice_list = top_voice_list[:10]

    def _finish_breakdown(mapping: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        items = sorted(mapping.values(), key=lambda v: (-v["requests"], -v["characters"], str(v["value"])))
        for item in items:
            item["audio_seconds"] = round(item["audio_seconds"], 3)
        return items

    return {
        "summary": summary,
        "daily": daily_list,
        "top_voices": top_voice_list,
        "by_format": _finish_breakdown(by_format),
        "by_mode": _finish_breakdown(by_mode),
        "by_source": _finish_breakdown(by_source),
        "by_service": [
            {
                "service": v["service"],
                "requests": v["requests"],
                "usage_value": round(v["usage_value"], 3),
                "characters": v["characters"],
            }
            for v in sorted(by_service.values(), key=lambda v: (-v["requests"], v["service"]))
        ],
    }


async def key_usage_stats(db: Database, key: APIKey) -> dict[str, Any]:
    """Usage totals (all time + current UTC month) for one API key."""
    now = utcnow()
    month_start, month_end = period_bounds(now)
    async with db.sessionmaker() as session:
        total_row = (
            await session.execute(
                select(
                    func.count(TTSRequest.id),
                    func.coalesce(func.sum(TTSRequest.text_chars), 0),
                    func.coalesce(func.sum(TTSRequest.audio_duration_seconds), 0.0),
                ).where(
                    TTSRequest.api_key_id == key.id,
                    TTSRequest.status == "succeeded",
                )
            )
        ).one()
        failed = (
            await session.execute(
                select(func.count(TTSRequest.id)).where(
                    TTSRequest.api_key_id == key.id,
                    TTSRequest.status == "failed",
                )
            )
        ).scalar_one()
        month_chars = (
            await session.execute(
                select(func.coalesce(func.sum(TTSRequest.text_chars), 0)).where(
                    TTSRequest.api_key_id == key.id,
                    TTSRequest.status == "succeeded",
                    TTSRequest.created_at >= month_start,
                    TTSRequest.created_at < month_end,
                )
            )
        ).scalar_one()
        month_requests = (
            await session.execute(
                select(func.count(TTSRequest.id)).where(
                    TTSRequest.api_key_id == key.id,
                    TTSRequest.status == "succeeded",
                    TTSRequest.created_at >= month_start,
                    TTSRequest.created_at < month_end,
                )
            )
        ).scalar_one()
        all_requests = (
            await session.execute(
                select(func.count(TTSRequest.id)).where(TTSRequest.api_key_id == key.id)
            )
        ).scalar_one()
        month_service = (
            await session.execute(
                select(TTSRequest.service, func.coalesce(func.sum(TTSRequest.usage_value), 0.0))
                .where(
                    TTSRequest.api_key_id == key.id,
                    TTSRequest.status.in_(BILLABLE_STATUSES),
                    TTSRequest.created_at >= month_start,
                    TTSRequest.created_at < month_end,
                )
                .group_by(TTSRequest.service)
            )
        ).all()
    month_by_service = {svc: float(val or 0.0) for svc, val in month_service}
    return {
        "total_requests": int(all_requests or 0),
        "succeeded": int(total_row[0] or 0),
        "failed": int(failed or 0),
        "characters": int(total_row[1] or 0),
        "audio_seconds": round(float(total_row[2] or 0.0), 3),
        "month_requests": int(month_requests or 0),
        "month_characters": int(month_chars or 0),
        "month_by_service": {
            svc: round(month_by_service.get(svc, 0.0), 3) for svc in SERVICES
        },
    }


async def usage_summary_for_key(
    db: Database,
    settings: Any,
    limiter: Any,
    key: APIKey,
    *,
    days: int = 14,
) -> dict[str, Any]:
    now = utcnow()
    days = max(1, min(int(days), 90))
    start_date = now.date() - timedelta(days=days - 1)
    start_dt = datetime(start_date.year, start_date.month, start_date.day)
    columns = (
        TTSRequest.id,
        TTSRequest.created_at,
        TTSRequest.status,
        TTSRequest.service,
        TTSRequest.usage_value,
        TTSRequest.text_chars,
        TTSRequest.audio_duration_seconds,
        TTSRequest.audio_bytes,
        TTSRequest.processing_ms,
        TTSRequest.voice_id,
        TTSRequest.voice_name,
        TTSRequest.response_format,
        TTSRequest.mode,
        TTSRequest.source,
        TTSRequest.api_key_id,
    )
    async with db.sessionmaker() as session:
        rows = (
            await session.execute(
                select(*columns)
                .where(TTSRequest.api_key_id == key.id, TTSRequest.created_at >= start_dt)
                .order_by(TTSRequest.created_at.asc())
            )
        ).all()
    stats = aggregate_rows(rows, start_date, days, today=now.date())
    rpm = int(key.rate_limit_rpm or settings.default_rate_limit_rpm)
    remaining, reset_after = limiter.peek(f"key:{key.id}", rpm)
    quota = await quota_snapshot(db, key, now)
    return {
        "object": "usage.summary",
        "period": {"days": days, "start": iso_utc(start_dt), "end": iso_utc(now), "timezone": "UTC"},
        "key": key_info(key),
        **stats,
        "quota": quota,
        "quotas": {svc: await quota_snapshot(db, key, now, svc) for svc in SERVICES},
        "rate_limit": {"limit_rpm": rpm, "remaining": remaining, "reset_after_seconds": reset_after},
    }
