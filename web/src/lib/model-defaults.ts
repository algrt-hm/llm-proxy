/**
 * What each model does when a request sets neither an effort nor a reasoning
 * switch, checked on 30 Dec 2026. Models not listed show as `default`.
 *
 * `effort` is the level that applies: `none` for a model that doesn't reason
 * unless asked (or at all), `on` for one that reasons but has no levels.
 * `reasons: false` marks a model that has an effort but no reasoning by default.
 *
 * To check an OpenAI model, send the Responses API a request without an effort:
 * the response says which it applied. OpenRouter lists its models' defaults at
 * /api/v1/models (`reasoning.default_effort` and `default_enabled`).
 */
interface ModelDefault {
  effort: string;
  reasons?: false;
}

/** Anthropic requests went to its API until this date, and through Claude Code, whose defaults differ, since. */
export const CLAUDE_CODE_SINCE = "2026-12-13";

/** Keyed by `provider/model`, without a date suffix; `anthropic-api` is Anthropic before CLAUDE_CODE_SINCE. */
export const MODEL_DEFAULTS: Record<string, ModelDefault> = {
  // Reported by the API, except the retired gpt-5-nano: OpenAI documented
  // medium for every reasoning model before gpt-5.1.
  "openai/gpt-6.2-sol": { effort: "medium" },
  "openai/gpt-6.2-astra": { effort: "medium" },
  "openai/gpt-6.1-terra": { effort: "medium" },
  "openai/gpt-5.6-sol": { effort: "medium" },
  "openai/gpt-5.5": { effort: "medium" },
  "openai/gpt-5.4": { effort: "none" },
  "openai/gpt-5.4-mini": { effort: "none" },
  "openai/gpt-5.2": { effort: "none" },
  "openai/gpt-5-nano": { effort: "medium" },
  "openai/gpt-4.1-mini": { effort: "none" },
  "openai/gpt-4o-mini": { effort: "none" },

  // code.claude.com/docs/en/model-config
  "anthropic/claude-opus-5-6": { effort: "medium" },
  "anthropic/claude-opus-5-5": { effort: "medium" },
  "anthropic/claude-opus-5": { effort: "high" },
  "anthropic/opus": { effort: "medium" },
  "anthropic/claude-sonnet-5-6": { effort: "medium" },
  "anthropic/claude-sonnet-5-5": { effort: "medium" },
  "anthropic/claude-sonnet-5": { effort: "high" },
  "anthropic/claude-sonnet-4-6": { effort: "high" },
  "anthropic/claude-haiku-5-5": { effort: "medium" },
  "anthropic/haiku": { effort: "medium" },
  "anthropic/claude-haiku-4-5": { effort: "on" },

  // platform.claude.com/docs: Effort, and Thinking configuration
  "anthropic-api/claude-opus-5-5": { effort: "medium" },
  "anthropic-api/claude-opus-5": { effort: "high" },
  "anthropic-api/claude-sonnet-5-5": { effort: "high" },
  "anthropic-api/claude-sonnet-4-6": { effort: "high", reasons: false },
  "anthropic-api/claude-haiku-4-5": { effort: "none" },

  // api-docs.deepseek.com/guides/thinking_mode
  "deepseek/deepseek-v4-pro": { effort: "high" },
  "deepseek/deepseek-v4-flash": { effort: "high" },
  "deepseek/deepseek-flash": { effort: "high" },

  // inference-docs.cerebras.ai/capabilities/reasoning
  "cerebras/inkling-2-small": { effort: "high" },
  "cerebras/qwen-3.8-27b": { effort: "high" },
  "cerebras/gpt-oss-120b": { effort: "medium" },
  "cerebras/gemma-4-31b": { effort: "none" },
  "cerebras/llama3.1-8b": { effort: "none" },

  // Moonshot's docs (see README)
  "moonshot/kimi-k3.1-pro": { effort: "max" },

  // ai.google.dev/gemini-api/docs/thinking
  "gemini/gemini-3-pro-preview": { effort: "high" },
  "gemini/gemini-3-flash-preview": { effort: "high" },

  // openrouter.ai/api/v1/models
  "openrouter/moonshotai/kimi-k2.6": { effort: "on" },
  "openrouter/moonshotai/kimi-k2.5": { effort: "on" },
  "openrouter/deepseek/deepseek-v4.1-flash": { effort: "high" },
  "openrouter/openai/gpt-4o-mini": { effort: "none" },
};
