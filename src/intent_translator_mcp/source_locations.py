"""Local review pointers for material not explicitly cited. Never grade from these."""

import re

# A numeric match cannot strip a sign, decimal, thousands separator, exponent,
# or percent suffix. Entity IDs are kept as one token to prevent partial hits.
_TOKEN = re.compile(
    r"[A-Za-z][A-Za-z0-9_]*(?:[.-][A-Za-z0-9_]+)*"
    r"|(?<![0-9.,+\-−])[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)"
    r"(?:\.\d+)?(?:[eE][-+]?\d+)?[%％]?(?!\d|\.\d|,\d|[%％])"
)
_PHRASE = re.compile(r"(?=([\u3400-\u9fff]{6}))")


def _items(text):
    for m in _TOKEN.finditer(text):
        if len(m[0]) >= 3:
            yield m[0], m.start(), m.end()
    for m in _PHRASE.finditer(text):
        yield m[1], m.start(1), m.end(1)


def locate(answer, facts, missing, *, per_source=3):
    """Select unique source positions with non-overlapping context per source.

    Scan all sources, not just omitted ones. Keep at most one candidate per
    token and bounded output. A pointer says nothing about truth or attribution.
    """
    found = {k: [] for k in missing}
    if not found:
        return found
    wanted = {term for term, _, _ in _items(answer)}
    index = {}
    for key, source in facts.items():
        for term, a, b in _items(source):
            if term in wanted:
                index[term] = None if term in index else (key, a, b)
    for term, lo, hi in _items(answer):
        loc = index.get(term)
        if not loc:
            continue
        key, a, b = loc
        if key not in found or len(found[key]) >= per_source:
            continue
        if any(a < y and x < b for _, _, x, y in found[key]):
            continue
        found[key].append([lo, hi, a, b])
    return found
