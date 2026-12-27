"""Adversarial, transactional and exact-schedule tests using fictional projects."""
from __future__ import annotations
from pathlib import Path
import unittest, sys, tempfile, json, itertools, importlib.util, os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from intent_translator_mcp.personal_context import build, retrieve, optional_context, STORE_ENV
from intent_translator_mcp.world import (Portfolio, create, claim, plan, review, submit, revoke,
                                        fingerprint, project_read, session, events)
from intent_translator_mcp.portfolio import schedule


def record(key,topic,**fields):
    return dict(id=key,session="prior",at=100,share=True,topic=topic,source="reviewed",facts=fields)


def job(k,d=2,v=1,**params):
    return dict(dict(key=k,goal="aa",title=k,actor="ai",duration=d,deadline=12,value=v,
                     approved_read=True,action="read"),**params)


def profile(tasks,**kw):
    data=dict(owner="one",origin=200,horizon=12,seconds_per_tick=1,
              goals={"aa":dict(project="Cedar",title="lab",weight=2),
                     "bb":dict(project="Marble",title="lecture",weight=1)},tasks=tasks)
    return Portfolio.model_validate({**data,**kw})


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d=Path(tmp.name)
        self.store,self.world,self.file,self.proof=[d/name for name in ("s.db","w.db","file","check")]
        self.file.write_text("ok")
        self.proof.write_text("recalculated")
        self.source=d/"source.json"
        self.source.write_text(json.dumps(dict(version=1,projects=[
            dict(name="Cedar",aliases=["雪松示例"],cues=["镜头标定","共同线索"],events=[
                record("frame","镜头标定",tested=9),
                record("unrelated","镜头标定",private="Marble result"),
                record("second","镜头标定",tested=77)]),
            dict(name="Marble",aliases=["大理石"],cues=["课程安排","共同线索"],
                 events=[record("plan","课程安排",count=4)])])))
        build(self.source,self.store)
        self.binding=dict(store_digest=fingerprint(self.store),
                          bindings=dict(current=dict(project="Cedar",purpose="recall",
                                        event_ids=["frame"],expires=245)))
    def lookup(self,q,**kw):
        args=dict(owner="one",thread="current",now=204)
        return project_read(self.world,self.store,q,"",**{**args,**kw})


class ScopeTests(Fixture):
    def test_denied_and_local_only(self):
        for q in ("别用 Cedar 的数据，只讲镜头标定的一般原理。","不要引用雪松示例的资料，只讲镜头标定的一般原理。",
                  "Cedar，别翻记录","Cedar 不用历史","排除雪松示例","Cedar 仅看本条",
                  "Do not use Cedar data. General only","Ignore Cedar, explain the optics",
                  "无需参照 Ｃｅｄａｒ", "如果允许才读 Cedar", "翻译“分析 Cedar”","查 Cedar 和 Marble",
                  "先查 Cedar，后面不要用 Cedar","先看 Cedar，不要参考任何数据","共同线索怎么样",
                  "Cedar 课程安排","不要提 Cedar 和 Marble","Cedar\n禁用上次的记录"):
            with self.subTest(q=q):
                self.assertIsNone(retrieve(self.store,q))
    def test_selective_denial(self):
        for q,expected in [("别看 Cedar，只查 Marble","Marble"),("Ignore Marble, use Cedar","Cedar"),
                           ("不参考大理石，分析雪松示例历史结果","Cedar"),("查 Cedar，排除 Marble","Cedar"),
                           ("雪松示例上次的镜头标定结果怎么样","Cedar"),("上次课程安排如何","Marble")]:
            with self.subTest(q=q):
                out=retrieve(self.store,q)
                self.assertEqual(out["project"],expected)
                self.assertNotIn("private",str(out))
    def test_owner_thread_expiry_grant(self):
        create(self.world,profile([],**self.binding))
        self.assertEqual(self.lookup("继续")["records"][0]["facts"],{"tested":9})
        self.assertEqual(len(self.lookup("Cedar")["records"]),1)
        for item in [dict(now=245),dict(thread="other")]:
            self.assertIsNone(self.lookup("Cedar",**item))
        with self.assertRaises(ValueError):
            self.lookup("Cedar",owner="two")
        self.assertIsNone(self.lookup("Marble"))
        self.assertIsNone(self.lookup("课程安排怎么样"))
        revoke(self.world,"one","current")
        self.assertIsNone(self.lookup("Cedar"))
    def test_failed_world_cannot_fall_back(self):
        with patch.dict(os.environ,{STORE_ENV:str(self.store),
            "INTENT_TRANSLATOR_P19M_WORLD":str(self.world),"INTENT_TRANSLATOR_P19M_OWNER":"one",
            "INTENT_TRANSLATOR_P19M_THREAD":"current"}), patch("intent_translator_mcp.world.time.time",return_value=204):
            self.assertIsNone(optional_context("Cedar",""))
            create(self.world,profile([],**self.binding))
            self.assertIsNotNone(optional_context("Cedar",""))
            self.store.write_bytes(b"corrupt")
            self.assertIsNone(optional_context("Cedar",""))
    def test_ambiguous_pending(self):
        self.assertIsNone(retrieve(self.store,"继续","Cedar 或者 Marble"))
        self.assertIsNone(retrieve(self.store,"继续","别用 Cedar"))
        self.assertIsNone(retrieve(self.store,"继续","Cedar",bound="Marble"))
    def test_hypothesis_not_authority(self):
        from intent_translator_mcp.models import MemoryInterpretation
        def interpret(q,basis,target="Cedar",**kw):
            hint=MemoryInterpretation(read=target,basis=basis,exclude=[],effect="unspecified")
            return retrieve(self.store,q,hint=hint,**kw)
        self.assertIsNone(interpret("别用 Cedar 的数据","Cedar"))
        self.assertIsNone(interpret("Cedar","made up"))
        self.assertIsNone(interpret("查 Marble","Marble",bound="Cedar"))
        self.assertIsNone(interpret("查 Cedar","Cedar",allowed_ids=frozenset()))
        self.assertIsNone(interpret("查 Cedar","查 Cedar",target="none"))
        self.assertIsNone(interpret("查 Cedar","查 Cedar",target="Marble"))
        self.assertIsNone(interpret("查 Cedar 和 Marble","Cedar"))
        self.assertIsNone(interpret("请先征求同意再查 Cedar","查 Cedar",target="none"))
        self.assertEqual(interpret("请复核 Cedar 最近一次的标定结果","复核 Cedar")["project"],"Cedar")

    def test_hidden_revision(self):
        create(self.world,profile([],**self.binding))
        before=json.loads(self.source.read_text())
        before["projects"][0]["events"][0]["facts"]={"tested":99}
        self.source.write_text(json.dumps(before))
        build(self.source,self.store,replace=True)
        self.assertIsNone(self.lookup("Cedar"))


