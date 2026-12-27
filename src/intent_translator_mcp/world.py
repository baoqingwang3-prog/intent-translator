"""Private local world. One SQLite file per owner. No MCP mutation endpoint.

A reviewed portfolio and immutable input snapshots determine permissions.
Outcomes and their supporting hashes are appended by the local host only.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from .portfolio import Portfolio, Block, lanes, schedule
from .personal_context import retrieve, MAX_DB


def fingerprint(path, limit=8*1024*1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("expected regular bounded file")
    with path.open("rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


@contextmanager
def session(path, owner, write=False):
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("invalid world")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(path.as_uri()+"?mode="+mode, uri=True, timeout=2)) as db, db:
        db.execute("pragma trusted_schema=off")
        db.execute("begin immediate" if write else "begin")
        raw, = db.execute("select payload from profile where id=1").fetchone()
        p = Portfolio.model_validate_json(raw)
        if not owner or owner != p.owner:
            raise ValueError("profile mismatch")
        yield db,p


def create(path, p):
    if not path.is_absolute():
        raise ValueError("use absolute world path")
    path.parent.mkdir(exist_ok=True, parents=True)
    os.close(os.open(path,os.O_CREAT | os.O_EXCL | os.O_WRONLY,0o600))
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE profile(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT);
            CREATE TABLE log(seq INTEGER PRIMARY KEY, task TEXT, event TEXT,
                          at INTEGER, detail TEXT, UNIQUE(task,event));
            CREATE TABLE denied(thread TEXT PRIMARY KEY);
        """)
        db.execute("insert into profile values(1,?)",(p.model_dump_json(),))


def revoke(path, owner, thread):
    with session(path, owner, True) as (db,p):
        db.execute("insert or ignore into denied values(?)",(thread,))


def project_read(world, store, query, context, *, owner=None, thread=None, now=None, hint=None):
    owner = owner or os.getenv("INTENT_TRANSLATOR_P19M_OWNER")
    thread = thread or os.getenv("INTENT_TRANSLATOR_P19M_THREAD")
    now = int(time.time()) if now is None else now
    if not owner or not thread:
        return None
    with session(world, owner) as (db,p):
        b = p.bindings.get(thread)
        if (not b or b.purpose != "recall" or not p.origin <= now < b.expires
                or db.execute("select 1 from denied where thread=?", (thread,)).fetchone()
                or not any(g.project==b.project and not g.suspended for g in p.goals.values())
                or fingerprint(store, MAX_DB) != p.store_digest):
            return None
        result = retrieve(store, query, context, now=now, bound=b.project, allowed_ids=frozenset(b.event_ids), hint=hint)
        if result and fingerprint(store, MAX_DB)==p.store_digest and result["project"]==b.project:
            return result
    return None


def events(db):
    return [(task,op,at,json.loads(body)) for task,op,at,body in db.execute(
        "select task,event,at,detail from log order by seq")]


def _append(db,key,event,now,**detail):
    db.execute("insert into log(task,event,at,detail) values(?,?,?,?)",
               (key,event,now,json.dumps(detail,ensure_ascii=False)))


