"""settings.py: key/value settings in the ``settings`` table, shared with the web dashboard.

The dashboard writes some keys (the Claude Code OAuth token) and the proxy
writes others (the Claude Code status it reports back), so reads go to the
database rather than the environment. ``get_cached`` keeps a short in-process
copy so a hot path doesn't query the database on every request.
"""

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite

from .constants import PACKAGE_NAME
from .db import SessionLocal, Setting

LOGGER = logging.getLogger(PACKAGE_NAME)

# key -> (monotonic time read, value or None)
_cache: dict[str, tuple[float, SettingValue | None]] = {}


@dataclass(frozen=True)
class SettingValue:
    value: str
    updated_at: datetime | None


def _aware(ts: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; every stored time is UTC."""
    if ts is None or ts.tzinfo is not None:
        return ts
    return ts.replace(tzinfo=UTC)


async def get_setting(key: str) -> SettingValue | None:
    async with SessionLocal() as session:
        row = await session.get(Setting, key)
        if row is None:
            return None
        return SettingValue(value=row.value, updated_at=_aware(row.updated_at))


async def set_setting(key: str, value: str) -> None:
    """Insert or replace *key* (an upsert, so concurrent writers don't collide)."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        dialect = session.bind.dialect.name
        insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
        stmt = insert(Setting).values(key=key, value=value, updated_at=now)
        stmt = stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at})
        await session.execute(stmt)
        await session.commit()
    _cache.pop(key, None)


async def delete_setting(key: str) -> None:
    async with SessionLocal() as session:
        await session.execute(delete(Setting).where(Setting.key == key))
        await session.commit()
    _cache.pop(key, None)


async def get_cached(key: str, *, ttl_s: float) -> SettingValue | None:
    """``get_setting`` through a *ttl_s* in-process cache.

    A failed read logs a warning and keeps serving the last value read (or
    None), so a database blip doesn't take the setting away.
    """
    now = time.monotonic()
    hit = _cache.get(key)
    if hit is not None and now - hit[0] < ttl_s:
        return hit[1]
    try:
        value = await get_setting(key)
    except Exception as exception:  # noqa: BLE001
        LOGGER.warning("Reading setting %r failed: %s", key, exception)
        value = hit[1] if hit is not None else None
    _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    _cache.clear()
