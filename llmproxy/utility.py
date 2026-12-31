import logging

from .constants import PACKAGE_NAME
from .validation import ProviderStatus

LOGGER = logging.getLogger(PACKAGE_NAME)


def _unconfigured(status: ProviderStatus) -> bool:
    """True for "no OPENAI_API_KEY configured" and anthropic's "no Claude Code OAuth token saved" details."""
    return not status.ok and status.detail.startswith("no ")


def log_validation_results(results: dict[str, ProviderStatus]) -> None:
    valid = [n for n, s in results.items() if s.ok]
    invalid = [n for n, s in results.items() if not s.ok and not _unconfigured(s)]
    unconfigured = [n for n, s in results.items() if _unconfigured(s)]

    if valid:
        LOGGER.info("Valid providers: %s", ", ".join(valid))
    if invalid:
        for name in invalid:
            LOGGER.warning("Invalid provider %s: %s", name, results[name].detail)
    if unconfigured:
        LOGGER.info("Unconfigured providers: %s", ", ".join(unconfigured))
    if not valid and not invalid:
        LOGGER.warning("No provider API keys configured.")
