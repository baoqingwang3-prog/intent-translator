"""No model, network, private corpus or write access required."""
from dataclasses import replace
from hashlib import sha256
import json
import unittest

from intent_translator_mcp.checked_delivery import (
    plan, verify, check_artifact, run_checked, validate_limits, units)
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.inline_evidence import InlineComparison, check_inline


def encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("private", "s", "local", "M", "V", "replay", 50)
        self.raw = "同时保留限制条件"
        self.old = "如果数量相等，核对计数；若不符，返回上一个版本。"
        panel = dict(project="local", source="table", metrics=["n", "err"], columns="n/err",
                     reference="A", candidate="B", parallel_groups=False, constant=["n"],
                     pools={"dev": dict(control="a", intervention="b")},
                     rows={"a": "10/4.34", "b": "10/1.32"})
        self.table = check_inline(InlineComparison.model_validate(panel))["table"]
        self.facts = {"notes": "测量过程是隔离的。不存在重复样品。", "x": encode(panel).decode()}
        self.src = [Source(k, v, "local", "s", 42, digest(["local", "s", k, 42, v]))
                    for k, v in self.facts.items()]
        self.body = dict(original=self.raw, prior=self.old, constraints=[],
                         evidence=dict(facts=self.facts, comparisons={"x": self.table}))
        self.response = dict(answer="样本相等，误差减少。", goal="核对数据",
                             citations=[dict(source="notes", quote="不存在重复样品")])

    def make(self, **options):
        settings = dict(scope=self.scope, admitted=True, original=self.raw, prior=self.old,
                        offset=0, sources=self.src, panels=["x"])
        settings.update(options)
        return plan(encode(self.body), **settings)

    def test_delivery_round_trip(self):
        p = self.make()
        raw = encode(self.response)
        artifact, audit = verify(p, raw, request_hash=p.request_hash, append=True)
        self.assertEqual(check_artifact(p, artifact, expected=audit["final"]), {"x": 2})
        self.assertIn("(-3.02)", artifact.decode())
        self.assertTrue(audit["structural_checks"])
        self.assertIsNone(audit["semantic_acceptance"])
        self.assertEqual(audit["missing_before"], ["x"])
        self.assertEqual(audit["missing_after"], [])
        self.assertTrue(audit["unmatched_unit_indices"])
        self.response["answer"] = artifact.decode()
        self.assertEqual(verify(p, encode(self.response), request_hash=p.request_hash, append=True)[0], artifact)

    def test_scope_and_authority(self):
        for scope in (replace(self.scope, thread="s2"), replace(self.scope, project="bad"),
                      replace(self.scope, as_of=40)):
            with self.assertRaises(EvidenceGap):
                self.make(scope=scope)
        with self.assertRaises(PermissionError):
            self.make(admitted=False)
        with self.assertRaises(EvidenceGap):
            self.make(prior="")
        with self.assertRaises(EvidenceGap):
            self.make(original=self.raw+"。")
        with self.assertRaises(EvidenceGap):
            self.make(sources=self.src[:1])
        with self.assertRaises(EvidenceGap):
            self.make(panels=[])
        with self.assertRaises(EvidenceGap):
            self.make(budget=0)
        with self.assertRaises(EvidenceGap):
            self.make(appendix_limit=4)
        self.body["evidence"]["comparisons"]["x"] = self.table.replace("3.02", "0.02")
        with self.assertRaises(EvidenceGap):
            self.make()

    def test_false_or_missing_quote(self):
        p = self.make()
        for ref in [dict(source="notes", quote="测量过程不存在重复样品"),
                    dict(source="bad", quote="不存在重复样品"), dict(source="notes", quote="。")]:
            self.response["citations"] = [ref]
            _, audit = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
            self.assertFalse(audit["structural_checks"])
            self.assertEqual(audit["rejected"], [0])
            self.assertEqual(audit["unaccounted_sources"], ["notes"])

    def test_tampered_delivery(self):
        p = self.make()
        with self.assertRaises(EvidenceGap):
            verify(p, encode(self.response), request_hash="wrong", append=True)
        with self.assertRaises(EvidenceGap):
            verify(p, b'{"answer":"A","answer":"B","citations":[],"goal":"G"}', request_hash=p.request_hash)
        artifact, audit = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        with self.assertRaises(EvidenceGap):
            check_artifact(p, artifact + b"!", expected=audit["final"])
        for text in (self.table.replace("-3.02", "+3.02"), self.table.replace("4.34", "1.32"),
                     self.table.replace("dev", "train"), self.table.replace("err", "rate")):
            changed = replace(p, tables=(("x", text),))
            with self.assertRaises(EvidenceGap):
                check_artifact(changed, text.encode(), expected=sha256(text.encode()).hexdigest())

    def test_one_call(self):
        p = self.make()
        calls = []
        def once(body):
            calls.append(body)
            return encode(self.response)
        kw = dict(scope=self.scope, monitor=None, rubric=None, family="audit", active=True, append=True)
        with self.assertRaises(PermissionError):
            run_checked(once, p, admitted=False, **kw)
        self.assertEqual(calls, [])
        run, trace = run_checked(once, p, admitted=True, **kw)
        self.assertEqual(calls, [p.packet.body])
        self.assertEqual(sha256(run.answer).hexdigest(), trace["final"])

    def test_conditional_spans(self):
        t = "🔎若有“不要删除，测试”标签，先查 0.56；否则，不训练。"
        span = units("original", t)
        self.assertEqual("".join(t[a.start:a.end] for a in span), t)
        self.assertEqual(len(span), 4)
        self.assertEqual(span[1].branch, 0)
        self.assertEqual(span[3].branch, span[2].start)
        self.assertEqual(span[3].role, "限制候选")

    def test_source_anchoring(self):
        def veto(text, action):
            return [dict(type="prohibited-action", action=action, text=text)]
        with self.assertRaises(EvidenceGap):
            validate_limits("核查识别测试", veto("别测试", "测试"))
        with self.assertRaises(EvidenceGap):
            validate_limits("文档写着“别发布”", veto("别发布", "publish"))
        with self.assertRaises(EvidenceGap):
            validate_limits("别删除文件", veto("别删除文件", "upload"))
        with self.assertRaises(EvidenceGap):
            validate_limits("别删除文件", [])
        validate_limits("别删除文件", veto("别删除文件", "delete"))


    def test_quote_boundary_whitespace(self):
        p = self.make()
        self.response["citations"][0]["quote"] = " 不存在重复样品  "
        _, audit = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        self.assertEqual(audit["boundary_trimmed"], [0])
        self.assertEqual(audit["rejected"], [])
        self.response["citations"][0]["quote"] = "不存在 重复样品"
        _, audit = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        self.assertEqual(audit["rejected"], [0])

    def test_quoted_positions_are_unique(self):
        from intent_translator_mcp.checked_delivery import _quotes
        hit, bad = _quotes([dict(source="s", quote="12例")], {"s": "甲12例，乙12例"}, {})
        self.assertEqual((hit, bad), ([], [0]))

    def test_reading_audit_and_competing_results(self):
        from intent_translator_mcp.discourse import Reading, Link
        reading = Reading(relation="extend", links=[
            Link(span=self.raw, role="require", prior="核对计数", target="限制条件", guard="")])
        p = self.make(reading=reading)
        self.assertIn("核对关系", p.packet.body.decode())
        _, report = verify(p, encode(self.response), request_hash=p.request_hash)
        self.assertFalse(report["turn_semantics"]["authorizes"])
        self.response["turn_reading"] = reading.model_dump()
        with self.assertRaises(EvidenceGap):
            verify(p, encode(self.response), request_hash=p.request_hash)
        plain = self.make()
        _, audit = verify(plain, encode(self.response), request_hash=plain.request_hash)
        self.assertEqual(audit["turn_semantics"], report["turn_semantics"])

    def test_optional_account_pins_answer_and_citations(self):
        p = self.make(require_account=True)
        self.assertIn("逐段索引", p.packet.body.decode())
        _, report = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        self.assertEqual(report["coverage"]["missing"], list(range(len(p.segments))))
        self.assertTrue(report["needs_review"])
        ref = dict(unit=0, status="evidenced", passage="误差减少", citations=[0])
        self.response["coverage"] = [ref, ref, dict(ref, unit=1, citations=[4]),
                                     dict(ref, unit=2, passage="不存在的句子"),
                                     dict(ref, unit=3, citations=[]), dict(ref, unit=True)]
        _, report = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        self.assertEqual(report["coverage"]["invalid"], [1, 2, 3, 4, 5])
        self.assertEqual(report["coverage"]["bindings"][0]["span"], [5, 9])
        self.assertIsNone(report["semantic_acceptance"])
        self.response["answer"] = "误差减少，误差减少。"
        _, report = verify(p, encode(self.response), request_hash=p.request_hash)
        self.assertEqual(report["coverage"]["bindings"], [])

    def test_uncredited_source_pointers(self):
        from intent_translator_mcp.source_locations import locate
        self.assertFalse(locate("12.34%", {"a": "112.34%"}, ["a"])["a"])
        self.assertFalse(locate("12.34%", {"a": "-12.34%"}, ["a"])["a"])
        self.assertFalse(locate("12.34%", {"a": "12.34%", "b": "12.34%"}, ["a"])["a"])
        self.assertTrue(locate("12.34%", {"a": "结果是12.34%"}, ["a"])["a"])
        self.response["answer"] = "结果表明不存在重复样品。"
        self.response["citations"] = []
        p = self.make()
        _, r = verify(p, encode(self.response), request_hash=p.request_hash, append=True)
        self.assertTrue(r["review_locations"]["notes"])
        self.assertIn("notes", r["unaccounted_sources"])
        self.assertFalse(r["structural_checks"])
