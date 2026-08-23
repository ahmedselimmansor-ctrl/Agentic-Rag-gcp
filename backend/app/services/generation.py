"""LLM generation.

Streaming yields typed events so the agent layer never has to know about the
OpenAI SDK's chunk shape:

    {"type": "token",      "content": str}
    {"type": "tool_calls", "calls": [...]}
    {"type": "usage",      "tokens_in": int, "tokens_out": int}
    {"type": "end"}

Offline behaviour is explicit. With no `OPENAI_API_KEY` the app still answers,
but the answer is clearly labelled as retrieval-only rather than pretending a
model produced it.
"""

from collections.abc import Iterator

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)

from app.config import settings
from app.core.logging import get_logger
from app.core.tokens import count_tokens
from app.prompts.system import SYSTEM_PROMPT

log = get_logger(__name__)

_client: OpenAI | None = None


class GenerationError(RuntimeError):
    """A generation failure with a message that is safe to show a user."""


def _client_instance() -> OpenAI:
    # Reused so the underlying httpx connection pool survives between requests;
    # constructing a client per call added a TLS handshake to every turn.
    global _client
    if _client is None:
        _client = OpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            timeout=settings.openai_timeout_seconds,
            max_retries=settings.openai_max_retries,
        )
    return _client


def reset_client() -> None:
    global _client
    _client = None


WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the public web for current facts, news, and citations.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Search query"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


def build_messages(history: list[dict], augmented: str, summary: str = "") -> list[dict]:
    """Assemble the request.

    `history` must already exclude the current turn — the caller owns that, and
    `augmented` is the current turn wrapped in retrieved context.
    """
    system = SYSTEM_PROMPT
    if summary:
        system += f"\n\nConversation summary so far:\n{summary}"

    messages: list[dict] = [{"role": "system", "content": system}]
    for turn in history:
        if turn.get("role") in {"user", "assistant"} and turn.get("content"):
            messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": augmented})
    return messages


def _describe(exc: Exception) -> str:
    """Map SDK exceptions to messages that help without leaking internals."""
    if isinstance(exc, AuthenticationError):
        return "the generation API rejected the configured credentials"
    if isinstance(exc, RateLimitError):
        return "the generation API is rate limiting; please retry shortly"
    if isinstance(exc, APITimeoutError):
        return "the generation API timed out"
    if isinstance(exc, APIConnectionError):
        return "could not reach the generation API"
    if isinstance(exc, BadRequestError):
        return f"the generation request was rejected: {exc}"
    if isinstance(exc, APIStatusError):
        return f"the generation API returned HTTP {exc.status_code}"
    return "generation failed"


def _offline_answer(messages: list[dict]) -> str:
    last = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    return (
        "**Offline mode** — `OPENAI_API_KEY` is not configured, so no model was "
        "called. Below is the retrieved context that *would* have been sent. "
        "Treat it as search output, not as an answer.\n\n---\n\n"
        f"{(last or '')[:4000]}"
    )


def stream_completion(messages: list[dict], enable_tools: bool = False) -> Iterator[dict]:
    if not settings.generation_configured:
        text = _offline_answer(messages)
        for i in range(0, len(text), 32):
            yield {"type": "token", "content": text[i : i + 32]}
        yield {
            "type": "usage",
            "tokens_in": sum(count_tokens(str(m.get("content") or "")) for m in messages),
            "tokens_out": count_tokens(text),
        }
        yield {"type": "end"}
        return

    kwargs: dict = {
        "model": settings.openai_model,
        "messages": messages,
        "stream": True,
        # Without this the usage block never arrives on a streamed response and
        # token accounting silently stays zero.
        "stream_options": {"include_usage": True},
        "max_completion_tokens": settings.max_output_tokens,
    }
    if enable_tools:
        kwargs["tools"] = [WEB_SEARCH_TOOL]
        kwargs["tool_choice"] = "auto"

    try:
        stream = _create(kwargs)
    except Exception as exc:
        log.error("generation request failed", extra={"error": str(exc)[:500]})
        raise GenerationError(_describe(exc)) from exc

    tool_calls: dict[int, dict] = {}
    tokens_in = tokens_out = 0
    emitted_tools = False

    try:
        for chunk in stream:
            if usage := getattr(chunk, "usage", None):
                tokens_in = getattr(usage, "prompt_tokens", 0) or 0
                tokens_out = getattr(usage, "completion_tokens", 0) or 0
            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta
            if delta and delta.content:
                yield {"type": "token", "content": delta.content}
            if delta and delta.tool_calls:
                for call in delta.tool_calls:
                    slot = tool_calls.setdefault(call.index, {"id": "", "name": "", "arguments": ""})
                    if call.id:
                        slot["id"] = call.id
                    if call.function and call.function.name:
                        slot["name"] = call.function.name
                    if call.function and call.function.arguments:
                        slot["arguments"] += call.function.arguments

            if choice.finish_reason == "tool_calls" and tool_calls and not emitted_tools:
                emitted_tools = True
                yield {"type": "tool_calls", "calls": list(tool_calls.values())}
                # Do not return: the usage chunk arrives after finish_reason.
    except Exception as exc:
        log.error("generation stream failed", extra={"error": str(exc)[:500]})
        raise GenerationError(_describe(exc)) from exc

    if tokens_in or tokens_out:
        yield {"type": "usage", "tokens_in": tokens_in, "tokens_out": tokens_out}
    yield {"type": "end"}


def _create(kwargs: dict):
    """Create the stream, retrying once without `temperature` if unsupported.

    Some reasoning-tier models reject an explicit temperature; the retry keeps
    one config working across tiers.
    """
    client = _client_instance()
    try:
        return client.chat.completions.create(**kwargs, temperature=settings.generation_temperature)
    except BadRequestError as exc:
        if "temperature" not in str(exc).lower():
            raise
        log.info("model rejected temperature; retrying with the default")
        return client.chat.completions.create(**kwargs)


def complete_after_tools(messages: list[dict]) -> Iterator[dict]:
    """Second pass once tool results are appended. Tools are off to stop loops."""
    yield from stream_completion(messages, enable_tools=False)


def complete_text(prompt: str, max_tokens: int = 400) -> str:
    """Small non-streaming helper for query rewriting and summarisation.

    Returns "" when generation is unavailable so callers can degrade instead of
    failing the whole turn.
    """
    if not settings.generation_configured:
        return ""
    try:
        response = _client_instance().chat.completions.create(
            model=settings.openai_model,
            messages=[{"role": "user", "content": prompt}],
            max_completion_tokens=max_tokens,
        )
    except Exception as exc:
        log.warning("auxiliary completion failed", extra={"error": str(exc)[:300]})
        return ""
    return (response.choices[0].message.content or "").strip()
