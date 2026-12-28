from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from intent_translator_mcp.native_bridge import Requirement, reconcile, run_native
from intent_translator_mcp.passive import EvidenceGap, Monitor
from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.reviewed_turn import Rubric


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.s = Scope("local", "thread", "project", "model", "build", "replay", 12)
        self.plan = (Requirement("history", digest("prior text")), Requirement("table", digest("raw data")))
        self.packet = b'prefix\n{ "original":"continue", "prior":"prior text", "evidence": { "facts": { "table": "raw data" } } }'
        self.requests = []

    def supply(self, keys):
        self.requests.append(keys)
        return [Source(key, val, "project", "thread", 11, digest(["project", "thread", key, 11, val]))
                for key, val in [("history", "prior text"), ("table", "raw data"), ("irrelevant", "private")]]

    def check(self, data, approved=True, deps=None):
        return reconcile(self.s, data, admitted=approved, requirements=self.plan if deps is None else deps,
                         resolver=self.supply, offset=7, budget=90)

    def test_missing_only(self):
        result = self.check(self.packet)
        self.assertIs(result.body, self.packet)
        self.assertEqual(self.requests, [])
        short = self.packet.replace(b'prior text', b'')
        result = self.check(short)
        self.assertEqual(self.requests, [("history",)])
        self.assertTrue(result.body.startswith(short))
        self.assertEqual(result.body.count(b"raw data"), 1)
        self.assertEqual(result.body.count(b"prior text"), 1)
        self.assertNotIn(b"private", result.body)

    def test_deny_before_query(self):
        with self.assertRaises(PermissionError):
            self.check(b'not even JSON', False)
        for packet in [self.packet.replace(b"raw data", b"stale"),
                       self.packet.replace(b'"prior"', b'"prior":"bad","prior"'),
                       self.packet.replace(b'"table"', b'"history":"bad","table"'),
                       b'prefix\n[]']:
            with self.assertRaises(EvidenceGap):
                self.check(packet)
        self.assertEqual(self.requests, [])

    def test_resolver_cannot_substitute(self):
        plan = (replace(self.plan[0], content_digest=digest("other")),)
        with self.assertRaises(EvidenceGap):
            self.check(self.packet.replace(b'prior text', b''), deps=plan)

    def test_monitor_failure_is_advisory(self):
        with tempfile.TemporaryDirectory() as d:
            db = Monitor(Path(d)/"data.sqlite")
            seen = []
            def broken(*args, **kwargs):
                raise RuntimeError("injected outage")
            db.predict = broken
            db.deliver = broken
            try:
                r = run_native(lambda b: seen.append(b) or b"ok", self.packet,
                               scope=self.s, rubric=Rubric("v", (("understanding", ("goal",)),)),
                               family="default", monitor=db, admitted=True, active=True)
                self.assertEqual(seen, [self.packet])
                self.assertEqual(r.answer, b"ok")
                self.assertFalse(r.forecast.recorded)
                self.assertFalse(r.delivery.recorded)
            finally:
                db.close()
