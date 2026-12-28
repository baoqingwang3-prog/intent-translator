"""Trusted host integration for an existing, approved JSON request.

The enclosing host owns task dependencies, deadlines and access control.
Neither the language model nor the calibration process chooses those inputs.
"""
from __future__ import annotations

from dataclasses import dataclass
import json

from .passive import EvidenceGap, dispatch, prepare
from .reliability import digest, select_sources


@dataclass(frozen=True)
class Requirement:
    """A task graph dependency, bound to the authorized version of its content."""
    key: str
    content_digest: str


def _unique(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise EvidenceGap("ambiguous duplicate member")
        obj[key] = val
    return obj


def reconcile(scope, raw, *, admitted, requirements=(), resolver=None, budget=0, offset=0):
    """Check only declared dependencies, lookup only missing values.

    The host uses offset to skip its fixed non-JSON preamble. Never parse
    natural language for keywords. A mismatch goes back to the host; a later
    value must not override contradictory material already in the request.
    """
    if admitted is not True:
        raise PermissionError("host admission required")
    if not requirements:
        return prepare(scope, raw, admitted=admitted)
    if not isinstance(raw, bytes) or type(offset) is not int or not 0 <= offset < len(raw):
        raise ValueError("invalid request framing")
    try:
        packet = json.loads(raw[offset:].decode("utf8"), object_pairs_hook=_unique)
        facts = packet.get("evidence", {}).get("facts", {})
        if not isinstance(facts, dict) or not isinstance(packet.get("original"), str):
            raise EvidenceGap("invalid packet")
    except (ValueError, AttributeError, RecursionError) as exc:
        raise EvidenceGap("invalid evidence frame") from exc
    needs = {}
    for dep in requirements:
        if (not isinstance(dep, Requirement) or not dep.key.strip()
                or dep.key in needs or not dep.content_digest):
            raise EvidenceGap("invalid or duplicate dependency")
        needs[dep.key] = dep.content_digest
    missing = []
    for key, expected in needs.items():
        values = [facts[key]] if key in facts else []
        if key == "history" and packet.get("prior") not in (None, ""):
            values.append(packet["prior"])
        if not values:
            missing.append(key)
        elif any(not isinstance(v, str) or digest(v) != expected for v in values):
            raise EvidenceGap("current packet conflicts with dependency")
    if not missing:
        return prepare(scope, raw, admitted=True)
    if resolver is None:
        raise EvidenceGap("missing source resolver")
    sources = tuple(resolver(tuple(missing)))
    valid, conflict, _ = select_sources(scope, [s for s in sources if s.key in missing])
    if conflict or any(key not in valid or digest(valid[key]) != needs[key] for key in missing):
        raise EvidenceGap("dependency cannot be recovered at this time")
    return prepare(scope, raw, admitted=True, missing=missing, sources=sources, budget=budget)


def run_native(native, raw, *, scope, rubric, family, monitor, admitted, active,
               requirements=(), resolver=None, budget=0, offset=0):
    """No model fallback. Only the existing native executor can run an action."""
    packet = reconcile(scope, raw, admitted=admitted, requirements=requirements,
                       resolver=resolver, budget=budget, offset=offset)
    return dispatch(native, packet, monitor, scope, rubric, family, active=active)
