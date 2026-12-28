"""P19R host adapter. One native response with locally addressable evidence."""
from __future__ import annotations

from dataclasses import dataclass, asdict, replace
from hashlib import sha256
import re

from .checked_delivery import Plan, _load, _encode, verify
from .claim_check import audit, partition, compare
from .continuity import Window, History
from .passive import EvidenceGap, prepare, dispatch
from .pragmatics import perspective
from .reliability import digest
from .proof_index import _object


@dataclass(frozen=True)
class Request:
    bound: Plan
    passages: tuple
    window: Window | None
    required: tuple
    checksum: str

    def schema(self):
        props = {"goal": {"type": "string", "maxLength": 210},
                 "answer": {"type": "string", "maxLength": 900}}
        if self.window:
            props["references"] = dict(type="array", maxItems=16, items=_object({
                "turn": {"type": "integer"}, "anchor": {"type": "string", "maxLength": 128}}))
        return _object(props)


def _signature(bound, passages, window, required):
    return digest([asdict(bound.packet) | {"body": sha256(bound.packet.body).hexdigest()},
                   bound.request_hash, bound.scope_hash, bound.fields, bound.evidence, bound.tables,
                   [asdict(s) for s in bound.segments], [asdict(p) for p in passages],
                   asdict(window) if window else None, required, bound.appendix_limit])


def compact(bound, *, scope, offset, admitted, history: History | None = None, task=None,
            roles=None, history_budget=24576, overhead=4096):
    """Receive an admitted checked_delivery.plan. Keep its trusted instruction prefix.

    The prefix must specify goal/answer and allow inline citation IDs. Host owns
    history admission and roles. A source labeled method can never prove an outcome.
    """
    if admitted is not True or digest(asdict(scope)) != bound.scope_hash:
        raise PermissionError("scope/admission mismatch")
    raw = bound.packet.body
    if (type(offset) is not int or not 0 <= offset < len(raw) or type(overhead) is not int
            or overhead < 0 or sha256(raw).hexdigest() != bound.request_hash
            or bound.reading is not None or bound.require_account):
        raise EvidenceGap("changed or incompatible plan")
    src = _load(raw[offset:])
    if set(src)-{"original","prior","constraints","tool","evidence","active_task"}:
        raise EvidenceGap("unmapped request fields")
    if set(src["evidence"])-{"facts","comparisons"}:
        raise EvidenceGap("unmapped source fields")
    prior, original = (dict(bound.fields)[k] for k in ("prior", "original"))
    if src["prior"] != prior or src["original"] != original:
        raise EvidenceGap("turn mismatch")
    window = None
    frame = {"original": original}
    if "tool" in src:
        frame["tool"] = src["tool"]
    if history is not None:
        window = history.window(scope, task, prior=prior, budget=history_budget, admitted=True)
        frame["turns"] = window.present()
        frame["omitted_proposals"] = window.omitted
    elif prior:
        frame["prior"] = prior
    # Transport the original wording, without duplicating compiler glosses.
    if src["constraints"]:
        frame["解析候选"] = [[c["type"], c.get("action"), c.get("text")] for c in src["constraints"]]
    kinds = dict(roles or {})
    facts, tables = dict(bound.evidence), dict(bound.tables)
    if (set(kinds)-facts.keys() or set(kinds)&tables.keys()
            or any(k not in ("context","method","material") for k in kinds.values())):
        raise EvidenceGap("bad source role")
    if "history" in facts:
        if facts["history"] != prior:
            raise EvidenceGap("different prior")
        kinds["history"] = "context"
    passages, sources, required = [], {}, []
    for name, value in facts.items():
        if name == "history":
            continue
        role = "table" if name in tables else kinds.get(name, "material")
        text = tables.get(name, value)
        parts = partition(name, text, role)
        if "".join(p.text for p in parts) != text:
            raise EvidenceGap("evidence omitted")
        sources[name] = [role, {str(i): p.text for i, p in enumerate(parts, len(passages)+1)}]
        passages.extend(parts)
        if role in ("material", "table"):
            required.append(name)
    if len(passages) > 99999:
        raise EvidenceGap("too many passages")
    if sources:
        frame["evidence"] = sources
    guidance = perspective(prior=prior, original=original, window=window)
    if window:
        guidance += ("按有序话轮追踪修改，仅替换被改的部分。references 用 turn 编号与该轮唯一原文短语 anchor 标出"
                     "有效对象和继承条件。提议不是指令。若缺关键指代则明确待定，勿虚构。")
    if sources:
        guidance += ("事实分行，行末用【段号】或【段号,段号】标依据，编号为材料内数字键。"
                     "核对组别、方向、分母及反例。条件与研究方案不能充当已有结果，明确缺证和可区分检验。")
    if tables:
        guidance += "核算表由本地附上。实证差异可写【表段号:组名:指标:+】表示候选值较大，较小用-，相等用=。"
    if guidance:
        frame["指引"] = guidance
    payload = raw[:offset]+_encode(frame)
    limit = len(raw)+overhead+(history_budget if window else 0)
    if len(payload) > limit:
        raise EvidenceGap("compact packet over budget")
    packet = prepare(scope, payload, admitted=True)
    plan = replace(bound, packet=packet, request_hash=sha256(payload).hexdigest(),
                   evidence=tuple((k,v) for k,v in bound.evidence if k != "history"))
    return Request(plan, tuple(passages), window, tuple(required),
                   _signature(plan, passages, window, required))


