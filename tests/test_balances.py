import httpx
import pytest
from fastapi import FastAPI

from llmproxy import balances
from llmproxy.providers import get_provider_config

REPLIES = {
    "https://openrouter.ai/api/v1/credits": {"data": {"total_credits": 20, "total_usage": 7.5}},
    "https://api.deepseek.com/user/balance": {
        "is_available": True,
        "balance_infos": [{"currency": "USD", "total_balance": "5.20", "granted_balance": "0.20", "topped_up_balance": "5.00"}],
    },
    "https://api.moonshot.ai/v1/users/me/balance": {
        "code": 0,
        "data": {"available_balance": 9.5, "voucher_balance": 1.5, "cash_balance": 8.0},
        "status": True,
    },
}


@pytest.fixture(autouse=True)
def _providers(monkeypatch):
    for provider in balances.SOURCES:
        for suffix in ("BASE_URL", "AUTH_HEADER", "AUTH_PREFIX", "AUTH_QUERY"):
            monkeypatch.delenv(f"{provider.upper()}_{suffix}", raising=False)
        monkeypatch.setenv(f"{provider.upper()}_API_KEY", f"{provider}-key")
    get_provider_config.cache_clear()
    yield
    get_provider_config.cache_clear()


async def _get(overrides: dict | None = None) -> dict[str, dict]:
    """GET /balances by provider. *overrides*: hostname -> response, or exception to raise."""

    def upstream(request: httpx.Request) -> httpx.Response:
        override = (overrides or {}).get(request.url.host)
        if isinstance(override, Exception):
            raise override
        return override or httpx.Response(200, json=REPLIES[str(request.url)])

    app = FastAPI()
    app.include_router(balances.router)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as app.state.http_client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://proxy") as client,
    ):
        response = await client.get("/balances")
    assert response.status_code == 200
    body = response.json()
    assert body["checked_at"]
    assert [p["provider"] for p in body["providers"]] == ["openrouter", "deepseek", "moonshot"]
    return {p["provider"]: p for p in body["providers"]}


@pytest.mark.asyncio
async def test_reports_each_provider_in_the_same_shape():
    result = await _get()
    assert all(p["error"] is None for p in result.values())
    assert result["openrouter"]["balances"] == [{"currency": "USD", "available": 12.5, "breakdown": {"purchased": 20, "used": 7.5}}]
    assert result["deepseek"]["balances"] == [{"currency": "USD", "available": 5.2, "breakdown": {"topped up": 5, "granted": 0.2}}]
    assert result["moonshot"]["balances"] == [{"currency": "USD", "available": 9.5, "breakdown": {"cash": 8, "vouchers": 1.5}}]


@pytest.mark.asyncio
async def test_sends_each_provider_its_own_key():
    seen = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen[request.url.host] = request.headers["authorization"]
        return httpx.Response(200, json=REPLIES[str(request.url)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        for provider in balances.SOURCES:
            await balances.fetch_balance(provider, client)
    assert seen == {
        "openrouter.ai": "Bearer openrouter-key",
        "api.deepseek.com": "Bearer deepseek-key",
        "api.moonshot.ai": "Bearer moonshot-key",
    }


@pytest.mark.asyncio
async def test_deepseek_can_hold_two_currencies():
    info = {"total_balance": "10", "granted_balance": "0", "topped_up_balance": "10"}
    reply = httpx.Response(200, json={"balance_infos": [{"currency": "CNY", **info}, {"currency": "USD", **info}]})
    result = await _get({"api.deepseek.com": reply})
    assert [b["currency"] for b in result["deepseek"]["balances"]] == ["CNY", "USD"]


@pytest.mark.asyncio
async def test_moonshot_china_balance_is_in_cny(monkeypatch):
    monkeypatch.setenv("MOONSHOT_BASE_URL", "https://api.moonshot.cn/v1")
    get_provider_config.cache_clear()
    reply = httpx.Response(200, json=REPLIES["https://api.moonshot.ai/v1/users/me/balance"])
    result = await _get({"api.moonshot.cn": reply})
    assert [b["currency"] for b in result["moonshot"]["balances"]] == ["CNY"]
    assert result["openrouter"]["balances"][0]["currency"] == "USD"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.Response(403, text="management key required"), "HTTP 403: management key required"),
        (httpx.Response(500), "HTTP 500: <empty>"),
        (httpx.ReadTimeout(""), "request failed: ReadTimeout"),
        (httpx.ConnectError("no route"), "request failed: no route"),
        (httpx.Response(200, text="<html>"), "unexpected response: <html>"),
        (httpx.Response(200, json={"balance_infos": []}), 'unexpected response: {"balance_infos":[]}'),
        (httpx.Response(200, json={"error": "x"}), 'unexpected response: {"error":"x"}'),
    ],
)
async def test_one_failure_leaves_the_others(failure, error):
    result = await _get({"api.deepseek.com": failure})
    assert result["deepseek"] == {"provider": "deepseek", "balances": [], "error": error}
    assert result["openrouter"]["balances"] and result["moonshot"]["balances"]


@pytest.mark.asyncio
async def test_says_when_a_key_is_missing(monkeypatch):
    monkeypatch.delenv("MOONSHOT_API_KEY")
    get_provider_config.cache_clear()
    result = await _get()
    assert result["moonshot"]["error"] == "no API key configured"
    assert result["openrouter"]["balances"]
