"""Reference host for an already admitted task. No live registration or grants."""
from dataclasses import asdict
from hashlib import sha256
from intent_translator_mcp import native_delivery as nd
from intent_translator_mcp.checked_delivery import _load
from intent_translator_mcp.outcome import inspect
from intent_translator_mcp.passive import EvidenceGap
from intent_translator_mcp.reliability import digest


def ongoing(task, history, *, resume, pins=(), budget=24576):
    """Keep all still-effective requests and the current exchange when resuming.

    The host must provide a single task history, retire revoked events via
    confirmed revisions, and pin any older proposals explicitly relied on.
    Starting a separate task must not carry any part of the previous history.
    """
    if type(resume) is not bool or (not resume and pins):
        raise EvidenceGap("inconsistent task continuation")
    if not resume:
        return nd.Recall(task, resume=False, budget=budget)
    keep = tuple(event.ordinal for event in history.active() if event.actor == "user")
    return nd.Recall.dialogue(task, history, pins=keep+tuple(pins), budget=budget)


def audit_written(req, *, sealed_request, reply, sealed_reply, artifact, sealed_output,
                  materials, scope, admitted):
    """Readback stage. Pass externally recorded fingerprints and bytes read from disk.

    This certifies only that the model text was preserved and the requested table
    matches the frozen data. Free prose is never automatically marked correct.
    """
    req.validate(scope, admitted)
    if req.signature != sealed_request or sha256(reply).hexdigest() != sealed_reply:
        raise EvidenceGap("wrong delivery or reply")
    data = _load(reply)
    if (set(data) != {"goal", "answer"} or not all(isinstance(x, str) and x.strip()
            for x in data.values()) or "### 原表复算" in data["answer"]):
        raise EvidenceGap("invalid response")
    audit = inspect(artifact, expected=sealed_output, original=data["answer"],
                    scope=scope, views=req.views, materials=materials, admitted=admitted,
                    binding=req.binding)
    return dict(audit, request=req.signature, reply=sealed_reply, requires_review=True,
                review_key=digest([asdict(scope), sealed_request, sealed_reply, sealed_output]),
                text_verified=False)


if __name__ == "__main__":
    import json
    from intent_translator_mcp.continuity import Event, History
    from intent_translator_mcp.outcome import View
    from intent_translator_mcp.reliability import Scope
    here = Scope("owner", "thread", "lab", "native", "S", "replay", 10)
    h = History.start(here, "job")
    for i, (actor, text) in enumerate([("user","只查表，先不要发布。"),
                                      ("proposal","上次的推测。"),
                                      ("user","以第二版为准。"),
                                      ("proposal","我找到了这张表。")], 1):
        h = h.append(here,"job",Event(i,i,actor,text),admitted=True)
    data = b"id,group,events\n001,A,3\n002,B,1\n003,A,2\n"
    key = sha256(data).hexdigest()
    view = View("明细", key, "lab", "thread", 6, ("id",), ("group",), ("events",))
    args = dict(scope=here, admitted=True, materials={key:data})
    request = nd.plan(original="各组加起来呢？",history=h,recall=ongoing("job",h,resume=True),
                      views=(view,), **args)
    signature = request.signature
    assert request.recall == (1,3,4)
    # Local fixture only. Real integrations use nd.run with the native callback.
    message = json.dumps(dict(goal="分组求和",answer="以下按组列出合计。")).encode()
    receipt = sha256(message).hexdigest()
    content, trace = nd.finish(request,message,**args)
    import tempfile
    with tempfile.TemporaryFile() as file:
        file.write(content)
        file.seek(0)
        audit = audit_written(request,sealed_request=signature,reply=message,
                              sealed_reply=receipt,artifact=file.read(),sealed_output=trace["delivery"],**args)
    assert audit["rows"] == 2 and audit["requires_review"] and audit["semantic_acceptance"] is None
    print(content.decode())
    print(json.dumps(audit))
