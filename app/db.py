"""Database models and async engine/session helpers (SQLAlchemy 2 + SQLite)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    select,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.timeutil import utcnow


class Base(DeclarativeBase):
    pass


class APIKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    key_last4: Mapped[str] = mapped_column(String(8), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), default="admin", nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    monthly_char_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    monthly_asr_seconds_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    monthly_llm_tokens_limit: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    session_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    @property
    def masked_key(self) -> str:
        return f"{self.key_prefix}...{self.key_last4}"

    def status(self, now: datetime | None = None) -> str:
        now = now or utcnow()
        if self.revoked_at is not None:
            return "revoked"
        if self.expires_at is not None and self.expires_at <= now:
            return "expired"
        return "active"


class TTSRequest(Base):
    __tablename__ = "tts_requests"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    api_key_id: Mapped[Optional[str]] = mapped_column(
        String(40), ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(24), default="api", nullable=False, index=True)
    service: Mapped[str] = mapped_column(String(16), default="tts", nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False, index=True)
    mode: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    model: Mapped[str] = mapped_column(String(64), default="mojo-tts-1", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_chars: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    usage_value: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    language: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    voice_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    voice_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    instruct: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    response_format: Mapped[str] = mapped_column(String(16), default="mp3", nullable=False)
    speed: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    duration_requested: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    options_json: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)

    audio_duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sample_rate: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    audio_path: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    audio_bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    audio_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    content_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    idempotency_key: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    queue_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    prep_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    processing_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    total_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    prompt_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    generate_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    prompt_cache_hit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    prompt_cache_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    client_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_tts_key_created", "api_key_id", "created_at"),
        Index("ix_tts_status_created", "status", "created_at"),
        Index("ix_tts_voice_created", "voice_id", "created_at"),
        Index("ix_tts_service_created", "service", "created_at"),
    )


class RuntimeConfig(Base):
    """Admin-managed runtime settings (active ASR/LLM model, deploy state)."""

    __tablename__ = "runtime_config"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow, nullable=False
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    api_key_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="in_progress", nullable=False)
    request_id: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    response_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("api_key_id", "key", name="uq_idem_key"),)


class Voice(Base):
    __tablename__ = "voices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    language_primary: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    languages_json: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    gender: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    accent_country: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    accent_region: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    accent_json: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    provider_variant: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    provider_external_id: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    styles_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)

    sample_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sample_playback_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sample_media_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sample_duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sample_byte_size: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    sample_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sample_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    has_transcript: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    rank_all: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    rank_7d: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    share_all: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    share_7d: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ranking_json: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)

    search_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tags_search: Mapped[str] = mapped_column(Text, default="\n\n", nullable=False)
    styles_search: Mapped[str] = mapped_column(Text, default="\n\n", nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class VoiceSyncRun(Base):
    __tablename__ = "voice_sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)
    voice_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    etag: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    not_modified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    triggered_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    target_type: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    target_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    detail_json: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    request_id: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)


class Database:
    """Holds the async engine and session factory."""

    def __init__(self, url: str) -> None:
        kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"timeout": 30}
        self.engine: AsyncEngine = create_async_engine(url, **kwargs)
        self.sessionmaker: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )
        if url.startswith("sqlite"):
            self._configure_sqlite(self.engine)

    @staticmethod
    def _configure_sqlite(engine: AsyncEngine) -> None:
        @event.listens_for(engine.sync_engine, "connect")
        def _set_pragmas(dbapi_connection, _record):  # pragma: no cover - driver callback
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            if self.engine.url.get_backend_name() == "sqlite":
                await conn.run_sync(self._migrate_sqlite)

    @staticmethod
    def _migrate_sqlite(conn: Any) -> None:
        """Add columns introduced after the initial schema to existing DBs."""
        from sqlalchemy import inspect

        inspector = inspect(conn)
        existing_tables = set(inspector.get_table_names())
        wanted: dict[str, dict[str, str]] = {
            "api_keys": {
                "monthly_asr_seconds_limit": "INTEGER",
                "monthly_llm_tokens_limit": "INTEGER",
            },
            "tts_requests": {
                "service": "VARCHAR(16) NOT NULL DEFAULT 'tts'",
                "usage_value": "FLOAT NOT NULL DEFAULT 0.0",
            },
        }
        for table, columns in wanted.items():
            if table not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
            if table == "tts_requests":
                conn.exec_driver_sql(
                    "UPDATE tts_requests SET usage_value = text_chars "
                    "WHERE service = 'tts' AND usage_value = 0"
                )

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> bool:
        try:
            async with self.sessionmaker() as session:
                await session.execute(select(func.count()).select_from(APIKey))
            return True
        except Exception:
            return False
