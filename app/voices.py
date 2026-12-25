"""Voice catalog: sync from S3 JSON, indexing/search, sample proxy and cache."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy import and_, case, delete, func, or_, select

from app.audio import write_atomic
from app.db import Database, Voice, VoiceSyncRun
from app.reftext import internal_asr_available
from app.timeutil import iso_utc, utcnow

logger = logging.getLogger("mojo.voices")

MAX_SAMPLE_BYTES = 50 * 1024 * 1024


class VoiceNotFoundError(LookupError):
    pass


class SampleUnavailableError(RuntimeError):
    pass


class VoiceSyncError(RuntimeError):
    pass


@dataclass(frozen=True)
class PublishConfig:
    """Curated voice publish manifest (empty ``published_ids`` = publish all)."""

    default_voice_id: str = ""
    featured_voice_ids: tuple[str, ...] = ()
    published_ids: frozenset[str] = frozenset()

    @property
    def active(self) -> bool:
        return bool(self.published_ids)


def _id_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.replace("\n", ",").split(",")]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            val = item.strip()
            if val and val not in out:
                out.append(val)
    return out


def load_publish_config(settings: Any) -> PublishConfig:
    """Read ``MOJO_VOICE_PUBLISH_FILE`` (JSON manifest or plain ID list).

    Manifest keys: ``default_voice_id``, ``featured_voice_ids`` (shown first in
    that exact order), ``published_voice_ids`` (the only voices exposed by the
    public catalog and usable for voice cloning). ``MOJO_DEFAULT_VOICE_ID`` wins
    over the file's ``default_voice_id``.
    """
    file_default = ""
    published: list[str] = []
    featured: tuple[str, ...] = ()
    file_raw = getattr(settings, "voice_publish_file", "") or ""
    if file_raw:
        path = Path(file_raw)
        if path.is_file():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    published = _id_list(payload.get("published_voice_ids") or payload.get("voices"))
                    featured = tuple(_id_list(payload.get("featured_voice_ids")))
                    file_default = str(payload.get("default_voice_id") or "").strip()
                else:
                    published = _id_list(payload)
            except Exception:
                logger.warning("Could not read voice publish file %s", path, exc_info=True)
    default_id = (getattr(settings, "default_voice_id", "") or "").strip() or file_default
    if default_id and published and default_id not in published:
        published = [default_id] + published
    return PublishConfig(default_id, featured, frozenset(published))


def normalize_search(value: str) -> str:
    """Lowercase, strip Vietnamese/other diacritics and collapse whitespace."""
    text = unicodedata.normalize("NFC", value or "")
    text = text.replace("đ", "d").replace("Đ", "D").replace("ð", "d").replace("Ð", "D")
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


def _clean_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if isinstance(item, (str, int, float)) and str(item).strip()]


def _parse_ranking_entry(entry: Any) -> Optional[dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    return {
        "rank": _to_int(entry.get("rank")),
        "share": _to_float(entry.get("share")),
        "delta": _to_int(entry.get("delta")),
        "computed_at": _clean_str(entry.get("computedAt")),
    }


def parse_voice_record(raw: dict[str, Any], synced_at: datetime) -> Optional[dict[str, Any]]:
    """Convert one catalog entry into Voice column values (tolerates null fields)."""
    if not isinstance(raw, dict):
        return None
    voice_id = _clean_str(raw.get("id"))
    if not voice_id:
        return None
    name = _clean_str(raw.get("name")) or voice_id
    description = _clean_str(raw.get("description"))

    languages = raw.get("languages") if isinstance(raw.get("languages"), dict) else {}
    primary = _clean_str(languages.get("primary"))
    primary = primary.lower() if primary else None
    additional = _clean_list(languages.get("additional"))
    languages_json = {"primary": primary, "additional": additional}

    gender = _clean_str(raw.get("gender"))
    gender = gender.lower() if gender else None

    accent = raw.get("accent") if isinstance(raw.get("accent"), dict) else {}
    country = _clean_str(accent.get("country"))
    country = country.upper() if country else None
    region = _clean_str(accent.get("region"))
    region = region.lower() if region else None
    accent_json = {"country": country, "region": region} if (country or region) else None

    source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
    provider = _clean_str(source.get("provider"))
    provider = provider.lower() if provider else None
    variant = _clean_str(source.get("variant"))
    external_id = _clean_str(source.get("externalId"))

    styles = _clean_list(raw.get("styles"))
    tags = _clean_list(raw.get("tags"))

    sample = raw.get("sample") if isinstance(raw.get("sample"), dict) else {}
    sample_url = _clean_str(sample.get("downloadUrl")) or _clean_str(sample.get("playbackUrl"))
    playback_url = _clean_str(sample.get("playbackUrl")) or sample_url
    sample_text = _clean_str(sample.get("text"))
    has_transcript = bool(sample_text)
    sample_sha = _clean_str(sample.get("sha256"))
    sample_sha = sample_sha.lower() if sample_sha else None
    media_type = _clean_str(sample.get("mediaType"))
    sample_duration = _to_float(sample.get("durationSeconds"))
    sample_bytes = _to_int(sample.get("byteSize"))

    ranking = raw.get("ranking") if isinstance(raw.get("ranking"), dict) else {}
    rank_all_entry = _parse_ranking_entry(ranking.get("all"))
    rank_7d_entry = _parse_ranking_entry(ranking.get("7d"))
    ranking_json = {}
    if rank_all_entry:
        ranking_json["all"] = rank_all_entry
    if rank_7d_entry:
        ranking_json["7d"] = rank_7d_entry

    search_parts = [
        voice_id,
        name,
        description or "",
        primary or "",
        " ".join(additional),
        gender or "",
        country or "",
        region or "",
        provider or "",
        variant or "",
        external_id or "",
        " ".join(styles),
        " ".join(tags),
    ]
    search_text = normalize_search(" ".join(search_parts))

    def _exact_index(values: list[str]) -> str:
        return "\n" + "\n".join(sorted({unicodedata.normalize("NFC", v).lower() for v in values})) + "\n" if values else "\n\n"

    return {
        "id": voice_id,
        "name": name,
        "description": description,
        "language_primary": primary,
        "languages_json": languages_json,
        "gender": gender,
        "accent_country": country,
        "accent_region": region,
        "accent_json": accent_json,
        "provider": provider,
        "provider_variant": variant,
        "provider_external_id": external_id,
        "styles_json": styles,
        "tags_json": tags,
        "sample_url": sample_url,
        "sample_playback_url": playback_url,
        "sample_media_type": media_type,
        "sample_duration_seconds": sample_duration,
        "sample_byte_size": sample_bytes,
        "sample_text": sample_text,
        "sample_sha256": sample_sha,
        "has_transcript": has_transcript,
        "rank_all": (rank_all_entry or {}).get("rank"),
        "rank_7d": (rank_7d_entry or {}).get("rank"),
        "share_all": (rank_all_entry or {}).get("share"),
        "share_7d": (rank_7d_entry or {}).get("share"),
        "ranking_json": ranking_json or None,
        "search_text": search_text,
        "tags_search": _exact_index(tags),
        "styles_search": _exact_index(styles),
        "synced_at": synced_at,
    }


def serialize_voice(
    voice: Voice, *, asr_available: bool, internal_asr: bool = False
) -> dict[str, Any]:
    cloneable = bool(voice.sample_url) and (
        bool(voice.has_transcript) or bool(asr_available) or bool(internal_asr)
    )
    accent = None
    if voice.accent_country or voice.accent_region:
        accent = {"country": voice.accent_country, "region": voice.accent_region}
    languages = voice.languages_json or {"primary": voice.language_primary, "additional": []}
    ranking = voice.ranking_json or {}
    return {
        "id": voice.id,
        "name": voice.name,
        "description": voice.description,
        "language": voice.language_primary,
        "languages": languages,
        "gender": voice.gender,
        "accent": accent,
        "provider": voice.provider,
        "provider_variant": voice.provider_variant,
        "styles": voice.styles_json or [],
        "tags": voice.tags_json or [],
        "sample": {
            "url": voice.sample_url,
            "playback_url": voice.sample_playback_url or voice.sample_url,
            "preview_url": f"/v1/voices/{voice.id}/sample",
            "media_type": voice.sample_media_type,
            "duration_seconds": voice.sample_duration_seconds,
            "byte_size": voice.sample_byte_size,
            "has_transcript": bool(voice.has_transcript),
            "sha256": voice.sample_sha256,
        },
        "cloneable": cloneable,
        "ranking": {
            "all": ranking.get("all"),
            "7d": ranking.get("7d"),
        },
    }


def serialize_sync_run(run: VoiceSyncRun | None) -> Optional[dict[str, Any]]:
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status,
        "started_at": iso_utc(run.started_at),
        "finished_at": iso_utc(run.finished_at),
        "duration_ms": run.duration_ms,
        "voice_count": run.voice_count,
        "not_modified": bool(run.not_modified),
        "source_url": run.source_url,
        "etag": run.etag,
        "error": run.error,
        "triggered_by": run.triggered_by,
    }


class VoiceCatalog:
    def __init__(self, settings: Any, db: Database, client: httpx.AsyncClient, engine_manager: Any) -> None:
        self.settings = settings
        self.db = db
        self._client = client
        self.engine_manager = engine_manager
        self._sync_lock = asyncio.Lock()
        self._syncing = False
        self._file_locks: dict[str, asyncio.Lock] = {}
        self._facets_cache: tuple[float, dict[str, Any]] | None = None
        self._facets_ttl = 30.0
        self._publish_key: tuple[int, int] | None = None
        self._publish = PublishConfig()

    def publish_config(self) -> PublishConfig:
        """Return publish manifest, hot-reloaded when the file changes."""
        file_raw = getattr(self.settings, "voice_publish_file", "") or ""
        key: tuple[int, int] | None = None
        if file_raw:
            try:
                st = Path(file_raw).stat()
                key = (st.st_mtime_ns, st.st_size)
            except OSError:
                key = None
        if key != self._publish_key:
            self._publish = load_publish_config(self.settings)
            self._publish_key = key
            self._facets_cache = None
        return self._publish

    # ------------------------------------------------------------------
    # Cache/meta helpers
    # ------------------------------------------------------------------
    @property
    def meta_file(self) -> Path:
        return self.settings.cache_dir / "voices.meta.json"

    def _read_meta(self) -> dict[str, Any]:
        try:
            data = json.loads(self.meta_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_cache(self, raw_bytes: bytes, meta: dict[str, Any]) -> None:
        try:
            write_atomic(self.settings.raw_voices_file, raw_bytes)
            write_atomic(
                self.meta_file,
                json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        except Exception:
            logger.exception("Could not write voice catalog cache files")

    def _write_meta_only(self, meta: dict[str, Any]) -> None:
        try:
            write_atomic(self.meta_file, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        except Exception:
            logger.exception("Could not write voice meta file")

    # ------------------------------------------------------------------
    # Sync
    # ------------------------------------------------------------------
    async def count(self) -> int:
        async with self.db.sessionmaker() as session:
            return int((await session.execute(select(func.count()).select_from(Voice))).scalar_one())

    async def _replace_voices(self, records: list[dict[str, Any]]) -> None:
        async with self.db.sessionmaker() as session:
            try:
                await session.execute(delete(Voice))
                session.add_all([Voice(**record) for record in records])
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def import_cached_raw(self, triggered_by: str = "cache") -> int:
        """Seed an empty DB from the raw cache file written by a previous sync."""
        if not self.settings.raw_voices_file.is_file():
            return 0
        if await self.count() > 0:
            return 0
        started_dt = utcnow()
        t0 = time.perf_counter()
        try:
            raw_bytes = self.settings.raw_voices_file.read_bytes()
            payload = json.loads(raw_bytes)
            voices_raw = payload.get("voices") if isinstance(payload, dict) else None
            if not isinstance(voices_raw, list) or not voices_raw:
                raise ValueError("cached voices.json has no voices")
            records = self._parse_records(voices_raw, started_dt)
            if not records:
                raise ValueError("cached voices.json produced no valid records")
            await self._replace_voices(records)
            await self._record_run(
                started_at=started_dt,
                status="succeeded",
                voice_count=len(records),
                etag=self._read_meta().get("etag"),
                triggered_by=triggered_by,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
            logger.info("Imported %d voices from raw cache", len(records))
            return len(records)
        except Exception as exc:
            logger.warning("Could not import cached voices.json: %s", exc)
            return 0

    async def sync(self, *, force: bool = False, triggered_by: str = "manual") -> dict[str, Any]:
        async with self._sync_lock:
            self._syncing = True
            try:
                return await self._sync_locked(force=force, triggered_by=triggered_by)
            finally:
                self._syncing = False

    async def _sync_locked(self, *, force: bool, triggered_by: str) -> dict[str, Any]:
        started_dt = utcnow()
        t0 = time.perf_counter()
        url = self.settings.voice_data_url
        meta = self._read_meta()
        etag: Optional[str] = meta.get("etag") if isinstance(meta.get("etag"), str) else None
        not_modified = False
        voice_count: Optional[int] = None
        try:
            headers: dict[str, str] = {"Accept": "application/json"}
            can_revalidate = bool(
                not force
                and etag
                and meta.get("url") == url
                and self.settings.raw_voices_file.is_file()
            )
            if can_revalidate:
                headers["If-None-Match"] = etag
            try:
                response = await self._client.get(
                    url,
                    headers=headers,
                    timeout=self.settings.voice_fetch_timeout_seconds,
                    follow_redirects=True,
                )
            except httpx.HTTPError as exc:
                raise VoiceSyncError(f"Could not fetch voice catalog: {exc}") from exc

            if response.status_code == 304 and can_revalidate:
                not_modified = True
                voice_count = await self.count()
                meta["checked_at"] = iso_utc(started_dt)
                self._write_meta_only(meta)
            else:
                if response.status_code != 200:
                    raise VoiceSyncError(f"Voice catalog returned HTTP {response.status_code}")
                content = response.content
                try:
                    payload = json.loads(content)
                except Exception as exc:
                    raise VoiceSyncError(f"Voice catalog is not valid JSON: {exc}") from exc
                voices_raw = payload.get("voices") if isinstance(payload, dict) else None
                if not isinstance(voices_raw, list) or not voices_raw:
                    raise VoiceSyncError("Voice catalog JSON has no 'voices' array")
                records = self._parse_records(voices_raw, started_dt)
                if not records:
                    raise VoiceSyncError("Voice catalog has no valid voice records")
                await self._replace_voices(records)
                new_etag = response.headers.get("etag") or etag
                self._write_cache(
                    content,
                    {
                        "url": url,
                        "etag": new_etag,
                        "saved_at": iso_utc(started_dt),
                        "count": len(records),
                    },
                )
                etag = new_etag
                voice_count = len(records)
                self._facets_cache = None

            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            await self._record_run(
                started_at=started_dt,
                status="succeeded",
                voice_count=voice_count,
                etag=etag,
                not_modified=not_modified,
                triggered_by=triggered_by,
                duration_ms=duration_ms,
            )
            logger.info(
                "Voice catalog sync OK (%s, %d voices, %.0fms)",
                "not modified" if not_modified else "updated",
                voice_count or 0,
                duration_ms,
            )
            return {
                "status": "succeeded",
                "not_modified": not_modified,
                "voice_count": voice_count or 0,
                "duration_ms": duration_ms,
                "etag": etag,
                "source_url": url,
                "triggered_by": triggered_by,
            }
        except Exception as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            error = str(exc)[:1000]
            await self._record_run(
                started_at=started_dt,
                status="failed",
                voice_count=None,
                etag=etag,
                triggered_by=triggered_by,
                duration_ms=duration_ms,
                error=error,
            )
            logger.warning("Voice catalog sync failed: %s", error)
            raise VoiceSyncError(error) from exc

    @staticmethod
    def _parse_records(voices_raw: list[Any], synced_at: datetime) -> list[dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for item in voices_raw:
            record = parse_voice_record(item, synced_at)
            if record is not None:
                by_id[record["id"]] = record
        return list(by_id.values())

    async def _record_run(
        self,
        *,
        started_at: datetime,
        status: str,
        voice_count: Optional[int],
        etag: Optional[str],
        triggered_by: Optional[str],
        duration_ms: Optional[float],
        not_modified: bool = False,
        error: Optional[str] = None,
    ) -> None:
        try:
            async with self.db.sessionmaker() as session:
                session.add(
                    VoiceSyncRun(
                        started_at=started_at,
                        finished_at=utcnow(),
                        status=status,
                        voice_count=voice_count,
                        source_url=self.settings.voice_data_url,
                        etag=etag[:200] if etag else None,
                        not_modified=not_modified,
                        error=error,
                        duration_ms=duration_ms,
                        triggered_by=(triggered_by or "system")[:120],
                    )
                )
                await session.commit()
        except Exception:
            logger.exception("Could not record voice sync run")

    async def latest_run(self) -> VoiceSyncRun | None:
        async with self.db.sessionmaker() as session:
            result = await session.execute(
                select(VoiceSyncRun).order_by(VoiceSyncRun.id.desc()).limit(1)
            )
            return result.scalar_one_or_none()

    async def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.db.sessionmaker() as session:
            result = await session.execute(
                select(VoiceSyncRun).order_by(VoiceSyncRun.id.desc()).limit(limit)
            )
            return [serialize_sync_run(run) for run in result.scalars().all()]

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def _cloneable_condition(self) -> Any:
        base = and_(Voice.sample_url.is_not(None), Voice.sample_url != "")
        if self.engine_manager.asr_available or internal_asr_available(self.settings):
            return base
        return and_(base, Voice.has_transcript.is_(True))

    async def get_voice(self, voice_id: str, *, allow_unpublished: bool = False) -> Voice | None:
        """Look up a voice; ``allow_unpublished`` is honoured only when the server
        opts in via ``MOJO_VOICE_ALLOW_UNPUBLISHED_ID`` (TTS resolution only).
        Public catalog, details and sample endpoints always use the allowlist.
        """
        cfg = self.publish_config()
        bypass = allow_unpublished and bool(
            getattr(self.settings, "voice_allow_unpublished_ids", False)
        )
        if cfg.active and not bypass and voice_id not in cfg.published_ids:
            return None
        async with self.db.sessionmaker() as session:
            return await session.get(Voice, voice_id)

    async def query_voices(
        self,
        *,
        q: Optional[str] = None,
        language: Optional[str] = None,
        gender: Optional[str] = None,
        provider: Optional[str] = None,
        accent: Optional[str] = None,
        tag: Optional[str] = None,
        style: Optional[str] = None,
        cloneable: Optional[bool] = None,
        sort: str = "recommended",
        limit: int = 24,
        offset: int = 0,
    ) -> dict[str, Any]:
        cfg = self.publish_config()
        conditions = []
        if cfg.active:
            conditions.append(Voice.id.in_(cfg.published_ids))
        if q and q.strip():
            normalized = normalize_search(q)[:200]
            for token in normalized.split()[:8]:
                conditions.append(Voice.search_text.contains(token, autoescape=True))
        if language and language.strip():
            conditions.append(Voice.language_primary == language.strip().lower())
        if gender and gender.strip():
            conditions.append(Voice.gender == gender.strip().lower())
        if provider and provider.strip():
            conditions.append(Voice.provider == provider.strip().lower())
        if accent and accent.strip():
            needle = accent.strip().lower()
            conditions.append(
                or_(func.lower(Voice.accent_region) == needle, func.lower(Voice.accent_country) == needle)
            )
        if tag and tag.strip():
            tag_norm = unicodedata.normalize("NFC", tag.strip()).lower()
            conditions.append(Voice.tags_search.contains("\n" + tag_norm + "\n", autoescape=True))
        if style and style.strip():
            style_norm = unicodedata.normalize("NFC", style.strip()).lower()
            conditions.append(Voice.styles_search.contains("\n" + style_norm + "\n", autoescape=True))
        if cloneable is True:
            conditions.append(self._cloneable_condition())
        elif cloneable is False:
            conditions.append(~self._cloneable_condition())

        if sort == "name":
            order_by = [func.lower(Voice.name).asc(), Voice.name.asc(), Voice.id.asc()]
        elif sort == "popular":
            order_by = [
                Voice.rank_7d.is_(None),
                Voice.rank_7d.asc(),
                Voice.rank_all.is_(None),
                Voice.rank_all.asc(),
                Voice.name.asc(),
            ]
        else:  # recommended
            order_by = []
            if cfg.featured_voice_ids:
                featured_positions = {vid: i for i, vid in enumerate(cfg.featured_voice_ids)}
                order_by.append(case(featured_positions, value=Voice.id).asc().nulls_last())
            order_by += [
                Voice.rank_all.is_(None),
                Voice.rank_all.asc(),
                Voice.has_transcript.desc(),
                Voice.name.asc(),
                Voice.id.asc(),
            ]

        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        asr_ready = self.engine_manager.asr_available

        async with self.db.sessionmaker() as session:
            total = int(
                (
                    await session.execute(
                        select(func.count()).select_from(Voice).where(*conditions)
                    )
                ).scalar_one()
            )
            result = await session.execute(
                select(Voice).where(*conditions).order_by(*order_by).limit(limit).offset(offset)
            )
            voices = result.scalars().all()
            items = [
                serialize_voice(
                    v,
                    asr_available=asr_ready,
                    internal_asr=internal_asr_available(self.settings),
                )
                for v in voices
            ]
        return {
            "object": "list",
            "data": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
            "default_voice_id": cfg.default_voice_id or None,
        }

    async def facets(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._facets_cache and now - self._facets_cache[0] < self._facets_ttl:
            return self._facets_cache[1]
        async with self.db.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(
                        Voice.id,
                        Voice.language_primary,
                        Voice.gender,
                        Voice.provider,
                        Voice.accent_country,
                        Voice.accent_region,
                        Voice.styles_json,
                        Voice.tags_json,
                        Voice.sample_url,
                        Voice.has_transcript,
                    )
                )
            ).all()
        cfg = self.publish_config()
        if cfg.active:
            rows = [row for row in rows if row.id in cfg.published_ids]
        total = len(rows)
        languages: Counter[str] = Counter()
        genders: Counter[str] = Counter()
        providers: Counter[str] = Counter()
        accents: Counter[tuple[Optional[str], Optional[str]]] = Counter()
        styles: Counter[str] = Counter()
        tags: Counter[str] = Counter()
        asr_ready = self.engine_manager.asr_available or internal_asr_available(self.settings)
        cloneable = 0
        for row in rows:
            if row.language_primary:
                languages[row.language_primary] += 1
            if row.gender:
                genders[row.gender] += 1
            if row.provider:
                providers[row.provider] += 1
            if row.accent_country or row.accent_region:
                accents[(row.accent_country, row.accent_region)] += 1
            for item in row.styles_json or []:
                styles[str(item)] += 1
            for item in row.tags_json or []:
                tags[str(item)] += 1
            if row.sample_url and (row.has_transcript or asr_ready):
                cloneable += 1

        def _sorted(counter: Counter, limit: Optional[int] = None) -> list[dict[str, Any]]:
            items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0]).lower()))
            if limit:
                items = items[:limit]
            return [{"value": str(k), "count": int(v)} for k, v in items]

        result = {
            "total": total,
            "cloneable": cloneable,
            "languages": _sorted(languages),
            "genders": _sorted(genders),
            "providers": _sorted(providers),
            "accents": [
                {"country": country, "region": region, "count": int(count)}
                for (country, region), count in sorted(
                    accents.items(), key=lambda kv: (-kv[1], str(kv[0]))
                )
            ],
            "styles": _sorted(styles),
            "tags": _sorted(tags, 100),
        }
        self._facets_cache = (now, result)
        return result

    async def status(self) -> dict[str, Any]:
        count = await self.count()
        async with self.db.sessionmaker() as session:
            cloneable = int(
                (
                    await session.execute(
                        select(func.count()).select_from(Voice).where(self._cloneable_condition())
                    )
                ).scalar_one()
            )
        latest = await self.latest_run()
        cfg = self.publish_config()
        result = {
            "count": count,
            "cloneable_count": cloneable or 0,
            "syncing": self._syncing,
            "source_url": self.settings.voice_data_url,
            "sync_interval_seconds": self.settings.voice_sync_interval_seconds,
            "raw_cache_present": self.settings.raw_voices_file.is_file(),
            "etag": self._read_meta().get("etag"),
            "asr_available": self.engine_manager.asr_available,
            "latest_run": serialize_sync_run(latest),
        }
        if cfg.active:
            async with self.db.sessionmaker() as session:
                result["published_count"] = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(Voice)
                            .where(Voice.id.in_(cfg.published_ids))
                        )
                    ).scalar_one()
                )
            result["catalog_count"] = count
            result["default_voice_id"] = cfg.default_voice_id or None
        return result

    # ------------------------------------------------------------------
    # Sample audio
    # ------------------------------------------------------------------
    @staticmethod
    def _sample_extension(voice: Voice) -> str:
        media = (voice.sample_media_type or "").lower()
        if "wav" in media:
            return ".wav"
        if "mpeg" in media or "mp3" in media:
            return ".mp3"
        if "ogg" in media or "opus" in media:
            return ".ogg"
        if "flac" in media:
            return ".flac"
        if "aac" in media:
            return ".aac"
        suffix = Path(urlparse(voice.sample_url or "").path).suffix.lower()
        return suffix if suffix in {".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a"} else ".bin"

    def _sample_cache_path(self, voice: Voice) -> Path:
        key = f"{voice.id}|{voice.sample_url}|{voice.sample_sha256 or ''}".encode("utf-8")
        digest = hashlib.sha256(key).hexdigest()[:32]
        return self.settings.voices_cache_dir / f"voice_{digest}{self._sample_extension(voice)}"

    def _lock_for(self, name: str) -> asyncio.Lock:
        lock = self._file_locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            self._file_locks[name] = lock
        return lock

    async def _download_sample(self, voice: Voice) -> bytes:
        url = voice.sample_url or ""
        parsed = urlparse(url)
        if parsed.scheme == "file":
            path = Path(unquote(parsed.path))
            return await asyncio.to_thread(path.read_bytes)
        if parsed.scheme == "" and os.path.isabs(url):
            return await asyncio.to_thread(Path(url).read_bytes)
        try:
            response = await self._client.get(
                url,
                timeout=self.settings.voice_fetch_timeout_seconds,
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            raise SampleUnavailableError(f"Could not fetch voice sample: {exc}") from exc
        if response.status_code != 200:
            raise SampleUnavailableError(f"Voice sample returned HTTP {response.status_code}")
        if len(response.content) > MAX_SAMPLE_BYTES:
            raise SampleUnavailableError("Voice sample is too large")
        return response.content

    async def sample_path(self, voice: Voice, *, refresh: bool = False) -> Path:
        """Return a local, checksum-verified sample file for *voice*."""
        if not voice.sample_url:
            raise SampleUnavailableError("This voice has no sample audio")
        path = self._sample_cache_path(voice)
        lock = self._lock_for(path.name)
        async with lock:
            if path.is_file() and path.stat().st_size > 0 and not refresh:
                return path
            try:
                data = await self._download_sample(voice)
            except SampleUnavailableError:
                raise
            except Exception as exc:
                raise SampleUnavailableError(f"Could not fetch voice sample: {exc}") from exc
            if not data:
                raise SampleUnavailableError("Voice sample is empty")
            if len(data) > MAX_SAMPLE_BYTES:
                raise SampleUnavailableError("Voice sample is too large")
            if voice.sample_sha256 and len(voice.sample_sha256) == 64:
                digest = hashlib.sha256(data).hexdigest()
                if not hmac.compare_digest(digest, voice.sample_sha256.lower()):
                    raise SampleUnavailableError("Voice sample checksum mismatch")
            write_atomic(path, data)
            return path

    async def sample_and_path(self, voice_id: str, *, refresh: bool = False) -> tuple[Voice, Path]:
        voice = await self.get_voice(voice_id)
        if voice is None:
            raise VoiceNotFoundError(voice_id)
        path = await self.sample_path(voice, refresh=refresh)
        return voice, path
