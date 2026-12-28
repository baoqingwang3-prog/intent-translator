"""One native generation. No rewriting, permission grants, or model retries."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256

from .checked_delivery import _encode, _load
from .continuity import History
from .outcome import appendix, inspect, ledger, manifest
from .passive import prepare, dispatch, EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Recall:
    task: str
    parents: tuple[tuple[int, int], ...] = ()
    pins: tuple[int, ...] = ()
    resume: bool = True
    budget: int = 24576

    @classmethod
    def dialogue(cls, task, history, *, pins=(), resume=True, budget=24576):
        """Derive adjacency pairs from a chronological host dialogue.

        A reply depends on its pending requests. An unanswered follow-up
        depends on the most recent visible response. Never stitch across
        a retired event. Host-supplied pins can keep earlier limits live.
        """
        edges, pending, last = [], [], None
        for e in history.active():
            if last and e.ordinal != last.ordinal+1:
                pending, last = [], None
            if e.actor == "user":
                pending.append(e.ordinal)
            elif pending:
                edges.extend((e.ordinal, i) for i in pending)
                pending.clear()
            elif last:
                edges.append((e.ordinal, last.ordinal))
            last = e
        if pending:
            parent = pending[0]-1
            edges.extend((pending[-1], k) for k in pending[:-1])
            if any(e.ordinal == parent for e in history.active()):
                edges.append((pending[-1], parent))
        return cls(task, tuple(edges), tuple(pins), resume, budget)

    def select(self, history: History, scope, *, admitted):
        """Recover the live exchange and transitive dependencies, not nearest text.

        Edges and persistent commitments come from the host. Neither recency nor
        an old answer creates authority to act. Explicit omissions are recorded.
        """
        if admitted is not True:
            raise PermissionError("not admitted")
        history.check(scope, self.task)
        active = history.active()
        index = {e.ordinal: e for e in active}
        if (type(self.budget) is not int or self.budget < 0 or type(self.resume) is not bool
                or any(type(i) is not int or i not in index for i in self.pins)):
            raise EvidenceGap("invalid recall or retired pin")
        links = {}
        for child, parent in self.parents:
            if (type(child) is not int or type(parent) is not int or child not in index
                    or parent not in index or parent >= child):
                raise EvidenceGap("missing, stale or noncausal dependency")
            links.setdefault(child, set()).add(parent)
        stack = list(self.pins)
        if self.resume and active:
            stack.append(active[-1].ordinal)
        keep = set()
        while stack:
            n = stack.pop()
            if n not in keep:
                stack.extend(links.get(n, ()))
                keep.add(n)
        chosen = [(e.ordinal, e.actor, e.text) for e in active if e.ordinal in keep]
        if chosen and len(_encode(chosen)) > self.budget:
            raise EvidenceGap("cannot fit complete dependents")
        return chosen, dict(used=sorted(keep), omitted=sorted(index.keys()-keep),
                            checkpoint=history.checkpoint()[1], authorizes=False)


@dataclass(frozen=True)
class Request:
    packet: object
    recall: tuple[int, ...]
    binding: str
    views: tuple
    rows: tuple[str, ...]
    scope: str
    signature: str

    def validate(self, scope, admitted):
        if admitted is not True or self.scope != digest(asdict(scope)):
            raise PermissionError("wrong scope")
        if (manifest(scope, self.views) != self.binding or self.signature != digest([
                self.scope, self.binding, self.rows, self.recall, sha256(self.packet.body).hexdigest()])):
            raise EvidenceGap("changed delivery plan")


def plan(*, original, scope, admitted, materials, views=(), history=None, recall=None,
         context=(), prefix=b"", limit=65536):
    """context is host-approved explanatory material, never executable policy."""
    if admitted is not True:
        raise PermissionError("not admitted")
    if (not isinstance(original, str) or not original.strip() or not isinstance(prefix, bytes)
            or type(limit) is not int or limit < 1 or (history is None) != (recall is None)):
        raise EvidenceGap("invalid native request")
    frame = {"original": original}
    used = ()
    if history is not None:
        turns, info = recall.select(history, scope, admitted=True)
        used = tuple(info["used"])
        if turns:
            frame["turns"] = turns
    if context:
        from .reliability import select_sources
        data, conflicts, denied = select_sources(scope, context)
        if conflicts or denied:
            raise EvidenceGap("untrusted explanatory context")
        frame["materials"] = data
    views = tuple(views)
    rows = ledger(views, materials, scope=scope, admitted=True)
    if rows:
        frame["computed"] = rows
    # For an ordinary turn the native transport sees the exact user bytes.
    body = prefix + (original.encode() if len(frame) == 1 else _encode(frame))
    if len(body) > limit:
        raise EvidenceGap("native packet exceeds budget")
    packet = prepare(scope, body, admitted=True)
    binding, sid = manifest(scope, views), digest(asdict(scope))
    sig = digest([sid, binding, rows, used, sha256(body).hexdigest()])
    return Request(packet, used, binding, views, rows, sid, sig)


def finish(req, reply, *, materials, scope, admitted):
    """Issue structural proof only. Free prose always stays ungraded."""
    req.validate(scope, admitted)
    response = _load(reply)
    if (set(response) != {"goal","answer"} or any(not isinstance(response[k], str)
            or not response[k].strip() for k in response)):
        raise EvidenceGap("malformed response")
    prose = response["answer"]
    if "### 原表复算" in prose:
        raise EvidenceGap("host appendix cannot be impersonated")
    output = (prose+appendix(req.rows)).encode()
    trace = inspect(output, expected=sha256(output).hexdigest(), original=prose,
                    scope=scope, admitted=True, views=req.views, binding=req.binding, materials=materials)
    trace.update(request=sha256(req.packet.body).hexdigest(), reply=sha256(reply).hexdigest(),
                 history=req.recall, proof_scope="host_table_only", text_verified=False)
    return output, trace


def run(native, req, *, materials, scope, admitted, monitor, rubric, family, active):
    req.validate(scope, admitted)
    trace = {}

    def deliver(data):
        answer, audit = finish(req, native(data), materials=materials, scope=scope, admitted=True)
        trace.update(audit)
        return answer

    return dispatch(deliver, req.packet, monitor, scope, rubric, family, active=active), trace
