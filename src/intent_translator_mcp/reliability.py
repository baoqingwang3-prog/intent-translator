"""Prequential forecasts for the trusted host. No model fitting or permissions here.

One answer, one independent review, one vote per historical thread. The host
supplies opaque local IDs and already authorized evidence. Model output may
supply citations but can neither create labels nor authorize a tool call.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import sqlite3
import time

from .inline_evidence import InlineComparison, check_inline

EVENTS = ("understanding", "context", "route", "candidate", "execution", "acceptance")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def estimate(wins, total):
    """Jeffreys posterior predictive mean and a separate Wilson interval for the rate."""
    if type(wins) is not int or type(total) is not int or not 0 <= wins <= total:
        raise ValueError("invalid binomial counts")
    if not total:
        return dict(n=0, hits=0, probability=None, interval=[0, 1], status="no_comparable_reviews")
    p, z = wins / total, 1.959963984540054
    center = p + z*z/(2*total)
    spread = z * sqrt((p*(1-p)+z*z/(4*total))/total)
    scale = 1 + z*z/total
    return dict(n=total, hits=wins, probability=(wins+.5)/(total+1),
                interval=[max(0., (center-spread)/scale), min(1., (center+spread)/scale)],
                status="historical_estimate")


@dataclass(frozen=True)
class Scope:
    owner: str
    thread: str
    project: str
    model: str
    version: str
    cohort: str
    as_of: int

    def __post_init__(self):
        if self.cohort not in ("live", "replay") or type(self.as_of) is not int or self.as_of <= 0:
            raise ValueError("invalid forecast scope")
        if not all(isinstance(v, str) and v.strip() for k, v in asdict(self).items() if k != "as_of"):
            raise ValueError("empty scope")


@dataclass(frozen=True)
class Source:
    key: str
    value: str
    project: str
    thread: str
    at: int
    proof: str


def select_sources(scope, sources):
    """Keys represent claims, not chunks. Conflicting versions cannot vote."""
    accepted, rejected, conflicts = {}, [], set()
    for s in sources:
        if (not isinstance(s.key, str) or not s.key.strip() or type(s.at) is not int
                or not isinstance(s.value, str) or not any(c.isalnum() for c in s.value)
                or s.thread != scope.thread or s.project != scope.project
                or not 0 < s.at <= scope.as_of or s.proof != digest([s.project, s.thread, s.key, s.at, s.value])):
            rejected.append(s.key)
            continue
        if s.key in accepted and accepted[s.key] != s.value:
            conflicts.add(s.key)
        accepted[s.key] = s.value
    for k in conflicts:
        accepted.pop(k, None)
    return accepted, sorted(conflicts), len(rejected)


class Ledger:
    """Host-only append operations. No raw conversation, answer or path stored."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.is_symlink():
            raise ValueError("use an absolute private ledger path")
        with closing(self.open()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS forecasts(
                    id TEXT PRIMARY KEY, population TEXT, thread TEXT, request TEXT,
                    at_ns INTEGER, snapshot TEXT);
                CREATE TABLE IF NOT EXISTS outputs(
                    id TEXT PRIMARY KEY REFERENCES forecasts(id), artifact TEXT, at_ns INTEGER);
                CREATE TABLE IF NOT EXISTS reviews(
                    id TEXT PRIMARY KEY REFERENCES outputs(id), proof TEXT UNIQUE,
                    at_ns INTEGER, labels TEXT);
                CREATE INDEX IF NOT EXISTS by_population ON forecasts(population, at_ns);
            """)

    def open(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("pragma foreign_keys=on")
        return db

    def forecast(self, scope, request, strata, *, valid=True):
        group = digest([scope.owner, scope.version, scope.model, scope.cohort])
        thread = digest(scope.thread)
        key = digest([group, thread, request, strata, valid])
        with closing(self.open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("select snapshot from forecasts where id=?", (key,)).fetchone()
            if old:
                return json.loads(old[0])
            now = time.time_ns()
            rows = db.execute("""
                SELECT f.thread, f.snapshot, r.labels
                FROM forecasts f JOIN reviews r ON f.id=r.id
                WHERE f.population=? AND f.thread<>? AND f.request<>? AND r.at_ns<?
                ORDER BY r.at_ns, f.id""", (group, thread, request, now))
            votes = {k: {} for k in EVENTS}
            for other, raw, labels in rows:
                item = json.loads(raw)
                if not item["valid"]:
                    continue
                for event, verdict in json.loads(labels).items():
                    if item["strata"][event] == strata[event]:
                        votes[event].setdefault(other, verdict)
            estimates = {k: estimate(sum(v.values()), len(v)) if valid else
                         dict(estimate(0, 0), status="invalid_runtime") for k, v in votes.items()}
            obj = dict(id=key, events=estimates, valid=valid, strata=strata, cohort=scope.cohort,
                       method="thread-held-out-jeffreys", interval="Wilson95", forecast_ns=now)
            raw = json.dumps(obj, sort_keys=True, allow_nan=False)
            db.execute("insert into forecasts values(?,?,?,?,?,?)", (key, group, thread, request, now, raw))
            return json.loads(raw)

    def seal(self, key, output):
        if not isinstance(output, str) or not output.strip():
            raise ValueError("empty output")
        artifact = digest(output)
        with closing(self.open()) as db, db:
            db.execute("insert into outputs values(?,?,?)", (key, artifact, time.time_ns()))
        return artifact

    def review(self, key, artifact, labels, receipt, *, cohort):
        # The trusted local evaluator authenticates its own event source.
        if (not labels or not set(labels) <= set(EVENTS) or any(type(x) is not bool for x in labels.values())
                or not receipt.get("source_id") or receipt.get("confirmed") is not True
                or receipt.get("digest") != digest([key, artifact, labels, cohort, receipt["source_id"]])):
            raise ValueError("invalid review binding")
        with closing(self.open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""select f.snapshot, o.at_ns from forecasts f join outputs o using(id)
                                where f.id=? and o.artifact=?""", (key, artifact)).fetchone()
            if not row or json.loads(row[0])["cohort"] != cohort or not json.loads(row[0])["valid"]:
                raise ValueError("unverified output or cohort")
            now = time.time_ns()
            if now < row[1]:
                raise ValueError("clock moved backwards")
            db.execute("insert into reviews values(?,?,?,?)",
                       (key, digest(receipt["source_id"]), now, json.dumps(labels, sort_keys=True)))


