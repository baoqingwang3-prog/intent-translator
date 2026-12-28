"""Question-independent cross checks for categorical counts in prose.

Declare source axes in the host manifest. Reconstruct margins and intersections
from disjoint cells, and show when a pair of counts addresses the SAME event
in DIFFERENT populations. Never infer the author's intended axis from prose.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from itertools import combinations

from .checked_delivery import _load
from .claim_check import _MARK, _values
from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Population:
    label: str
    path: tuple[str | int, ...]


@dataclass(frozen=True)
class Layout:
    project: str
    thread: str
    at: int
    sha256: str
    rows: tuple[Population, ...]
    total: str
    counts: str
    # Each disjoint cell maps to a tuple of all true events in that cell.
    cells: tuple[tuple[str, tuple[str, ...]], ...]


def _read(doc, path):
    for k in path:
        if type(k) is int and type(doc) is list and 0 <= k < len(doc):
            doc = doc[k]
        elif isinstance(k, str) and type(doc) is dict and k in doc:
            doc = doc[k]
        else:
            raise EvidenceGap("unavailable observation")
    if not isinstance(doc, dict):
        raise EvidenceGap("expected population record")
    return doc


def crosscheck(raw, artifact, *, expected, layout, scope, admitted):
    if admitted is not True or layout.project != scope.project or layout.thread != scope.thread:
        raise PermissionError("wrong context")
    if (type(layout.at) is not int or not 0 < layout.at <= scope.as_of
            or not isinstance(raw, bytes) or sha256(raw).hexdigest() != layout.sha256
            or not isinstance(artifact, bytes) or not artifact or sha256(artifact).hexdigest() != expected):
        raise EvidenceGap("changed source, time or delivery")
    rows, bins = layout.rows, layout.cells
    if (not rows or not bins or len(set(r.label for r in rows)) != len(rows)
            or len(set(r.path for r in rows)) != len(rows) or len(dict(bins)) != len(bins)
            or any(not isinstance(r.label, str) or not r.label.strip() for r in rows)
            or any(not name or len(set(tags)) != len(tags) for name, tags in bins)):
        raise EvidenceGap("ambiguous coordinates")
    tags = sorted({tag for _, values in bins for tag in values})
    if not tags or not all(isinstance(x, str) and x.strip() for x in tags):
        raise EvidenceGap("missing axis")
    projections = [(t,) for t in tags] + list(combinations(tags, 2))
    doc = _load(raw)
    matrix = []
    for pop in rows:
        record = _read(doc, pop.path)
        n, observed = record.get(layout.total), record.get(layout.counts)
        if (type(n) is not int or n < 1 or not isinstance(observed, dict)
                or not observed.keys() <= dict(bins).keys()
                or not all(type(x) is int and x >= 0 for x in observed.values())
                or sum(observed.values()) != n):
            raise EvidenceGap("not an exhaustive frequency table")
        # A cell can be absent only when all N observations are accounted for.
        counts = [sum(observed.get(key, 0) for key, labels in bins if set(ev) <= set(labels))
                  for ev in projections]
        matrix.append(dict(population=pop.label, total=n, counts=counts))
    links = []
    for no, line in enumerate(artifact.decode("utf8").splitlines(), 1):
        values = {n for n, unit in _values(_MARK.sub("", line)) if not unit}
        if len(values) < 2:
            continue
        for j, ev in enumerate(projections):
            hits = [[r["population"], r["counts"][j]] for r in matrix if r["counts"][j] in values]
            if len({v for _, v in hits}) >= 2:
                links.append(dict(line=no, event=ev, matches=hits, action="check_group_vs_event"))
    return dict(source=layout.sha256, layout=digest(asdict(layout)), scope=digest(asdict(scope)),
                delivery=expected, columns=projections, rows=matrix, inspect=links,
                semantic_acceptance=None, authorizes=False)
