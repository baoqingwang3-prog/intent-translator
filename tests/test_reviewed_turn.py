"""No real profile, external model, or system change required."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intent_translator_mcp import server, __version__
from intent_translator_mcp.core import IntentCompiler
from intent_translator_mcp.models import CompileRequest
from intent_translator_mcp.reliability import Ledger, Scope
from intent_translator_mcp.reviewed_turn import Rubric, ReviewedTurn, measured


class ReviewedTurnTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ledger = Ledger(self.root / "test.sqlite")
        (self.root / "mcp").mkdir()
        manifest = {"version": __version__, "command": sys.executable}
        (self.root / "mcp/current.json").write_text(json.dumps(manifest), encoding="utf8")
        skill = Path(__file__).resolve().parents[1] / "skills/intent-translator"
        env = patch.dict(os.environ, {"INTENT_TRANSLATOR_HOME": str(self.root),
                                      "INTENT_TRANSLATOR_SKILL_DIR": str(skill),
                                      "INTENT_TRANSLATOR_DATA_DIR": str(self.root),
                                      "INTENT_TRANSLATOR_MEMORY_DB": str(self.root / "none.db"),
                                      "INTENT_TRANSLATOR_PROFILE": str(self.root / "none.json")})
        env.start()
        self.addCleanup(env.stop)
        self.base = IntentCompiler(registry=dict(skills=[], errors=[]), entrypoint="mcp",
                                   profile={"language": "zh-CN", "memory": {"adapter": "none"}},
                                   profile_exists=True)
        self.rubric = Rubric("1", (("understanding", ("goal", "object", "negation")),
                                    ("acceptance", ("deliverable", "negation"))))

    def turn(self, t, q, family="a"):
        scope = Scope("anon", t, "p", "demo", "v1", "replay", 20)
        return ReviewedTurn(self.ledger, scope, self.rubric, family, q)

    def test_partial_observation(self):
        bits = dict(goal=True, object=True, negation=True, deliverable=None)
        self.assertEqual(self.rubric.labels(bits), dict(understanding=True))
        bits["negation"] = False
        self.assertEqual(self.rubric.labels(bits), dict(understanding=False, acceptance=False))
        with self.assertRaises(ValueError):
            self.rubric.labels(dict(bits, extra=True))

    def test_binding(self):
        q = CompileRequest(utterance="只核对表格，不要发邮件", semantic_mode="off")
        turn = self.turn("a", q)
        with self.assertRaises(ValueError):
            turn.compile(self.base, CompileRequest(utterance="发邮件"))
        with self.assertRaises(ValueError):
            turn.deliver("anything")
        with measured(turn):
            with self.assertRaises(ValueError):
                with measured(turn):
                    pass
        with self.assertRaises(ValueError):
            self.turn("t", CompileRequest(utterance="继续", context="outside")).compile(
                self.base, CompileRequest(utterance="继续", context="outside"))

    def test_scoped_compact_mcp(self):
        q = CompileRequest(utterance="概括甲文", semantic_mode="off")
        other = CompileRequest(utterance="概括乙文", semantic_mode="off")
        with patch.object(server, "compiler", return_value=self.base):
            baseline = server.intent_compile(q)
            with measured(self.turn("thread", q)) as host:
                first = server.intent_compile(q)
                self.assertIsNone(first["confidence"])
                self.assertEqual(first["risk"], baseline["risk"])
                self.assertIn("events", first["confidence_calibration"])
                with self.assertRaises(ValueError):
                    server.intent_compile(q)
            self.assertIsNone(self.base.evidence_session)
            self.assertEqual(server.intent_compile(q)["confidence"], baseline["confidence"])
            receipt = host.deliver("a real host supplies its actual output here")
            observations = dict(goal=True, object=True, negation=True, deliverable=False)
            with self.assertRaises(ValueError):
                host.review("forged", observations, source_id="r", confirmed=True)
            with self.assertRaises(ValueError):
                host.review(receipt, observations, source_id="r", confirmed=False)
            host.review(receipt, observations, source_id="r", confirmed=True)
            with measured(self.turn("second", other)):
                next_result = server.intent_compile(other)
                self.assertEqual(next_result["confidence"], .75)
                events = next_result["confidence_calibration"]["events"]
                self.assertEqual(events["acceptance"]["probability"], .25)
            with measured(self.turn("third", other, family="new")):
                self.assertIsNone(server.intent_compile(other)["confidence"])


    def test_probability_neither_authorizes_nor_penalizes(self):
        for i, text in enumerate(["删除目录里的文件", "把草稿发给客户", "只读核对数字", "继续"]):
            req = CompileRequest(utterance=text, semantic_mode="off")
            baseline = self.base.compile(req)
            turn = self.turn("thread" + str(i), req)
            result = turn.compile(self.base, req)
            # A fresh confirmation challenge is intentionally unique per call.
            for item in (result, baseline):
                risk = item["risk"]
                challenge = risk.pop("confirmation_challenge", None)
                risk["issued"] = bool(challenge)
            self.assertEqual(result["risk"], baseline["risk"])
            self.assertEqual(result["clarification_required"], baseline["clarification_required"])
            self.assertIsNone(result["confidence"])
            self.assertEqual(result["confidence_calibration"]["authority"], "advisory_only")

    def test_profile_metrics_cannot_buy_confidence(self):
        q = CompileRequest(utterance="继续", pending_action="只读核对报告数字", semantic_mode="off")
        snapshots = []
        for value in [0.0, 1.0]:
            self.base.profile["evaluation_metrics"] = dict(route_accuracy=value, candidate_hit_rate=value)
            output = self.turn("z", q).compile(self.base, q)
            snapshots.append(output["confidence_calibration"])
        self.assertEqual(*snapshots)

    def test_incomplete_installation_cannot_take_credit(self):
        (self.root / "mcp/current.json").unlink()
        q = CompileRequest(utterance="概括本段", semantic_mode="off")
        turn = self.turn("t", q)
        forecast = turn.compile(self.base, q)
        self.assertFalse(forecast["runtime_status"]["active"])
        self.assertIsNone(forecast["confidence"])
        receipt = turn.deliver("sample")
        with self.assertRaises(ValueError):
            turn.review(receipt, dict(goal=True, object=True, negation=True, deliverable=True),
                        source_id="unverified", confirmed=True)
