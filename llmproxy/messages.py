"""Text extraction from OpenAI chat message content, shared by the SDK adapters (Gemini, Claude Code)."""

import logging
from typing import Any

from .constants import PACKAGE_NAME

LOGGER = logging.getLogger(PACKAGE_NAME)


def content_to_text(content: Any) -> str:
    """Return the text of an OpenAI message ``content`` (a string or a list of parts).

    Text parts are joined with newlines; other parts (``image_url``, audio...)
    are skipped with a warning, since the SDK adapters forward text only.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
                continue
            if isinstance(part, dict):
                if "text" in part:
                    parts.append(str(part["text"]))
                    continue
                # Skip unsupported multimodal parts (image_url, etc.)
                LOGGER.warning(
                    "Skipping unsupported content part type: %s",
                    part.get("type", "unknown"),
                )
                continue
            LOGGER.warning("Skipping non-text content part: %s", type(part).__name__)
        if parts:
            return "\n".join(p for p in parts if p)
        return ""
    return str(content)
