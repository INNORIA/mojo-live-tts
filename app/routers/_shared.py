"""Small helpers shared by the public, admin and user routers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Iterable

from fastapi.responses import Response
from sqlalchemy import func, select

from app.audio import CONTENT_TYPES
from app.db import APIKey, TTSRequest
from app.errors import APIError
from app.services import Services
from app.tts import resolve_audio_path
from app.usage import serialize_request
from app.timeutil import iso_utc

REQUEST_STATUSES = ("queued", "processing", "succeeded", "failed")


def expiry_iso(payload: dict[str, Any]) -> str | None:
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    return iso_utc(datetime.fromtimestamp(exp, tz=timezone.utc))


async def load_key_lookup(db: Any) -> dict[str, tuple[str, str]]:
    """Map API key id -> (name, key_prefix)."""
    async with db.sessionmaker() as session:
        rows = (await session.execute(select(APIKey.id, APIKey.name, APIKey.key_prefix))).all()
    return {row.id: (row.name, row.key_prefix) for row in rows}


async def query_requests(
    services: Services,
    *,
    conditions: Iterable[Any],
    limit: int,
    offset: int,
    audio_route: str | None,
    key_lookup: dict[str, tuple[str, str]] | None = None,
    detail: bool = False,
) -> dict[str, Any]:
    conds = list(conditions)
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    async with services.db.sessionmaker() as session:
        total = int(
            (
                await session.execute(
                    select(func.count()).select_from(TTSRequest).where(*conds)
                )
            ).scalar_one()
        )
        rows = (
            await session.execute(
                select(TTSRequest)
                .where(*conds)
                .order_by(TTSRequest.created_at.desc(), TTSRequest.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        items = []
        for row in rows:
            key_name = key_prefix = None
            if key_lookup and row.api_key_id:
                key_name, key_prefix = key_lookup.get(row.api_key_id, (None, None))
            items.append(
                serialize_request(
                    row,
                    detail=detail,
                    key_name=key_name,
                    key_prefix=key_prefix,
                    audio_route=audio_route,
                )
            )
    return {
        "object": "list",
        "data": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


async def serve_request_audio(
    services: Services,
    row: TTSRequest,
    *,
    download: bool = False,
    cache_control: str = "private, no-store",
) -> Response:
    if not row.audio_path:
        raise APIError(
            404,
            "audio_not_available",
            "No audio is stored for this request.",
            type="not_found_error",
        )
    path = resolve_audio_path(services.settings, row.audio_path)
    if path is None or not path.is_file():
        raise APIError(
            404,
            "audio_not_available",
            "The audio for this request is no longer available (retention may have expired).",
            type="not_found_error",
        )
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        raise APIError(
            404,
            "audio_not_available",
            f"Could not read stored audio: {type(exc).__name__}",
            type="not_found_error",
        ) from exc
    extension = path.suffix.lstrip(".") or "bin"
    media_type = row.content_type or CONTENT_TYPES.get(row.response_format or "", "application/octet-stream")
    disposition = "attachment" if download else "inline"
    headers = {
        "Content-Disposition": f'{disposition}; filename="{row.id}.{extension}"',
        "Cache-Control": cache_control,
        "X-Mojo-Request-Id": row.id,
    }
    if row.audio_sha256:
        headers["ETag"] = f'"{row.audio_sha256}"'
    return Response(content=data, media_type=media_type, headers=headers)
