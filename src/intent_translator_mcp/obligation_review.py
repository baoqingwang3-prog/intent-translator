"""Optional host review of restated pending work after an authenticated transition."""
from __future__ import annotations

import json
from pathlib import Path

from .research import Gap, encode, seal
from .research_cycle import persist, restore


def _apply(directory, decision):
    original = restore(directory, decision["checkpoint"])
    if not original.get("parent"):
        raise Gap("needs an earlier checkpoint")
    parent = restore(directory, original["parent"])
    if (original["identity"] != parent["identity"]
            or original["turns"] <= parent["turns"]
            or original["cutoff"] <= parent["cutoff"]):
        raise Gap("incompatible checkpoints")
    result = json.loads(encode(original))
    current = result["issues"]
    earlier = parent["issues"]
    if not isinstance(decision["links"], list) or not decision["links"]:
        raise Gap("expected explicit decisions")
    for link in decision["links"]:
        keep, repeated = link["retain"], link["restatement"]
        if (link.get("relation") != "same-obligation"
                or not isinstance(link.get("basis"), str) or not link["basis"].strip()
                or keep not in earlier or keep not in current or repeated in earlier
                or repeated not in current or not isinstance(keep, str)):
            raise Gap("review only an old open item and its new restatement")
        old, new = current[keep], current[repeated]
        # An incoming row cannot supersede an older constraint or carry authority.
        for key, item in ((keep, old), (repeated, new)):
            if (item.get("authority") is not False or not item.get("source")
                    or seal([original["identity"], item["text"]])[:20] != key):
                raise Gap("unbound pending item")
        if earlier[keep] != original["issues"][keep] or new.keys() != {"source","text","authority"}:
            raise Gap("changed status or nested replacement")
        old["review"] = seal(decision)
        del current[repeated]
    return result


def consolidate(directory, checkpoint, decision, *, reviewer, executor, admitted=False):
    """Call only from the trusted host after checking scope, conditions and evidence.

    Review authority and the checkpoint pointer come from the host, never from
    generated answers. No fuzzy similarity, new authorization or inferred closure.
    """
    if (admitted is not True or not reviewer or not executor or reviewer == executor
            or not isinstance(decision, dict) or checkpoint != decision.get("checkpoint")
            or decision.get("reviewer") != reviewer or decision.get("executor") != executor):
        raise Gap("unbound review")
    note = json.loads(encode(decision))
    new = _apply(directory, note)
    review_key = persist(Path(directory) / "reviews", note)
    new_key = persist(directory, new)
    return new_key, review_key


def recheck(directory, checkpoint, reviewed, review_key, *, admitted=False):
    """Reconstruct from the retained originals and a separately pinned review receipt."""
    if admitted is not True:
        raise Gap("admission required")
    note = restore(Path(directory) / "reviews", review_key)
    if note["checkpoint"] != checkpoint or note["reviewer"] == note["executor"]:
        raise Gap("wrong review")
    expected = _apply(directory, note)
    if expected != restore(directory, reviewed):
        raise Gap("pending-item history diverged")
    return expected
