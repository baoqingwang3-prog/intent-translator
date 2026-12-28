"""Reproduce reads against a fresh corpus and bind open judgments to delivered bytes."""
from __future__ import annotations

import json
import re
from pathlib import Path
from .research import Gap, Laboratory, encode, seal, sha


def prepare(job, *, full=False, pins=()):
    from .research import initial_turns
    frame = dict(original=job["original"], project=job["snapshot"]["project"],
                 snapshot=job["label"], earlier=initial_turns(job["memory"], full=full, pins=pins))
    if not full:
        frame["available_history"] = len(job["memory"]["events"])
        frame["task"] = job["memory"]["task"]
    return encode(frame)


def replay(job, store, events, *, expected, receipts, admitted):
    """No hidden gold table. Rebuild data and rerun all executed plans including errors."""
    if not isinstance(events,list) or len(events)>32 or seal(events) != receipts:
        raise Gap("changed transcript")
    lab = Laboratory(job, store, expected=expected, admitted=admitted)
    from .research_cycle import Cycle
    cycle = Cycle(lab,checking=True) if "cycle" in job else None
    valid, failures = {}, []
    try:
        for i,event in enumerate(events,1):
            eid = "E"+str(i)
            if event["task"] != expected or event["id"] != eid:
                raise Gap("foreign or reordered event")
            op = event["op"]
            try:
                out = cycle.perform(event["input"]) if op=="probe" and cycle else lab.perform(op,event["input"])
            except (ValueError, TypeError, KeyError) as exc:
                out = dict(error=str(exc)[:250])
            if encode(out) != encode(event["output"]):
                raise Gap("evidence does not replay")
            if isinstance(out,dict) and "error" in out:
                failures.append(eid)
            elif op in ("query","probe"):
                results=out["rows"] if op=="probe" else out
                statements=cycle.statements(event["input"]) if op=="probe" and results else event["input"]
                for n,row in enumerate(results,1):
                    ref = eid+"."+str(n)
                    if "error" in row:
                        failures.append(ref)
                    else:
                        valid[ref] = dict(kind="query", data=row, statement=statements[n-1])
            else:
                valid[eid] = dict(kind=op, data=out)
    finally:
        lab.close()
    return valid,failures


def read_events(folder):
    f = list(Path(folder).glob("E*.json"))
    return [json.loads((Path(folder)/("E"+str(i)+".json")).read_bytes())
            for i in range(1,len(f)+1)]


def inspect(job, store, events, output, *, expected, receipts, delivered, admitted):
    """Output can be rendered, but structural success is explicitly not scientific acceptance."""
    if sha(output) != delivered:
        raise Gap("changed output")
    payload = json.loads(output)
    if set(payload) != {"goal","answer"} or not all(isinstance(v,str) and v.strip() for v in payload.values()):
        raise Gap("invalid response")
    evidence, errors = replay(job,store,events,expected=expected,receipts=receipts,admitted=admitted)
    refs = sorted(set(re.findall(r"(?<![a-zA-Z0-9])E[0-9]+(?:\.[0-9]+)?",payload["answer"])))
    missing = sorted(set(refs)-evidence.keys())
    queries = [key for key in refs if key in evidence and evidence[key]["kind"]=="query"]
    sources = {k for key in queries for k in evidence[key]["data"]["sources"]}
    source_map = {}
    lab = Laboratory(job,store,expected=expected,admitted=admitted)
    try:
        for k in sources:
            source_map[k] = lab.files[k][0]
    finally:
        lab.close()
    return dict(key=seal([expected, receipts, delivered]), refs=refs, invalid=missing,
                cited_queries=queries, sources=source_map, failed_calls=errors,
                replayed=len(events), judgment="pending", authorizes=False,
                semantic_acceptance=None)


def adjudicate(audit, verdict, *, required, empirical, reviewer, executor, admitted):
    """Only an independent, scoped reviewer can close a predeclared obligation.

    Reviewer identity, original criteria and verdict come from the host, never
    from the producer. The host must authenticate reviewers separately.
    """
    if (admitted is not True or not reviewer or not executor or reviewer == executor
            or audit["key"] != verdict["key"] or not required
            or len(set(required)) != len(required) or not set(empirical) <= set(required)):
        raise Gap("unbound review")
    rows = verdict["items"]
    if len(rows)!=len(required) or {r["criterion"] for r in rows} != set(required):
        raise Gap("incomplete review")
    status = []
    for r in rows:
        state = r["state"]
        if (state not in ("pass","fail","unknown") or not isinstance(r["why"],str)
                or not r["why"].strip() or not isinstance(r["refs"], list)
                or not set(r["refs"]) <= set(audit["refs"])):
            raise Gap("invalid finding")
        if (state == "pass" and r["criterion"] in empirical
                and not set(r["refs"]).intersection(audit["cited_queries"])):
            state = "unknown"
        status.append(state)
    if audit["invalid"]:
        status.append("unknown")
    result = "fail" if "fail" in status else "unknown" if "unknown" in status else "pass"
    return dict(key=audit["key"], judgment=result, semantic_acceptance=result=="pass",
                review=seal(verdict), reviewer=reviewer, authorizes=False)
