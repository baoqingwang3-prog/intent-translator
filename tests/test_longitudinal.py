import itertools
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from intent_translator_mcp.stream_check import check_stream, diagnostic
from intent_translator_mcp.passive import Monitor, dispatch, prepare
from intent_translator_mcp.reliability import Scope
from intent_translator_mcp.reviewed_turn import Rubric


class SequentialCheck(unittest.TestCase):
    def test_bound_for_every_completion(self):
        stream = [(.8, True), (.3, None), (.9, None), (.1, False), (.6, None)]
        bound = diagnostic(stream)
        self.assertEqual(bound["possible_rate"], [.2,.8])
        self.assertEqual(bound["reviewed"], 2)
        for bits in itertools.product([True, False], repeat=3):
            fill = iter(bits)
            complete = diagnostic([(p, next(fill) if x is None else x) for p, x in stream])
            self.assertLessEqual(bound["log_peak_lower_bound"], complete["log_peak_lower_bound"]+1.e-12)

    def test_persistent_errors_in_either_direction(self):
        self.assertTrue(diagnostic([(.98, False)]*50)["warning"])
        self.assertTrue(diagnostic([(.02, True)]*50)["warning"])
        self.assertFalse(diagnostic([(.98, None)]*100)["warning"])
        self.assertFalse(diagnostic([(.5, False),(.5, True)]*100)["warning"])
        self.assertIsNone(diagnostic([])["observed_brier"])

    def test_first_forecast_not_first_available_label(self):
        with TemporaryDirectory() as d:
            monitor = Monitor(Path(d)/"test.db")
            rubric = Rubric("r1", (("understanding", ("source",)),))
            a = Scope("a", "thread", "p", "m", "v", "live", 10)
            b = replace(a, thread="second")
            try:
                for i, scope in enumerate([a,b,b]):
                    packet = prepare(scope, str(i).encode(), admitted=True)
                    out = dispatch(lambda raw: b"ok", packet, monitor, scope, rubric, "group", active=True)
                    if i != 1:
                        monitor.review(scope, rubric, "group", packet, out.delivery,
                                       dict(source=True), source_id=str(i), confirmed=True)
                stats = check_stream(monitor, b, rubric, "group", "pass")
                self.assertEqual((stats["threads"], stats["cold"], stats["missing"]), (2,1,1))
                self.assertEqual(stats["reviewed"], 0)
                self.assertFalse(stats["warning"])
            finally:
                monitor.close()
