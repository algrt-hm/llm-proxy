import pytest

from llmproxy import tokens as tokens_module
from llmproxy.tokens import count_payload_tokens, request_text, response_text


def test_request_text_is_path_query_and_body():
    payload = {"method": "POST", "path": "web/search", "params": [("q", "red kite"), ("count", "5")], "headers": {"accept": "x"}}
    assert request_text(payload) == "web/search?q=red kite&count=5"
    assert request_text({**payload, "body": {"q": "é"}}) == 'web/search?q=red kite&count=5\n{"q":"é"}'
    assert request_text({"path": "Line/Status", "params": []}) == "Line/Status"
    assert request_text(None) is None


def test_response_text_by_stored_shape():
    # JSON compact and unescaped, as the cache serves it back.
    assert response_text({"name": "Café", "lines": [1, 2]}) == '{"name":"Café","lines":[1,2]}'
    assert response_text([1, 2]) == "[1,2]"
    # Non-JSON bodies: Brave's {"raw"} and the REST pass-through's {"raw", "content_type"}.
    assert response_text({"raw": "<html>hi</html>"}) == "<html>hi</html>"
    assert response_text({"raw": "a b", "content_type": "text/plain"}) == "a b"
    # A JSON body that happens to have a "raw" key among others is JSON.
    assert response_text({"raw": "x", "other": 1}) == '{"raw":"x","other":1}'
    assert response_text({"binary_bytes": 10, "content_type": "image/png"}) is None
    assert response_text(None) is None


def test_count_payload_tokens():
    assert count_payload_tokens({"path": "a b", "params": []}, {"raw": "one two three"}) == (2, 3)
    assert count_payload_tokens({"path": "a", "params": []}, None) == (1, None)


def test_count_payload_tokens_degrades_when_the_encoding_fails(monkeypatch):
    def broken():
        raise OSError("no network")

    monkeypatch.setattr(tokens_module, "_encoding", broken)
    assert count_payload_tokens({"path": "a", "params": []}, {"raw": "b"}) == (None, None)


@pytest.mark.asyncio
async def test_live_count_is_skipped_until_the_encoding_is_ready(monkeypatch):
    monkeypatch.setattr(tokens_module, "_ready", False)
    assert await tokens_module.count_payload_tokens_async({"path": "a", "params": []}, {"raw": "b"}) == (None, None)


def test_warm_sets_ready_only_on_success(monkeypatch):
    monkeypatch.setattr(tokens_module, "_ready", False)

    def broken():
        raise OSError("no network")

    monkeypatch.setattr(tokens_module, "_encoding", broken)
    tokens_module.warm()
    assert tokens_module._ready is False
    monkeypatch.setattr(tokens_module, "_encoding", lambda: object())
    tokens_module.warm()
    assert tokens_module._ready is True


def test_real_encoding_counts_special_tokens_as_text(monkeypatch):
    # The one test that may go online: it downloads the vocabulary when it
    # isn't cached, and skips when that fails.
    monkeypatch.undo()  # the real o200k_base, not conftest's stand-in
    try:
        tokens_module._encoding()
    except Exception:
        pytest.skip("tiktoken encoding not downloadable here")
    assert tokens_module.count_tokens("hello world") == 2
    assert tokens_module.count_tokens("<|endoftext|>") > 1
