"""cache_settings.py: what the proxy caches, saved for the web viewer's Cache Settings page.

The viewer reads only Postgres, so the proxy writes a snapshot of its cache
configuration to the ``settings`` table (key ``proxy.cache_settings``) at every
startup. The REST upstreams' settings come from the environment, which the
systemd service reads only when it starts, so a startup snapshot stays true
until the next restart.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from .constants import PACKAGE_NAME
from .rest import CONDITIONAL_HEADERS, FORWARDED_HEADERS, UNTRACED_HEADERS, rest_status
from .settings import set_setting

LOGGER = logging.getLogger(PACKAGE_NAME)

SETTINGS_KEY = "proxy.cache_settings"


def snapshot() -> dict[str, Any]:
    return {
        "updated_at": datetime.now(UTC).isoformat(),
        "llm": {
            "applies_to": "Non-streaming chat completions and embeddings, for every LLM provider",
            "ttl_s": None,
            "key": "Provider, model and the request body as sent upstream",
            "opt_out": 'Send "cache": false in the request body',
            "rules": [
                "Only successful responses are served",
                "Chat replies with no text and no tool calls are never served",
                "Streaming requests are never served from the cache",
                "An Idempotency-Key header replays the response stored for that key",
            ],
        },
        # Each upstream as /status lists it, forwarded headers included.
        "rest": [{"name": name, **info} for name, info in rest_status().items()],
        "rest_default_forwarded_headers": sorted(FORWARDED_HEADERS),
        "rest_unkeyed_headers": sorted(UNTRACED_HEADERS),
        "rest_rules": [
            "Only GET requests with a successful response are cached",
            "Keyed on the method, path, query parameters and forwarded headers, except " + ", ".join(sorted(UNTRACED_HEADERS)),
            "When an upstream caches, " + " and ".join(sorted(CONDITIONAL_HEADERS)) + " are not sent to it, so a miss always fetches "
            "a full answer the cache can keep",
            "Cache-Control: no-cache or no-store fetches a fresh copy and stores it",
            "Binary responses are not cached",
        ],
        "brave": {
            "cached": False,
            "reason": "Web search results are expected to change, so they are never served from a cache",
        },
    }


async def save() -> None:
    """Write the snapshot to the settings table (best effort: startup never fails over it)."""
    try:
        await set_setting(SETTINGS_KEY, json.dumps(snapshot()))
    except Exception as exception:  # noqa: BLE001
        LOGGER.warning("Saving the cache settings for the web viewer failed: %s", exception)
