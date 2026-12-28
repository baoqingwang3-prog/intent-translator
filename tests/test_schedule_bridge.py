"""Exercise the same isolated solver and checkpoint format used by the MCP host."""
import asyncio
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import subprocess

from intent_translator_mcp import schedule_bridge as bridge


def request():
    plan = dict(owner="local", origin=0, seconds_per_tick=60, horizon=90,
                goals={"g": dict(project="Demo", title="Practice", weight=1)},
                tasks=[dict(key="notes", goal="g", title="Notes", actor="ai", duration=20, deadline=90, value=1),
                       dict(key="review", goal="g", title="Review", actor="both", duration=15,
                            deadline=90, value=1, depends=["notes"]),
                       dict(key="mail", goal="g", title="Mail", actor="ai", duration=1,
                            deadline=90, value=1, action="external")])
    return bridge.Schedule(owner="local", plan=plan)


class ScheduleBridgeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "plans"
        store = patch.object(bridge, "plan_store", return_value=self.store)
        store.start()
        self.addCleanup(store.stop)

    @skipUnless(find_spec("ortools"), "optional planning dependency")
    def test_proposal_and_explicit_save(self):
        original = request()
        with patch.object(bridge, "plan_store", side_effect=AssertionError("stateless proposal")):
            result = asyncio.run(bridge.intent_schedule(original))
        self.assertFalse(self.store.exists())
        self.assertEqual(result["excluded"], {"mail": "authorization"})
        self.assertEqual([(t["start"], t["end"]) for t in result["planned"]], [(0, 20), (20, 35)])
        saved = asyncio.run(bridge.intent_save_schedule(original))
        key = saved.pop("checkpoint")
        self.assertEqual(result, saved)
        follow = bridge.Schedule(owner="local", checkpoint=key, replace_busy=[dict(actor="human", start=0, end=40)])
        new = asyncio.run(bridge.intent_schedule(follow))
        self.assertEqual(new["planned"][1]["start"], 40)
        self.assertTrue(new["assumes_all_unfinished"])
        self.assertEqual(len(list(self.store.iterdir())), 1)
        with self.assertRaises(ValueError):
            bridge.calculate(bridge.Schedule(owner="other", checkpoint=key), False)
        (self.store / (key + ".json")).write_bytes(b"{}")
        with self.assertRaises(ValueError):
            bridge.calculate(follow, False)

    def test_no_grants_or_mixed_sources(self):
        q = request()
        with self.assertRaises(ValueError):
            bridge.calculate(bridge.Schedule(owner="local", checkpoint="b"*64, plan=q.plan), True)
        q.plan.tasks[0].action = "read"
        q.plan.tasks[0].approved_read = True
        with self.assertRaises(ValueError):
            bridge.calculate(q, True)
        self.assertFalse(self.store.exists())

    def test_timeout_never_saves(self):
        with patch.object(bridge.subprocess, "run", side_effect=subprocess.TimeoutExpired("solver", 23)):
            with self.assertRaisesRegex(ValueError, "timed out"):
                bridge.calculate(request(), True)
        self.assertFalse(self.store.exists())