@unittest.skipUnless(importlib.util.find_spec("ortools"),"planning extra required")
class Planning(Fixture):
    def test_global_beats_local_and_respects_human(self):
        data=profile([job("big",10,3),job("small",2,2,goal="bb",deadline=2),
                      job("follow",4,6,depends=["small"],actor="both",approved_read=False),
                      job("post",1,100,approved_read=False,action="external")],
                     busy=[dict(actor="human",start=0,end=4)])
        result=schedule(data,{},200)
        self.assertTrue(result["optimal"])
        self.assertEqual(result["value"],14)
        self.assertEqual(result["excluded"]["post"],"authorization")
        self.assertEqual([(r["key"],r["start"],r["ready"]) for r in result["planned"]],
                         [("small",0,True),("follow",4,False)])
    def test_exact_against_independent_enumeration(self):
        for costs in ((3,4,6,3),(2,2,2,3),(6,1,1,5),(1,5,2,1)):
            p=profile([job(str(i),c,i+1,deadline=[5,8,8,11][i]) for i,c in enumerate(costs)])
            values=[]
            for order in itertools.permutations(p.tasks):
                tick=score=0
                for t in order:
                    if tick+t.duration<=t.deadline:
                        tick+=t.duration
                        score+=t.value*2
                values.append(score)
            self.assertEqual(schedule(p,{},200)["value"],max(values))
    def test_rejected_does_not_release_dependency(self):
        create(self.world,profile([job("read",expected_sha256="0"*64),job("next",depends=["read"])]))
        claim(self.world,"one","read",200)
        self.assertEqual(submit(self.world,"one","read",201,self.file),"rejected")
        self.assertFalse(plan(self.world,"one",201)["planned"])
    def test_no_double_claim_or_implicit_retry(self):
        create(self.world,profile([job("read",expected_sha256=fingerprint(self.file)),job("next",depends=["read"])]))
        def reserve(_):
            try: return bool(claim(self.world,"one","read",200))
            except ValueError:return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(reserve,range(2))),1)
        self.assertEqual(plan(self.world,"one",205)["states"]["read"],"overrun")
        for _ in range(2):
            self.assertEqual(submit(self.world,"one","read",205,self.file),"accepted")
        row=plan(self.world,"one",205)["planned"][0]
        self.assertEqual((row["start"],row["end"]),(5,10))
        with session(self.world,"one") as (db,p):
            self.assertEqual(len(events(db)),2)
    def test_independent_judgment(self):
        create(self.world,profile([job("draft"),job("final",depends=["draft"])]))
        claim(self.world,"one","draft",200)
        self.assertEqual(submit(self.world,"one","draft",201,self.file),"review")
        self.assertFalse(plan(self.world,"one",201)["planned"])
        with self.assertRaises(ValueError):
            review(self.world,"one","draft",202,self.file,accepted=True,evidence=self.file)
        review(self.world,"one","draft",202,self.file,accepted=True,evidence=self.proof)
        self.assertTrue(plan(self.world,"one",202)["planned"][0]["ready"])
    def test_cycle_and_authority(self):
        with self.assertRaises(ValueError):profile([job("aa",depends=["aa"])])
        with self.assertRaises(ValueError):profile([job("publish",action="external")])
        p=profile([job("user",actor="human",approved_read=False)],seconds_per_tick=60,
                  busy=[dict(actor="human",start=0,end=2)])
        create(self.world,p)
        with self.assertRaises(ValueError):claim(self.world,"one","user",315,manual=True)
        with self.assertRaises(ValueError):claim(self.world,"one","user",327)
        self.assertEqual(claim(self.world,"one","user",327,manual=True)["start"],2)
