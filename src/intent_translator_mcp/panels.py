"""Typed evidence projections. No access to raw files, network, or model."""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, localcontext
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from .portfolio import Digest, Strict


Tag = Annotated[str, StringConstraints(pattern=r"^[\w.%()+/-]{1,48}$")]


def stamp(value) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


class Pair(Strict):
    control: Tag
    intervention: Tag


class Comparison(Strict):
    """An immutable study design, not an answer or an inferred permission.

    Each pool maps to two row IDs in a reviewed Event.facts mapping.
    Every row uses the event's declared column order. Numeric fields only.
    """
    project: Tag
    source: Tag
    observed: int = Field(ge=0)
    as_of: int = Field(ge=0)
    record_digest: Digest
    parallel_groups: bool = False
    header: Tag
    metrics: list[Tag] = Field(min_length=1, max_length=8)
    constant: list[Tag] = Field(default_factory=list, max_length=8)
    reference: Tag
    candidate: Tag
    pools: dict[Tag, Pair] = Field(min_length=1, max_length=7)

    @model_validator(mode='after')
    def validate_matrix(self):
        if (len(set(self.metrics)) != len(self.metrics) or not set(self.constant) <= set(self.metrics)
                or len(set(self.constant)) != len(self.constant) or self.observed > self.as_of
                or self.reference == self.candidate or self.header in self.metrics):
            raise ValueError("invalid schema or future observation")
        ids = [k for pair in self.pools.values() for k in (pair.control, pair.intervention)]
        if len(set(ids + [self.header])) != 1+len(ids):
            raise ValueError("duplicate row mapping")
        return self


def number(text):
    if not isinstance(text,str) or not re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,24})?",text):
        raise ValueError("noncanonical or missing number")
    return Decimal(text)


def fmt(x):
    s = format(x, 'f')
    return s.rstrip('0').rstrip('.') if '.' in s else s


def materialize(spec: Comparison, packet: dict) -> dict:
    """Project all required coordinates or fail without a partial table."""
    if not packet.get("advisory_only") or packet.get("project") != spec.project:
        raise ValueError("out-of-project")
    selected = [v for v in packet['records'] if v['source']==spec.source and v['at']==spec.observed]
    if len(selected)!=1 or stamp(selected[0])!=spec.record_digest:
        raise ValueError("no unique authorized version")
    record=selected[0]
    facts=record['facts']
    if str(facts.get(spec.header)).split("；",1)[0] != "/".join(spec.metrics):
        raise ValueError("column order or units changed")
    cells=[]
    selected_keys={spec.header}
    for name,pair in spec.pools.items():
        left,right=[],[]
        for dest,key in [(left,pair.control),(right,pair.intervention)]:
            selected_keys.add(key)
            value=facts.get(key)
            if not isinstance(value,str) or len(value.split('/'))!=len(spec.metrics):
                raise ValueError("missing coordinate or unknown width")
            dest.extend(number(s) for s in value.split('/'))
        with localcontext() as ctx:
            ctx.prec=60
            for field,x,y in zip(spec.metrics,left,right):
                if field in spec.constant and x!=y:
                    raise ValueError("unmatched comparison")
                cells.append(dict(pool=name,metric=field,control=fmt(x),candidate=fmt(y),change=None if spec.parallel_groups else fmt(y-x),
                                  keys=[pair.control,pair.intervention]))
    require={(p,m) for p in spec.pools for m in spec.metrics}
    if len(cells)!=len(require) or {(r['pool'],r['metric'])for r in cells}!=require:
        raise ValueError("coverage violation")
    # Preserve auxiliary facts already released by the host. They are not certified deltas.
    other={k:v for k,v in facts.items() if k not in selected_keys}
    if "；" in facts[spec.header]:
        other[spec.header]=facts[spec.header].split("；",1)[1]
    return dict(project=spec.project,source=spec.source,at=spec.observed,record_digest=spec.record_digest,
                spec=stamp(spec.model_dump()),topic=record['topic'],reference=spec.reference,
                candidate=spec.candidate,cells=cells,supplement=other)


def render(proof: dict) -> str:
    """A short independently computed annex. No model-provided values."""
    pools = list(dict.fromkeys(c['pool'] for c in proof['cells']))
    metrics = list(dict.fromkeys(c['metric'] for c in proof['cells']))
    by_key={(c['pool'],c['metric']):c for c in proof['cells']}
    grouped=proof["cells"][0]["change"] is None
    title=(f"并列计数　{proof['reference']} / {proof['candidate']}（不同样本）" if grouped else f"核对表　{proof['reference']} → {proof['candidate']}（括号内为差值）")
    parts=[title,
           "", "| 范围 | "+" | ".join(metrics)+" |", "|---|"+"---:|"*len(metrics)]
    for pool in pools:
        row=[]
        for field in metrics:
            item=by_key[pool,field]
            d=item['change']
            if grouped:
                row.append(f"{item['control']} / {item['candidate']}")
                continue
            if Decimal(d)>0:
                d='+'+d
            row.append(f"{item['control']} → {item['candidate']} ({d})")
        parts.append("| "+pool+" | "+" | ".join(row)+" |")
    parts.extend(["",f"来源　{proof['source']} · {proof['record_digest'][:12]}"])
    return "\n".join(parts)


def brief(proof:dict) -> str:
    return json.dumps(dict(project=proof['project'],observed_unix=proof['at'],topic=proof['topic'],
                           table=render(proof),related=proof['supplement']),
                      ensure_ascii=False,separators=(',',':'))


def verify(proof, spec, packet, text):
    # Never trust stored derived data. Authorization is refreshed by the host.
    recomputed=materialize(spec,packet)
    tail="\n\n"+render(recomputed)
    if stamp(recomputed)!=stamp(proof) or not text.endswith(tail) or not text[:-len(tail)].strip():
        raise ValueError("changed proof or incomplete delivery")
    return dict(expected=len(recomputed['cells']),covered=len(recomputed['cells']),
                proof=stamp(recomputed),artifact=hashlib.sha256(text.encode()).hexdigest(),
                narrative="needs_independent_review")
