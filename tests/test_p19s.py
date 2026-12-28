"""Negative controls and differential tests for the S host adapter."""
from dataclasses import replace
from hashlib import sha256
import json
import random
import unittest

from intent_translator_mcp import native_delivery as nd
from intent_translator_mcp.continuity import History, Event
from intent_translator_mcp.outcome import View, inspect, manifest, ledger, appendix
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import Scope, Source


scope = Scope("operator","thread","project","model","rev","replay",100)
access = dict(scope=scope, admitted=True)
raw = b"group,id,side,count\nA,01,E,15\nB,01,W,7\nA,02,E,3\nA,03,W,1"
key = sha256(raw).hexdigest()
view = View("experiment",key,"project","thread",85,("group","id"),("side",),("count",))
opts = dict(materials={key: raw}, views=(view,), **access)


def build_history():
    history = History.start(scope, "job")
    for i,(author,text) in enumerate([("user","只读。"),("proposal","旧方案，摘录而已。"),
                                     ("user","查甲组。"),("proposal","结果在这里。"),
                                     ("user","那乙呢？")], 1):
        history = history.append(scope, "job", Event(i,i,author,text), admitted=True)
    return history


def output(data):
    return json.dumps(dict(goal="核对",answer=data),ensure_ascii=False).encode()


class TestRecall(unittest.TestCase):
    def test_minimal(self):
        msg = "  看看这个　原版\n别乱动。"
        req = nd.plan(original=msg, **access, materials={})
        self.assertEqual(req.packet.body, msg.encode())
        self.assertFalse(req.recall)

    def test_adjacency_and_pin(self):
        h = build_history()
        rec = nd.Recall.dialogue("job",h,pins=(1,))
        rows, info = rec.select(h, **access)
        self.assertEqual(info["used"],[1,3,4,5])
        self.assertEqual([text for _,_,text in rows], [h.events[i].text for i in (0,2,3,4)])
        self.assertFalse(info["authorizes"])
        self.assertEqual(info["omitted"],[2])

    def test_new_goal(self):
        h = build_history()
        req = nd.plan(original="新的事",history=h,recall=nd.Recall.dialogue("job",h,resume=False),
                      materials={}, **access)
        self.assertEqual(req.packet.body, "新的事".encode())

    def test_reply_after_revision(self):
        h = build_history()
        h = h.append(scope,"job",Event(6,6,"user","只查丙。",(5,)),admitted=True,confirmed_revision=True)
        rec = nd.Recall.dialogue("job",h)
        rows, report = rec.select(h, **access)
        self.assertEqual(report["used"],[6])
        with self.assertRaises(EvidenceGap):
            replace(rec,pins=(5,)).select(h,**access)

    def test_missing_link(self):
        h = build_history()
        for rec in [nd.Recall("wrong"),nd.Recall("job",((2,5),)),nd.Recall("job",((4,0),)),
                    nd.Recall("job",pins=(True,)),nd.Recall("job",budget=1)]:
            with self.subTest(case=rec), self.assertRaises(EvidenceGap):
                rec.select(h,**access)

    def test_no_cross_scope(self):
        h = build_history()
        for changes in [dict(project="other"),dict(thread="new"),dict(owner="stranger"),
                        dict(cohort="live"),dict(as_of=1)]:
            with self.assertRaises(EvidenceGap):
                nd.Recall("job").select(h,scope=replace(scope,**changes),admitted=True)

    def test_mixed_provenance(self):
        with self.assertRaises(EvidenceGap):
            nd.plan(original="ok",context=[Source("note","only","project","other",1,"bad")],
                    materials={},**access)

    def test_foreign_plan_cannot_call(self):
        req = nd.plan(original="查明", **opts)
        calls = []
        for item in (replace(req, rows=()), replace(req, packet=replace(req.packet,body=b"changed")),
                     replace(req,views=())):
            with self.assertRaises(EvidenceGap):
                nd.run(calls.append,item,materials=opts["materials"],**access,
                       monitor=None,rubric=None,family="a",active=True)
        self.assertFalse(calls)