def _plan(db,p,now):
    states, durations, reservations = {}, {}, []
    jobs = {t.key:t for t in p.tasks}
    for key,op,at,d in events(db):
        if at > now:
            raise ValueError("clock moved backwards")
        states[key] = op,d
        if op == "accepted":
            t = jobs[key]
            elapsed = max(1,(d["elapsed_ms"]+1000*p.seconds_per_tick-1)//(1000*p.seconds_per_tick))
            durations[p.goals[t.goal].project,t.kind,t.actor] = elapsed
    status = {}
    for key,(op,d) in states.items():
        status[key] = op
        if op == "claimed":
            # An overrun holds the lane and needs host intervention. Never repeat a side effect.
            end = d["end"]
            if now >= p.origin+end*p.seconds_per_tick:
                status[key], end = "overrun", p.horizon
            reservations.append(Block(actor=jobs[key].actor,start=d["start"],end=end))
    plan = schedule(p, status, now, reservations=reservations, observations=durations)
    plan["states"] = status
    return plan


def plan(path, owner, now):
    with session(path,owner) as (db,p):
        return _plan(db,p,now)


def claim(path, owner, key, now, *, manual=False):
    with session(path,owner,True) as (db,p):
        row = next((r for r in _plan(db,p,now)["planned"] if r["key"]==key), None)
        if not row or not row["ready"] or not (row["auto_read"] or manual):
            raise ValueError("not admitted")
        _append(db,key,"claimed",now,start=row["start"],end=row["end"])
        return row


def submit(path, owner, key, now, artifact, *, elapsed_ms=None):
    """Record actual material. Only a precommitted digest can auto-accept."""
    digest = fingerprint(artifact)
    with session(path,owner,True) as (db,p):
        t = next((t for t in p.tasks if t.key == key),None)
        history = [(op,at,d) for k,op,at,d in events(db) if k==key]
        if t is None or not history:
            raise ValueError("unknown or unclaimed")
        op,at,d = history[-1]
        if op != "claimed":
            if d.get("digest")==digest:
                return op
            raise ValueError("duplicate or conflicting result")
        if now < at:
            raise ValueError("clock moved backwards")
        elapsed_ms = (now-at)*1000 if elapsed_ms is None else elapsed_ms
        if type(elapsed_ms) is not int or elapsed_ms < 0 or abs(elapsed_ms-(now-at)*1000)>1000:
            raise ValueError("inconsistent measurement")
        verdict = ("review" if t.expected_sha256 is None else
                   "accepted" if t.expected_sha256==digest else "rejected")
        _append(db,key,verdict,now,digest=digest,elapsed_ms=elapsed_ms)
        return verdict


def review(path, owner, key, now, artifact, *, accepted, evidence, corrections=None):
    """Local adjudicator only. No inference from silence, prompts or model satisfaction."""
    if type(accepted) is not bool or (corrections is not None and
        (type(corrections) is not int or corrections < 0)):
        raise ValueError("invalid feedback")
    digest, proof = fingerprint(artifact), fingerprint(evidence)
    if proof == digest or evidence.stat().st_size == 0:
        raise ValueError("separate evidence required")
    with session(path,owner,True) as (db,p):
        history = [(op,at,d) for k,op,at,d in events(db) if k==key]
        if not history or history[-1][0]!="review" or history[-1][2]["digest"]!=digest or now<history[-1][1]:
            raise ValueError("stale verdict")
        _append(db,key,"accepted" if accepted else "rejected",now,
                evidence=proof,corrections=corrections,**history[-1][2])


def main():
    parser = argparse.ArgumentParser(description="Personal project scheduling, local decisions only")
    parser.add_argument("--world",type=Path,required=True)
    parser.add_argument("--owner",required=True)
    sub = parser.add_subparsers(dest="command",required=True)
    sub.add_parser("init").add_argument("source",type=Path)
    sub.add_parser("plan")
    sub.add_parser("revoke").add_argument("thread")
    sub.add_parser("log")
    claim_p = sub.add_parser("claim")
    claim_p.add_argument("key")
    claim_p.add_argument("--manual",action="store_true")
    for action in ("submit","review"):
        tool = sub.add_parser(action)
        tool.add_argument("key")
        tool.add_argument("artifact",type=Path)
        if action == "review":
            tool.add_argument("--evidence",type=Path,required=True)
            tool.add_argument("--verdict",choices=("accepted","rejected"),required=True)
            tool.add_argument("--corrections",type=int)
    a = parser.parse_args()
    path,owner,now = a.world.absolute(),a.owner,int(time.time())
    if a.command == "init":
        p=Portfolio.model_validate_json(a.source.read_bytes())
        if owner != p.owner:
            raise ValueError("wrong profile")
        create(path,p)
    elif a.command == "plan":
        print(json.dumps(plan(path,owner,now),ensure_ascii=False,indent=2))
    elif a.command=="claim":
        print(json.dumps(claim(path,owner,a.key,now,manual=a.manual)))
    elif a.command=="submit":
        print(submit(path,owner,a.key,now,a.artifact))
    elif a.command=="review":
        review(path,owner,a.key,now,a.artifact,accepted=a.verdict=="accepted",
               evidence=a.evidence,corrections=a.corrections)
    elif a.command=="revoke":
        revoke(path,owner,a.thread)
    else:
        with session(path,owner) as (db,p):
            print(json.dumps(events(db),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
