"""Single-pass research and local checkpoints. No registration or global resume."""
import argparse
import json
from pathlib import Path
import time

import p19t
from intent_translator_mcp import research_cycle as cycle
from intent_translator_mcp import research as lab
from intent_translator_mcp import research_audit as audit


def checkpoint(root,store,receipt,*,admitted,reviewed=()):
    """The host supplies an independent receipt and any authenticated retirements."""
    root=Path(root)
    report=p19t.recheck(root,store,receipt,admitted=admitted)
    return _record(root,report,reviewed,admitted)


def _record(root,report,reviewed,admitted):
    load=lambda name:json.loads((root/name).read_bytes())
    job=load("job.json")
    return cycle.save_state(job,report,audit.read_events(root/"audit"),
                            load("answer.json")["answer"],load("raw.json"),
                            previous=job["cycle"]["parent"],reviewed=reviewed,admitted=admitted)


def run(base,store,folder,*,owner,expected,admitted,history=None,parent=None,reviewed=()):
    if not admitted or lab.seal(base)!=expected or (parent and history is None):
        raise lab.Gap("admit original task before starting")
    old=cycle.restore(history,parent) if parent else None
    job=cycle.resume(base,owner,old,expected=parent,admitted=admitted)
    receipt,report=p19t.submit(job,store,folder,expected=lab.seal(job),admitted=admitted)
    key=None
    try:
        state=_record(Path(folder),report,reviewed,admitted)
        key=cycle.persist(history or Path(folder)/"history",state)
    except lab.Gap as exc:
        lab.atomic(Path(folder)/"unresolved.json",lab.encode(dict(reason=str(exc),prior=parent)))
    return receipt,report,key


if __name__=="__main__":
    p=argparse.ArgumentParser(description="Start a new scoped native research question")
    p.add_argument("--project",required=True)
    p.add_argument("--question",required=True)
    p.add_argument("--folder",type=Path,action="append",required=True)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    scope=p19t.Scope("owner",out.name,args.project,p19t.MODEL,"U","replay",time.time_ns()//10**6)
    job=p19t.request(args.question,args.folder,out/"data",scope,p19t.History.start(scope,"active"),
                     "active",admitted=True)
    receipt,review,key=run(job,out/"data",out/"delivery",owner=scope.owner,
                           expected=lab.seal(job),admitted=True)
    print((out/"delivery/answer.json").read_text("utf8"))
    print(json.dumps(dict(review=review,checkpoint=key),ensure_ascii=False))
