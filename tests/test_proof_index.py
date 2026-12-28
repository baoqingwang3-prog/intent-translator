import json
from dataclasses import replace
import unittest

from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.checked_delivery import plan
from intent_translator_mcp.proof_index import index, run_indexed, expand
from intent_translator_mcp.passive import EvidenceGap


def wire(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("private", "th", "project", "model", "ver", "replay", 50)
        text = "复核计数。保留隔离条件。"
        fact = "首轮计数为二。\n第二轮计数为三。"
        src = Source("a", fact, "project", "th", 23, digest(["project", "th", "a", 23, fact]))
        body = dict(original=text, prior="", constraints=[], evidence=dict(facts={"a": fact}, comparisons={}))
        self.plan = plan(wire(body), scope=self.scope, admitted=True, original=text,
                         prior="", offset=0, sources=[src])
        self.idx = index(self.plan, offset=0, scope=self.scope, admitted=True)
        self.reply = dict(goal="复核计数", answer="第二轮计数为三。\n隔离尚未核对。",
                          account={"u0": "E1", "u1": "U2"}, pointers={"s0": "2@1"})
        self.kw = dict(scope=self.scope, monitor=None, rubric=None, family="audit", active=True, admitted=True)

    def test_exact_text(self):
        inp = json.loads(self.idx.bound.packet.body)
        self.assertEqual("".join(inp["evidence"]["facts"]["s0"]["passages"].values()),
                         dict(self.plan.evidence)["a"])
        self.assertEqual(inp["original"], dict(self.plan.fields)["original"])
        expanded, _ = expand(self.idx, wire(self.reply))
        self.assertEqual(json.loads(expanded)["citations"][0]["quote"], "第二轮计数为三。")
        self.assertEqual(len(self.idx.schema()["properties"]["account"]["required"]), 2)

    def test_one_delivery(self):
        calls = []
        def native(b):
            calls.append(b)
            return wire(self.reply)
        run, receipt = run_indexed(native, self.idx, **self.kw)
        self.assertEqual(len(calls), 1)
        self.assertEqual(run.answer.decode(), self.reply["answer"])
        self.assertEqual(receipt["coverage"]["unresolved"], [1])
        self.assertEqual(receipt["unaccounted_sources"], [])
        self.assertTrue(receipt["needs_review"])
        self.assertIsNone(receipt["semantic_acceptance"])

    def test_no_substitution(self):
        with self.assertRaises(PermissionError):
            index(self.plan, offset=0, scope=replace(self.scope, thread="other"), admitted=True)
        with self.assertRaises(EvidenceGap):
            index(self.plan, offset=0, scope=self.scope, admitted=True, budget=1)
        with self.assertRaises(EvidenceGap):
            expand(replace(self.idx, sources=()), wire(self.reply))
        for k in ("account", "pointers"):
            with self.assertRaises(EvidenceGap):
                expand(self.idx, wire(dict(self.reply, **{k: {}})))
        with self.assertRaises(EvidenceGap):
            expand(self.idx, wire(dict(self.reply, answer="")))

    def test_cannot_invent_line_or_citation(self):
        for pointer in ("0", "1@8", "9@1", "2@0", "2.0@1"):
            self.reply["pointers"]["s0"] = pointer
            _, receipt = run_indexed(lambda _: wire(self.reply), self.idx, **self.kw)
            self.assertTrue(receipt["needs_review"])
            self.assertEqual(receipt["unaccounted_sources"], ["a"])
            self.assertEqual(receipt["coverage"]["missing"], [0])
        self.reply["account"]["u0"] = "U0"
        _, receipt = run_indexed(lambda _: wire(self.reply), self.idx, **self.kw)
        self.assertTrue(receipt["needs_review"])
        self.assertEqual(receipt["coverage"]["missing"], [0])

    def test_many_to_many(self):
        self.reply["answer"] = "第一次只有二个。\n第二次三个。\n两轮差一个。"
        self.reply["account"] = {"u0": "E3", "u1": "E1"}
        self.reply["pointers"]["s0"] = "1@1,2@2,1@3,2@3"
        _, r = run_indexed(lambda _: wire(self.reply), self.idx, **self.kw)
        self.assertEqual(len(r["quotes"]), 2)
        self.assertEqual(len(r["index"]["source_lines"]), 4)
        self.assertEqual(r["coverage"]["bindings"][0]["citations"], [0, 1])
        self.reply["pointers"]["s0"] = "1@1,1@1"
        _, r = run_indexed(lambda _: wire(self.reply), self.idx, **self.kw)
        self.assertTrue(r["index"]["invalid"])
