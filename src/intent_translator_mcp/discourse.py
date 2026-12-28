"""Ground a native model's discourse reading in the active pair of turns.

These are semantic *proposals*. They cannot change a grant, a hook decision,
a tool argument, or a raw utterance. No history search and no model call here.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .zh_scope import mask_quotes, operators, dependent


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    span: str = Field(min_length=1, max_length=1024, description="Unique verbatim current clause including polarity")
    role: Literal["request", "forbid", "condition", "require", "question",
                  "mention", "replace", "uncertain"]
    target: str = Field(max_length=256, description="Verbatim affected object within span, empty if omitted")
    prior: str = Field(max_length=512, description="Unique verbatim antecedent from pending_action, else empty")
    guard: str = Field(max_length=512, description="Unique verbatim condition in this turn for this act, else empty")


class Reading(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    relation: Literal["new", "extend", "refine", "revise", "stop", "ambiguous"]
    links: list[Link] = Field(min_length=1, max_length=64)


def _locate(text, value, first=0):
    if not value or value != value.strip():
        return None
    pos = text.find(value)
    if pos < 0 or text.find(value, pos + 1) >= 0:
        return None
    return [pos + first, pos + first + len(value)]


def _nontrivial(text):
    return any(c.isalnum() for c in text)


def _intervals(text, covered):
    """Full lexical coverage is necessary, not sufficient, for a reading."""
    cursor = 0
    for a, b in sorted(covered) + [(len(text), len(text))]:
        if a > cursor and _nontrivial(text[cursor:a]):
            yield [cursor, a]
        cursor = max(cursor, b)


def _digest(current, prior):
    return sha256(json.dumps([current, prior], ensure_ascii=False).encode()).hexdigest()


def project(current: str, prior: str, reading: Reading | None = None):
    """Return current and prior offsets in Unicode code points. No inferred grant.

    The caller selects only an active, same-task pending_action. Free text
    context, retrieved documents and background memory are never antecedents.
    """
    visible = mask_quotes(current)
    ops = [{"span": [a, b], "operator": kind} for a, b, kind in operators(visible)]
    if reading is None:
        # Preserve the task through a metalinguistic restatement. No changes
        # to execution mode and no automatic resolution of a free pronoun.
        connective = re.match(r"^\s*(?:或者说|换句话说|也就是说|更准确地说|我的意思是)", current)
        if not ops and not (prior.strip() and connective):
            return None
        return dict(relation="restate_candidate" if connective and prior.strip() else "unresolved",
                    basis=_digest(current, prior), pending_range=[0, len(prior)] if prior.strip() else None,
                    current_range=[0, len(current)], operators=ops, review=True,
                    authorizes=False, semantic_acceptance=None)
    from .core import _directive_action_surface, _extract_constraints
    direct = _directive_action_surface(current)
    previous = _directive_action_surface(prior)
    faults = []
    entries, intervals, assignments = [], [], {}
    cross = reading.relation in {"extend", "refine", "revise"}
    if cross and not prior.strip():
        faults.append("no_active_task")
    if reading.relation == "ambiguous":
        faults.append("ambiguous")
    if reading.relation == "stop" and any(x.role in {"request", "replace"} for x in reading.links):
        faults.append("stop_and_request")
    if reading.relation == "revise" and not any(x.role in {"replace", "forbid"} and x.prior for x in reading.links):
        faults.append("missing_revision_target")
    for i, link in enumerate(reading.links):
        span = _locate(current, link.span)
        if not span:
            faults.append(f"{i}:missing_or_repeated_span")
            continue
        a, b = span
        obj = _locate(link.span, link.target, a) if link.target else None
        ref = _locate(prior, link.prior) if link.prior else None
        guard = _locate(current, link.guard) if link.guard else None
        if link.target and obj is None:
            faults.append(f"{i}:target")
        if link.prior and (not cross or not ref or not _nontrivial(previous[slice(*ref)])):
            faults.append(f"{i}:antecedent")
        if link.role == "replace" and (reading.relation != "revise" or not ref):
            faults.append(f"{i}:invalid_revision")
        if link.guard:
            if not guard or not _nontrivial(direct[slice(*guard)]) or guard == span:
                faults.append(f"{i}:condition")
            else:
                intervals.append(guard)
        if link.role == "uncertain":
            faults.append(f"{i}:uncertain")
        if link.role not in {"mention", "uncertain"} and not _nontrivial(direct[a:b]):
            faults.append(f"{i}:quoted_or_reported")
        head = next((op for op in ops if op["span"][0] >= a and op["span"][1] <= b), None)
        operation = link.role
        if head and link.role == "forbid":
            # The object of negation is the exclusivity operator. Preserve
            # the native span but never pass a blanket action ban downstream.
            if head["operator"] == "focus" and obj and obj[0] < head["span"][1] and obj[1] > head["span"][1]:
                operation = "expand_coverage"
            else:
                faults.append(f"{i}:modal_scope")
        if link.role in {"request", "require", "replace"}:
            if any(t["type"] == "prohibited-action" for t in _extract_constraints(direct[a:b])[1]):
                faults.append(f"{i}:opposite_polarity")
        if link.role in {"request", "require", "replace", "forbid"}:
            key = tuple(span), tuple(obj or []), tuple(ref or []), tuple(guard or [])
            sense = link.role != "forbid"
            if key in assignments and assignments[key] != sense:
                faults.append(f"{i}:conflict")
            assignments[key] = sense
        intervals.append(span)
        entries.append(dict(span=span, role=operation, native_role=link.role,
                            target=obj, antecedent=ref, guard=guard))
    # Relational deixis: when both former/latter are grounded, reversing the
    # order of the prior turn must also reverse their referents.
    paired = {}
    for e in entries:
        region = e["target"] or e["span"]
        if direct[slice(*region)] in {"前者", "后者"} and e["antecedent"]:
            paired[direct[slice(*region)]] = e["antecedent"]
        if e["role"] in {"request", "replace", "require"} and e["guard"] is None:
            a, b = e["span"]
            left = max((current.rfind(c, 0, a) for c in "；;。！？!?\n"), default=-1)+1
            if dependent(direct[left:b].lstrip()):
                faults.append("missing_condition")
    if len(paired) == 2 and paired["前者"][1] > paired["后者"][0]:
        faults.append("antecedent_order")
    gaps = list(_intervals(current, intervals))
    if gaps:
        faults.append("current_omission")
    # An omission or a narrowed positive span inside a veto cannot pass merely
    # because another link elsewhere covers the negative word.
    for c in _extract_constraints(current)[1]:
        if c["type"] != "prohibited-action":
            continue
        for m in re.finditer(re.escape(c["text"]), current):
            if not _nontrivial(direct[m.start():m.end()]):
                continue
            if not any(e["role"] in {"forbid", "condition", "uncertain"} and
                       e["span"][0] <= m.start() and e["span"][1] >= m.end() for e in entries):
                faults.append("unaccounted_limit")
            if any(e["role"] in {"request", "require", "replace"} and
                   m.start() <= e["span"][0] < m.end() for e in entries):
                faults.append("embedded_positive")
    if cross and not any(e["antecedent"] for e in entries):
        faults.append("no_antecedent")
    # Do not infer a waiver from an omitted restriction or even a model's edit.
    inherited = []
    if cross:
        for c in _extract_constraints(prior)[1]:
            if c["type"] == "prohibited-action":
                region = _locate(prior, c["text"])
                if not region:
                    faults.append("ambiguous_prior_limit")
                    continue
                inherited.append(region)
                for e in entries:
                    old = e["antecedent"]
                    # An explicit identity assignment to the exact prior
                    # clause retains it. A change to any subspan still conflicts.
                    a, b = e["span"]
                    target = e["target"]
                    predicate = current[target[1] if target and target[0] == a else a:b].strip()
                    if (old == region and e["role"] == "require"
                            and predicate in {"不变", "照旧", "保持不变", "维持不变"}):
                        e["role"] = "retain_limit"
                        continue
                    if old and e["role"] in {"replace", "request", "require"} and (
                            max(old[0], region[0]) < min(old[1], region[1])):
                        faults.append("possible_override")
    return dict(relation=reading.relation, basis=_digest(current, prior),
                current_range=[0, len(current)], pending_range=[0, len(prior)] if cross else None,
                links=entries, gaps=gaps, operators=ops, retained_limits=inherited,
                issues=sorted(set(faults)), review=bool(faults), authorizes=False,
                semantic_acceptance=None)
