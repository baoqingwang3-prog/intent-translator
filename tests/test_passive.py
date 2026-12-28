from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest

from intent_translator_mcp.feedback_window import Correction, finalize_window
from intent_translator_mcp.passive import EvidenceGap, Monitor, WEEK, dispatch, prepare
from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.reviewed_turn import Rubric


class PassiveTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "history.db"
        self.scope = Scope("owner", "a", "project", "model", "v1", "live", 42)
        self.rubric = Rubric("1", (("understanding", ("goal", "bound")), ("acceptance", ("result",))))
        self.now = 100
        self.monitor = self.new()
        self.packet = prepare(self.scope, b" native\n", admitted=True)

    def new(self, **opts):
        monitor = Monitor(self.path, clock=lambda: self.now, **opts)
        self.addCleanup(monitor.close)
        return monitor

    def run_one(self, scope=None, packet=None, native=lambda raw: b"response"):
        return dispatch(native, packet or self.packet, self.monitor, scope or self.scope,
                        self.rubric, "research", active=True)

    def review(self, output, ok=True, source="e1"):
        self.now += 1
        self.monitor.review(self.scope, self.rubric, "research", self.packet, output.delivery,
                            dict(goal=ok, bound=True, result=None), source_id=source, confirmed=True)
        self.now += 1

    def test_exact_bytes_and_no_permission_grant(self):
        seen = []
        out = self.run_one(native=lambda b: seen.append(b) or b"yes")
        self.assertEqual(seen, [b" native\n"])
        self.assertEqual(out.answer, b"yes")
        with self.assertRaises(PermissionError):
            prepare(self.scope, b"delete", admitted=False)
        with self.assertRaises(ValueError):
            self.run_one(replace(self.scope, project="other"))
        with self.assertRaises(ValueError):
            self.run_one(packet=replace(self.packet, body=b"other"))

    def test_only_required_evidence(self):
        def source(key, value):
            return Source(key, value, "project", "a", 10, digest(["project", "a", key, 10, value]))
        a, b = source("plan", "first"), source("other", "private")
        packet = prepare(self.scope, b"continue", admitted=True, missing=["plan"],
                         sources=[a, b], budget=200)
        self.assertTrue(packet.body.startswith(b"continue\n"))
        self.assertIn(b"first", packet.body)
        self.assertNotIn(b"private", packet.body)
        for group in [[b], [a, source("plan", "second")], [replace(a, at=56)], [replace(a, thread="wrong")]]:
            with self.assertRaises(EvidenceGap):
                prepare(self.scope, b"continue", admitted=True, missing=["plan"], sources=group, budget=200)
        with self.assertRaises(EvidenceGap):
            prepare(self.scope, b"continue", admitted=True, missing=["plan"], sources=[a], budget=2)

    def test_frozen_forecast_restart_and_no_raw_text(self):
        first = self.run_one()
        self.review(first)
        self.assertEqual(self.monitor.close(), dict(failed=0, dropped=0))
        self.assertNotIn(b" native\n", self.path.read_bytes())
        self.assertNotIn(b"response", self.path.read_bytes())
        self.monitor = self.new()
        self.assertIsNone(first.forecast.events["understanding"]["probability"])
        b = replace(self.scope, thread="b")
        for scope in [self.scope, replace(b, version="v2"), replace(b, cohort="replay"),
                      replace(b, model="other"), replace(b, owner="x"), b]:
            text = b" native\n" if scope == b else b"next"
            z = self.run_one(scope, prepare(scope, text, admitted=True))
            self.assertEqual(z.forecast.events["understanding"]["n"], 0)
        z = self.run_one(b, prepare(b, b"next", admitted=True))
        self.assertEqual(z.forecast.events["understanding"]["probability"], .75)
        self.assertIsNone(z.forecast.events["acceptance"]["probability"])

    def test_duplicate_review_and_wrong_proof(self):
        out = self.run_one()
        with self.assertRaises(ValueError):
            self.review(replace(out, delivery=replace(out.delivery, proof="wrong")))
        self.review(out)
        with self.assertRaises(sqlite3.IntegrityError):
            self.review(out, False, "another")
        with self.assertRaises(sqlite3.IntegrityError):
            self.review(self.run_one(), False)
        self.review(self.run_one(), False, "e2")
        b = replace(self.scope, thread="b")
        z = self.run_one(b, prepare(b, b"more", admitted=True))
        self.assertEqual(z.forecast.events["understanding"]["n"], 1)

    def test_no_retries(self):
        calls = []
        def failing(raw):
            calls.append(raw)
            raise OSError("native failure")
        with self.assertRaises(OSError):
            self.run_one(native=failing)
        self.assertEqual(len(calls), 1)
        self.monitor.close()
        out = self.run_one()
        self.assertEqual(out.answer, b"response")
        self.assertFalse(out.forecast.recorded)

    def test_blocked_storage_is_off_path(self):
        self.monitor.close()
        self.monitor = self.new(capacity=1)
        blocked, release = Event(), Event()
        def stalled(sql, row):
            blocked.set()
            release.wait(3)
            raise OSError("unavailable")
        self.monitor._persist = stalled
        try:
            result = self.run_one()
            self.assertEqual(result.answer, b"response")
            self.assertTrue(blocked.wait(2))
            calls = []
            for i in range(4):
                self.run_one(native=lambda b: calls.append(b) or b"ok")
            self.assertEqual(calls, [self.packet.body]*4)
            self.assertGreater(self.monitor.dropped, 0)
        finally:
            release.set()
        self.assertGreater(self.monitor.close()["failed"], 0)

    def test_atomic_correction_window(self):
        out = self.run_one()
        self.review(out)
        self.monitor.close()
        self.monitor = self.new()
        def status():
            return self.monitor.coverage(self.scope, self.rubric, "research", "pass")
        def finalize(events, full=True):
            return finalize_window(self.monitor, self.scope, self.rubric, "research",
                                   self.packet, out.delivery, source_id="user-review",
                                   start_ns=99, through_ns=self.now, events=events,
                                   uninterrupted=full, confirmed=True)
        self.assertIsNone(status()["corrections"])
        with self.assertRaises(ValueError):
            finalize([])
        self.now += WEEK
        valid = Correction("reply-1", out.delivery.proof, 103)
        for event in [replace(valid, proof="unrelated"), replace(valid, at_ns=99),
                      replace(valid, at_ns=100+WEEK)]:
            with self.assertRaises(ValueError):
                finalize([event])
        with self.assertRaises(ValueError):
            finalize([], False)
        with self.assertRaises(sqlite3.IntegrityError):
            finalize([valid, valid])
        self.assertIsNone(status()["corrections"])
        self.assertEqual(finalize([valid]), 1)
        self.assertEqual(status()["corrections"], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            finalize([])

    def test_absent_window_distinct_from_verified_zero(self):
        out = self.run_one()
        self.now += WEEK
        finalize_window(self.monitor, self.scope, self.rubric, "research", self.packet,
                        out.delivery, source_id="complete", start_ns=100, through_ns=self.now,
                        events=[], uninterrupted=True, confirmed=True)
        stats = self.monitor.coverage(self.scope, self.rubric, "research", "pass")
        self.assertEqual((stats["observed_windows"], stats["corrections"], stats["reviewed"]), (1, 0, 0))
