"""Local longitudinal observations. Caller = trusted host, never an MCP endpoint.
A recorded evaluation, a delivered response and a confirmed user signal differ.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager,closing
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time
from typing import Literal
from pydantic import Field
from .portfolio import Key, Digest, Strict
from .world import fingerprint
from .panels import stamp


def _receipt(path, item, kind):
    # The trusted local exporter binds payload to a distinct actual message ID.
    if path.stat().st_size>65536:
        raise ValueError("receipt too large")
    data=json.loads(path.read_bytes())
    if (not isinstance(data,dict) or data.get("type")!=kind or data.get("digest")!=stamp(item.model_dump())
            or data.get("source_id")!=item.source_id or data.get("confirmed") is not True):
        raise ValueError("unbound receipt")



class Delivery(Strict):
    owner: Key
    project: Key
    run: Key
    version: Key
    kind: Key
    artifact: Digest
    thread: Digest
    when: int = Field(gt=0)
    duration_ms: int = Field(ge=0,le=10**10)
    # A live delivery needs a distinct host receipt. Replays never enter live metrics.
    cohort: Literal["replay","live"]
    source_id: Digest


class Signal(Strict):
    owner: Key
    project: Key
    run: Key
    artifact: Digest
    thread: Digest
    source_id: Digest
    when: int = Field(gt=0)
    outcome: Literal["correction","accepted","change_request","withdraw","unresolved"]
    supersedes: Digest | None = None


@contextmanager
def _connect(path: Path,write=False):
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("invalid log path")
    with closing(sqlite3.connect(path.as_uri()+("?mode=rwc" if write else "?mode=ro"),uri=True,timeout=4)) as db, db:
        db.execute("pragma trusted_schema=off")
        if write:
            db.execute("begin immediate")
            db.execute("create table if not exists deliveries(owner text,run text,source text,body text,proof text,seen integer,primary key(owner,run),unique(owner,source))")
            db.execute("create table if not exists signals(owner text,run text,source text,body text,proof text,seen integer,primary key(owner,source))")
        else:
            db.execute("begin")
        yield db


def register(path: Path,item: Delivery,output: Path,receipt: Path):
    """A proof file is made by the delivery host, not by the answering model."""
    proof=fingerprint(receipt)
    if fingerprint(output)!=item.artifact or proof==item.artifact or receipt.stat().st_size==0:
        raise ValueError("missing delivery evidence")
    if item.cohort=='live':
        _receipt(receipt,item,'delivered')
    if item.when>int(time.time()):
        raise ValueError("future delivery")
    with _connect(path,True) as db:
        row=db.execute("select body,proof from deliveries where owner=? and run=?",(item.owner,item.run)).fetchone()
        data=item.model_dump_json()
        if row:
            if row==(data,proof):
                return False
            raise ValueError("conflicting delivery")
        db.execute("insert into deliveries values(?,?,?,?,?,?)",(item.owner,item.run,item.source_id,data,proof,int(time.time())))
        return True


def record(path: Path,item: Signal,receipt: Path):
    """Import an explicitly classified human event; no text inference or silent assent."""
    proof=fingerprint(receipt)
    now=int(time.time())
    _receipt(receipt,item,'human')
    if receipt.stat().st_size==0 or item.when>now:
        raise ValueError("missing or future signal")
    with _connect(path,True) as db:
        row=db.execute("select body,proof from deliveries where owner=? and run=?",(item.owner,item.run)).fetchone()
        if not row:
            raise ValueError("unknown run")
        d=Delivery.model_validate_json(row[0])
        if (d.cohort!='live' or (d.thread,d.project,d.artifact)!=(item.thread,item.project,item.artifact)
                or item.when<d.when or proof in (d.artifact,row[1]) or item.source_id==d.source_id):
            raise ValueError("feedback does not match a live delivery")
        existing=db.execute("select body,proof from signals where owner=? and source=?",(item.owner,item.source_id)).fetchone()
        data=item.model_dump_json()
        if existing:
            if existing==(data,proof):
                return False
            raise ValueError("conflicting feedback event")
        if item.outcome=='withdraw':
            old=db.execute("select body from signals where owner=? and run=? and source=?",(item.owner,item.run,item.supersedes)).fetchone()
            if not old:
                raise ValueError("missing original")
            prior=Signal.model_validate_json(old[0])
            if prior.outcome=='withdraw' or prior.when>item.when:
                raise ValueError("not retractable")
        elif item.supersedes:
            raise ValueError("withdraw before replacing")
        db.execute("insert into signals values(?,?,?,?,?,?)",(item.owner,item.run,item.source_id,data,proof,now))
        return True


def report(path:Path,owner:str,version:str,*,as_of=None,window_days=7,lookback=90,project=None):
    """Window is [delivery, delivery + window). Missing or unsettled != zero."""
    now=int(time.time()) if as_of is None else as_of
    if not (1<=window_days<=lookback<=3650 and 0<now<=int(time.time())):
        raise ValueError("invalid observation cutoff")
    groups={};runs={}
    with _connect(path)as db:
        for body, in db.execute("select body from deliveries where owner=? and seen<=?",(owner,now)):
            d=Delivery.model_validate_json(body)
            if (d.cohort=='live' and d.version==version and now-86400*lookback<=d.when<=now
                    and (project is None or d.project==project)):
                runs[d.run]=d
                groups[d.run]=[]
        for key,body in db.execute("select run,body from signals where owner=? and seen<=?",(owner,now)):
            if key in groups:
                item=Signal.model_validate_json(body)
                if item.when<=now:
                    groups[key].append(item)
    missing=open_window=known=corrected=count=late=0
    settled_times={}
    for key,items in groups.items():
        d=runs[key]
        end=d.when+86400*window_days
        removed={x.supersedes for x in items if x.outcome=='withdraw'}
        active=[x for x in items if x.source_id not in removed and x.outcome!='withdraw']
        late+=sum(x.when>=end and x.outcome=='correction' for x in active)
        events=[x for x in active if x.when<end and x.outcome!='change_request']
        if now<end:
            open_window+=1
            continue
        # Without a final explicit acceptance, allow only a lower bound.
        events.sort(key=lambda x:x.when)
        c=sum(x.outcome=='correction' for x in events)
        count+=c
        if (not events or events[-1].outcome!='accepted'
                or any(x.when==events[-1].when and x.outcome!='accepted' for x in events)):
            missing+=1
            continue
        known+=1
        corrected+=int(c>0)
        if not c and d.duration_ms:
            settled_times.setdefault((d.project,d.kind),[]).append(d.duration_ms)
    # Only complete cohorts have an estimable numerator, never fill gaps with zero.
    complete=known>0 and missing==0
    return dict(owner=owner,version=version,live=len(runs),pending=open_window,unconfirmed=missing,confirmed=known,
                mature=len(runs)-open_window,window_days=window_days,lookback=lookback,
                observed_mature_corrections=count,late_corrections=late,
                corrections=count if complete else None,corrections_per_delivery=count/known if complete else None,
                first_pass=(known-corrected)/known if complete else None,
                planning_hints=[dict(project=p,kind=k,n=len(v),median_seconds=math.ceil(statistics.median(v)/1000))
                    for (p,k),v in sorted(settled_times.items()) if len(v)>=3 and complete])


def projected_portfolio(portfolio, snapshot):
    """Advisory duration floor. The caller validates owner and applies only on a new plan."""
    if snapshot['owner']!=portfolio.owner:
        raise ValueError("owner mismatch")
    floors={(h['project'],h['kind']):h['median_seconds'] for h in snapshot['planning_hints']}
    record=portfolio.model_dump()
    for t in record['tasks']:
        key=(portfolio.goals[t['goal']].project,t['kind'])
        if t['approved_read'] and key in floors:
            ticks=math.ceil(floors[key]/portfolio.seconds_per_tick)
            t['duration']=max(ticks,t['duration'])
    return type(portfolio).model_validate(record)


def main():
    parser=argparse.ArgumentParser(description="Trusted local feedback importer. Never infer feedback from silence.")
    parser.add_argument("--db",required=True,type=Path)
    sub=parser.add_subparsers(dest="cmd",required=True)
    for name in ("delivery","feedback"):
        q=sub.add_parser(name)
        q.add_argument("item",type=Path)
        q.add_argument("evidence",type=Path)
        if name=="delivery":
            q.add_argument("output",type=Path)
    q=sub.add_parser("report")
    q.add_argument("owner")
    q.add_argument("version")
    q.add_argument("--project")
    q.add_argument("--window",type=int,default=7)
    q.add_argument("--days",type=int,default=90)
    args=parser.parse_args()
    path=args.db.absolute()
    if args.cmd=='delivery':
        value=register(path,Delivery.model_validate_json(args.item.read_bytes()),args.output,args.evidence)
    elif args.cmd=='feedback':
        value=record(path,Signal.model_validate_json(args.item.read_bytes()),args.evidence)
    else:
        value=report(path,args.owner,args.version,project=args.project,window_days=args.window,lookback=args.days)
    print(json.dumps(value,ensure_ascii=False))

if __name__=='__main__':
    main()
