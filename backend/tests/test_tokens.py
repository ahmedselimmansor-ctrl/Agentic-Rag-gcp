from app.core.tokens import count_tokens, truncate_to_tokens


def test_count_and_truncate():
    text = "hello world " * 50
    assert count_tokens(text) > 10
    short = truncate_to_tokens(text, 8)
    assert count_tokens(short) <= 8
