import json
import unittest

from intent_translator_mcp.native_bridge import Requirement
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.verified_output import with_tables


class TableTests(unittest.TestCase):
    def setUp(self):
        self.s = Scope("u", "t", "x", "m", "1", "replay", 4)
        v = json.dumps(dict(project="x", source="sheet", columns="tp/fp", metrics=["tp","fp"],
                            constant=[], reference="a", candidate="b", parallel_groups=False,
                            pools={"dev": dict(control="a", intervention="b")},
                            rows={"a":"4/8","b":"6/3"}))
        self.args = dict(required=[Requirement("v",digest(v))], budget=2048, admitted=True,
                         sources=[Source("v",v,"x","t",1,digest(["x","t","v",1,v]))])

    def test_visible_missing_difference_exactly_once(self):
        calls = []
        fn = with_tables(lambda b: calls.append(b) or b"result", self.s, **self.args)
        text = fn(b"input")
        self.assertTrue(text.startswith(b"result"))
        self.assertIn(b"(-5)", text)
        self.assertEqual(calls, [b"input"])
        self.assertEqual(with_tables(lambda b: text, self.s, **self.args)(b"input"), text)

    def test_check_before_call(self):
        for args in [dict(sources=[]),dict(budget=1),dict(required=[Requirement("v","wrong")])]:
            with self.assertRaises(EvidenceGap):
                with_tables(self.fail, self.s, **{**self.args, **args})
        with self.assertRaises(PermissionError):
            with_tables(self.fail, self.s, admitted=False)
        plain = lambda b: b
        self.assertIs(with_tables(plain, self.s, admitted=True), plain)
