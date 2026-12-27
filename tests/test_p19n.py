"""Synthetic tests. Temporary clocks and user feedback are never deployment measurements."""
import copy
import importlib.util
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from intent_translator_mcp.panels import Comparison, stamp, materialize, render, verify
from intent_translator_mcp.longitudinal import Delivery, Signal, register, record, report, projected_portfolio
from intent_translator_mcp.one_turn import run, ReviewJob, tool_for
from intent_translator_mcp.world import fingerprint,create,plan,revoke,Portfolio,claim
from intent_translator_mcp.personal_context import build

class Fixture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d=self.d=Path(tmp.name)
        self.db=d/'feedback.db'
        env=patch.dict(os.environ,dict(INTENT_TRANSLATOR_HOME=tmp.name,HOME=tmp.name,USERPROFILE=tmp.name))
        env.start()
        self.addCleanup(env.stop)
        self.t=int(time.time())
        self.row=dict(topic='air',source='lab',at=50,facts={'fields':'budget/count','d-A':'2/5.100','d-B':'2/7.4','t-A':'8/8','t-B':'8/5'})
        self.spec=Comparison(project='Cedar',source='lab',observed=50,as_of=60,record_digest=stamp(self.row),
            header='fields',metrics=['budget','count'],constant=['budget'],reference='A',candidate='B',
            pools={x:dict(control=x+'-A',intervention=x+'-B')for x in ('d','t')})
        self.packet=dict(project='Cedar',records=[self.row],advisory_only=True)

    def setup_job(self,q='看看 Cedar 上次的结果'):
        d=self.d
        snapshot=dict(version=1,projects=[dict(name='Cedar',events=[dict(**self.row,id='point',session='old',share=True)])])
        (d/'input').write_text(json.dumps(snapshot),'utf8')
        build(d/'input',d/'store.db')
        self.p=Portfolio(owner='me',origin=self.t,horizon=600,seconds_per_tick=1,
            goals={'goal':dict(project='Cedar',title='optics',weight=1)},
            tasks=[dict(key='job',title='review',goal='goal',actor='ai',kind='optics',action='read',approved_read=True,duration=10,deadline=600,value=1)],
            store_digest=fingerprint(d/'store.db'),
            bindings={'thread':dict(project='Cedar',purpose='recall',expires=self.t+600,event_ids=['point'])})
        create(d/'world.db',self.p)
        return ReviewJob(world=str(d/'world.db'),grants=str(d/'world.db'),store=str(d/'store.db'),owner='me',thread='thread',
                       key='job',spec=self.spec,utterance=q,allow_projection=True)

    def live(self,key='run',age=9,cohort='live'):
        file=self.d/(key+'.md')
        file.write_text(key,'utf8')
        d=Delivery(owner='me',project='Cedar',run=key,version='test',kind='optics',artifact=fingerprint(file),
            thread=stamp('room'),when=self.t-86400*age,duration_ms=23050,cohort=cohort,source_id=stamp(key))
        register(self.db,d,file,self.proof(d,'delivered'))
        return d

    def proof(self,item,kind='human'):
        path=self.d/(item.source_id+'.json')
        path.write_text(json.dumps(dict(type=kind,digest=stamp(item.model_dump()),source_id=item.source_id,confirmed=True)),'utf8')
        return path

    def signal(self,d,name,op,delay=1,**opts):
        return Signal(owner='me',project=d.project,run=d.run,thread=d.thread,artifact=d.artifact,
                      when=d.when+delay,source_id=stamp(name),outcome=op,**opts)

    def send(self,*args,**kwargs):
        item=self.signal(*args,**kwargs)
        return record(self.db,item,self.proof(item))

    def stats(self):return report(self.db,'me','test')


