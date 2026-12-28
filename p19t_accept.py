"""Combine independent replay, original obligations and open evidence checks."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p19t_review as claims
from intent_translator_mcp import research_audit as audit, research as lab


def verify(job, store, events, output, receipt, *, contract, expected_contract,
           verdict, reviewer, callback, admitted):
    """Caller authenticates the receipt, expected contract and independent reviewer.

    contract.required and contract.empirical are the frozen original obligations.
    checks are independent post-execution probes, kept outside the solver. Pin the
    combined contract before invoking a reviewer. Side effects are never authorized.
    """
    if (admitted is not True or not reviewer or not receipt.get("session")
            or reviewer == receipt["session"] or lab.seal(contract) != expected_contract
            or contract.get("job") != receipt["job"]):
        raise lab.Gap("untrusted review or mismatched contract")
    report = audit.inspect(job, store, events, output, expected=receipt["job"],
                           receipts=receipt["receipts"], delivered=receipt["delivered"],
                           admitted=True)
    action = audit.adjudicate(report, verdict, required=contract["required"],
                              empirical=contract["empirical"], reviewer=reviewer,
                              executor=receipt["session"], admitted=True)
    context, bound = claims.envelope(job, output, report, receipt, contract["checks"])
    semantic = claims.assess(context, expected=bound, reviewer=reviewer,
                             executor=receipt["session"], callback=callback)
    if lab.seal(contract) != expected_contract or lab.seal(verdict) != action["review"]:
        raise lab.Gap("changed review material")
    result = action["judgment"]
    if semantic["evidence_state"] == "contradicted":
        result = "fail"
    elif semantic["evidence_state"] == "unknown" and result != "fail":
        result = "unknown"
    return dict(key=report["key"], action=action, claims=semantic, contract=expected_contract,
                judgment=result, semantic_acceptance=result=="pass", authorizes=False)
