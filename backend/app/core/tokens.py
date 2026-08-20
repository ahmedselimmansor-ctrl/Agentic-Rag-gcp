import tiktoken

_enc = None


def encoder():
    global _enc
    if _enc is None:
        try:
            _enc = tiktoken.get_encoding("o200k_base")
        except Exception:
            _enc = tiktoken.get_encoding("cl100k_base")
    return _enc


def count_tokens(text: str) -> int:
    if not text:
        return 0
    return len(encoder().encode(text))


def truncate_to_tokens(text: str, limit: int) -> str:
    tokens = encoder().encode(text)
    if len(tokens) <= limit:
        return text
    return encoder().decode(tokens[:limit])
