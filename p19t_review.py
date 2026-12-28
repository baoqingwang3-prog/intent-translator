"""Independent claim review for a readback. No model provider or tool grants."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent/"src"))
from intent_translator_mcp import research as lab


def review_input(job, evidence_report, answer, *, checks, expected):
    """The host, not the answerer, owns the checks, data and independent record.

    Each record contains a question in ordinary language and separate evidence
    obtained by the reviewer. No source selection or target results are revealed
    to the producing model.
    """
    context = dict(original=job["original"], answer=answer, checks=checks,
                   key=evidence_report["key"])
    if lab.seal(context)!=expected or not checks or evidence_report["invalid"]:
        raise lab.Gap("review not bound to valid evidence")
    if any(not row["question"].strip() or not row["id"] for row in checks):
        raise lab.Gap("empty criterion")
    if len(set(r["id"]for r in checks))!=len(checks):
        raise lab.Gap("duplicate criterion")
    return context


def assess(context, *, expected, reviewer, executor, callback):
    """Evaluate an open-ended answer with a separate, host-provided reviewer.

    A pass here corroborates a finding, never authorizes execution or replaces a
    required environmental check. A failed or unsupported finding blocks closure.
    """
    if not reviewer or not executor or executor==reviewer or lab.seal(context)!=expected:
        raise lab.Gap("reviewer or evidence mismatch")
    verdict=callback(lab.encode(context))
    if lab.seal(context)!=expected:
        raise lab.Gap("review input changed")
    fields={r["id"]:r for r in context["checks"]}
    if not isinstance(verdict,dict) or fields.keys()!=verdict.keys():
        raise lab.Gap("missing or unexpected review")
    for key,item in verdict.items():
        if (not isinstance(item,dict) or set(item)!={"state","why","quote"}
                or item["state"] not in ("supported","contradicted","unknown")
                or not isinstance(item["why"],str) or not item["why"].strip()
                or not isinstance(item["quote"],str)):
            raise lab.Gap("ambiguous reviewer verdict")
        if (item["state"]!="unknown" and (not item["quote"].strip()
                or item["quote"] not in context["answer"])):
            raise lab.Gap("review did not locate the claim")
        if not fields[key].get("evidence") and item["state"]!="unknown":
            raise lab.Gap("unsupported review")
    outcome="corroborated"
    if any(row["state"]=="contradicted" for row in verdict.values()):
        outcome="contradicted"
    elif any(row["state"]=="unknown" for row in verdict.values()):
        outcome="unknown"
    return dict(key=context["key"], review=expected, evidence_state=outcome,
                findings=verdict, reviewer=reviewer, executor=executor, authorizes=False,
                semantic_acceptance=None)


def envelope(job, output, report, receipt, checks):
    """Caller must retain pinned process receipts separately from the response."""
    if (lab.sha(output)!=receipt["delivered"] or lab.seal(job)!=receipt["job"]
            or report["key"]!=lab.seal([receipt[x]for x in ("job","receipts","delivered")])):
        raise lab.Gap("changed proposal")
    answer=json.loads(output)["answer"]
    seal=lab.seal(dict(original=job["original"],answer=answer,checks=checks,key=report["key"]))
    return review_input(job,report,answer,checks=checks,expected=seal),seal