class TestLedger(unittest.TestCase):
    def test_equal_numbers_wrong_axis(self):
        lines = ledger(**opts)
        self.assertEqual(lines,("experiment · side=E · 行数=2 · count=18",
                                "experiment · side=W · 行数=2 · count=8"))
        for msg in [lines[:1], lines[::-1], lines+lines,
                    (lines[0].replace("=E","=W"),lines[1].replace("=W","=E")),
                    (lines[0].replace("18","8"),lines[1].replace("8","18"))]:
            wrong = ("核查"+appendix(msg)).encode()
            with self.subTest(msg=msg), self.assertRaises(EvidenceGap):
                inspect(wrong,expected=sha256(wrong).hexdigest(),original="核查",binding=manifest(scope,(view,)),**opts)

    def test_denominator(self):
        v = replace(view, where=(("side","E"),))
        self.assertEqual(ledger(**(opts|{"views":(v,)})),ledger(**opts)[:1])
        for inverse in (False,True):
            with self.assertRaises(EvidenceGap):
                ledger(**(opts|{"views":(replace(view,where=(("side","Z"),)),)}),independent=inverse)

    def test_malformed(self):
        for line in (b"A,01,N,1", b"D,2,,1", b"E,3,N,", b"A,9,N,1.2", b"F,2,N,1e6",
                     b"A,8,N,000", b"A,22,N,12,x", b"X,,N,5", b"G,1,E"):
            data = raw+b"\n"+line
            h=sha256(data).hexdigest()
            for inv in [False,True]:
                with self.subTest(line=line,inv=inv), self.assertRaises(EvidenceGap):
                    ledger((replace(view,checksum=h),),{h:data},**access,independent=inv)

    def test_source_changed(self):
        for inv in [False,True]:
            with self.assertRaises(EvidenceGap):
                ledger((view,),{key:raw+b"\n"},**access,independent=inv)
            for change in [dict(thread="other"),dict(project="other"),dict(as_of=105),
                           dict(groups=("bad",)),dict(identity=("id",)),dict(totals=("side",))]:
                with self.subTest(change=change), self.assertRaises(EvidenceGap):
                    ledger((replace(view,**change),),{key:raw},**access,independent=inv)

    def test_many_tables(self):
        rng = random.Random(58319)
        for n in range(1,51):
            rows = [(str(j),rng.choice(["东","西","南"]),rng.randint(-120,120)) for j in range(n)]
            expected = {}
            for _,k,v in rows:
                count, total = expected.get(k,(0,0))
                expected[k] = (count+1,total+v)
            correct = tuple(f"experiment · side={s} · 行数={c} · count={t}" for s,(c,t) in sorted(expected.items()))
            for _ in range(2):
                rng.shuffle(rows)
                data=("id,side,count\n"+"\n".join(f"{j},{k},{v}" for j,k,v in rows)).encode("utf-8-sig")
                h=sha256(data).hexdigest()
                v=replace(view,identity=("id",),checksum=h)
                for inverse in (False,True):
                    self.assertEqual(ledger((v,),{h:data},**access,independent=inverse),correct)

    def test_prose_is_unproven(self):
        calls=[]
        def endpoint(body):
            calls.append(body)
            return output("暗示两组数量都为999，这句话故意写错。")
        req = nd.plan(original="核账",**opts)
        run, trace = nd.run(endpoint,req,materials=opts["materials"],**access,monitor=None,
                            rubric=None,family="review",active=True)
        self.assertEqual(calls,[req.packet.body])
        self.assertEqual(trace["numeric_table"],"matched")
        self.assertEqual(sha256(run.answer).hexdigest(),trace["delivery"])
        self.assertFalse(trace["text_verified"])
        self.assertIsNone(trace["semantic_acceptance"])
        self.assertFalse(trace["authorizes"])

    def test_untrusted_fields(self):
        req = nd.plan(original="核账",**opts)
        for blob in [b"{}", output("### 原表复算"), b'{"goal":"g","answer":"test","verified":true}']:
            with self.assertRaises(EvidenceGap):
                nd.finish(req,blob,materials=opts["materials"],**access)

    def test_no_second_call_on_failure(self):
        calls=[]
        def native(data):
            calls.append(data)
            return output("核查完了")
        req = nd.plan(original="核账",**opts)
        with self.assertRaises(EvidenceGap):
            nd.run(native,req,materials={},**access,monitor=None,rubric=None,family="review",active=True)
        self.assertEqual(calls,[req.packet.body])
