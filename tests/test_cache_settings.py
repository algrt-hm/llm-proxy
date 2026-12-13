"""The cache settings snapshot the proxy saves at startup for the web viewer's Cache Settings page."""

import json
import os

import pytest

from llmproxy import cache_settings


@pytest.fixture
def upstreams(monkeypatch):
    # Nothing from the shell may leak in (a TFL_RPS or BBC_WEATHER_USER_AGENT exported there).
    for name in list(os.environ):
        if name.startswith(("TFL_", "BBC_WEATHER_", "BROKEN_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("LLM_PROXY_REST_UPSTREAMS", "tfl, bbc_weather, broken")
    monkeypatch.setenv("TFL_BASE_URL", "https://api.tfl.gov.uk")
    monkeypatch.setenv("TFL_API_KEY", "secret-key")
    monkeypatch.setenv("TFL_CACHE_TTL_S", "60")
    monkeypatch.setenv("BBC_WEATHER_BASE_URL", "https://weather-broker-cdn.api.bbci.co.uk/en")
    monkeypatch.setenv("BBC_WEATHER_CACHE_TTL_S", "600")
    monkeypatch.setenv("BBC_WEATHER_FORWARD_HEADERS", "If-None-Match")


def test_snapshot_lists_each_upstreams_cache_time(upstreams):
    snap = cache_settings.snapshot()
    rest = {entry["name"]: entry for entry in snap["rest"]}

    assert rest["tfl"]["cache_ttl_s"] == 60 and rest["tfl"]["auth"] is True
    assert rest["bbc_weather"]["cache_ttl_s"] == 600
    assert "if-none-match" in rest["bbc_weather"]["forwarded_headers"]
    assert rest["broken"]["configured"] is False and rest["broken"]["detail"]
    assert "secret-key" not in json.dumps(snap)
    assert rest["tfl"]["rps"] == 0.0 and rest["tfl"]["user_agent"] is None
    assert "if-none-match" in snap["rest_unkeyed_headers"]  # not part of the key
    assert "if-none-match" not in snap["rest_default_forwarded_headers"]
    assert any("not sent to it" in rule for rule in snap["rest_rules"])
    assert snap["brave"]["cached"] is False
    assert snap["llm"]["ttl_s"] is None


@pytest.mark.asyncio
async def test_save_writes_the_settings_key(upstreams, monkeypatch):
    saved: dict[str, str] = {}

    async def fake_set_setting(key, value):
        saved[key] = value

    monkeypatch.setattr(cache_settings, "set_setting", fake_set_setting)
    await cache_settings.save()
    assert json.loads(saved[cache_settings.SETTINGS_KEY])["rest"][0]["name"] == "tfl"


@pytest.mark.asyncio
async def test_save_never_fails_startup(upstreams, monkeypatch):
    async def broken(key, value):  # noqa: ARG001
        raise RuntimeError("database down")

    monkeypatch.setattr(cache_settings, "set_setting", broken)
    await cache_settings.save()  # logs a warning, raises nothing
