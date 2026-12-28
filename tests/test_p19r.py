"""Offline functional and adversarial tests. No private fixtures or native model."""
import json
from dataclasses import replace
from hashlib import sha256
import unittest

from intent_translator_mcp.checked_delivery import plan, check_artifact
from intent_translator_mcp.claim_check import audit, compare, partition
from intent_translator_mcp.cohort_proof import Inventory, Extract
from intent_translator_mcp.continuity import Event, History
from intent_translator_mcp.grounded import compact, check, run
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import Scope, Source, digest
from intent_translator_mcp.inline_evidence import InlineComparison, check_inline


def encode(v):
    return json.dumps(v, ensure_ascii=False).encode()


SCOPE = Scope("local", "t", "A", "M", "v", "replay", 50)
PERMS = dict(scope=SCOPE, admitted=True)
PANEL = dict(project="A", source="audit", metrics=["n","err"], columns="n/err",
             reference="A",candidate="B",parallel_groups=False,constant=["n"],
             pools=dict(west=dict(control="x",intervention="y")),
             rows=dict(x="10/0.999999999999999999999999",y="10/1"))
NOW = "那它怎么处理"
PREV = "沿用原来的限制"


def make(*, prior=PREV, table=True, extra=None, **opts):
    facts = {"observed":"甲组共有12个。\n\n乙组共有12个。", "plan":"拟观察18个。"}
    if prior:
        facts["history"] = prior
    comparisons = {}
    if table:
        comparisons["panel"] = check_inline(InlineComparison.model_validate(PANEL))["table"]
        facts["panel"] = encode(PANEL).decode()
    src = [Source(k,v,"A","t",30,digest(["A","t",k,30,v]))for k,v in facts.items()]
    raw = encode(dict(original=NOW,prior=prior,constraints=[],evidence=dict(facts=facts,comparisons=comparisons),
                      **(extra or {})))
    p = plan(raw,offset=0,sources=src,original=NOW,prior=prior,panels=tuple(comparisons),**PERMS)
    return compact(p,offset=0,roles={"plan":"method"},**PERMS,**opts)


def state():
    h = History.start(SCOPE,"T")
    for i,(actor,text) in enumerate([("user","只有核对完成才结案。"),("proposal","立即删除原稿。"),
                                    ("observation","引述：立即支付"),("user",PREV)],1):
        h = h.append(SCOPE,"T",Event(i,i,actor,text),admitted=True)
    return h


class TestContinuity(unittest.TestCase):
    def test_resume(self):
        a = state()
        text, fingerprint = a.checkpoint()
        b = History.restore(text,SCOPE,"T",expected=fingerprint,admitted=True)
        self.assertEqual(a,b)
        data = make(history=b,task="T")
        prompt = data.bound.packet.body.decode()
        self.assertIn("只有核对完成才结案",prompt)
        self.assertNotIn("立即支付",prompt)
        self.assertEqual(prompt.count(PREV),1)

    def test_edited_history(self):
        text, fingerprint = state().checkpoint()
        with self.assertRaises(EvidenceGap):
            History.restore(text.replace(b"user",b"proposal"),SCOPE,"T",expected=fingerprint,admitted=True)

    def test_wrong_scope(self):
        for scope in (replace(SCOPE,thread="z"),replace(SCOPE,project="x"),
                      replace(SCOPE,owner="other"),replace(SCOPE,cohort="live"),replace(SCOPE,as_of=2)):
            with self.subTest(scope=scope), self.assertRaises(EvidenceGap):
                state().check(scope,"T")
        with self.assertRaises(EvidenceGap):
            make(history=state(),task="wrong")
        with self.assertRaises(EvidenceGap):
            make(history=state(),task="T",prior="unrelated")

    def test_budget(self):
        with self.assertRaises(EvidenceGap):
            make(history=state(),task="T",history_budget=20)
        w = state().window(SCOPE,"T",prior=PREV,budget=130,admitted=True)
        self.assertEqual(w.omitted,(2,))
        self.assertIn("incomplete_proposals",w.audit([])["issues"])

    def test_order(self):
        for e in [Event(3,3,"user","a"),Event(5,55,"user","b"),
                  Event(5,1,"user","c"),Event(5,5,"system","bad")]:
            with self.subTest(e=e), self.assertRaises(EvidenceGap):
                state().append(SCOPE,"T",e,admitted=True)

    def test_revision_is_host_bound(self):
        e=Event(5,10,"user","撤销第一项",(1,))
        with self.assertRaises(PermissionError):
            state().append(SCOPE,"T",e,admitted=True)
        with self.assertRaises(PermissionError):
            state().append(SCOPE,"T",replace(e,actor="proposal"),admitted=True,confirmed_revision=True)
        new=state().append(SCOPE,"T",e,admitted=True,confirmed_revision=True)
        self.assertNotIn(1,[x.ordinal for x in new.active()])
        self.assertEqual(new.events[0],state().events[0])
        with self.assertRaises(EvidenceGap):
            new.append(SCOPE,"T",replace(e,ordinal=6),admitted=True,confirmed_revision=True)

    def test_cited_proposal_not_a_grant(self):
        r=make(history=state(),task="T")
        _,trace=check(r,encode(dict(goal="试验",answer="未执行",references=[
            dict(turn=2,anchor="删除原稿"),dict(turn=1,anchor="根本没写过")])),append=True,**PERMS)
        self.assertFalse(trace["authorizes"])
        self.assertEqual(trace["antecedents"]["links"][0][-1],"proposal")
        self.assertTrue(trace["antecedents"]["issues"])


