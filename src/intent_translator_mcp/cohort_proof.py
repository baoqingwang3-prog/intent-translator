"""Independent, closed-world proofs about admitted CSV cohorts, not free prose.

Identifiers are composite strings; no fuzzy joins or imputation. The host,
not generated text, supplies source fingerprints, permissions and key maps.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import csv
from hashlib import sha256
import io
from typing import Literal

from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Extract:
    name: str
    sha256: str
    at: int
    project: str
    thread: str
    keys: tuple[str, ...]
    where: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Cohort:
    lineage: str
    keys: frozenset[tuple[str, ...]]
    origin: str
    bindings: tuple[str, ...]

    def _check(self, other):
        if not isinstance(other, Cohort) or self.lineage != other.lineage:
            raise EvidenceGap("not the same approved universe")

    def minus(self, other):
        self._check(other)
        return Cohort(self.lineage, self.keys-other.keys, digest(["difference", self.origin, other.origin]),
                      self.bindings+other.bindings)

    def _stats(self):
        return dict(count=len(self.keys), members=digest(sorted(self.keys)),
                    extraction=self.origin, manifests=self.bindings)

    def prove(self, relation: Literal["same", "subset", "disjoint", "count"], rhs):
        left = self._stats()
        if relation == "count":
            if type(rhs) is not int or rhs < 0:
                raise EvidenceGap("non-integer count")
            right, truth, overlap = rhs, len(self.keys) == rhs, None
        else:
            self._check(rhs)
            if relation not in ("same", "subset", "disjoint"):
                raise EvidenceGap("unsupported relation")
            right = rhs._stats()
            overlap = len(self.keys & rhs.keys)
            truth = {"same": len(self.keys)==overlap==len(rhs.keys),
                     "subset": overlap==len(self.keys), "disjoint": overlap==0}[relation]
        return dict(left=left, test=relation, right=right, intersection=overlap,
                    status="supported" if truth else "contradicted",
                    meaning="specified_rows_only", semantic_acceptance=None)


@dataclass(frozen=True)
class Inventory:
    scope: str
    universe: str
    columns: tuple[str, ...]
    manifests: tuple[Extract, ...]

    @classmethod
    def bind(cls, scope, universe, columns, manifests, *, admitted):
        if admitted is not True:
            raise PermissionError("admission required")
        columns, manifests = tuple(columns), tuple(manifests)
        if (not columns or len(set(columns))!=len(columns) or not manifests
                or not isinstance(universe, str) or not universe.strip()
                or len(set(m.name for m in manifests))!=len(manifests)):
            raise EvidenceGap("ambiguous inventory")
        for m in manifests:
            if (m.project!=scope.project or m.thread!=scope.thread
                    or type(m.at) is not int or not 0<m.at<=scope.as_of
                    or not m.name or len(m.keys)!=len(columns) or len(set(m.keys))!=len(columns)
                    or len(dict(m.where))!=len(m.where)):
                raise EvidenceGap("invalid key, time or source")
        return cls(digest(asdict(scope)), universe, columns, manifests)

    def load(self, name, raw, *, scope, admitted):
        if admitted is not True or self.scope != digest(asdict(scope)):
            raise PermissionError("different source context")
        m=next((e for e in self.manifests if e.name==name),None)
        if m is None or not isinstance(raw,bytes) or sha256(raw).hexdigest()!=m.sha256:
            raise EvidenceGap("unapproved, missing or changed material")
        try:
            source = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""),strict=True)
            header = next(source)
            if (not all(header) or len(header)!=len(set(header))
                    or not set(m.keys+tuple(dict(m.where))).issubset(header)):
                raise EvidenceGap("missing or duplicated columns")
            rows = {}
            for record in source:
                if len(record)!=len(header):
                    raise EvidenceGap("ragged observation")
                data=dict(zip(header,record))
                if any(not data[k].strip() for k,_ in m.where):
                    raise EvidenceGap("unknown population")
                if any(data[k]!=v for k,v in m.where):
                    continue
                key=tuple(data[k] for k in m.keys)
                if key in rows or any(not val or val!=val.strip() for val in key):
                    raise EvidenceGap("duplicate or missing identity")
                rows[key]=tuple(record)
        except (csv.Error,StopIteration,UnicodeError) as exc:
            raise EvidenceGap("unreadable source") from exc
        if not rows:
            raise EvidenceGap("no observed population")
        return Table(digest(asdict(self)),digest(asdict(m)),tuple(header),tuple(rows.items()))


@dataclass(frozen=True)
class Table:
    lineage: str
    manifest: str
    header: tuple[str, ...]
    rows: tuple

    def cohort(self, indicator=None):
        if indicator is not None and indicator not in self.header:
            raise EvidenceGap("unknown measure")
        column=self.header.index(indicator) if indicator is not None else None
        if column is not None and any(row[column] not in ("0","1") for _,row in self.rows):
            raise EvidenceGap("unknown, missing or nonbinary indicator")
        ids=frozenset(key for key,row in self.rows if column is None or row[column]=="1")
        return Cohort(self.lineage,ids,digest([self.manifest,indicator]),(self.manifest,))
