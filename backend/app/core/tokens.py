"""Tokeniser access.

`tiktoken` fetches its BPE ranks on first use. In an air-gapped container or a
network-restricted CI runner that raises, which previously took down every
request that counted tokens.

So this module works in *units* rather than assuming real token ids:

* with tiktoken, one unit is one BPE token (`UNITS_PER_TOKEN == 1`);
* without it, one unit is one character and `units_per_token()` returns 4, the
  usual English prose ratio.

Callers size budgets with `units_for_tokens()` and always get text back from
`decode_units()`, so chunking stays correct either way — only the precision of
the accounting changes.
"""

import threading

from app.core.logging import get_logger

log = get_logger(__name__)

_ENCODER = None
_FALLBACK = False
_LOCK = threading.Lock()

_FALLBACK_CHARS_PER_TOKEN = 4


def _load_encoder():
    global _ENCODER, _FALLBACK
    if _ENCODER is not None or _FALLBACK:
        return _ENCODER
    with _LOCK:
        if _ENCODER is not None or _FALLBACK:
            return _ENCODER
        try:
            import tiktoken

            try:
                _ENCODER = tiktoken.get_encoding("o200k_base")
            except Exception:
                _ENCODER = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _FALLBACK = True
            log.warning(
                "tiktoken unavailable; token counts are approximate. "
                "Bake the BPE cache into the image to get exact counts.",
                exc_info=True,
            )
    return _ENCODER


def has_exact_tokenizer() -> bool:
    return _load_encoder() is not None


def units_per_token() -> int:
    return 1 if has_exact_tokenizer() else _FALLBACK_CHARS_PER_TOKEN


def units_for_tokens(tokens: int) -> int:
    return max(1, tokens * units_per_token())


def encode_units(text: str) -> list[int]:
    encoder = _load_encoder()
    if encoder is None:
        return [ord(c) for c in (text or "")]
    return encoder.encode(text or "", disallowed_special=())


def decode_units(units: list[int]) -> str:
    encoder = _load_encoder()
    if encoder is None:
        return "".join(chr(u) for u in units)
    return encoder.decode(units)


def count_tokens(text: str) -> int:
    if not text:
        return 0
    encoder = _load_encoder()
    if encoder is None:
        return max(1, len(text) // _FALLBACK_CHARS_PER_TOKEN)
    return len(encoder.encode(text, disallowed_special=()))


def truncate_to_tokens(text: str, limit: int) -> str:
    if not text or limit <= 0:
        return ""
    units = encode_units(text)
    budget = units_for_tokens(limit)
    if len(units) <= budget:
        return text
    return decode_units(units[:budget])