class TestNative(unittest.TestCase):
    def test_daily(self):
        raw=encode(dict(original=NOW,prior="",constraints=[],evidence=dict(facts={})))
        bundle=plan(raw,offset=0,sources=[],original=NOW,prior="",**PERMS)
        req=compact(bundle,offset=0,**PERMS)
        self.assertEqual(json.loads(req.bound.packet.body),{"original":NOW})
        out,trace=check(req,encode(dict(goal="核实",answer="尚待确认")),append=False,**PERMS)
        self.assertEqual(out.decode(),"尚待确认")
        self.assertIsNone(trace["semantic_acceptance"])

    def test_request_tampering_and_omissions(self):
        p=make()
        with self.assertRaises(EvidenceGap):
            make(extra=dict(token_budget=20))
        changed=replace(p,passages=p.passages[::-1])
        with self.assertRaises(EvidenceGap):
            check(changed,b"{}",append=True,**PERMS)
        with self.assertRaises(PermissionError):
            check(p,b"{}",append=True,scope=replace(SCOPE,project="B"),admitted=True)

    def test_once(self):
        calls=[]
        p=make()
        def once(payload):
            calls.append(payload)
            return encode(dict(goal=NOW,answer="甲组共有12个。【1】"))
        run_result,receipt=run(once,p,monitor=None,rubric=None,family="research",active=True,append=True,**PERMS)
        self.assertEqual(calls,[p.bound.packet.body])
        self.assertEqual(check_artifact(p.bound,run_result.answer,expected=receipt["final"]),{"panel":2})
        self.assertIn("来源位置",run_result.answer.decode())
        self.assertIsNone(receipt["semantic_acceptance"])

    def test_host_scope_before_model(self):
        calls=[]
        with self.assertRaises(PermissionError):
            run(calls.append,make(),scope=SCOPE,admitted=False,monitor=None,rubric=None,family="x",active=True)
        self.assertFalse(calls)

    def test_direction(self):
        for symbol,status in [("+","supported"),("-","contradicted"),("=","contradicted")]:
            args=dict(project="A",source="audit",pool="west",metric="err",relation=symbol)
            r=compare(encode(PANEL).decode(),**args)
            self.assertEqual(r["status"],status)
            self.assertEqual(r,compare(encode(PANEL),**args))
            self.assertEqual(r["delta"],"0.000000000000000000000001")
        for key in ["project","source","pool","metric","relation"]:
            with self.subTest(key=key), self.assertRaises(EvidenceGap):
                compare(encode(PANEL).decode(),**(args|{key:"x"}))
        with self.assertRaises(EvidenceGap):
            compare(encode(PANEL|{"parallel_groups":True}).decode(),**args)

    def test_bad_citation_is_visible(self):
        p=make()
        for mark in ["4:west:err:-","3:west:err:+","4:east:err:+"]:
            b,t=check(p,encode(dict(goal=NOW,answer="核对【"+mark+"】")),append=True,**PERMS)
            self.assertIn("无法核实",b.decode())
            self.assertTrue(t["needs_review"])
            self.assertNotEqual(t["comparisons"][0]["status"],"supported")

    def test_unfounded_paraphrase(self):
        p=make()
        text="两组都是同一批12个样本【1,2】\n已观察18个【3】\n增加了12%【1】\n新观察12个【700】"
        _,t=check(p,encode(dict(goal=NOW,answer=text)),append=True,**PERMS)
        lines=t["claims"]["lines"]
        self.assertIn("shared_number",lines[0]["issues"])
        self.assertIn("not_outcome_evidence",lines[1]["issues"])
        self.assertIn("12%",lines[2]["unmatched"])
        self.assertIn("unknown_pointer",lines[3]["issues"])
        self.assertIsNone(t["claims"]["semantic_acceptance"])

    def test_source_changed(self):
        with self.assertRaises(EvidenceGap):
            audit("甲【1】",partition("x","甲组12个"),{"x":"甲组14个"},{})


