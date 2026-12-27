"""Offline walkthrough. Fictional data and a fixed reply. No network or real user."""
import json
from pathlib import Path
import tempfile
import time
from intent_translator_mcp.one_turn import ReviewJob,run
from intent_translator_mcp.panels import Comparison,stamp
from intent_translator_mcp.world import create,Portfolio,fingerprint,review,plan
from intent_translator_mcp.personal_context import build
from intent_translator_mcp.longitudinal import report


def setup(path):
    now=int(time.time())
    row=dict(at=now-100,source='readonly-table',topic='Optics',
             facts={'columns':'budget/hits/complete','dev-A':'3/12/4','dev-B':'3/13/5',
                    'transfer-A':'2/10/3','transfer-B':'2/8/2'})
    data=dict(version=1,projects=[dict(name='Cedar',events=[dict(**row,id='r1',session='older',share=True)])])
    source=path/'source.json'
    source.write_text(json.dumps(data),'utf8')
    store=path/'observations.db'
    build(source,store)
    world=path/'world.db'
    create(world,Portfolio(owner='local',origin=now,horizon=3600,seconds_per_tick=1,
        goals={'try':dict(project='Cedar',weight=1,title='Lab')},
        tasks=[dict(key='trial',goal='try',title='Compare',actor='ai',kind='review',
                 value=2,duration=60,deadline=3600,action='read',approved_read=True),
               dict(key='audit',goal='try',title='Inspect',actor='human',kind='review',
                 value=1,duration=60,deadline=3600,depends=['trial'])],
        store_digest=fingerprint(store),
        bindings={'thread':dict(project='Cedar',event_ids=['r1'],purpose='recall',expires=now+3600)}))
    spec=Comparison(project='Cedar',source='readonly-table',observed=row['at'],as_of=now,
        record_digest=stamp(row),header='columns',metrics=['budget','hits','complete'],constant=['budget'],
        reference='A',candidate='B',pools={p:dict(control=p+'-A',intervention=p+'-B') for p in ('dev','transfer')})
    return ReviewJob(owner='local',key='trial',thread='thread',store=str(store),world=str(world),grants=str(world),
                     allow_projection=True,spec=spec,utterance='核对 Cedar 的上次结果')


def main():
    with tempfile.TemporaryDirectory()as tmp:
        root=Path(tmp)
        job=setup(root)
        calls=[]
        def example(prompt,tool):
            calls.append(1)
            assert prompt.endswith(job.utterance) and tool is None
            return "示例回答。开发池有改善，迁移池退化。当前无法确认泛化。"
        r=run(job,root/'attempt',example,journal=root/'journal.db')
        assert len(calls)==1 and r['covered']==6
        output=root/'attempt/delivery.md'
        text=output.read_text('utf8')
        print(text)
        assert '10 → 8 (-2)' in text and '4 → 5 (+1)' in text
        before=plan(Path(job.world),job.owner,int(time.time()))
        assert before['excluded']['audit']=='dependency'
        check=root/'independent.txt'
        check.write_text('Checked two fixed-budget pools by hand against the example.','utf8')
        review(Path(job.world),job.owner,job.key,int(time.time()),output,accepted=True,evidence=check)
        after=plan(Path(job.world),job.owner,int(time.time()))
        assert after['planned'][0]['key']=='audit' and not after['planned'][0]['auto_read']
        assert report(root/'journal.db',job.owner,'P19N')['live']==0
        print('DEMO_OK offline only')
if __name__=='__main__':main()
