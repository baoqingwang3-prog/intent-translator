"""Regression checks for a trusted, local forecast clock and review boundary."""
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from intent_translator_mcp.local_policy import (
    acknowledge_recovery, autonomy_status, record_correct_restatement, record_misunderstanding,
)
from intent_translator_mcp.models import CompileRequest
from intent_translator_mcp.reliability import (
    EVENTS, EvidenceSession, Ledger, Scope, Source, digest, estimate,
)


class TestReliability(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = Ledger(self.root / "events.sqlite")
        self.scope = Scope("a", "t", "p", "model", "v1", "live", 20)
        self.strata = {k: digest(k) for k in EVENTS}

    def predict(self, thread, q, **kw):
        return self.db.forecast(replace(self.scope, thread=thread, **kw), digest(q), self.strata)

    def mark(self, f, y, source="x"):
        key = f["id"]
        out = self.db.seal(key, "reply")
        labels = {"understanding": y}
        receipt = dict(source_id=source, confirmed=True, digest=digest([key, out, labels, "live", source]))
        self.db.review(key, out, labels, receipt, cohort="live")

    def source(self, key="history", value="original project", at=1):
        return Source(key, value, "p", "t", at, digest(["p", "t", key, at, value]))

    def test_interval_limits(self):
        self.assertIsNone(estimate(0, 0)["probability"])
        self.assertEqual(estimate(3, 3)["probability"], .875)
        self.assertAlmostEqual(estimate(3, 3)["interval"][0], .438502968, places=7)
        self.assertGreater(estimate(99, 99)["probability"], .9)
        self.assertLess(estimate(0, 22)["probability"], .2)
        with self.assertRaises(ValueError):
            estimate(4, 3)

    def test_prequential_and_one_vote_per_thread(self):
        early = self.predict("z", "old")
        self.mark(self.predict("t", "a"), True)
        self.mark(self.predict("t", "b"), False, "second")
        self.assertEqual(early, self.predict("z", "old"))
        r = self.predict("z", "new")["events"]
        self.assertEqual(r["understanding"]["probability"], .75)
        self.assertIsNone(r["route"]["probability"])
        self.assertEqual(self.predict("t", "next")["events"]["understanding"]["n"], 0)

    def test_isolation(self):
        self.mark(self.predict("t", "x"), False)
        for field in ("version", "model", "owner", "cohort"):
            r = self.predict("z", "test", **{field: "replay"})
            self.assertEqual(r["events"]["understanding"]["n"], 0)
        self.assertEqual(self.predict("z", "x")["events"]["understanding"]["n"], 0)
        self.strata["understanding"] = digest("different")
        self.assertEqual(self.predict("z", "y")["events"]["understanding"]["n"], 0)

    def test_no_self_rating_or_reuse(self):
        f = self.predict("t", "x")
        key = f["id"]
        out = self.db.seal(key, "one")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.seal(key, "two")
        for value, cohort, status, art in [(True, "replay", True, out), (1, "live", True, out),
                                           (True, "live", False, out), (True, "live", True, "invalid")]:
            labels = {"understanding": value}
            proof = dict(source_id="s", confirmed=status, digest=digest([key, art, labels, cohort, "s"]))
            with self.assertRaises(ValueError):
                self.db.review(key, art, labels, proof, cohort=cohort)
        self.mark(self.predict("u", "a"), True)
        with self.assertRaises(sqlite3.IntegrityError):
            self.mark(self.predict("v", "b"), False)

    def test_invalid_runtime_abstains(self):
        self.mark(self.predict("z", "x"), True)
        invalid = self.db.forecast(self.scope, digest("y"), self.strata, valid=False)
        self.assertEqual(invalid["events"]["understanding"]["status"], "invalid_runtime")
        with self.assertRaises(ValueError):
            self.mark(invalid, True, "new")

    def test_context_provenance(self):
        s = self.source()
        es = EvidenceSession(self.db, self.scope, [
            self.source(value="。"), replace(s, project="q"), replace(s, thread="x"),
            self.source(at=21), replace(s, proof="fake"),
        ])
        self.assertEqual((es.context_state, es.excluded, es.bound_history()), ("none", 5, ""))
        es = EvidenceSession(self.db, self.scope, [s, self.source(value="different")])
        self.assertEqual((es.context_state, es.bound_history()), ("conflict", ""))

    def test_numeric_grounding_and_tool(self):
        data = dict(project="p", source="sheet", columns="tp", metrics=["tp"], constant=[],
                    reference="ref", candidate="new", parallel_groups=False,
                    pools={"dev": dict(control="a", intervention="b")}, rows={"a": "7", "b": "8"})
        src = self.source("panel", json.dumps(data))
        e = EvidenceSession(self.db, self.scope, [src], [("panel", data)])
        req = CompileRequest(utterance="核对")
        pr = e.prepare(req, None, [], dict(active=True), False)
        self.assertEqual(pr["tool"], "intent_evidence_check")
        self.assertEqual(pr["authority"], "advisory_only")
        for name in ["panel", "comparisons.panel", "evidence.comparisons.panel"]:
            a = e.audit(dict(citations=[dict(source=name, quote="7 → 8 (+1)")]))
            self.assertFalse(a["requires_review"])
            self.assertIsNone(a["semantic_correctness"])
        self.assertTrue(e.audit(dict(citations=[dict(source="panel", quote="99")]))["requires_review"])
        bad = EvidenceSession(self.db, self.scope, [src], [("panel", dict(data, rows={"a": "3", "b": "2"}))])
        self.assertEqual(bad.context_state, "conflict")
        self.assertFalse(bad.material()["comparisons"])

    def test_generic_diagnosis_requires_software_scope(self):
        name = "diagnosing-bugs"
        c = [dict(name=name, matched_terms=["diagnose-action-owner"])]
        self.assertEqual(EvidenceSession(self.db, self.scope).route(name, c), (None, []))
        s = EvidenceSession(self.db, self.scope, capabilities=["software"])
        self.assertEqual(s.route(name, c), (name, c))

    def test_reviewed_recovery(self):
        path = self.root / "policy.sqlite"
        for _ in range(2):
            record_misunderstanding(path, wrong="a", correct="b", scope="s")
        before = record_correct_restatement(path, scope="s")
        self.assertEqual(before["mode"], "cautious")
        for scope, flag in [("other", True), ("s", False)]:
            with self.assertRaises(ValueError):
                acknowledge_recovery(path, scope=scope, through=before["review_through"], confirmed=flag)
        after = record_correct_restatement(path, scope="s")
        with self.assertRaises(ValueError):
            acknowledge_recovery(path, scope="s", through=before["review_through"], confirmed=True)
        acknowledge_recovery(path, scope="s", through=after["review_through"], confirmed=True)
        self.assertEqual(autonomy_status(path, scope="s")["mode"], "normal")
        with self.assertRaises(ValueError):
            acknowledge_recovery(path, scope="s", through=after["review_through"], confirmed=True)
