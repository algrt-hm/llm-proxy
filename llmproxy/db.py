import logging
import re
from datetime import datetime, timezone
from os import getenv

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .constants import PACKAGE_NAME

DB_URL = getenv("LLM_PROXY_DB_URL", "sqlite+aiosqlite:///./llmproxy.db")
LOGGER = logging.getLogger(PACKAGE_NAME)


def redact_db_url(url: str) -> str:
    """Redact password from a database URL for safe logging."""
    return re.sub(r"://([^:]+):([^@]+)@", r"://\1:***@", url)


class Base(DeclarativeBase):
    pass


class Trace(Base):
    __tablename__ = "traces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(256))
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    cache_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # tiktoken counts for the pass-throughs (Brave, REST upstreams), whose
    # responses carry no usage. LLM traces leave these null and keep theirs in
    # response_json's usage object.
    tok_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tok_out: Mapped[int | None] = mapped_column(Integer, nullable=True)


class CacheHit(Base):
    __tablename__ = "cache_hits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(256))
    cache_type: Mapped[str] = mapped_column(String(16))  # "response" or "idempotency"
    cached_trace_id: Mapped[int] = mapped_column(Integer)
    request_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class Setting(Base):
    """Key/value settings shared with the web dashboard (which writes some of them)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ClaudeCodeTokenUsage(Base):
    """Hourly non-cached token counts pushed by Claude Code's statusLine hook.

    Keyed by ``(host, session_id, bucket_start)`` with absolute per-hour totals
    for that session so retries, out-of-order deliveries, and backfills are
    idempotent (upsert keeps the max per counter).
    """

    __tablename__ = "claude_code_token_usage"

    host: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True, index=True)
    tok_in: Mapped[int] = mapped_column(BigInteger, default=0)
    tok_out: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


engine = create_async_engine(DB_URL, echo=False, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


def _get_trace_columns(sync_conn) -> set[str]:
    inspector = inspect(sync_conn)
    return {column["name"] for column in inspector.get_columns("traces")}


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Migrate existing databases: add columns if missing.
        trace_columns = await conn.run_sync(_get_trace_columns)

        if "idempotency_key" not in trace_columns:
            await conn.execute(text("ALTER TABLE traces ADD COLUMN idempotency_key VARCHAR(256)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_traces_idempotency_key ON traces (idempotency_key)"))
        if "cache_key" not in trace_columns:
            await conn.execute(text("ALTER TABLE traces ADD COLUMN cache_key VARCHAR(64)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_traces_cache_key ON traces (cache_key)"))
        for column in ("tok_in", "tok_out"):
            if column not in trace_columns:
                await conn.execute(text(f"ALTER TABLE traces ADD COLUMN {column} INTEGER"))


async def test_db_connectivity() -> None:
    async with engine.connect() as conn:
        result = await conn.scalar(text("SELECT 1"))
    if result != 1:
        raise RuntimeError(f"Database connectivity check failed for {redact_db_url(DB_URL)!r}: expected 1, got {result!r}")
    LOGGER.info("Database connectivity check passed.")
