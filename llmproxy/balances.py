"""Prepaid balances at the providers that report one, for the trace viewer's Balances page.

OpenAI and Cerebras have no balance endpoint, and anthropic runs on a subscription.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel

from .constants import PACKAGE_NAME
from .providers import build_auth, get_provider_config

LOGGER = logging.getLogger(PACKAGE_NAME)

# Not the shared client's timeout, which is sized for long completions.
TIMEOUT_S = 10.0

router = APIRouter()


class Balance(BaseModel):
    currency: str
    available: float
    # What `available` is made up of, in the provider's terms.
    breakdown: dict[str, float]


class ProviderBalance(BaseModel):
    provider: str
    # One per currency. Empty when `error` is set.
    balances: list[Balance] = []
    error: str | None = None


class BalancesResponse(BaseModel):
    checked_at: datetime
    providers: list[ProviderBalance]


def _parse_openrouter(body: Any) -> list[Balance]:
    purchased = float(body["data"]["total_credits"])
    used = float(body["data"]["total_usage"])
    return [Balance(currency="USD", available=purchased - used, breakdown={"purchased": purchased, "used": used})]


def _parse_deepseek(body: Any) -> list[Balance]:
    return [
        Balance(
            currency=info["currency"],
            available=float(info["total_balance"]),
            breakdown={"topped up": float(info["topped_up_balance"]), "granted": float(info["granted_balance"])},
        )
        for info in body["balance_infos"]
    ]


def _parse_moonshot(body: Any) -> list[Balance]:
    # The response names no currency: the docs give USD for api.moonshot.ai and CNY
    # for api.moonshot.cn. Cash goes negative when money is owed, and
    # `available_balance` is then the vouchers alone.
    host = urlsplit(get_provider_config("moonshot").base_url).hostname or ""
    data = body["data"]
    return [
        Balance(
            currency="CNY" if host.endswith(".cn") else "USD",
            available=float(data["available_balance"]),
            breakdown={"cash": float(data["cash_balance"]), "vouchers": float(data["voucher_balance"])},
        )
    ]


# Provider -> path under its base URL, and how to read the reply. In display order.
SOURCES: dict[str, tuple[str, Callable[[Any], list[Balance]]]] = {
    "openrouter": ("credits", _parse_openrouter),
    "deepseek": ("user/balance", _parse_deepseek),
    "moonshot": ("users/me/balance", _parse_moonshot),
}


async def fetch_balance(provider: str, client: httpx.AsyncClient) -> ProviderBalance:
    """The provider's balance, or why there is none: one failing must not hide the others."""
    config = get_provider_config(provider)
    if not config.api_key:
        return ProviderBalance(provider=provider, error="no API key configured")

    path, parse = SOURCES[provider]
    headers, params = build_auth(config)
    try:
        response = await client.get(f"{config.base_url.rstrip('/')}/{path}", headers=headers, params=params, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        # Timeouts have an empty message.
        error = f"request failed: {str(exc) or type(exc).__name__}"
    else:
        if response.is_success:
            try:
                if balances := parse(response.json()):
                    return ProviderBalance(provider=provider, balances=balances)
            except KeyError, TypeError, ValueError:
                pass
            error = f"unexpected response: {response.text[:300]}"
        else:
            error = f"HTTP {response.status_code}: {response.text[:300] or '<empty>'}"

    LOGGER.warning("Could not get the %s balance: %s", provider, error)
    return ProviderBalance(provider=provider, error=error)


@router.get("/balances")
async def balances(request: Request) -> BalancesResponse:
    """Asked of the providers on every call, all at once; the endpoints are free."""
    client = request.app.state.http_client
    results = await asyncio.gather(*(fetch_balance(provider, client) for provider in SOURCES))
    return BalancesResponse(checked_at=datetime.now(UTC), providers=results)
