"""LLM access: one OpenAI-compatible client for both Groq (cloud) and Ollama (offline)."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openai
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

# Groq retired llama-3.3-70b-versatile for free/developer accounts on 2026-08-16;
# gpt-oss-120b is the replacement Groq recommends and it supports tool calling.
DEFAULT_MODELS = {"groq": "openai/gpt-oss-120b", "ollama": "qwen2.5:7b"}
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
# Groq counts its limits per model (free tier: 8,000 tokens a minute, 100 requests a day), so a
# second model keeps the chat going when the first one is used up.
GROQ_FALLBACK_MODEL = "openai/gpt-oss-20b"
MAX_RETRY_WAIT = 20.0


class LLMError(Exception):
    """An LLM failure whose message is safe and useful to show to the user."""


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    base_url: str
    api_key: str

    @property
    def ready(self) -> bool:
        return bool(self.api_key)


def load_config() -> LLMConfig:
    """Read settings fresh each time, so editing .env takes effect without a restart."""
    load_dotenv(ENV_PATH, override=True)
    provider = (os.getenv("LLM_PROVIDER") or "groq").strip().lower()
    if provider not in DEFAULT_MODELS:
        raise LLMError(f"LLM_PROVIDER in .env must be 'groq' or 'ollama', not '{provider}'.")
    model = (os.getenv("MODEL") or "").strip() or DEFAULT_MODELS[provider]
    if provider == "ollama":
        base_url = os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434/v1"
        return LLMConfig(provider, model, base_url, "ollama")  # Ollama ignores the key
    return LLMConfig(provider, model, GROQ_BASE_URL, (os.getenv("GROQ_API_KEY") or "").strip())


def _client(config: LLMConfig) -> openai.OpenAI:
    if not config.ready:
        raise LLMError(
            "No Groq API key found. Get a free one at https://console.groq.com/keys and put it "
            "in the `.env` file as `GROQ_API_KEY=...`, then send your message again."
        )
    # A local 7B model on CPU can take minutes; the cloud should answer within one.
    timeout = 300.0 if config.provider == "ollama" else 60.0
    return openai.OpenAI(
        base_url=config.base_url, api_key=config.api_key, timeout=timeout, max_retries=0
    )


def _retry_after(error: openai.RateLimitError) -> float:
    try:
        return float(error.response.headers.get("retry-after", "3"))
    except ValueError:
        return 3.0


def _retry_wait(error: Exception) -> float | None:
    """Seconds to wait before the single retry, or None if retrying is pointless."""
    if isinstance(error, openai.RateLimitError):
        wait = _retry_after(error)
        return wait + 0.5 if wait <= MAX_RETRY_WAIT else None
    if isinstance(error, (openai.APIConnectionError, openai.InternalServerError)):
        return 2.0
    # Groq rejects a malformed tool call from the model with a 400; a second sample usually works.
    if isinstance(error, openai.BadRequestError) and "tool" in str(error).lower():
        return 0.5
    return None


def _friendly(error: Exception, config: LLMConfig) -> LLMError:
    if isinstance(error, openai.RateLimitError):
        minutes = math.ceil(_retry_after(error) / 60)
        return LLMError(
            "The AI service's free limit is used up for now. "
            f"Please try again in about {minutes} minute{'s' if minutes > 1 else ''}."
        )
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return LLMError("The AI service rejected the API key. Check `GROQ_API_KEY` in `.env`.")
    if isinstance(error, openai.NotFoundError):
        hint = f" Run `ollama pull {config.model}` first." if config.provider == "ollama" else ""
        return LLMError(f"The model `{config.model}` isn't available. Check `MODEL` in `.env`.{hint}")
    if isinstance(error, openai.APITimeoutError):
        return LLMError("The AI service took too long to answer. Please try again.")
    if isinstance(error, openai.APIConnectionError):
        if config.provider == "ollama":
            return LLMError("Can't reach Ollama. Start the Ollama app and try again.")
        return LLMError("Can't reach Groq. Check your internet connection and try again.")
    if isinstance(error, openai.APIStatusError) and error.status_code == 413:
        return LLMError("That was too much text for the AI service in one go. Try a shorter message.")
    return LLMError(f"The AI service returned an error: {str(error)[:200]}")


def chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    json_mode: bool = False,
    retry: bool = True,
) -> Any:
    """Send a chat request and return the assistant message.

    A rate limit first switches to the fallback model; any other passing problem, or a limit on
    both models, is retried once after a pause. Then it raises LLMError.
    """
    config = load_config()
    client = _client(config)
    kwargs: dict[str, Any] = {"messages": messages, "temperature": 0.2}
    if tools:
        kwargs["tools"] = tools
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    def send(model: str) -> Any:
        # Low effort is faster and saves free-tier tokens.
        effort = {"reasoning_effort": "low"} if "gpt-oss" in model else {}
        return client.chat.completions.create(model=model, **kwargs, **effort).choices[0].message

    def send_or_switch() -> Any:
        try:
            return send(config.model)
        except openai.RateLimitError:
            if config.provider != "groq" or config.model == GROQ_FALLBACK_MODEL:
                raise
            return send(GROQ_FALLBACK_MODEL)

    try:
        return send_or_switch()
    except openai.OpenAIError as error:
        wait = _retry_wait(error)
        if not retry or wait is None:
            raise _friendly(error, config) from error
    time.sleep(wait)
    try:
        return send_or_switch()
    except openai.OpenAIError as error:
        raise _friendly(error, config) from error
