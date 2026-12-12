"""Token counts for the pass-throughs (Brave, the REST upstreams).

An LLM response reports its own ``usage``; a REST response doesn't, yet its body
is usually headed for an LLM's context (a tool result). Counting it with
tiktoken makes those calls comparable with the LLM traffic in the stats.

Counts are taken from the payloads as the trace stores them (JSON re-serialised
compactly, without ASCII escaping), so a live count and a backfill from stored
traces agree, and both match what the REST cache serves back.
"""

import asyncio
import json
import logging
import threading
from functools import cache

import tiktoken

from .constants import PACKAGE_NAME

LOGGER = logging.getLogger(PACKAGE_NAME)

# The GPT-4o / GPT-5 encoding. Other model families tokenise differently, so
# treat counts as an estimate of context size, not a bill.
ENCODING = "o200k_base"
# Keys of a stored non-JSON body: the REST pass-through stores exactly this
# pair (rest.py serves it back from cache); Brave stores ``{"raw": text}``.
RAW_KEYS = {"raw", "content_type"}

# Set once warm() has loaded the encoding. Until then the live path skips
# counting: tiktoken's download has no timeout and loads are serialised behind
# a lock, so a slow or unreachable download would otherwise hold up every
# pass-through response. Requests served before it is set stay uncounted (the
# backfill script covers them).
_ready = False


@cache
def _encoding() -> tiktoken.Encoding:
    # The first call downloads the vocabulary (cached on disk after that).
    return tiktoken.get_encoding(ENCODING)


def warm() -> None:
    """Load the encoding; live counting stays off until this succeeds (no retry until restart)."""
    global _ready
    try:
        _encoding()
        _ready = True
    except Exception:
        LOGGER.warning("Could not load tiktoken encoding %s; pass-through token counts will be missing", ENCODING, exc_info=True)


def warm_in_background() -> None:
    # A daemon thread rather than asyncio.to_thread: a download that hangs must
    # not hold up shutdown, and an executor thread would.
    threading.Thread(target=warm, name="tiktoken-warm", daemon=True).start()


def count_tokens(text: str) -> int:
    # encode_ordinary: special-token text such as "<|endoftext|>" in a response
    # is just text here, not a reason to raise.
    return len(_encoding().encode_ordinary(text))


def _dump(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def request_text(payload: object) -> str | None:
    """The request a pass-through trace records, as text: path, query string and body."""
    if not isinstance(payload, dict):
        return None
    text = str(payload.get("path", ""))
    params = payload.get("params") or []
    if params:
        text += "?" + "&".join(f"{key}={value}" for key, value in params)
    body = payload.get("body")
    if body is not None:
        text += "\n" + _dump(body)
    return text


def response_text(payload: object) -> str | None:
    """A stored pass-through response as text, or None when there is no text to count."""
    if payload is None:
        return None
    if isinstance(payload, dict):
        if "binary_bytes" in payload:
            return None
        if "raw" in payload and set(payload) <= RAW_KEYS:
            return str(payload["raw"])
    return _dump(payload)


def count_payload_tokens(request_payload: object, response_payload: object) -> tuple[int | None, int | None]:
    """(tokens in, tokens out) for a pass-through trace; None where there is nothing to count or counting failed."""
    try:
        texts = (request_text(request_payload), response_text(response_payload))
        return tuple(None if text is None else count_tokens(text) for text in texts)
    except Exception:
        LOGGER.warning("Token counting failed", exc_info=True)
        return None, None


async def count_payload_tokens_async(request_payload: object, response_payload: object) -> tuple[int | None, int | None]:
    if not _ready:
        return None, None
    # Off the event loop: a large search result takes milliseconds to encode.
    return await asyncio.to_thread(count_payload_tokens, request_payload, response_payload)
