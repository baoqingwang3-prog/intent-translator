"""Run a private, temporary planning and verification exercise. No model needed."""
from pathlib import Path
import sys, json, hashlib, tempfile
sys.path.insert(0,str(Path(__file__).parent/'src'))
from intent_translator_mcp.personal_context import build
from intent_translator_mcp.world import (Portfolio,create,plan,claim,submit,review,session,events,
                                         revoke,fingerprint,project_read)
def exercise(root):
    source=Path(__file__).parent/'examples'/'p19l.example.json'
    store=root/'demo.sqlite'
    world=root/'tasks.sqlite'
    build(source,store)
    def task(key,goal,d,v,**kw):
        dct=dict(key=key,goal=goal,title=key,actor="ai",duration=d,value=v,
                 action="read",approved_read=True,deadline=12)
        return {**dct,**kw}
    t=1700000500
    p=Portfolio(owner="example",origin=t,seconds_per_tick=1,horizon=12,store_digest=fingerprint(store),
        goals={"research":dict(project="Cedar",title="Check optics",weight=2),
               "reading":dict(project="Shore",title="Reading notes",weight=1)},
        bindings={"demo":dict(project="Cedar",event_ids=["record-01"],purpose="recall",expires=t+100)},
        busy=[dict(actor="human",start=0,end=4)],
        tasks=[task("optional","reading",11,8),task("ratio","research",2,1,deadline=3,
                   expected_sha256=hashlib.sha256(b"80%").hexdigest()),
               task("discuss","research",4,4,actor="both",approved_read=False,action="review",depends=["ratio"]),
               task("send","reading",1,100,action="external",approved_read=False)])
    create(world,p)
    first=plan(world,"example",t)
    assert first["value"]==10 and first["optimal"] and first["excluded"]["send"]=="authorization"
    row=next(r for r in first["planned"] if r["auto_read"])
    claim(world,"example",row["key"],t)
    def read_project(q):
        return project_read(world,store,q,"",owner="example",thread="demo",now=t)
    assert read_project("别用 Cedar 的数据，只讲镜头标定的一般原理。") is None
    values=read_project("继续")["records"][0]["facts"]
    artifact=root/'report'
    artifact.write_bytes(f"{values['accepted']/values['total']:.0%}".encode())
    assert submit(world,"example","ratio",t+2,artifact)=="accepted"
    recovered=plan(world,"example",t+4)
    assert any(r["key"]=="discuss" and r["ready"] and not r["auto_read"] for r in recovered["planned"])
    revoke(world,"example","demo")
    assert read_project("Cedar") is None
    failed=root/'negative.sqlite'
    create(failed,p)
    claim(failed,"example","ratio",t)
    artifact.write_bytes(b"81%")
    assert submit(failed,"example","ratio",t+2,artifact)=="rejected"
    blocked=plan(failed,"example",t+4)
    assert all(r["key"]!="discuss" for r in blocked["planned"])
    return dict(initial=first,after_accept=recovered,after_reject=blocked,revocation=True,
                demonstration="Fictional projects and logical time, real SQLite, files and CP-SAT.")
if __name__=="__main__":
    if not __debug__:raise SystemExit("Do not disable checks with -O.")
    with tempfile.TemporaryDirectory() as d:
        print(json.dumps(exercise(Path(d)),indent=2))
