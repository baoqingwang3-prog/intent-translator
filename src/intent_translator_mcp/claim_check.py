"""Independent proof checks over frozen material, with no second model call.

A pointer is only a location. A free-form sentence never becomes a verified
implication via shared vocabulary, a number, or the presence of a citation.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
import re
import unicodedata

from .checked_delivery import _load
from .panels import number, fmt
from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Passage:
    key: str
    start: int
    end: int
    text: str
    kind: str
    source_hash: str

    def check(self, source):
        if (digest(source) != self.source_hash or not 0 <= self.start < self.end <= len(source)
                or source[self.start:self.end] != self.text):
            raise EvidenceGap("passage not in approved source")


def partition(key, text, kind="material"):
    """Split on paragraph boundaries only. Preserve table headers and code."""
    if kind not in {"material", "context", "table", "method"}:
        raise EvidenceGap("unknown evidence role")
    stamp = digest(text)
    positions = [0]
    if kind != "table":
        positions.extend(m.end() for m in re.finditer(r"\r?\n[ \t]*\r?\n+", text)
                         if m.end() < len(text))
    positions.append(len(text))
    return tuple(Passage(key, i, j, text[i:j], kind, stamp)
                 for i, j in zip(positions, positions[1:]))


def compare(panel_text, *, project, source, pool, metric, relation):
    """Verify one typed control→intervention claim, never infer causality."""
    from .inline_evidence import InlineComparison, check_inline
    if isinstance(panel_text, bytes):
        panel_text = panel_text.decode("utf-8")
    if not isinstance(panel_text, str):
        raise EvidenceGap("expected UTF-8 panel data")
    data = InlineComparison.model_validate(_load(panel_text))
    check_inline(data)
    if (data.source != source or data.project != project or pool not in data.pools
            or metric not in data.metrics or data.parallel_groups
            or relation not in ("+", "-", "=")):
        raise EvidenceGap("not a paired claim at this coordinate")
    pair = data.pools[pool]
    column = data.metrics.index(metric)
    left, right = [number(data.rows[k].split("/")[column]) for k in (pair.control, pair.intervention)]
    with localcontext() as ctx:
        ctx.prec = 60
        delta = right-left
        observed = "+" if delta > 0 else "-" if delta < 0 else "="
        return dict(project=project, source=source, pool=pool, metric=metric,
                    reference=pair.control, candidate=pair.intervention, before=fmt(left),
                    after=fmt(right), delta=fmt(delta), asserted=relation, observed=observed,
                    status="supported" if observed == relation else "contradicted",
                    proof=digest(panel_text), scope="paired_numeric_relation_only")


_DIGIT = re.compile(r"(?<![a-zA-Z0-9_])([+\-−]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%|个百分点)?(?![\da-zA-Z_])")
_MARK = re.compile(r"【([0-9]{1,5}(?:,[0-9]{1,5})*)】")


def _values(text):
    for m in _DIGIT.finditer(unicodedata.normalize("NFKC", text)):
        sign, integral, tail, unit = m.groups()
        if len(integral) > 60 or (tail and len(tail) > 60):
            continue
        value = Decimal(sign.replace("−", "-")+integral.replace(",", "")+(tail or ""))
        yield value, unit or ""


def audit(answer, passages, facts, tables, *, required=()):
    """Citations attach to one line, never to neighboring claims.

    Value checks identify gaps, not falsehoods. Only an exact passage counts
    as an extract. Different passages containing the same value are not votes.
    """
    rows, issues, quotes, cited, used = [], [], [], set(), set()
    for p in passages:
        p.check((tables if p.kind == "table" else facts)[p.key])
    occurrences = {}
    for p in passages:
        if p.kind in ("material", "table"):
            for value in _values(p.text):
                occurrences[value] = occurrences.get(value, 0) + 1
    for no, line in enumerate(answer.splitlines(), 1):
        if not line.strip():
            continue
        refs = [int(k) for m in _MARK.finditer(line) for k in m[1].split(",")]
        claim = _MARK.sub("", line).strip()
        flags, evidence, locators = [], [], []
        if "【" in claim or "】" in claim:
            flags.append("malformed_pointer")
        for key in dict.fromkeys(refs):
            if not 1 <= key <= len(passages):
                flags.append("unknown_pointer")
                continue
            p = passages[key-1]
            locators.append([key, p.key, p.start, p.end, p.kind])
            if p.kind in ("context", "method"):
                flags.append("not_outcome_evidence")
                continue
            evidence.append(p)
            cited.add(p.key)
            if key not in used:
                used.add(key)
                quotes.append(dict(source=p.key, quote=p.text))
        values = set(_values(claim))
        available = set()
        for p in evidence:
            available.update(_values(p.text))
        missing = sorted([str(v)+u for v,u in values-available])
        if missing:
            flags.append("value_requires_derivation" if evidence else "unlinked_number")
        if not claim:
            flags.append("empty_claim")
        if evidence and any(occurrences.get(x,0) > 1 for x in values):
            flags.append("shared_number")
        extract = bool(len(evidence) == 1 and claim == evidence[0].text.strip() and not flags)
        status = ("extract_only" if extract else "check" if flags else
                  "inference_unverified" if evidence else "unattributed")
        rows.append(dict(line=no, claim_hash=digest(claim), sources=locators,
                         status=status, unmatched=missing, issues=sorted(set(flags))))
        if flags:
            issues.append(no)
    missing_keys = sorted(set(required)-cited)
    return dict(lines=rows, review_lines=issues, missing_evidence=missing_keys,
                material_keys=sorted(cited), semantic_acceptance=None), quotes