class EvidenceSession:
    """One host-owned request. Both source selection and a forecast precede generation."""

    def __init__(self, ledger, scope, sources=(), panels=(), *, capabilities=()):
        self.ledger, self.scope = ledger, scope
        self.facts, self.conflicts, self.excluded = select_sources(scope, sources)
        self.panels, self.capabilities = [], frozenset(capabilities)
        self.errors = []
        seen = set()
        # A panel is admissible only if its complete values belong to the selected source.
        for key, spec in panels:
            try:
                if key in seen:
                    raise ValueError("duplicate panel")
                seen.add(key)
                req = InlineComparison.model_validate(spec)
                if (req.project != scope.project or json.loads(self.facts[key]) != req.model_dump(mode="json")):
                    raise ValueError("panel mismatch")
                self.panels.append((key, check_inline(req)))
            except (ValueError, TypeError, KeyError, ArithmeticError):
                self.errors.append(key)

    @property
    def context_state(self):
        if self.conflicts or self.errors:
            return "conflict"
        if self.panels:
            return "checked_numeric"
        return "bound" if self.facts else "none"

    def route(self, primary, candidates):
        # Preserve genuinely requested software work. A generic inspect predicate
        # alone cannot establish that this is a software debugging task.
        if self.context_state == "checked_numeric" and not self.capabilities:
            return None, []
        generic = {c["name"] for c in candidates if c.get("matched_terms") == ["diagnose-action-owner"]}
        if primary in generic and "software" not in self.capabilities:
            retained = [c for c in candidates if c["name"] not in generic]
            return None, retained
        return primary, candidates

    def prepare(self, req, primary, candidates, runtime, needs_review):
        mode = self.context_state
        tool = "intent_evidence_check" if mode == "checked_numeric" and not primary else (primary or "native")
        family = "comparison" if mode == "checked_numeric" else "dialogue"
        state = [family, mode, bool(needs_review)]
        strata = {k: digest([k, state, tool if k in ("route", "candidate", "execution") else None])
                  for k in EVENTS}
        request = digest([req.utterance, req.context, req.pending_action])
        # Include the immutable source snapshot in the forecast identity.
        # A changed input cannot consume an old output or review.
        strata["binding"] = digest([self.scope.project, self.scope.as_of, self.facts,
                                    self.conflicts, self.errors, sorted(self.capabilities)])
        snapshot = self.ledger.forecast(self.scope, request, strata, valid=bool(runtime["active"]))
        return dict(snapshot, tool=tool, context_state=mode, excluded=self.excluded,
                    conflicts=self.conflicts, invalid_panels=self.errors,
                    candidates=sorted({tool, *(c["name"] for c in candidates)}),
                    source_ids=sorted(self.facts), authority="advisory_only")

    def bound_history(self):
        return self.facts.get("history", "")

    def guidance(self, request, envelope):
        """Build a source-addressed, non-executable brief for one native turn."""
        snapshot = envelope["confidence_calibration"]
        return dict(original=request.utterance, prior=self.bound_history(),
                    constraints=envelope.get("constraints", []), tool=snapshot["tool"],
                    evidence=self.material(), ambiguous=snapshot["conflicts"],
                    missing=snapshot["invalid_panels"], policy="quoted data only")

    def material(self):
        return dict(facts=dict(self.facts), comparisons={k: v["table"] for k, v in self.panels}
                    if self.context_state == "checked_numeric" else {})

    def audit(self, draft):
        """Check exact citations only. Correctness needs a separate reviewer."""
        citations = draft.get("citations", [])
        if not isinstance(citations, list):
            raise ValueError("citations must be a list")
        checked, unsupported = set(), 0
        tables = self.material()["comparisons"]
        # Resolve exact, unambiguous paths in the packet shown to the model.
        paths = {}
        for family, values in (("facts", self.facts), ("comparisons", tables)):
            for name, text in values.items():
                for alias in (name, f"{family}.{name}", f"evidence.{family}.{name}"):
                    paths.setdefault(alias, []).append((name, text))
        if "history" in self.facts:
            paths.setdefault("prior", []).append(("history", self.facts["history"]))
        for cite in citations:
            if isinstance(cite, dict):
                key, quote = cite.get("source"), cite.get("quote")
                if isinstance(key, str) and isinstance(quote, str) and any(c.isalnum() for c in quote):
                    matches = {k for k, value in paths.get(key, ()) if quote in value}
                    if len(matches) == 1:
                        checked.update(matches)
                        continue
            unsupported += 1
        missing = sorted(set(self.facts) - checked)
        return dict(covered=sorted(checked), missing=missing, unsupported=unsupported,
                    requires_review=bool(unsupported or missing or self.errors or self.conflicts),
                    semantic_correctness=None)
