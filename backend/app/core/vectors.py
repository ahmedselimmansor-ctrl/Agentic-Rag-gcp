def as_pgvector(values: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.8f}" for x in values) + "]"
