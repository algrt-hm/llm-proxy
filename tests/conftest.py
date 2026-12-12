import pytest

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
