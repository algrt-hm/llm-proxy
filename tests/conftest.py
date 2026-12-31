import pytest

from llmproxy import claude_code
from llmproxy import tokens as tokens_module


class WhitespaceEncoding:
    """Stands in for tiktoken's o200k_base: one token per whitespace-separated word."""

    def encode_ordinary(self, text: str) -> list[str]:
        return text.split()


@pytest.fixture(autouse=True)
def fake_tokenizer(monkeypatch):
    # The real encoding is a download on first use; tests stay offline.
    monkeypatch.setattr(tokens_module, "_encoding", WhitespaceEncoding)
    # The live path counts only once warm() has loaded the encoding.
    monkeypatch.setattr(tokens_module, "_ready", True)


@pytest.fixture(autouse=True)
def cli_models(monkeypatch) -> list[dict]:
    """What the Claude Code CLI says its aliases run, without starting it. Tests can change the list."""
    models = [{"value": "default", "resolvedModel": "claude-opus-5-5"}, {"value": "opus", "resolvedModel": "claude-opus-5-5"}]

    async def fake_list_cli_models() -> list[dict]:
        return models

    monkeypatch.setattr(claude_code, "list_cli_models", fake_list_cli_models)
    return models
