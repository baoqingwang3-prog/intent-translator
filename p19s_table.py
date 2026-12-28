"""Optional closed-scope numeric delivery. No prose is certified here."""
from dataclasses import asdict, dataclass
from fractions import Fraction
from hashlib import sha256
from intent_translator_mcp.outcome import manifest, _validate, _independent
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import digest


@dataclass(frozen=True)
class Cell:
    view: str
    group: tuple[str, ...]
    metric: str


@dataclass(frozen=True)
class Question:
    left: Cell
    op: str = "value"
    right: Cell | None = None


def bind(req, questions):
    return digest([req.signature, [asdict(q) for q in questions]])


def verified_numbers(req, questions, proposed, *, expected, materials, scope, admitted):
    """Proposed is an ordered list of (numerator, denominator) integer pairs.

    Questions originate from the admitting host before the model runs. Sealing
    their order prevents dropping an obligation or switching to an easier one.
    Render from coordinates, never from model-supplied labels or text.
    """
    req.validate(scope, admitted)
    if (not isinstance(questions, tuple) or not questions or bind(req, questions) != expected
            or len(set(questions)) != len(questions) or len(proposed) != len(questions)):
        raise EvidenceGap("changed or incomplete obligations")
    index = {}
    if manifest(scope, req.views) != req.binding:
        raise EvidenceGap("view mismatch")
    for v in req.views:
        raw = materials.get(v.checksum)
        required = _validate(v, raw, scope)
        for g, totals in _independent(v, raw, required):
            for m, value in zip(("行数",)+v.totals, totals, strict=True):
                index[Cell(v.name, g, m)] = (v.groups, value)

    def read(cell):
        if cell not in index:
            raise EvidenceGap("unknown coordinate")
        fields, value = index[cell]
        coords = "，".join(k+"="+s for k,s in zip(fields, cell.group, strict=True))
        return f"{cell.view}（{coords}）{cell.metric}", value

    lines = []
    for q, pair in zip(questions, proposed, strict=True):
        if (not isinstance(pair,(list,tuple)) or len(pair)!=2
                or any(type(i) is not int for i in pair) or pair[1]<=0):
            raise EvidenceGap("exact fraction required")
        label, a = read(q.left)
        if q.op == "value" and q.right is None:
            target = Fraction(a)
        elif q.op in ("difference","ratio") and q.right is not None:
            other, b = read(q.right)
            if q.op == "ratio" and b <= 0:
                raise EvidenceGap("invalid denominator")
            label += (" 减 " if q.op == "difference" else " 除以 ") + other
            target = Fraction(a-b) if q.op == "difference" else Fraction(a,b)
        else:
            raise EvidenceGap("malformed question")
        if target != Fraction(*pair):
            raise EvidenceGap("numeric claim contradicts source")
        lines.append(label+" = "+str(target))
    payload = "\n".join(lines).encode()
    return payload, dict(question_set=expected, numerical_claims=len(lines),
                         delivery=sha256(payload).hexdigest(), semantic_acceptance=None,
                         proof_scope="specified_coordinates_only", authorizes=False)
