"""Resolve project-level historical read scope before any record is ranked.

A mention is a reference, not permission. A positive clause must have a
single target. A denial on the same target wins across clauses. Unknown
scope omits the side-channel without refusing the underlying task.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Scope:
    target: str | None
    basis: str
    denied: frozenset[str] = frozenset()


def norm(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf").split())


def occurs(text, key):
    key = norm(key)
    if not key:
        return False
    left = r"(?<![a-z0-9_])" if key[0].isascii() and key[0].isalnum() else ""
    right = r"(?![a-z0-9_])" if key[-1].isascii() and key[-1].isalnum() else ""
    return bool(re.search(left + re.escape(key) + right, text))


# Lexical cues belong to the parser only. Access to the store is controlled
# separately by the host, project grant, event visibility, time and slot.
NEG = re.compile(r"不|别|勿|禁|莫|无须|无需|排除|忽略|除外|除去|跳过|撇开|舍弃|避开|去掉|放下|"
                 r"先放|封存|屏蔽|谢绝|拒绝|脱离|抛开|绕开|搁置|停用|免用|排斥|"
                 r"\b(?:no|not|never|without|avoid|except|exclude|ignore|skip|omit|discard|"
                 r"neither|nor|forget|don't|don’t|dont|cannot|can't|can't use|rather than)\b")
PRIVATE = re.compile(r"历史|记忆|背景|前情|上次|过往|旧会话|以前|以往|记录|上下文|资料|档案|数据|"
                     r"\b(?:history|memory|memories|context|data|records|sources|files|prior)\b")
LOCAL = re.compile(r"(?:只|仅)(?:看|按|用|依据|基于|根据|参考|讲|说|讨论)(?:本轮|本条|原话|眼前|当[前下]|通用|一般|这段|所给|本次)|"
                   r"(?:general|generic|this message|current turn) only|standalone|from scratch")
CONDITION = re.compile(r"如果|假如|除非|仅当|能否使用|可否使用|假设|除.{1,40}以外|\b(if|unless|except for|provided that)\b")
# A negative polarity question about a result is not a memory prohibition.
POLAR = re.compile(r"(是|能|好|行|对|会|可)不\1")
STATE = re.compile(r"^(?:为什[么麽]|为啥|为何|怎么|how|why)")
ACCESS = re.compile(r"用|取|参考|引用|读|查|看|提|调|基于|涉及|依赖|带|借|结合|据|说|回忆|"
                    r"\b(?:read|review|mention|use|access|recall|bring|look|include)\b")
SPLIT = re.compile(r"[,;。!?！？；]|\b(?:but|instead use)\b|但是|而是|不过|改为|改看|转而")
REFER = re.compile(r"继续|接着|上次|此前|之前|最近|刚才|现有|前面|进度|进展|那[个条份]|这[个条份]|上一轮|"
                   r"\b(?:continue|resume|last time|what changed|status|previous|current)\b")
ACTION = re.compile(r"看|用|查|请|读|分析|总结|解释|复盘|回顾|结果|进展|核对|数据|说说|如何|怎样|怎么样|"
                    r"\b(?:review|use|read|summarize|explain|compare|what|how|show|report|check|status)\b")
QUOTE = re.compile(r'["“”「」『』<>`]|转述|原文是|举例|翻译|quote|translate')
PURE = re.compile(r"^(?:继续|接着|上次的结果|进展如何|continue|resume|what changed|status)[?。.!！ ]*$")


# A tiny closed grammar provides low-latency proofs for simple requests.
# Unparsed named clauses need a grounded interpretation from the host.
SAFE = re.compile(r"(?:帮我|请|看看|看|用|查|读|分析|总结|解释|复盘|回顾|结果|进展|核对|复核|数据|"
                  r"说说|如何|怎样|怎么样|一下|的|之前|历史|记录|上次|最近|实验|情况|进度|"
                  r"只|仅|第\s*\d+\s*轮|v\d+(?:\.\d+)*|[?。.! ]|"
                  r"\b(?:review|use|read|summarize|explain|what|how|show|report|check|status)\b)")
WRITE = re.compile(r"改动|修改|写入|删除|发布|发送|外发|发报告|\b(?:write|edit|publish|send|delete)\b")
REFERENCE = re.compile(r"^(?:上次|最近|现有|接着|继续|上回|这[个件]|那[个件]|当前|前面|之前|刚才)")
QUEST = re.compile(r"为啥|为何|为什么|怎么|\b(?:why|how)\b")
def local_proof(p, clause):
    # Strip complete names and reviewed index vocabulary only. Unknown
    # modifiers are not interpreted as positive merely because a name occurs.
    words = [p.name,*p.aliases,*p.cues]
    residue = clause
    for name in sorted(words,key=len,reverse=True):
        residue = residue.replace(norm(name)," ")
    residue = SAFE.sub("",residue).strip()
    # A simple, single topic word may still be an indexed query.
    return not residue or (residue.isascii() and residue.isalnum() and
        any(norm(e.topic or "") == residue and e.share for e in p.events))


def resolve(projects, utterance, context="", *, bound=None, hint=None):
    text = norm(utterance)
    empty = Scope(None, "abstain")
    if not text or QUOTE.search(text) or CONDITION.search(text) or LOCAL.search(text):
        return empty
    def names(s):
        return {p.name for p in projects if any(occurs(s, a) for a in [p.name, *p.aliases])}
    def cues(s):
        return {p.name for p in projects if any(occurs(s, a) for a in p.cues)}
    known = {p.name:p for p in projects}
    support, excluded = "", set()
    if hint is not None:
        support = norm(hint.basis)
        excluded = set(hint.exclude)
        if (hint.read not in known or hint.read in excluded or not support or support not in text
                or not excluded <= known.keys()):
            return empty
    positive, denied, inferred = set(), set(), set()
    parts = [s.strip() for s in SPLIT.split(text) if s.strip()]
    ambiguous = False
    for part in parts:
        refs = names(part)
        hints = cues(part)
        predicate = POLAR.sub(r"\1",part)
        if NEG.search(predicate):
            # Distinguish blocked output effects and polarity of the problem
            # from the operation of reading historical evidence.
            if WRITE.search(part) and not refs and not PRIVATE.search(part) and not ACCESS.search(part):
                continue
            if not (PRIVATE.search(part) or ACCESS.search(part)) and (
                QUEST.search(part) or (hint is not None and refs == {hint.read} and ACTION.search(support))
            ):
                ambiguous |= bool(refs)
                positive.update(refs)
                continue
            if len(refs)!=1:
                return empty
            denied.update(refs)
            continue
        if len(refs)>1 or (refs and hints and not refs.intersection(hints)):
            return empty
        if refs:
            target = next(iter(refs))
            if target in excluded:
                denied.add(target)
                continue
            positive.add(target)
            ambiguous |= not local_proof(known[target],part)
        elif hints and (ACTION.search(part) or REFER.search(part)):
            inferred.update(hints)
        elif not (REFER.search(part) or QUEST.search(part) or ACTION.search(part)):
            ambiguous = True
    if len(positive)>1 or positive & denied or (denied and not positive):
        return empty
    if positive:
        target = next(iter(positive))
        if inferred and target not in inferred:
            return empty
        if denied and not any(names(s)==positive and ACTION.search(s) and not NEG.search(s) for s in parts):
            return empty
        if ambiguous and hint is None:
            return empty
        basis = "named"
    else:
        recent = names(norm(context[-1600:]))
        if bound:
            if bound not in known:
                return empty
            recent.add(bound)
        if len(recent)>1:
            return empty
        if inferred:
            if len(inferred)!=1 or (recent and recent!=inferred):
                return empty
            target,basis=next(iter(inferred)),"candidate"
        elif len(recent)==1 and (PURE.fullmatch(text) or (bound and REFER.search(text)
                and not re.search(r"[a-z]{2,}",text) and not PRIVATE.search(text.replace("上次","")))
                or (hint and (REFERENCE.search(text) or (bound and names(norm(context))=={bound} and hint.read==bound)))):
            if NEG.search(norm(context)) or QUOTE.search(norm(context)):
                return empty
            target,basis=next(iter(recent)),"conversation"
        else:
            return empty
    if bound and target!=bound:
        return empty
    if hint is not None:
        if target!=hint.read or not denied.issubset(excluded):
            return empty
        if basis=="named" and not (names(support)=={target} or ACTION.search(support)):
            return empty
    return Scope(target,basis,frozenset(denied))
