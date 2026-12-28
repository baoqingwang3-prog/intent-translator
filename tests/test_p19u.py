from pathlib import Path
import sys
import json
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import p19u
from intent_translator_mcp import research as lab, research_audit as audit, research_cycle as cycle
from intent_translator_mcp.research_host import reply


class CycleTests(unittest.TestCase):
    def setUp(self):
        box=tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root=Path(box.name)
        self.data=self.root/"raw"
        self.data.mkdir()
        (self.data/"a.csv").write_text("side,x\nA,1\nB,0\n","utf8")
        self.store=self.root/"objects"
        snap=lab.snapshot([self.data],self.store,as_of=10**14,project="p",admitted=True)
        self.base=dict(memory=dict(thread="s",task="z",events=[],cutoff=100,project="p"),
                       snapshot=snap,original="核对三步，完成数据核对再提交",label="test",access_until=10**14)
        self.job=cycle.resume(self.base,"user",admitted=True)
        self.plan=self.start(self.job)
        self.sql="select count(*) from t1"
        self.op=dict(question="enough?",if_true="score",if_false="missing",
                     reuse=[],statements=[self.sql],conditional=False)

    def start(self,j):
        engine=lab.Laboratory(j,self.store,expected=lab.seal(j),admitted=True)
        self.addCleanup(engine.close)
        return cycle.Cycle(engine)

    def run_save(self):
        rows=self.plan.perform(self.op)
        e=dict(task=lab.seal(self.job),id="E1",op="probe",input=self.op,output=rows)
        output=lab.encode(dict(goal="measure",answer="2 [E1.1]，待核对、提交"))
        report=audit.inspect(self.job,self.store,[e],output,expected=e["task"],receipts=lab.seal([e]),
                             delivered=lab.sha(output),admitted=True)
        self.assertEqual(report["cited_queries"],["E1.1"])
        st=cycle.save_state(self.job,report,[e],json.loads(output)["answer"],
                            dict(pending=["核对","提交"],stop="blocked"),previous=None,admitted=True)
        key=cycle.persist(self.root,st)
        base=json.loads(lab.encode(self.base))
        base["memory"].update(cutoff=200,events=[dict(id=1,body=self.base["original"],role="user",at=100)])
        base["original"]="不用提交"
        return base,key,cycle.restore(self.root,key)

    def test_zero_support_stops_only_its_branch(self):
        out=self.plan.perform(dict(self.op,conditional=True,
            statements=["select exists(select 1 from t1 where x>5)", "select error from t1"]))
        self.assertEqual((out["stop"],len(out["rows"])),("missing support",1))
        self.assertEqual(self.plan.perform(self.op)["rows"][0]["rows"],[[2]])
        self.assertEqual(reply(dict(output=out,id="E1",op="probe"),1)["cite"],["E1.1"])

    def test_invalid_condition_cannot_prove_a_gap(self):
        out=self.plan.perform(dict(self.op,conditional=True,statements=[self.sql,"select 42 from t1"]))
        self.assertEqual(out["stop"],"precondition unverified")
        self.assertEqual(len(out["rows"]),1)

    def test_equal_decisions_skip_query(self):
        out=self.plan.perform(dict(self.op,if_false="score"))
        self.assertFalse(out["rows"])
        self.assertFalse(self.plan.memo)

    def test_positive_and_repeated_probe(self):
        p=dict(self.op,conditional=True,statements=["select min(x)+1 from t1",self.sql])
        self.assertEqual(len(self.plan.perform(p)["rows"]),2)
        nxt=self.plan.perform(p)
        self.assertEqual(nxt["stop"],"no new observation")
        self.assertTrue(all(x["reuse"] for x in nxt["rows"]))

    def test_prior_not_executed_but_recomputed_on_review(self):
        base,key,old=self.run_save()
        j=cycle.resume(base,"user",old,expected=key,admitted=True)
        ptr=next(iter(old["facts"]))
        plan=self.start(j)
        op=dict(self.op,reuse=[ptr],statements=[])
        out=plan.perform(op)
        self.assertFalse(plan.lab.tables)
        self.assertEqual(out["rows"][0]["rows"],[[2]])
        e=[dict(task=lab.seal(j),id="E1",op="probe",input=op,output=out)]
        valid,_=audit.replay(j,self.store,e,expected=lab.seal(j),receipts=lab.seal(e),admitted=True)
        self.assertEqual(valid["E1.1"]["statement"],self.sql)
        j["cycle"]["facts"][ptr]["data"]["rows"]=[[40]]
        e[0]["task"]=lab.seal(j)
        with self.assertRaises(lab.Gap):
            audit.replay(j,self.store,e,expected=lab.seal(j),receipts=lab.seal(e),admitted=True)

    def test_history_and_revision_isolation(self):
        base,key,old=self.run_save()
        def read():
            return cycle.resume(base,"user",old,expected=key,admitted=True)
        with self.assertRaises(lab.Gap):
            cycle.resume(base,"other",old,expected=key,admitted=True)
        base["memory"]["thread"]="s2"
        with self.assertRaises(lab.Gap):read()
        base["memory"]["thread"]="s"
        base["snapshot"]["files"]={}
        j=read()
        self.assertFalse(j["cycle"]["facts"])
        self.assertEqual(len(j["cycle"]["issues"]),2)
        base["memory"]["events"][0]["body"]="different"
        with self.assertRaises(lab.Gap):read()

    def test_partial_revocation_protects_sibling(self):
        base,key,old=self.run_save()
        j=cycle.resume(base,"user",old,expected=key,admitted=True)
        ref=next(k for k,r in old["issues"].items() if r["text"]=="提交")
        def patch(**kw):
            return cycle.save_state(j,dict(invalid=[],key="later"),[],"ok",
                dict(pending=[],stop="revised"),previous=key,admitted=True,reviewed=[dict(id=ref,**kw)])
        kept=patch(kind="cancel",basis="不用提交")
        self.assertEqual([i["text"] for i in kept["issues"].values()],["核对"])
        with self.assertRaises(lab.Gap):patch(kind="cancel",basis="旧提议")
        with self.assertRaises(lab.Gap):patch(kind="done",receipt=dict(verified=True,item="wrong"))

    def test_pinned_checkpoint_and_pending_render(self):
        _,key,old=self.run_save()
        (self.root/(key+".json")).write_bytes(b"{}")
        with self.assertRaises(lab.Gap):cycle.restore(self.root,key)
        answer=cycle.render(dict(goal="纠正",answer="取消手工步骤",stop="revised",pending=["核对","提交"]))
        self.assertIn("核对",json.loads(answer)["answer"])
        self.assertIn("提交",json.loads(answer)["answer"])
