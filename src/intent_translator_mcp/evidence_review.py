"""Offline review for completed Q and R deliveries. No model calls or edits.

Hypotheses are typed, host-supplied questions, not a parser of prose. Run a
batch per approved scope and delivery. Each admitted source is read once.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256

from .cohort_proof import Inventory
from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Selection:
    source: str
    flag: str | None = None
    exclude: str | None = None


@dataclass(frozen=True)
class Question:
    name: str
    left: Selection
    relation: str
    right: Selection | int


def review(artifact, *, expected, scope, admitted, inventory: Inventory, materials, questions):
    """Attach a separate proof sheet to a verified delivery fingerprint.

    expected is the final digest from the host's existing delivery record.
    Invalid or missing data never supports an assertion. Different scopes,
    deliveries and runs do not share mutable caches.
    """
    if admitted is not True or inventory.scope != digest(asdict(scope)):
        raise PermissionError("scope not admitted")
    if not isinstance(artifact, bytes) or not artifact or sha256(artifact).hexdigest() != expected:
        raise EvidenceGap("delivery changed")
    questions = tuple(questions)
    if not questions or any(not isinstance(q, Question) or not isinstance(q.name, str)
                            or not q.name.strip() for q in questions):
        raise EvidenceGap("expected named questions")
    if len({q.name for q in questions}) != len(questions):
        raise EvidenceGap("ambiguous question names")

    sources, cohorts, results = {}, {}, {}

    def select(spec):
        if not isinstance(spec, Selection) or not isinstance(spec.source, str) or any(
                v is not None and (not isinstance(v, str) or not v)
                for v in (spec.flag, spec.exclude)):
            raise EvidenceGap("invalid selection")
        if spec not in cohorts:
            key = spec.source
            if key not in sources:
                sources[key] = inventory.load(key, materials.get(key), scope=scope, admitted=True)
            table = sources[key]
            a = table.cohort(spec.flag)
            if spec.exclude is not None:
                a = a.minus(table.cohort(spec.exclude))
            cohorts[spec] = a
        return cohorts[spec]

    for q in questions:
        left = select(q.left)
        right = q.right if q.relation == "count" else select(q.right)
        results[q.name] = left.prove(q.relation, right)
    return dict(delivery=expected, scope=inventory.scope, inventory=digest(asdict(inventory)),
                questions=[asdict(q) for q in questions], proofs=results,
                checked_sources=sorted(sources), semantic_acceptance=None, authorizes=False)
