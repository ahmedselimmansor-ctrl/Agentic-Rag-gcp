import math


def as_pgvector(values: list[float]) -> str:
    """Render a Python float list as a pgvector literal.

    NaN and infinity are rejected rather than passed through: pgvector accepts
    them into a column but every distance against such a row is NaN, which
    quietly corrupts ranking for the whole query.
    """
    if not values:
        raise ValueError("cannot build a pgvector literal from an empty vector")
    parts = []
    for value in values:
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            raise ValueError("vector contains NaN or infinity")
        parts.append(f"{number:.8f}")
    return "[" + ",".join(parts) + "]"
