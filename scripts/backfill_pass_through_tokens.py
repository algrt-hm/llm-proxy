"""Fill traces.tok_in / tok_out for pass-through traces recorded before they were counted.

Brave and REST-upstream traces get tiktoken counts when they are written (see
llmproxy/tokens.py); this counts the older ones from their stored payloads, the
same text a live count uses. LLM provider traces are left alone: their usage is
in response_json. Safe to re-run: only rows with neither count are touched.

    LLM_PROXY_DB_URL=postgresql+asyncpg://postgres@host/llm-proxy uv run python scripts/backfill_pass_through_tokens.py
"""

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select, update

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llmproxy.db import DB_URL, SessionLocal, Trace, init_db, redact_db_url  # noqa: E402
from llmproxy.providers import PROVIDERS  # noqa: E402
from llmproxy import tokens  # noqa: E402
from llmproxy.tokens import count_payload_tokens  # noqa: E402

BATCH = 200


def _load(value: str | None) -> object:
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


async def main() -> None:
    print(f"Backfilling pass-through token counts in {redact_db_url(DB_URL)}")
    # Load once and stop if it can't be: otherwise every row would fail to
    # count (with a warning each) and be left as it is.
    tokens.warm()
    if not tokens._ready:
        sys.exit("tiktoken encoding could not be loaded; nothing counted")
    # Adds the tok_in / tok_out columns if the proxy hasn't been restarted yet.
    await init_db()
    last_id, updated = 0, 0
    while True:
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(Trace.id, Trace.request_json, Trace.response_json)
                    .where(Trace.id > last_id, Trace.provider.not_in(PROVIDERS), Trace.tok_in.is_(None), Trace.tok_out.is_(None))
                    .order_by(Trace.id)
                    .limit(BATCH)
                )
            ).all()
            if not rows:
                break
            for trace_id, request_json, response_json in rows:
                tok_in, tok_out = count_payload_tokens(_load(request_json), _load(response_json))
                if tok_in is not None or tok_out is not None:
                    await session.execute(update(Trace).where(Trace.id == trace_id).values(tok_in=tok_in, tok_out=tok_out))
                    updated += 1
            await session.commit()
            last_id = rows[-1].id
        print(f"  {updated} traces counted (up to id {last_id})")
    print(f"Done: {updated} traces counted.")


if __name__ == "__main__":
    asyncio.run(main())
