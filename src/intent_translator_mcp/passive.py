"""Opt-in native dispatch and delayed outcome measurement. Host API, not a model tool.

The model never receives a probability, a review, or a generic extra instruction.
Permissions and the approved byte string belong to the existing host. Only a
trusted host can attach time-bounded material or submit an independent review.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from functools import wraps
from pathlib import Path
from queue import Full, Queue
import sqlite3
from threading import Lock, Thread
import time
from uuid import uuid4

from .reliability import EVENTS, digest, estimate, select_sources
from .reviewed_turn import Rubric

WEEK = 7 * 86400 * 1_000_000_000


class EvidenceGap(ValueError):
    """Only the affected operation needs additional evidence."""


@dataclass(frozen=True)
class Packet:
    body: bytes
    action: str
    request_id: str
    binding: str


def prepare(scope, original, *, admitted, missing=(), sources=(), budget=0):
    """Consume approved native bytes. 'missing' names mandatory, absent fields.

    Host selects the missing slots from its task graph and supplies only
    approved sources. Leave intact frames byte-identical, including whitespace.
    """
    if admitted is not True:
        raise PermissionError("host admission required")
    if not isinstance(original, bytes) or not original.strip():
        raise ValueError("empty native packet")
    if not isinstance(missing, (tuple, list)):
        raise ValueError("must specify a concrete list of missing slots")
    base = sha256(original).hexdigest()
    action = "pass"
    if missing:
        if (isinstance(missing, str) or not all(isinstance(k, str) and k.strip() for k in missing)
                or len(set(missing)) != len(missing)):
            raise ValueError("invalid evidence slots")
        facts, conflicts, _ = select_sources(scope, [s for s in sources if s.key in missing])
        if conflicts or set(facts) != set(missing):
            raise EvidenceGap("required evidence missing or conflicting")
        addendum = b"\n" + json.dumps({"quoted_evidence": facts}, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode()
        if type(budget) is not int or len(addendum) > budget:
            raise EvidenceGap("evidence exceeds approved budget")
        original += addendum
        action = "supply"
    return Packet(original, action, base, digest([scope.owner, scope.thread, scope.project, scope.as_of,
                                        scope.model, scope.version, scope.cohort, sha256(original).hexdigest()]))


def _serialized(operation):
    @wraps(operation)
    def call(self, *args, **kwargs):
        with self._reviews:
            return operation(self, *args, **kwargs)
    return call


def _group(scope, rubric, family, action):
    if not isinstance(rubric, Rubric) or not isinstance(family, str) or not family.strip():
        raise ValueError("specify an outcome rubric and task family")
    return digest([scope.owner, scope.model, scope.version, scope.cohort,
                   rubric.version, rubric.criteria, family, action])


class _Counts:
    """Index first reviewed vote per thread/event, with exact input exclusions."""

    def __init__(self):
        self.votes = {}
        self.counts = {}
        self.by_request = {}

    def add(self, group, thread, request, labels):
        for event, verdict in labels.items():
            bucket = (group, event)
            if (bucket, thread) in self.votes:
                continue
            self.votes[bucket, thread] = (request, verdict)
            for index, key in ((self.counts, bucket), (self.by_request, (bucket, request))):
                hits, n = index.get(key, (0, 0))
                index[key] = hits + int(verdict), n + 1

    def snapshot(self, group, thread, request):
        result = {}
        for event in EVENTS:
            bucket = (group, event)
            hits, n = self.counts.get(bucket, (0, 0))
            h, m = self.by_request.get((bucket, request), (0, 0))
            prior = self.votes.get((bucket, thread))
            if prior and prior[0] != request:
                h, m = h + int(prior[1]), m + 1
            result[event] = estimate(hits - h, n - m)
        return result


@dataclass(frozen=True)
class Ticket:
    key: str
    forecast_ns: int
    events: dict
    recorded: bool
    reason: str = ""


@dataclass(frozen=True)
class Delivery:
    key: str
    proof: str
    recorded: bool


class Monitor:
    """One bounded writer for a private database per host. Start at host startup.

    The caller never waits for SQLite on the dispatch path. Queue overflow
    and failed writes are visible and never create labels. Flush with close()
    on orderly exit. Verify persisted receipts before relying on coverage.
    """

    def __init__(self, path, *, capacity=256, clock=time.time_ns):
        self.path = Path(path)
        if (not self.path.is_absolute() or self.path.is_symlink() or
                type(capacity) is not int or capacity <= 0):
            raise ValueError("private absolute path and bounded queue required")
        self.clock = clock
        self.queue = Queue(capacity)
        self._votes = _Counts()
        self._guard = Lock()
        self._reviews = Lock()
        self._closed = False
        self.failed = self.dropped = 0
        self._epoch = 0
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS prediction(
                  id TEXT PRIMARY KEY, pool TEXT, thread TEXT, request TEXT,
                  binding TEXT, forecast INTEGER, epoch INTEGER, snapshot TEXT, cohort TEXT);
                CREATE TABLE IF NOT EXISTS delivery(
                  id TEXT PRIMARY KEY REFERENCES prediction(id), proof TEXT, at_ns INTEGER);
                CREATE TABLE IF NOT EXISTS verdict(
                  seq INTEGER PRIMARY KEY, id TEXT UNIQUE REFERENCES delivery(id),
                  source TEXT UNIQUE, at_ns INTEGER, labels TEXT, corrections INTEGER);
                CREATE TABLE IF NOT EXISTS feedback_window(
                  id TEXT PRIMARY KEY REFERENCES delivery(id), source TEXT UNIQUE,
                  through_ns INTEGER, count INTEGER);
                CREATE TABLE IF NOT EXISTS feedback_event(
                  source TEXT PRIMARY KEY, id TEXT REFERENCES feedback_window(id), at_ns INTEGER);
                CREATE INDEX IF NOT EXISTS scope_lookup ON prediction(pool,forecast);
            """)
            for seq, g, t, r, at, labels in db.execute("""
                SELECT seq,pool,thread,request,at_ns,labels FROM verdict JOIN prediction USING(id)
                ORDER BY seq"""):
                self._votes.add(g, t, r, json.loads(labels))
                self._epoch = max(at, self._epoch)
        self._worker = Thread(target=self._drain, name="intent-feedback", daemon=True)
        self._worker.start()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=1.0)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _persist(self, sql, row):
        with closing(self._connect()) as db, db:
            db.execute(sql, row)

    def _drain(self):
        while True:
            task = self.queue.get()
            try:
                if task is None:
                    return
                self._persist(*task)
            except (sqlite3.Error, OSError, ValueError, OverflowError):
                self.failed += 1
            finally:
                self.queue.task_done()

    def _submit(self, sql, row):
        if not self._closed:
            try:
                self.queue.put_nowait((sql, row))
                return True
            except Full:
                pass
        self.dropped += 1
        return False

    def predict(self, scope, rubric, family, packet, *, active):
        if active is not True or self._closed:
            return Ticket("", 0, {}, False, "inactive")
        group = _group(scope, rubric, family, packet.action)
        thread = digest(scope.thread)
        if not self._guard.acquire(False):
            self.dropped += 1
            return Ticket("", 0, {}, False, "busy")
        try:
            now, epoch = self.clock(), self._epoch
            if now <= epoch:
                self.dropped += 1
                return Ticket("", now, {}, False, "clock")
            events = self._votes.snapshot(group, thread, packet.request_id)
            key = uuid4().hex
            ok = self._submit("INSERT INTO prediction VALUES(?,?,?,?,?,?,?,?,?)",
                              (key, group, thread, packet.request_id, packet.binding, now, epoch,
                               json.dumps(events, allow_nan=False), scope.cohort))
            return Ticket(key, now, events if ok else {}, ok, "" if ok else "overflow")
        finally:
            self._guard.release()

    def deliver(self, ticket, answer):
        if not ticket.recorded:
            return Delivery("", "", False)
        if not isinstance(answer, bytes) or not answer.strip():
            raise ValueError("missing actual delivery")
        proof = digest([ticket.key, sha256(answer).hexdigest()])
        now = self.clock()
        if not self._guard.acquire(False):
            self.dropped += 1
            return Delivery(ticket.key, proof, False)
        try:
            ok = now >= ticket.forecast_ns and self._submit(
                "INSERT INTO delivery VALUES(?,?,?)", (ticket.key, proof, now))
        finally:
            self._guard.release()
        return Delivery(ticket.key, proof, ok)

    @_serialized
    def review(self, scope, rubric, family, packet, delivery, observations, *,
               source_id, confirmed):
        """Trusted evaluator only. One final review per task, even after restart.

        Use finalize_window separately for delayed corrections. The host authenticates source IDs and event provenance.
        """
        if (not isinstance(source_id, str) or not source_id.strip() or confirmed is not True
                or self._closed or not delivery.recorded):
            raise ValueError("need a verified source and delivery")
        group = _group(scope, rubric, family, packet.action)
        labels = rubric.labels(observations)
        if not labels:
            raise ValueError("no outcome observed")
        self.queue.join()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT thread,request,at_ns FROM prediction JOIN delivery USING(id)
                WHERE id=? AND proof=? AND pool=? AND binding=? AND cohort=? AND forecast<=at_ns""",
                (delivery.key, delivery.proof, group, packet.binding, scope.cohort)).fetchone()
            now = self.clock()
            if not row or row[2] > now or row[0] != digest(scope.thread) or row[1] != packet.request_id:
                raise ValueError("delivery or time mismatch")
            db.execute("INSERT INTO verdict(id,source,at_ns,labels,corrections) VALUES(?,?,?,?,?)",
                       (delivery.key, digest([scope.owner, source_id]), now, json.dumps(labels), None))
            db.commit()
            with self._guard:
                self._votes.add(group, row[0], packet.request_id, labels)
                self._epoch = max(self._epoch, now)
        return labels

    def coverage(self, scope, rubric, family, action):
        """Off-path reconciliation. Unobserved outcomes and corrections remain missing."""
        group = _group(scope, rubric, family, action)
        self.queue.join()
        with closing(self._connect()) as db:
            rows = db.execute("""SELECT p.id,d.proof,d.at_ns,v.labels,w.count,p.snapshot
                FROM prediction p LEFT JOIN delivery d USING(id) LEFT JOIN verdict v USING(id)
                LEFT JOIN feedback_window w USING(id) WHERE p.pool=? ORDER BY p.forecast""", (group,)).fetchall()
        now = self.clock()
        stats = {k: dict(predicted=0, reviewed=0, paired=0, successes=0, brier_sum=0.) for k in EVENTS}
        counts = []
        for key, proof, at, raw, count, snapshot in rows:
            labels = json.loads(raw) if raw else {}
            if count is not None:
                counts.append(count)
            for k, event in json.loads(snapshot).items():
                p = event["probability"]
                st = stats[k]
                st["predicted"] += int(p is not None)
                st["reviewed"] += int(k in labels)
                if k in labels and p is not None:
                    st["paired"] += 1
                    st["successes"] += int(labels[k])
                    st["brier_sum"] += (p-labels[k])**2
        return dict(total=len(rows), delivered=sum(bool(row[1]) for row in rows),
                    reviewed=sum(row[3] is not None for row in rows), events=stats,
                    mature=sum(row[2] is not None and row[2]+WEEK <= now for row in rows),
                    observed_windows=len(counts), corrections=sum(counts) if counts else None)

    @_serialized
    def close(self):
        if not self._closed:
            with self._guard:
                self._closed = True
            self.queue.put(None)
            self._worker.join()
        return dict(failed=self.failed, dropped=self.dropped)


@dataclass(frozen=True)
class Run:
    answer: bytes
    forecast: Ticket
    delivery: Delivery


def dispatch(native, packet, monitor, scope, rubric, family, *, active):
    """Run an already admitted packet once. Never retry an effect after a monitor error."""
    if not isinstance(packet, Packet) or packet.binding != digest([
        scope.owner, scope.thread, scope.project, scope.as_of, scope.model, scope.version,
        scope.cohort, sha256(packet.body).hexdigest()
    ]):
        raise ValueError("packet does not belong to this request")
    try:
        forecast = monitor.predict(scope, rubric, family, packet, active=active)
    except Exception as exc:
        forecast = Ticket("", 0, {}, False, type(exc).__name__)
    answer = native(packet.body)
    try:
        delivery = monitor.deliver(forecast, answer)
    except Exception:
        delivery = Delivery(forecast.key, "", False)
    return Run(answer, forecast, delivery)
