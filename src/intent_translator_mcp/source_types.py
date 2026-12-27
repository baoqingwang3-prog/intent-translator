"""Convert explicitly declared source types before joining or sharing records.

The host supplies a data dictionary derived from the producing program.
This module never guesses a definition from a column name, a text label or a value.
"""
from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal
from pydantic import Field,model_validator
from .portfolio import Strict,Key,Digest
from .panels import number,fmt,stamp
from .personal_context import SECRET


class Measure(Strict):
    key: Key
    meaning: Key
    kind: Literal["flag","count","probability","decimal"]
    unit: Key | None = None
    definition_digest: Digest
    component_flags: list[Key] = Field(default_factory=list,max_length=32)

    @model_validator(mode="after")
    def valid(self):
        if (self.kind=="count" and not self.unit) or (self.kind=="flag" and self.unit):
            raise ValueError("specify count unit, never a flag unit")
        if self.component_flags and (self.kind!="flag" or self.key in self.component_flags
                or len(set(self.component_flags))!=len(self.component_flags)):
            raise ValueError("invalid conjunction")
        if any(SECRET.search(v) for v in [self.key,self.meaning,self.unit or "",*self.component_flags]):
            raise ValueError("unsafe dictionary")
        return self


def _flag(x):
    if type(x)is bool:
        return x
    if (type(x)is int and x in (0,1)) or (type(x)is str and x in ("0","1")):
        return str(x)=="1"
    raise ValueError("not a binary indicator")


def project_values(schema:list[Measure],values:dict,*,definition_digest:str):
    """Use separate predicates, sample counts and probabilities. Emit no raw scalars for flags."""
    if not schema or len({x.key for x in schema})!=len(schema) or len({x.meaning for x in schema})!=len(schema):
        raise ValueError("empty or ambiguous dictionary")
    display={}
    for field in schema:
        if definition_digest!=field.definition_digest or field.key not in values:
            raise ValueError("unverified definition or missing value")
        x=values[field.key]
        if field.kind=="flag":
            bit=_flag(x)
            if field.component_flags:
                flags=[_flag(values.get(k))for k in field.component_flags]
                if bit!=all(flags):
                    raise ValueError("predicate disagrees with component indicators")
            answer="成立" if bit else "不成立"
            value=f"布尔条件“{field.meaning}”{answer}（非个数）"
        elif field.kind=="count":
            if type(x)not in (str,int) or not re.fullmatch("0|[1-9][0-9]{0,15}",str(x)):
                raise ValueError("invalid count")
            value=f"{field.meaning}为{x}{field.unit}"
        else:
            n=number(str(x))
            if field.kind=="probability" and not Decimal(0)<=n<=Decimal(1):
                raise ValueError("invalid probability")
            value=f"{field.meaning}为{fmt(n)}{field.unit or ''}"
        display[field.key]=value
    return dict(fields=display,dictionary=stamp([x.model_dump()for x in schema]),
                source_definition=definition_digest,source_values=stamp({k:values[k]for s in schema for k in [s.key,*s.component_flags]}))