_CELL = re.compile(r"【([1-9][0-9]{0,4}):([^:【】\n]{1,80}):([^:【】\n]{1,80}):([+=-])】")


def check(request, response, *, scope, admitted, append):
    """Bind the audit to the bytes actually delivered. All prose remains reviewable."""
    plan = request.bound
    if admitted is not True or digest(asdict(scope)) != plan.scope_hash:
        raise PermissionError("scope/admission mismatch")
    if request.checksum != _signature(plan, request.passages, request.window, request.required):
        raise EvidenceGap("index changed")
    data = _load(response)
    if set(data) != set(request.schema()["properties"]):
        raise EvidenceGap("wrong response fields")
    if any(not isinstance(data[k], str) or not data[k].strip() or len(data[k]) > n
           for k,n in (("goal",210),("answer",900))):
        raise EvidenceGap("invalid response text")
    links = None
    if request.window:
        refs = data["references"]
        if not isinstance(refs, list) or len(refs)>16 or any(
                not isinstance(r,dict) or set(r)!={"turn","anchor"} or type(r["turn"]) is not int
                or not isinstance(r["anchor"],str) or len(r["anchor"])>128 for r in refs):
            raise EvidenceGap("bad antecedents")
        links = request.window.audit(refs)
    facts, tables = dict(plan.evidence), dict(plan.tables)
    relations = []
    def test_cell(m):
        key, pool, metric, direction = m.groups()
        n = int(key)
        try:
            p = request.passages[n-1]
            if p.kind != "table":
                raise EvidenceGap("no table")
            panel = _load(facts[p.key])
            cell = compare(facts[p.key], project=scope.project, source=panel["source"],
                           pool=pool, metric=metric, relation=direction)
        except (ValueError, IndexError, KeyError):
            cell = {"status":"unresolved"}
        relations.append(dict(cell, line=data["answer"].count("\n",0,m.start())+1, marker=m[0]))
        if cell["status"] != "supported":
            return "〔此处比较与材料不符或无法核实〕"
        return "【"+key+"】"
    answer = _CELL.sub(test_cell, data["answer"])
    claims, quotes = audit(answer, request.passages, facts, tables, required=request.required)
    result, receipt = verify(plan, _encode(dict(goal=data["goal"], answer=answer, citations=quotes)),
                             request_hash=plan.request_hash, append=append)
    # Previous user requests are context, not publications or evidence.
    receipt.update(claims=claims, comparisons=relations, antecedents=links,
                   wire_reply=sha256(response).hexdigest(), authorizes=False)
    receipt["needs_review"] = bool(receipt["needs_review"] or claims["review_lines"]
        or claims["missing_evidence"] or (links and links["issues"])
        or any(r["status"] != "supported" for r in relations))
    if append and request.passages:
        source_map = {}
        for line in claims["lines"]:
            for k, name, start, end, role in line["sources"]:
                source_map[k] = (name, start, end)
        if source_map:
            # Name and offset point to the immutable source, not to user intent.
            notes = ["【{}】{}[{}–{})".format(k, re.sub(r"[^\w.-]", "_", name), start, end)
                     for k,(name,start,end) in sorted(source_map.items())]
            extra = ("\n\n来源位置（字符） " + " · ".join(notes)).encode()
            if len(extra)+receipt["appended_bytes"] <= plan.appendix_limit:
                result += extra
                receipt["appended_bytes"] += len(extra)
                receipt["final"] = sha256(result).hexdigest()
            else:
                receipt["needs_review"] = True
                receipt["index_omitted"] = True
    return result, receipt


def run(native, request, *, scope, admitted, monitor, rubric, family, active, append=False):
    if admitted is not True or digest(asdict(scope)) != request.bound.scope_hash:
        raise PermissionError("scope/admission mismatch")
    if request.checksum != _signature(request.bound, request.passages, request.window, request.required):
        raise EvidenceGap("index changed before generation")
    log = {}

    def deliver(payload):
        final, receipt = check(request, native(payload), scope=scope, admitted=True, append=append)
        log.update(receipt)
        return final

    return dispatch(deliver, request.bound.packet, monitor, scope, rubric, family, active=active), log
