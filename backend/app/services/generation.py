from collections.abc import Iterator

from openai import OpenAI

from app.config import settings
from app.prompts.system import SYSTEM_PROMPT


def _client() -> OpenAI:
    return OpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)


WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the public web for current facts, news, and citations.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Search query"}},
            "required": ["query"],
        },
    },
}


def build_messages(history: list[dict], augmented: str, summary: str = "") -> list[dict]:
    system = SYSTEM_PROMPT
    if summary:
        system += f"\n\nConversation summary:\n{summary}"
    msgs = [{"role": "system", "content": system}]
    for m in history[:-1] if history else []:
        if m["role"] in {"user", "assistant"} and m.get("content"):
            msgs.append({"role": m["role"], "content": m["content"]})
    msgs.append({"role": "user", "content": augmented})
    return msgs


def _create_stream(messages: list[dict], enable_tools: bool) -> Iterator:
    kwargs: dict = {
        "model": settings.openai_model,
        "messages": messages,
        "stream": True,
    }
    if enable_tools:
        kwargs["tools"] = [WEB_SEARCH_TOOL]
        kwargs["tool_choice"] = "auto"
    client = _client()
    try:
        return client.chat.completions.create(**kwargs, temperature=0.4)
    except Exception as exc:
        if "temperature" not in str(exc).lower():
            raise
        return client.chat.completions.create(**kwargs)


def _offline_answer(messages: list[dict]) -> str:
    last = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    return (
        "Luna is running without OPENAI_API_KEY. Grounded context:\n\n"
        f"{(last or '')[:1800]}\n\nSet OPENAI_API_KEY to enable GPT-5.6 streaming."
    )


def stream_completion(messages: list[dict], enable_tools: bool = False) -> Iterator[dict]:
    if not settings.openai_api_key:
        text = _offline_answer(messages)
        for i in range(0, len(text), 24):
            yield {"type": "token", "content": text[i : i + 24]}
        yield {"type": "end"}
        return
    stream = _create_stream(messages, enable_tools)
    tool_acc: dict[int, dict] = {}
    for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta and delta.content:
            yield {"type": "token", "content": delta.content}
        if delta and delta.tool_calls:
            for tc in delta.tool_calls:
                slot = tool_acc.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
        finish = chunk.choices[0].finish_reason
        if finish == "tool_calls":
            yield {"type": "tool_calls", "calls": list(tool_acc.values())}
            return
    yield {"type": "end"}


def complete_after_tools(messages: list[dict]) -> Iterator[dict]:
    yield from stream_completion(messages, enable_tools=False)
