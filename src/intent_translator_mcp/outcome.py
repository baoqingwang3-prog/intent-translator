"""A host-defined ledger over frozen CSV bytes. No model SQL or file paths."""
from __future__ import annotations
import csv
import io
import re
import sqlite3
from dataclasses import dataclass, asdict
from hashlib import sha256
from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class View:
    name: str
    checksum: str
    project: str
    thread: str
    as_of: int
    identity: tuple[str, ...]
    groups: tuple[str, ...]
    totals: tuple[str, ...]
    where: tuple[tuple[str, str], ...] = ()


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
            and value.isprintable() and not set("|\x60<>\\[]").intersection(value))


def _validate(spec, data, scope):
    if (spec.project != scope.project or spec.thread != scope.thread or
            type(spec.as_of) is not int or not 0 < spec.as_of <= scope.as_of):
        raise EvidenceGap("source belongs to another scope or time")
    keys = tuple(k for k, _ in spec.where)
    if (not spec.identity or not spec.groups or not _text(spec.name)
            or not all(_text(s) for s in (*spec.identity, *spec.groups, *spec.totals, *keys))
            or any(len(v) != len(set(v)) for v in (spec.identity, spec.groups, spec.totals, keys))
            or set(spec.groups) & set(spec.totals) or "行数" in spec.groups+spec.totals
            or not all(_text(v) for _, v in spec.where)
            or not isinstance(data, bytes) or sha256(data).hexdigest() != spec.checksum):
        raise EvidenceGap("ambiguous view or changed material")
    return set((*keys, *spec.identity, *spec.groups, *spec.totals))


def _input(data):
    return io.StringIO(data.decode("utf-8-sig"), newline="")


def _produce(spec, data, required):
    reader = csv.DictReader(_input(data), strict=True)
    labels = reader.fieldnames
    if not labels or len(labels) != len(set(labels)) or not required.issubset(labels):
        raise EvidenceGap("missing or duplicated header")
    results, seen = {}, set()
    for row in reader:
        if None in row or None in row.values() or not all(_text(row[k]) for k, _ in spec.where):
            raise EvidenceGap("incomplete observation")
        if any(row[k] != v for k, v in spec.where):
            continue
        key = tuple(row[k] for k in spec.identity)
        group = tuple(row[k] for k in spec.groups)
        if key in seen or not all(map(_text, key + group)):
            raise EvidenceGap("nonunique or missing identity/dimension")
        seen.add(key)
        values = results.setdefault(group, [0]*(1+len(spec.totals)))
        values[0] += 1
        for j, k in enumerate(spec.totals, 1):
            if not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,15})", row[k]):
                raise EvidenceGap("not a complete integer measure")
            values[j] += int(row[k])
    return [(k, tuple(v)) for k, v in sorted(results.items())]


def _independent(spec, data, required):
    rows = csv.reader(_input(data), strict=True)
    header = next(rows, [])
    if not required.issubset(header) or len(dict.fromkeys(header)) != len(header):
        raise EvidenceGap("unverifiable columns")
    dims = spec.identity + spec.groups + tuple(k for k, _ in spec.where)
    indices = [header.index(x) for x in dims + spec.totals]
    cols = ["v"+str(i) for i in range(len(indices))]
    keys = cols[:len(spec.identity)]
    groups = cols[len(keys):len(keys)+len(spec.groups)]
    conditions = cols[len(keys)+len(groups):len(dims)]
    values = cols[len(dims):]

    def stream():
        for row in rows:
            if len(row) != len(header):
                raise EvidenceGap("malformed input")
            entry = [row[j] for j in indices]
            if not all(_text(x) for x in entry[len(keys)+len(groups):len(dims)]):
                raise EvidenceGap("missing filter")
            yield entry

    db = sqlite3.connect(":memory:")
    try:
        db.create_function("valid", 1, _text)

        def exact(x):
            if len(x.lstrip("-")) > 16 or (str(int(x)) != x and x != "-0"):
                raise ValueError("integer required")
            return int(x)

        db.create_function("exact", 1, exact)
        db.execute("CREATE TABLE input ("+",".join(cols)+")")
        db.executemany("INSERT INTO input VALUES ("+",".join("?" for _ in cols)+")", stream())
        clause = " WHERE "+" AND ".join(k+"=?" for k in conditions) if conditions else ""
        db.execute("CREATE TEMP TABLE selected AS SELECT * FROM input"+clause,
                   [v for _, v in spec.where])
        if db.execute("SELECT 1 FROM selected WHERE "+" OR ".join(
                "not valid("+k+")" for k in keys+groups)+" LIMIT 1").fetchone():
            raise EvidenceGap("invalid dimension")
        if db.execute("SELECT 1 FROM selected GROUP BY "+",".join(keys)+
                      " HAVING count(*)<>1 LIMIT 1").fetchone():
            raise EvidenceGap("duplicated identity")
        metrics = ["count(*)"] + ["sum(exact("+s+"))" for s in values]
        g = ",".join(groups)
        query = "SELECT "+g+","+(",".join(metrics))+" FROM selected GROUP BY "+g+" ORDER BY "+g
        return [(r[:len(groups)], r[len(groups):]) for r in db.execute(query)]
    except sqlite3.Error as exc:
        raise EvidenceGap("independent aggregation failed") from exc
    finally:
        db.close()


def ledger(views, materials, *, scope, admitted, independent=False):
    """Compare exact coordinate/value tuples, never a bag of numerals."""
    if admitted is not True:
        raise PermissionError("source admission required")
    views = tuple(views)
    if len(set(v.name for v in views)) != len(views):
        raise EvidenceGap("duplicate view")
    lines = []
    for v in views:
        raw = materials.get(v.checksum)
        required = _validate(v, raw, scope)
        values = (_independent if independent else _produce)(v, raw, required)
        if not values:
            raise EvidenceGap("empty denominator")
        for group, totals in values:
            labels = [k+"="+x for k,x in zip(v.groups, group)]
            facts = ["行数="+str(totals[0])] + [k+"="+str(x) for k,x in zip(v.totals, totals[1:])]
            lines.append(" · ".join((v.name, *labels, *facts)))
    return tuple(lines)


def manifest(scope, views):
    return digest([asdict(scope), [asdict(v) for v in views]])


def appendix(lines):
    if not lines:
        return ""
    return "\n\n### 原表复算\n\n" + "\n".join("- "+line for line in lines)


def inspect(artifact, *, expected, original, scope, views, materials, admitted, binding):
    """Verify actual output bytes against a second execution over admitted data."""
    if admitted is not True:
        raise PermissionError("not admitted")
    if (not isinstance(artifact, bytes) or sha256(artifact).hexdigest() != expected
            or binding != manifest(scope, views)):
        raise EvidenceGap("changed artifact or job")
    lines = ledger(views, materials, scope=scope, admitted=True, independent=True)
    suffix = appendix(lines)
    if not isinstance(original, str) or not original.strip() or artifact != (original+suffix).encode():
        raise EvidenceGap("final grouped data differ from independent recomputation")
    return dict(delivery=expected, binding=binding, rows=len(lines),
                evidence=digest(lines), numeric_table="matched" if lines else "absent",
                semantic_acceptance=None, authorizes=False)