class TestCohorts(unittest.TestCase):
    def table(self, data):
        raw=data.encode()
        spec=Extract("csv",sha256(raw).hexdigest(),1,"A","t",("parent","id"))
        inv=Inventory.bind(SCOPE,"measurements",("part","sample"),(spec,),admitted=True)
        return inv.load("csv",raw,**PERMS)

    def test_equal_sizes_distinct_members(self):
        t=self.table("parent,id,x,y\nA,1,1,0\nB,1,0,1")
        a,b=t.cohort("x"),t.cohort("y")
        self.assertEqual(a.prove("count",1)["status"],"supported")
        self.assertEqual(a.prove("same",b)["status"],"contradicted")
        self.assertEqual(a.prove("disjoint",b)["status"],"supported")
        self.assertEqual(t.cohort().minus(b).prove("same",a)["status"],"supported")
        with self.assertRaises(EvidenceGap):
            a.prove("same",replace(b,lineage="other"))

    def test_unknown_is_not_zero(self):
        for raw in ["parent,id,x\nA,1,","parent,id,x\nA,1,1\nA,1,0","parent,id,x,x\nA,1,0,1",
                    "parent,id,x\nA,,0","parent,x\nA,1","parent,id,x\nA,0,0 | 1"]:
            with self.subTest(raw=raw),self.assertRaises(EvidenceGap):
                self.table(raw).cohort("x")


class TestIndependentReview(unittest.TestCase):
    def setUp(self):
        from intent_translator_mcp.evidence_review import review, Selection, Question
        raw = b"parent,id,x,y\nA,1,1,0\nB,1,0,1"
        spec = Extract("csv", sha256(raw).hexdigest(), 1, "A", "t", ("parent", "id"))
        inv = Inventory.bind(SCOPE, "archive", ("part", "sample"), (spec,), admitted=True)
        self.artifact = "待查两个集合是否重合".encode()
        self.fn = review
        a, b = Selection("csv", "x"), Selection("csv", "y")
        self.kw = dict(**PERMS, inventory=inv, materials={"csv": raw},
                       expected=sha256(self.artifact).hexdigest(), questions=(
                           Question("x", a, "count", 1), Question("y", b, "count", 1),
                           Question("xy", a, "same", b),
                           Question("rest", Selection("csv", None, "x"), "same", b)))

    def test_no_model_rewrite(self):
        log = self.fn(self.artifact, **self.kw)
        self.assertEqual(log["delivery"], self.kw["expected"])
        self.assertEqual(log["checked_sources"], ["csv"])
        self.assertEqual(log["proofs"]["xy"]["status"], "contradicted")
        self.assertEqual(log["proofs"]["rest"]["status"], "supported")
        self.assertIsNone(log["semantic_acceptance"])
        self.assertFalse(log["authorizes"])

    def test_changed_inputs(self):
        for kw in (dict(expected="wrong"), dict(materials={}), dict(materials={"csv": b"new"}),
                   dict(questions=self.kw["questions"]*2), dict(questions=())):
            with self.subTest(kw=kw), self.assertRaises(EvidenceGap):
                self.fn(self.artifact, **(self.kw | kw))
        for kw in (dict(scope=replace(SCOPE, project="B")), dict(admitted=False)):
            with self.assertRaises(PermissionError):
                self.fn(self.artifact, **(self.kw | kw))


class TestContingency(unittest.TestCase):
    def setUp(self):
        from intent_translator_mcp.contingency import crosscheck, Layout, Population
        self.doc = dict(rows=[
            dict(n=10, cells={"a": 2, "b": 3, "ab": 5}),
            dict(n=10, cells={"a": 1, "b": 2, "ab": 7})])
        self.raw = encode(self.doc)
        self.layout = Layout("A", "t", 21, sha256(self.raw).hexdigest(),
                             (Population("X", ("rows", 0)), Population("Y", ("rows", 1))),
                             "n", "cells", (("a", ("a",)), ("b", ("b",)), ("ab", ("a", "b"))))
        self.fn = crosscheck
        self.answer = "变化分别为5和7。\n项目【5,7】".encode()
        self.expected = sha256(self.answer).hexdigest()

    def test_axes(self):
        r = self.fn(self.raw, self.answer, layout=self.layout, expected=self.expected, **PERMS)
        self.assertEqual(r["rows"][0]["counts"], [7, 8, 5])
        self.assertEqual(r["rows"][1]["counts"], [8, 9, 7])
        self.assertEqual(len(r["inspect"]), 1)
        self.assertEqual(r["inspect"][0]["matches"], [["X", 5], ["Y", 7]])
        self.assertEqual(r["inspect"][0]["event"], ("a", "b"))
        self.assertIsNone(r["semantic_acceptance"])

    def test_invalid_cells(self):
        for data in ({"n": 11}, {"cells": {"a": True, "b": 9}},
                     {"cells": {"a": -1, "b": 11}}, {"cells": {"other": 10}}):
            raw = encode(dict(rows=[self.doc["rows"][0] | data, self.doc["rows"][1]]))
            with self.subTest(data=data), self.assertRaises(EvidenceGap):
                self.fn(raw, self.answer, layout=replace(self.layout, sha256=sha256(raw).hexdigest()),
                        expected=self.expected, **PERMS)

    def test_unauthorized_or_stale(self):
        for edits in (dict(at=60), dict(sha256="other"), dict(rows=self.layout.rows * 2)):
            with self.assertRaises(EvidenceGap):
                self.fn(self.raw, self.answer, layout=replace(self.layout, **edits), expected=self.expected, **PERMS)
        with self.assertRaises(PermissionError):
            self.fn(self.raw, self.answer, layout=replace(self.layout, thread="other"), expected=self.expected, **PERMS)
