"""Research state for a single admitted history. No implicit tool permissions."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import sqlite3

from .research import Laboratory, Gap, encode, seal, _names, atomic, sha

FORMAT = "research-cycle/1"


def identity(job):
    m = job["memory"]
    return [m["project"], m["thread"], m["task"], job["cycle"]["owner"]]


def namespace(job):
    # The whole admitted manifest is conservative: a new table may also
    # change a t-id or a method. Reuse never crosses such a change.
    return seal([FORMAT,sqlite3.sqlite_version,job["snapshot"]["files"],identity(job)])


def resume(base, owner, previous=None, *, expected=None, admitted=False):
    """Reattach a host-pinned checkpoint to a strictly later history."""
    if not admitted or not isinstance(owner,str) or not owner.strip() or "cycle" in base:
        raise Gap("invalid scope")
    job=json.loads(encode(base))
    mem=job["memory"]
    frame=job["cycle"]=dict(owner=owner, issues={}, facts={}, version=FORMAT, parent=expected)
    if previous is None:
        if expected is not None:
            raise Gap("missing prior state")
        return job
    state=json.loads(encode(previous))
    if seal(state)!=expected or state["identity"]!=identity(job):
        raise Gap("foreign state")
    n=state["turns"]
    history=mem["events"]
    if (mem["cutoff"]<=state["cutoff"] or n>=len(history)
            or seal(history[:n])!=state["prefix"] or history[n]["role"]!="user"
            or history[n]["body"].strip()!=state["request"].strip()):
        raise Gap("history does not extend the checkpoint")
    frame["issues"]=state["issues"]
    if state["namespace"]==namespace(job) and state["available"]<=job["access_until"]:
        frame["facts"]=state["facts"]
    return job


def catalog(job, store):
    """Read structure, never reference answers. Do not choose a table here."""
    lab=Laboratory(job,store,expected=seal(job),admitted=True)
    try:
        result={}
        for key,(name,_) in lab.files.items():
            if key.startswith("t"):
                cols=_names(next(csv.reader(io.StringIO(lab.data(key),newline="")),[]))
                result[key]=[name,cols]
            else:
                result[key]=[name]
        return result
    finally:
        lab.close()


def prepare(job,store):
    from .research import initial_turns
    m=job["memory"]
    frame=job["cycle"]
    selected=initial_turns(m,pins=job.get("pins",[]))
    # Keep the current exchange intact. Pack earlier turns newest-first, with
    # user constraints ahead of proposals. No lossy edits to a retained turn.
    ids={x["id"] for x in selected}
    remaining=20000-len(encode(selected))
    for ev in sorted(m["events"],key=lambda e:(e["role"]!="user",-e["id"])):
        cost=len(encode(ev))+1
        if ev["id"] not in ids and cost<=remaining:
            ids.add(ev["id"])
            remaining-=cost
    index={k:[v["question"],v["data"]["columns"][:10],v["data"]["sources"]]
           for k,v in frame["facts"].items()}
    body=dict(original=job["original"],project=m["project"],snapshot=job["label"],
              sources=catalog(job,store), prior_index=index, open_items=frame["issues"],
              history=[x for x in m["events"] if x["id"] in ids],
              omitted=[x["id"] for x in m["events"] if x["id"] not in ids])
    return encode(body)


class Cycle:
    """Evaluate probes against a stable snapshot. Replay recomputes memo hits."""
    def __init__(self, lab, *, checking=False):
        self.lab=lab
        self.checking=checking
        self.memo={}
        self.lineage={}
        self.last={}
        self.prior=lab.job["cycle"]["facts"]

    def _one(self, sql, prior):
        if not isinstance(sql,str) or not sql.strip():
            raise Gap("empty probe")
        key=sql.strip()
        if key in self.memo:
            return dict(self.memo[key],reuse=self.lineage[key])
        if prior:
            saved=self.prior[prior]
            if saved["namespace"]!=namespace(self.lab.job):
                raise Gap("wrong source revision")
            # Hash the bytes before presenting a cached result. A replay
            # independently reruns the actual statement including its joins.
            for source in saved["data"]["sources"]:
                self.lab.data(source)
            data=saved["data"]
            if self.checking and encode(data)!=encode(self.lab.sql(key)):
                raise Gap("reused evidence diverges")
        else:
            data=self.lab.sql(key)
        self.memo[key]=data
        self.lineage[key]=prior or "same-run"
        return dict(data,reuse=prior) if prior else data

    def perform(self, arg):
        topic=arg["question"].strip()
        branches=[arg[key].strip() for key in ("if_true","if_false")]
        if not topic or not all(branches):
            raise Gap("state the missing fact and its consequences")
        if branches[0]==branches[1]:
            return dict(stop="decision unchanged",rows=[])
        prior,statements=arg["reuse"],arg["statements"]
        if not 1<=len(prior)+len(statements)<=6 or not set(prior)<=self.prior.keys():
            raise Gap("choose 1 to 6 available probes")
        pairs=[(self.prior[k]["sql"],k)for k in prior]+[(s,None)for s in statements]
        rows=[]
        # An optional, independently reproducible support proof comes first.
        # False or missing support suspends only dependent work.
        for i,(sql,k) in enumerate(pairs):
            try:
                data=self._one(sql,k)
            except (ValueError,sqlite3.Error) as exc:
                data={"error":str(exc)[:240]}
            rows.append(data)
            if not i and arg["conditional"]:
                vals=data.get("rows",[])
                if len(vals)!=1 or len(vals[0])!=1 or type(vals[0][0])!=int or vals[0][0] not in (0,1):
                    return dict(stop="precondition unverified",rows=rows)
                if vals[0][0]==0:
                    return dict(stop="missing support",rows=rows)
        if len(encode(rows))>38000:
            raise Gap("split or aggregate the batch")
        same=all("reuse" in z for z in rows)
        # Distinct computations can still produce the same observable.
        signature=seal([{k:v for k,v in r.items() if k!="reuse"} for r in rows])
        repeated=self.last.get(topic)==signature
        self.last[topic]=signature
        stop=("no new observation" if repeated else
              "already computed" if same and all(not v for _,v in pairs) else
              "check remaining obligations")
        return dict(stop=stop,rows=rows)

    def statements(self, arg):
        return [self.prior[k]["sql"] for k in arg["reuse"]]+arg["statements"]


def save_state(job,report,events,answer,closure,*,previous,reviewed=(),admitted=False):
    """Host-confirmed changes only. Unmentioned items remain open."""
    if not admitted or previous!=job["cycle"]["parent"] or report["invalid"]:
        raise Gap("inadmissible checkpoint")
    m=job["memory"]
    items=dict(job["cycle"]["issues"])
    for change in reviewed:
        ref=change["id"]
        if ref not in items:
            raise Gap("unknown or already retired obligation")
        if change["kind"]=="cancel":
            if not change["basis"].strip() or change["basis"] not in job["original"]:
                raise Gap("no current source for cancellation")
        elif change["kind"]=="done":
            if not change.get("receipt") or not change["receipt"].get("verified") or change["receipt"].get("item")!=ref:
                raise Gap("missing independent completion")
        else:
            raise Gap("unrecognized host transition")
        del items[ref]
    for text in closure["pending"]:
        if not isinstance(text,str) or not text.strip() or text not in answer:
            raise Gap("pending work must occur in delivery")
        key=seal([identity(job),text])[:20]
        items.setdefault(key,dict(text=text,source=report["key"],authority=False))
    if closure["stop"]=="blocked" and not closure["pending"]:
        raise Gap("blocked question without residual")
    facts=dict(job["cycle"]["facts"])
    for event in events:
        if event["op"]!="probe" or "rows" not in event["output"]:
            continue
        arg=event["input"]
        for i,row in enumerate(event["output"]["rows"]):
            ref=event["id"]+"."+str(i+1)
            if ref not in report["cited_queries"] or "reuse" in row or "error" in row:
                continue
            sql=arg["statements"][i-len(arg["reuse"])]
            info=dict(namespace=namespace(job),question=arg["question"],data=row,
                      sql=sql,origin=report["key"],ref=ref)
            facts["R"+seal([namespace(job),sql])[:12]]=info
    return dict(identity=identity(job),parent=previous,issues=items,namespace=namespace(job),
                facts=facts,cutoff=m["cutoff"],available=job["access_until"],request=job["original"],
                prefix=seal(m["events"]),turns=len(m["events"]))


def persist(directory,state):
    folder=Path(directory)
    folder.mkdir(parents=True,exist_ok=True)
    key=seal(state)
    path=folder/(key+".json")
    if not path.exists():
        atomic(path,encode(state))
    if sha(path.read_bytes())!=key:
        raise Gap("checkpoint mismatch")
    return key


def restore(directory,key):
    import re
    if not re.fullmatch("[0-9a-f]{64}",key):
        raise Gap("bad checkpoint identifier")
    raw=(Path(directory)/(key+".json")).read_bytes()
    if sha(raw)!=key:
        raise Gap("changed checkpoint")
    return json.loads(raw)


def render(raw):
    if (set(raw)!={"goal","answer","pending","stop"} or raw["stop"] not in
        ("delivered","blocked","revised") or not isinstance(raw["pending"],list)
        or not isinstance(raw["answer"],str) or not raw["answer"].strip()):
        raise Gap("invalid state output")
    if not all(isinstance(x,str) and x.strip() for x in raw["pending"]):
        raise Gap("invalid pending item")
    missing=[x for x in raw["pending"] if x not in raw["answer"]]
    suffix="\n\n待办\n"+"\n".join("- "+x for x in missing) if missing else ""
    return encode(dict(goal=raw["goal"],answer=raw["answer"]+suffix))
