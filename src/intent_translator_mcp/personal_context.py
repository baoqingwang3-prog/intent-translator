"""P19L: opt-in, advisory retrieval over a locally reviewed snapshot.

The host selects one store per person. Tool arguments cannot select a store,
import data or authorize an action. The host model receives only a bounded
projection of shareable entries, never the private search terms.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .atomic_io import exclusive_file_lock

STORE_ENV = "INTENT_TRANSLATOR_P19L_STORE"
MAX_SOURCE = 512 * 1024
MAX_DB = 2 * 1024 * 1024
MAX_CONTEXT = 2200
APP_ID = 0x5031394C
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Timestamp = Annotated[int, Field(ge=0, le=2**53 - 1)]
SECRET = re.compile(
    r"(?i)(?:[a-z]:[\\/]|\\\\|/(?:users|home|root|etc|mnt)/|https?://|@|"
    r"bearer\s+|(?:api[_-]?key|password|token|secret|密码)\s*[:=]|"
    r"\b(?:sk-|gh[pousr]_)[a-z0-9_-]{12,}|-----BEGIN |[\x00-\x1f])"
)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Event(Record):
    id: Name
    session: Name
    at: Timestamp
    seen: Timestamp | None = None
    until: Timestamp | None = None
    share: bool = False
    slot: Name | None = None
    terms: Annotated[str, StringConstraints(max_length=500)] = ""
    topic: Label | None = None
    source: Label | None = None
    facts: dict[Name, int | float | bool | Label] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def check(self):
        if self.share and (not self.topic or not self.source):
            raise ValueError("reviewed records need a topic and source")
        if self.until is not None and self.until <= self.at:
            raise ValueError("invalid interval")
        if self.share:
            fields = (self.topic, self.source, *self.facts, *map(str, self.facts.values()))
            if any(SECRET.search(field) for field in fields):
                raise ValueError("sensitive data in shared fields")
        return self


class Project(Record):
    name: Name
    aliases: list[Name] = Field(default_factory=list, max_length=10)
    cues: list[Name] = Field(default_factory=list, max_length=32)
    events: list[Event] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def check(self):
        if SECRET.search(self.name) or len({e.id for e in self.events}) != len(self.events):
            raise ValueError("invalid name or duplicate record")
        return self


class Snapshot(Record):
    version: Literal[1]
    projects: list[Project] = Field(min_length=1, max_length=48)

    @model_validator(mode="after")
    def check(self):
        names = [s.casefold() for p in self.projects for s in [p.name, *p.aliases]]
        if len(names) != len(set(names)):
            raise ValueError("ambiguous project alias")
        return self


def _load(path: Path) -> Snapshot:
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_DB:
        raise ValueError("invalid local store")
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.05)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("unknown store")
        rows = db.execute("SELECT payload, digest FROM snapshot LIMIT 2").fetchall()
        if len(rows) != 1:
            raise ValueError("invalid snapshot")
        blob, checksum = rows[0]
        if not isinstance(blob, bytes) or len(blob) > MAX_DB or hashlib.sha256(blob).hexdigest() != checksum:
            raise ValueError("snapshot integrity check failed")
        return Snapshot.model_validate_json(blob)
    finally:
        db.close()


def build(source: Path, store: Path, *, replace: bool = False) -> None:
    if source.resolve() == store.resolve() or not source.is_file() or source.stat().st_size > MAX_SOURCE:
        raise ValueError("invalid input")
    data = Snapshot.model_validate_json(source.read_bytes())
    for project in data.projects:
        for event in project.events:
            if not event.share:
                # Keep only a tombstone so an older version cannot resurface.
                event.topic = event.source = None
                event.terms = ""
                event.facts = {}
    blob = data.model_dump_json().encode()
    store = store.absolute()
    with exclusive_file_lock(store):
        if store.is_symlink():
            raise ValueError("refusing symlink")
        if store.exists():
            if not replace:
                raise FileExistsError("use --replace for an existing P19L store")
            _load(store)
        fd, name = tempfile.mkstemp(dir=store.parent, prefix=".p19l-")
        os.close(fd)
        tmp = Path(name)
        try:
            db = sqlite3.connect(tmp)
            try:
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("CREATE TABLE snapshot(payload BLOB NOT NULL, digest TEXT NOT NULL)")
                db.execute("INSERT INTO snapshot VALUES(?,?)", (blob, hashlib.sha256(blob).hexdigest()))
                db.commit()
            finally:
                db.close()
            _load(tmp)
            os.replace(tmp, store)
        finally:
            tmp.unlink(missing_ok=True)


def _match(text: str, key: str) -> bool:
    left = r"(?<![a-z0-9_])" if key[0].isascii() and key[0].isalnum() else ""
    right = r"(?![a-z0-9_])" if key[-1].isascii() and key[-1].isalnum() else ""
    return bool(re.search(left + re.escape(key.casefold()) + right, text.casefold()))


def _tokens(text: str) -> Counter:
    bag = Counter()
    for word in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.casefold()):
        if word.isascii() or len(word) == 1:
            bag[word] += 1
        else:
            bag.update(word[i:i+2] for i in range(len(word) - 1))
    return bag


def _eligible(project: Project, now: int) -> list[Event]:
    past = [e for e in project.events if e.at <= now and (e.seen is None or e.seen <= now)]
    versions = Counter((e.slot, e.at, e.seen if e.seen is not None else e.at) for e in past if e.slot)
    used = set()
    result = []
    for event in sorted(past, key=lambda e: (e.at, e.seen if e.seen is not None else e.at, e.id), reverse=True):
        if event.slot:
            if event.slot in used:
                continue
            used.add(event.slot)
            if versions[(event.slot, event.at, event.seen if event.seen is not None else event.at)] > 1:
                continue
        if event.share and (event.until is None or now < event.until):
            result.append(event)
    return result


def _rank(events: list[Event], query: str) -> list[Event]:
    """BM25 on words and CJK bigrams. Break ties by the incoming recency order."""
    q = _tokens(query)
    docs = [_tokens(e.terms + " " + (e.topic or "")) for e in events]
    freq = Counter(t for doc in docs for t in doc)
    lengths = [sum(doc.values()) for doc in docs]
    mean = sum(lengths) / max(len(events), 1) or 1
    scores = []
    for idx, (doc, size) in enumerate(zip(docs, lengths)):
        score = sum(
            math.log(1 + (len(docs) - freq[t] + .5) / (freq[t] + .5))
            * 2.2 * doc[t] / (doc[t] + 1.2 * (.25 + .75 * size / mean))
            for t in q if t in doc
        )
        if score:
            scores.append((-score, idx))
    return [events[idx] for _, idx in sorted(scores)]


def retrieve(path: Path, utterance: str, context: str = "", *, now: int | None = None,
             bound: str | None = None, allowed_ids: frozenset[str] | None = None, hint=None) -> dict | None:
    """Return background only, with no effect on the task contract."""
    query = " ".join(utterance.split())
    if not query or len(utterance) > 2000 or SECRET.search(query):
        return None
    from .memory_scope import resolve, occurs, norm
    if allowed_ids is not None and not allowed_ids:
        return None
    snapshot = _load(path)
    # The recognizer can only inspect terms from eligible, granted events.
    now = int(time.time()) if now is None else now
    catalog = []
    for p in snapshot.projects:
        visible = [] if bound and bound != p.name else [
            e for e in _eligible(p, now) if allowed_ids is None or e.id in allowed_ids
        ]
        catalog.append(p.model_copy(update={"events": visible}))
    scope = resolve(catalog, utterance, context, bound=bound, hint=hint)
    if scope.target is None:
        return None
    project = next(p for p in snapshot.projects if p.name == scope.target)
    basis = scope.basis
    foreign = [name for p in snapshot.projects if p.name != project.name for name in (p.name, *p.aliases)]
    def allowed(e):
        if allowed_ids is not None and e.id not in allowed_ids:
            return False
        values = (e.topic, e.source, e.terms, *e.facts.keys(), *e.facts.values())
        return not any(occurs(norm(str(value)), key) for value in values for key in foreign)
    events = [e for e in next(p.events for p in catalog if p.name == project.name) if allowed(e)]
    # A requested round or version is an exact filter, never a nearest neighbour.
    def references(text: str) -> set[tuple[str, str]]:
        return {(kind, value) for kind, pattern in (
            ("round", r"(?:第\s*|\bround\s*)(\d+)(?:\s*轮|\b)"),
            ("version", r"(?<![a-z0-9_])v(\d+(?:\.\d+)*)(?![a-z0-9_]|\.\d)"),
        ) for value in re.findall(pattern, text.casefold())}

    requested = references(query)
    if requested:
        def matches(event: Event) -> bool:
            available = references(f"{event.topic} {event.terms}")
            return {k for k, _ in requested & available} == {k for k, _ in requested}
        events = [e for e in events if matches(e)]
    ranked = _rank(events, utterance)
    if basis == "candidate" and not ranked:
        return None
    out = {"project": project.name, "basis": basis, "advisory_only": True, "records": []}
    covered = set()
    for e in (ranked or events):
        record = {"topic": e.topic, "source": e.source, "at": e.at, "facts": e.facts}
        candidate = {**out, "records": [*out["records"], record]}
        if len(json.dumps(candidate, ensure_ascii=False)) <= MAX_CONTEXT:
            out = candidate
            if requested:
                covered.update(references(f"{e.topic} {e.terms}"))
        if len(out["records"]) == 3:
            break
    if not out["records"] or requested - covered:
        return None
    return out


def optional_context(utterance: str, context: str, *, hint=None) -> dict | None:
    location = os.environ.get(STORE_ENV)
    if not location or (hint is not None and hint.read=="none"):
        return None
    try:
        world = os.environ.get("INTENT_TRANSLATOR_P19M_WORLD")
        if world:
            from .world import project_read
            return project_read(Path(world), Path(location), utterance, context, hint=hint)
        return retrieve(Path(location), utterance, context, hint=hint)
    except (OSError, ValueError, sqlite3.Error, TypeError, OverflowError, RuntimeError, KeyError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or preview a local P19L evidence store.")
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("build")
    create.add_argument("--source", required=True, type=Path)
    create.add_argument("--store", required=True, type=Path)
    create.add_argument("--replace", action="store_true")
    preview = actions.add_parser("preview")
    preview.add_argument("--store", required=True, type=Path)
    preview.add_argument("--query", required=True)
    args = parser.parse_args()
    try:
        if args.action == "build":
            build(args.source, args.store, replace=args.replace)
            print("P19L store verified.")
        else:
            print(json.dumps(retrieve(args.store.absolute(), args.query), ensure_ascii=False, indent=2))
    except (OSError, ValueError, ValidationError, sqlite3.Error, TypeError, OverflowError, RuntimeError):
        print("Could not verify P19L data. Check the paths, snapshot format and overwrite policy.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
