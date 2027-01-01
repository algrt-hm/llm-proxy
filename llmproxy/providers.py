import logging
from functools import lru_cache
from os import getenv

from pydantic import BaseModel, ConfigDict

from .constants import PACKAGE_NAME

LOGGER = logging.getLogger(PACKAGE_NAME)

# A self-hosted OpenAI-compatible server: no default address, and a key only if it wants one.
LOCAL = "local"
PROVIDERS = (
    "openai",
    "openrouter",
    "perplexity",
    "gemini",
    "cerebras",
    "anthropic",
    "deepseek",
    "moonshot",
    LOCAL,
)
DEFAULT_PROVIDER = getenv("LLM_PROXY_DEFAULT_PROVIDER", "openai").strip().lower()
if DEFAULT_PROVIDER not in PROVIDERS:
    raise ValueError(f"LLM_PROXY_DEFAULT_PROVIDER={DEFAULT_PROVIDER!r} is not a recognised provider. Valid providers: {', '.join(PROVIDERS)}")
DEFAULT_MODEL = getenv("LLM_PROXY_DEFAULT_MODEL", "deepseek/deepseek-v4-pro").strip()
# HTTP providers only. anthropic runs through Claude Code (llmproxy/claude_code.py),
# gemini through the google-genai SDK (its entry here is unused).
DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "perplexity": "https://api.perplexity.ai/v2",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "cerebras": "https://api.cerebras.ai/v1",
    "deepseek": "https://api.deepseek.com",
    "moonshot": "https://api.moonshot.ai/v1",
}


class ProviderConfig(BaseModel):
    """Various bits of config for the provider, including base URL and API key"""

    model_config = ConfigDict(frozen=True)

    name: str
    api_key: str | None
    base_url: str | None
    auth_header: str | None
    auth_prefix: str | None
    auth_query_param: str | None
    # The only models that may be requested; None for no limit.
    allowed_models: frozenset[str] | None = None

    @property
    def missing(self) -> str | None:
        """The environment variable still to be set before the provider can be used, or None."""
        if not self.base_url:
            return f"{self.name.upper()}_BASE_URL"
        if not self.api_key and self.name != LOCAL:
            return "GEMINI_API_KEY or GOOGLE_API_KEY" if self.name == "gemini" else f"{self.name.upper()}_API_KEY"
        if self.allowed_models is not None and not self.allowed_models:
            return f"{self.name.upper()}_MODELS"
        return None

    def allows(self, model: str) -> bool:
        return self.allowed_models is None or model in self.allowed_models


def parse_model(model: str) -> tuple[str, str]:
    cleaned = model.strip()
    if not cleaned:
        cleaned = DEFAULT_MODEL
    if ":" in cleaned:
        prefix, rest = cleaned.split(":", 1)
        prefix = prefix.lower()
        if prefix in PROVIDERS and rest:
            LOGGER.warning("Colon delimiter is deprecated, use '%s/%s' instead of '%s'", prefix, rest, cleaned)
            return prefix, rest
    if "/" in cleaned:
        prefix, rest = cleaned.split("/", 1)
        prefix = prefix.lower()
        if prefix in PROVIDERS and rest:
            return prefix, rest
        LOGGER.warning("Unrecognised provider prefix %r in model %r, falling back to %r", prefix, cleaned, DEFAULT_PROVIDER)
    return DEFAULT_PROVIDER, cleaned


@lru_cache(maxsize=len(PROVIDERS))
def get_provider_config(name: str) -> ProviderConfig:
    key = name.upper()
    if name == "gemini":
        api_key = getenv("GEMINI_API_KEY") or getenv("GOOGLE_API_KEY")
    else:
        api_key = getenv(f"{key}_API_KEY")
    base_url = getenv(f"{key}_BASE_URL") or DEFAULT_BASE_URLS.get(name)
    auth_header = getenv(f"{key}_AUTH_HEADER", "Authorization")
    auth_prefix = getenv(f"{key}_AUTH_PREFIX", "Bearer")
    auth_query_param = getenv(f"{key}_AUTH_QUERY")
    allowed_models = None
    if name == LOCAL:
        # Required, because requesting a model can make the server unload another to fit it.
        listed = (m.strip().removeprefix(f"{LOCAL}/") for m in getenv("LOCAL_MODELS", "").split(","))
        allowed_models = frozenset(m for m in listed if m)
    return ProviderConfig(
        name=name,
        api_key=api_key,
        base_url=base_url,
        auth_header=auth_header,
        auth_prefix=auth_prefix,
        auth_query_param=auth_query_param,
        allowed_models=allowed_models,
    )


def build_auth(config: ProviderConfig) -> tuple[dict[str, str], dict[str, str]]:
    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    if not config.api_key:
        return headers, params

    if config.auth_query_param:
        params[config.auth_query_param] = config.api_key
    elif config.auth_header:
        if config.auth_prefix:
            headers[config.auth_header] = f"{config.auth_prefix} {config.api_key}"
        else:
            headers[config.auth_header] = config.api_key

    return headers, params


def build_chat_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/chat/completions"):
        return trimmed
    return f"{trimmed}/chat/completions"


def build_embeddings_url(base_url: str) -> str:
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/embeddings"):
        return trimmed
    if trimmed.endswith("/chat/completions"):
        trimmed = trimmed[: -len("/chat/completions")]
    return f"{trimmed}/embeddings"


def build_systemone_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/systemone"
