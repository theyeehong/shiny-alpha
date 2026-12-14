"""Do not select historical securities using today's listing status or membership."""


def category_predicate(terms: tuple[str, ...], column="m.category") -> tuple[str, list[str]]:
    if not terms:
        return "TRUE", []
    return "(" + " OR ".join(f"contains(lower({column}), ?)" for _ in terms) + ")", [term.lower() for term in terms]
