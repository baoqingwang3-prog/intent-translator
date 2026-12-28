"""Behavioural tests of the task scope, computed results and independent outcome gate."""
import json
from pathlib import Path
import random
import tempfile
import unittest

from intent_translator_mcp import research as lab, research_audit as audit
from intent_translator_mcp.continuity import Event, History
from intent_translator_mcp.reliability import Scope


class ResearchTests(unittest.TestCase):
    def setUp(self):
        files = tempfile.TemporaryDirectory()
        self.addCleanup(files.cleanup)
        self.work = Path(files.name)
        self.data = self.work / "trial"
        self.data.mkdir()
        self.store = self.work/"objects"
        (self.data/"a.csv").write_bytes(b"id,part,count\n001,A,1\n002,B,4\n003,A,2\n004,A,\n")
        (self.data/"b.csv").write_bytes(b"id,value,Value\n001,10,100\n002,20,200\n003,30,300\n")
        (self.data/"protocol.md").write_text("Just data",encoding="utf8")
        (self.data/"report.md").write_text("excluded",encoding="utf8")
        self.now = 10**14
        self.scope = Scope("a","s","lab","native","t","replay",self.now)
        h = History.start(self.scope,"job")
        for i,a in enumerate(["user","proposal","user","proposal","user","proposal"],1):
            rev = (1,) if i==3 else ()
            h=h.append(self.scope,"job",Event(i,i,a,"clause "+str(i),rev),
                       admitted=True,confirmed_revision=bool(rev))
        self.mem=lab.memory(h,self.scope,"job",admitted=True)
        self.archive=self.capture()
        self.job=dict(snapshot=self.archive,memory=self.mem,access_until=self.now,
                      label="snapshot",original="   帮我算一下。")
        self.env = self.open()

    def capture(self):
        return lab.snapshot([self.data],self.store,as_of=self.now,project="lab",admitted=True)

    def open(self):
        self.key=lab.seal(self.job)
        env=lab.Laboratory(self.job,self.store,expected=self.key,admitted=True)
        self.addCleanup(env.close)
        return env

    def test_discovery_and_read(self):
        self.assertEqual(set(self.env.perform("discover",None)),{"t1","t2","d3"})
        detail=self.env.perform("describe",["t2","d3"])
        self.assertEqual(detail["t2"]["columns"],["id","value","Value_2"])
        self.assertEqual(detail["d3"],"Just data")
        with self.assertRaises(lab.Gap):
            self.env.perform("describe",["../../report.md"])

    def test_sealed_manifest_and_cutoff(self):
        self.job["original"]="wrong"
        with self.assertRaises(PermissionError):
            lab.Laboratory(self.job,self.store,expected=self.key,admitted=True)
        self.job["memory"]["project"]="other"
        with self.assertRaises(lab.Gap):
            self.open()
        self.now=1
        self.assertFalse(self.capture()["files"])

    def test_scope_and_revocation(self):
        self.assertEqual([e["id"]for e in lab.initial_turns(self.mem)],[5,6])
        self.assertEqual([e["id"]for e in lab.initial_turns(self.mem,pins=(3,))],[3,5,6])
        self.assertEqual(json.loads(audit.prepare(self.job))["original"],"   帮我算一下。")
        with self.assertRaises(lab.Gap):
            self.env.perform("recall",dict(ids=[1],term=""))
        self.assertEqual(self.env.perform("recall",dict(ids=[],term="clause 3"))[0]["id"],3)
        with self.assertRaises(lab.Gap):
            lab.initial_turns(self.mem,pins=(1,))
        self.mem["events"][0]["at"]=self.now
        with self.assertRaises(lab.Gap):
            self.open()

    def test_join_null_zero_and_conservation(self):
        data=self.env.sql("select part,sum(t1.count),sum(t2.value),count(t2.id),count(*) "
                          "from t1 left join t2 using(id) group by part order by part")
        self.assertEqual(data["sources"],["t1","t2"])
        self.assertEqual(data["rows"],[["A",3,40,2,3],["B",4,20,1,1]])
        self.assertEqual(self.env.sql("select id from t1 where count is null")["rows"],[["004"]])

    def test_read_only_limits_and_recovery(self):
        refused=["DELETE FROM t1","ATTACH ':memory:' AS outside","PRAGMA user_version",
                 "select name from sqlite_master","select 42","select random() from t1",
                 "select * from t1; select 2","select * from t1 a,t1 b,t1 c,t1 d"]
        for sql in refused:
            self.assertIn("error",self.env.perform("query",[sql])[0])
        self.assertEqual(self.env.sql("select count(*) from t1")["rows"],[[4]])

    def test_rejected_batch_item_does_not_hide_later_results(self):
        rows = self.env.perform("query", ["select * from t1; select 2", "select count(*) from t1"])
        self.assertIn("error", rows[0])
        self.assertEqual(rows[1]["rows"], [[4]])

    def test_group_equivalence(self):
        rng=random.Random(613)
        for _ in range(10):
            pairs=[(rng.randint(1,5),rng.randint(-5000,5000)) for i in range(95)]
            rng.shuffle(pairs)
            (self.data/"a.csv").write_bytes(("key,x\n"+"".join(f"{k},{x}\n"for k,x in pairs)).encode())
            self.job["snapshot"]=self.capture()
            env=self.open()
            self.assertEqual(env.sql("select key,sum(x) from t1 group by key order by key")["rows"],
                             [[i,sum(x for j,x in pairs if i==j)]for i in sorted(set(k for k,x in pairs))])

    def deliver(self, text="总计 7 (E1.1)"):
        sql=["select sum(count) from t1"]
        events=[dict(op="query",id="E1",input=sql,output=self.env.perform("query",sql),task=self.key)]
        raw=lab.encode(dict(goal="total",answer=text))
        return dict(job=self.job,store=self.store,events=events,output=raw,expected=self.key,
                    receipts=lab.seal(events),delivered=lab.sha(raw),admitted=True)

    def test_forged_answer_or_evidence(self):
        opts=self.deliver()
        with self.assertRaises(lab.Gap):
            audit.inspect(**(opts|dict(output=b"other")))
        opts["events"][0]["output"][0]["rows"]=[[999]]
        with self.assertRaises(lab.Gap):
            audit.inspect(**(opts|dict(receipts=lab.seal(opts["events"]))))

    def test_altered_source(self):
        opts=self.deliver()
        (self.store/self.env.files["t1"][1]).write_bytes(b"changed")
        with self.assertRaises(lab.Gap):
            audit.inspect(**opts)

    def test_semantic_handoff(self):
        outcome=audit.inspect(**self.deliver("假结论 E1.1，另见 E1.9"))
        self.assertIsNone(outcome["semantic_acceptance"])
        self.assertEqual(outcome["invalid"],["E1.9"])
        item=dict(criterion="number",state="pass",refs=["E1.1"],why="rechecked")
        verdict=dict(key=outcome["key"],items=[item])
        opts=dict(required=["number"],empirical=["number"],reviewer="r",executor="g",admitted=True)
        self.assertEqual(audit.adjudicate(outcome,verdict,**opts)["judgment"],"unknown")
        with self.assertRaises(lab.Gap):
            audit.adjudicate(outcome,verdict,**(opts|dict(reviewer="g")))
        with self.assertRaises(lab.Gap):
            audit.adjudicate(outcome,verdict,**(opts|dict(required=["number","control"])))
        with self.assertRaises(lab.Gap):
            audit.adjudicate(outcome,dict(key="other",items=[item]),**opts)
        correct=audit.inspect(**self.deliver())
        verdict["key"]=correct["key"]
        self.assertEqual(audit.adjudicate(correct,verdict,**opts)["judgment"],"pass")
        item["refs"]=[]
        self.assertEqual(audit.adjudicate(correct,verdict,**opts)["judgment"],"unknown")
        item["state"]="fail"
        self.assertEqual(audit.adjudicate(correct,verdict,**opts)["judgment"],"fail")