class Panels(Fixture):
    def test_decimal_and_two_pools(self):
        m=materialize(self.spec,self.packet)
        self.assertEqual([r['change']for r in m['cells']],['0','2.3','0','-3'])
        text='analysis\n\n'+render(m)
        self.assertEqual(verify(m,self.spec,self.packet,text)['covered'],4)
        with self.assertRaises(ValueError):verify(m,self.spec,self.packet,text.replace('8 → 5','5 → 8'))
        m['cells'][0]['change']='99'
        with self.assertRaises(ValueError):verify(m,self.spec,self.packet,text)

    def test_missing_schema_unmatched_or_bad_number(self):
        for key,value in [('fields','count/budget'),('d-A','3/5'),('d-B','2/NaN'),('t-A',''),('t-B',None)]:
            row=copy.deepcopy(self.row)
            if value is None:del row['facts'][key]
            else:row['facts'][key]=value
            spec=self.spec.model_copy(update={'record_digest':stamp(row)})
            with self.assertRaises(ValueError):materialize(spec,dict(self.packet,records=[row]))

    def test_duplicate_foreign_version_future(self):
        for packet in [dict(self.packet,records=[self.row]*2),dict(self.packet,project='Other'),
                       dict(self.packet,records=[dict(self.row,at=40)]),dict(self.packet,advisory_only=False)]:
            with self.assertRaises(ValueError):materialize(self.spec,packet)
        for change in [dict(as_of=49),dict(pools={'s':dict(control='a',intervention='a')})]:
            with self.assertRaises(ValueError):Comparison.model_validate(dict(self.spec.model_dump(),**change))

    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_local_provider_once_and_review_only(self):
        j=self.setup_job()
        calls=[]
        def answer(prompt,envelope):
            self.assertTrue(prompt.endswith(j.utterance))
            self.assertIn('"project":"Cedar"', prompt)
            self.assertIn('"observed_unix":50', prompt)
            self.assertIsNone(envelope)
            calls.append(prompt)
            return 'A review'
        result=run(j,self.d/'one',answer,journal=self.db)
        self.assertEqual((len(calls),result['covered']),(1,4))
        self.assertEqual(plan(Path(j.world),'me',int(time.time()))['states']['job'],'review')
        self.assertEqual(report(self.db,'me','P19N')['live'],0)
        with self.assertRaises(ValueError):run(j,self.d/'duplicate',answer,journal=self.db)
        self.assertEqual(len(calls),1)

    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_midturn_revoke_no_delivery(self):
        j=self.setup_job()
        def answer(prompt,env):
            revoke(Path(j.world),'me','thread')
            return 'stale'
        with self.assertRaises(ValueError):run(j,self.d/'result',answer,journal=self.db)
        self.assertFalse((self.d/'result/delivery.md').exists())

    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_denial_even_with_hint(self):
        j=self.setup_job('不要引用 Cedar 的资料')
        claim(Path(j.world),'me','job',self.t)
        use=tool_for(j,self.d/'reply.json')
        self.assertFalse(use('Cedar','Cedar',[],'unspecified')['available'])

    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_one_capability_even_across_restart(self):
        j=self.setup_job('现在怎样了')
        claim(Path(j.world),'me','job',self.t)
        def attempt(n):
            return tool_for(j,self.d/'choice.json')('Cedar','现在怎样了',[],'unspecified')['available']
        with ThreadPoolExecutor(2)as pool:
            self.assertEqual(sum(pool.map(attempt,[1,2])),1)
        self.assertFalse(attempt(3))


    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_supplied_input_is_bound_and_not_retrieved(self):
        from intent_translator_mcp.one_turn import SuppliedInput
        j=self.setup_job("核对 lab 记录")
        spec=j.spec.model_copy(update={"parallel_groups": True})
        direct=SuppliedInput(record=self.row,request_digest=stamp([j.owner,j.thread,j.key,j.history,j.utterance,spec.model_dump()]),emit="current_input")
        j=j.model_copy(update={"supplied":direct,"spec":spec,"grants":"","store":""})
        with self.assertRaises(ValueError):
            run(j.model_copy(update={"utterance":"不要使用 lab"}),self.d/'bad',None,journal=self.db)
        with patch("intent_translator_mcp.one_turn.project_read",side_effect=AssertionError):
            status=run(j,self.d/'ok',lambda prompt,tool:"summary",journal=self.db)
        self.assertEqual(status["lookup"],"attached")
        self.assertIn("不同样本",(self.d/'ok/delivery.md').read_text("utf8"))

    @unittest.skipUnless(importlib.util.find_spec("ortools"), "planning extra required")
    def test_missing_tool_blocks_but_releases_read_lease(self):
        j=self.setup_job("现在怎样了")
        with self.assertRaises(FileNotFoundError):
            run(j,self.d/'unused',lambda prompt,tool:"no evidence",journal=self.db)
        self.assertEqual(plan(Path(j.world),'me',int(time.time()))["states"]["job"],"blocked")


class Observations(Fixture):
    def test_no_assent_from_time_or_replay(self):
        a=self.live(cohort='replay')
        with self.assertRaises(ValueError):self.send(a,'click','accepted')
        self.live('unknown')
        self.live('early',age=1)
        self.assertEqual((self.stats()['pending'],self.stats()['unconfirmed']),(1,1))
        self.assertIsNone(self.stats()['corrections'])
        self.assertEqual(report(self.db,'other','test')['live'],0)

    def test_record_identity_retry_and_settlement(self):
        d=self.live()
        self.assertTrue(self.send(d,'note','correction'))
        self.assertFalse(self.send(d,'note','correction'))
        self.assertIsNone(self.stats()['first_pass'])
        self.send(d,'final','accepted',delay=100)
        self.assertEqual((self.stats()['first_pass'],self.stats()['corrections']),(0,1))
        self.send(d,'withdrawal','withdraw',delay=199,supersedes=stamp('note'))
        self.assertEqual(self.stats()['corrections'],0)
        self.send(d,'new','change_request',delay=201)
        self.assertEqual(self.stats()['first_pass'],1)

    def test_matching_scope_receipts_censoring(self):
        d=self.live()
        x=self.signal(d,'new','accepted')
        with self.assertRaises(ValueError):record(self.db,x,self.proof(x,'wrong'))
        for field in ['artifact','project','thread','owner','run']:
            other=x.model_copy(update={field:stamp('other')})
            with self.assertRaises(ValueError):record(self.db,other,self.proof(other))
        self.send(d,'late','correction',delay=7*86400)
        self.assertEqual(self.stats()['late_corrections'],1)
        self.assertIsNone(self.stats()['corrections'])
        self.assertEqual(report(self.db,'me','test',as_of=d.when+10)['live'],0)

    def test_only_confirmed_runs_raise_duration_floor(self):
        self.setup_job()
        for i in range(3):
            self.send(self.live('task'+str(i)),'ok'+str(i),'accepted')
        after=projected_portfolio(self.p,self.stats())
        self.assertEqual(after.tasks[0].duration,24)
        self.assertEqual(self.p.tasks[0].duration,10)
        self.assertEqual(self.p.bindings,after.bindings)
        self.assertEqual(after.tasks[0].approved_read,self.p.tasks[0].approved_read)

if __name__=='__main__':unittest.main()
