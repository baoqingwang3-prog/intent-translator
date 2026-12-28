"""Optional trusted-host boundary, outside the model's tool namespace.

Use a new ReviewedTurn for each invocation. Authentication of the evaluator,
evidence collection and durable storage of the signed-off checklist belong to
the host. Hashes detect mismatches; they cannot authenticate a local writer.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, replace

from .reliability import EVENTS, EvidenceSession, digest

_active = ContextVar("intent_reviewed_turn", default=None)


@dataclass(frozen=True)
class Rubric:
    """A versioned measurement definition with local criterion IDs only."""

    version: str
    criteria: tuple[tuple[str, tuple[str, ...]], ...]

    def __post_init__(self):
        names = [event for event, _ in self.criteria]
        if (not self.version.strip() or len(set(names)) != len(names)
                or "understanding" not in names or not set(names).issubset(EVENTS)):
            raise ValueError("invalid rubric")
        for _, keys in self.criteria:
            if not keys or len(set(keys)) != len(keys) or not all(k.strip() for k in keys):
                raise ValueError("invalid criteria")

    def labels(self, observations):
        # A missing observation never earns success. Unknowns stay unlabelled.
        expected = {item for _, keys in self.criteria for item in keys}
        if (set(observations) != expected or
                any(x is not None and type(x) is not bool for x in observations.values())):
            raise ValueError("review does not match rubric")
        result = {}
        for event, keys in self.criteria:
            values = [observations[k] for k in keys]
            if False in values:
                result[event] = False
            elif None not in values:
                result[event] = True
        return result


class ReviewedTurn:
    """A scoped prediction and an independently observed outcome.

    Family is assigned by the host before seeing the output. Bind the
    measurement schema and family to prevent incomparable labels pooling.
    """

    def __init__(self, ledger, scope, rubric, family, request, sources=(), panels=(), *, capabilities=()):
        if not family.strip():
            raise ValueError("need task family")
        self.rubric = rubric
        self.request = request.model_copy(deep=True)
        group = digest([scope.version, rubric.version, rubric.criteria, family])
        self.session = EvidenceSession(ledger, replace(scope, version=group), sources, panels,
                                       capabilities=capabilities)
        self.key = self.artifact = self.binding = None

    def compile(self, compiler, request):
        if self.key is not None or self.request != request:
            raise ValueError("turn already consumed or request changed")
        # Never mutate a cached MCP compiler shared between requests.
        local = copy(compiler)
        local.evidence_session = self.session
        result = local.compile(request)
        self.key = result["confidence_calibration"]["id"]
        return result

    def deliver(self, text):
        if self.key is None or self.artifact is not None:
            raise ValueError("need one unsealed prediction")
        self.artifact = self.session.ledger.seal(self.key, text)
        self.binding = digest([self.key, self.artifact, self.rubric.version, self.rubric.criteria])
        return self.binding

    def review(self, binding, observations, *, source_id, confirmed):
        if not binding or binding != self.binding or confirmed is not True:
            raise ValueError("a separate, bound review is required")
        labels = self.rubric.labels(observations)
        cohort = self.session.scope.cohort
        proof = digest([self.key, self.artifact, labels, cohort, source_id])
        receipt = dict(digest=proof, confirmed=confirmed, source_id=source_id)
        self.session.ledger.review(self.key, self.artifact, labels, receipt, cohort=cohort)
        return labels


@contextmanager
def measured(turn):
    """Opt in for one in-process host request. No review capability over MCP."""
    if _active.get() is not None:
        raise ValueError("nested review context")
    token = _active.set(turn)
    try:
        yield turn
    finally:
        _active.reset(token)


def compile_for_host(compiler, request):
    turn = _active.get()
    if turn is None:
        return compiler.compile(request)
    return turn.compile(compiler, request)
