"""Single native generation with inspectable, local acceptance checks.

The caller owns approval, active turns and source identity. Coverage of a
literal quote or a cell is never treated as proof of a scientific inference.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from decimal import Decimal, localcontext
import json
import re

from .inline_evidence import InlineComparison, check_inline
from .native_bridge import _unique
from .panels import number
from .passive import EvidenceGap, prepare, dispatch
from .reliability import digest, select_sources
from .zh_scope import cue_view, words
from .discourse import Reading, project
from .source_locations import locate


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _load(data):
    try:
        record = json.loads(data, object_pairs_hook=_unique)
    except (ValueError, RecursionError, TypeError) as exc:
        raise EvidenceGap("invalid structured artifact") from exc
    if not isinstance(record, dict):
        raise EvidenceGap("expected one object")
    return record


@dataclass(frozen=True)
class Unit:
    field: str
    start: int
    end: int
    role: str
    branch: int | None


def units(field, text):
    """Every code point belongs to one unit. Keep lists, decimals and quotes intact."""
    from .core import _directive_action_surface
    view = cue_view(_directive_action_surface(text))
    boundary = re.compile(r"[，；;。！？!?\n]+|,(?!\d)")
    result = []
    pos, branch = 0, None
    for end in [m.end() for m in boundary.finditer(view)] + [len(text)]:
        if end <= pos:
            continue
        v = re.sub(r"^[^\w]+", "", view[pos:end].strip())
        if re.match(r"(?:若|如果|仅在|只有|除非|否则|一旦|当.+时)", v):
            branch, role = pos, "条件"
        elif re.match(r"(?:请|先|暂时|千万)?(?:别|禁止|不得|勿|不(?!仅|但))", v):
            role = "限制候选"
        elif re.match(r"(?:保留|必须|确保|要求|至少|保持|严格)", v):
            role = "交付条件"
        else:
            role = "正文"
        result.append(Unit(field, pos, end, role, branch))
        if re.search(r"[；;。！？!?\n]", view[pos:end]):
            branch = None
        pos = end
    if "".join(text[u.start:u.end] for u in result) != text:
        raise EvidenceGap("lost turn fragment")
    return tuple(result)


@dataclass(frozen=True)
class Plan:
    packet: object
    request_hash: str
    fields: tuple
    segments: tuple
    evidence: tuple
    tables: tuple
    appendix_limit: int
    scope_hash: str
    reading: bytes | None = None
    require_account: bool = False


def validate_limits(original, constraints):
    """Verify literal provenance and predicate agreement independently of the caller.

    Supported here: a current, explicit research request. An approval, anaphoric
    revocation or policy veto needs the host's own receipt and is not reconstructed.
    """
    from .core import (_analyze_action_clauses, _directive_action_surface,
                       _extract_constraints, _structured_constraints)
    if not isinstance(constraints, list) or not all(isinstance(v, dict) for v in constraints):
        raise EvidenceGap("no constraint ledger")
    _, direct = _extract_constraints(original)
    derived = _structured_constraints(_analyze_action_clauses(original))
    view = cue_view(_directive_action_surface(original))

    def key(item):
        action = item.get("action")
        return "transfer" if action in ("upload", "send", "external-transfer") else action

    def equal(a, b):
        x, y = a.get("text", ""), b.get("text", "")
        return key(a) == key(b) and x and y and (x in y or y in x)

    observed = [c for c in constraints if c.get("type") == "prohibited-action"]
    expected = [c for c in direct + derived if c.get("type") == "prohibited-action"
                and c.get("action") != "other"]
    for c in observed:
        phrase = c.get("text", "")
        if not isinstance(phrase, str) or not phrase or phrase not in original:
            raise EvidenceGap("unanchored prohibition")
        if phrase.startswith("别") and not any(view[m.start()] == "别" for m in re.finditer(re.escape(phrase), original)):
            raise EvidenceGap("cue inside a word or quote")
        if not any(equal(c, item) for item in expected):
            raise EvidenceGap("unsupported prohibition or predicate")
    if any(not any(equal(c, item) for c in observed) for item in expected):
        raise EvidenceGap("lost explicit limit")


def plan(raw, *, scope, admitted, original, prior, offset, sources, panels=(),
         budget=4096, appendix_limit=4096, reading: Reading | None = None,
         require_account=False):
    """Bind an already authorized native bundle to two trusted, active turns.

    A previous turn must be the pending task supplied by the host, never a
    similarity hit. A replacement closes that task and passes an empty prior.
    All facts must participate in the host's frozen manifest, in both directions.
    """
    if admitted is not True:
        raise PermissionError("admission required")
    if (not isinstance(raw, bytes) or type(offset) is not int or not 0 <= offset < len(raw)
            or type(budget) is not int or budget < 0 or type(appendix_limit) is not int
            or appendix_limit < 0 or not isinstance(original, str) or not original.strip()
            or not isinstance(prior, str)):
        raise EvidenceGap("invalid host frame")
    body = _load(raw[offset:])
    if body.get("original") != original or body.get("prior") != prior:
        raise EvidenceGap("original or active task changed")
    validate_limits(original, body.get("constraints"))
    evidence = body.get("evidence")
    if not isinstance(evidence, dict):
        raise EvidenceGap("no evidence frame")
    trusted, conflicts, rejected = select_sources(scope, sources)
    if rejected or conflicts or trusted != evidence.get("facts"):
        raise EvidenceGap("evidence sources changed or missing")
    if "history" in trusted and trusted["history"] != prior:
        raise EvidenceGap("stale history")
    if len(set(panels)) != len(panels):
        raise EvidenceGap("duplicate panel")
    tables = {}
    for key in panels:
        if key not in trusted:
            raise EvidenceGap("missing panel")
        panel = InlineComparison.model_validate(_load(trusted[key]))
        if panel.project != scope.project:
            raise EvidenceGap("wrong panel project")
        tables[key] = check_inline(panel)["table"]
    if tables != evidence.get("comparisons", {}):
        raise EvidenceGap("changed or unaccounted comparison")
    fields = (("prior", prior), ("original", original))
    segments = tuple(u for name, text in fields for u in units(name, text))
    if "active_task" in body:
        raise EvidenceGap("duplicate task manifest")
    # Materialize a joint acceptance index only for linked turns and evidence.
    # Never replace either source string with an inferred paraphrase.
    payload = raw
    linked = project(original, prior, reading) if reading is not None else None
    if type(require_account) is not bool:
        raise EvidenceGap("invalid accounting option")
    if prior or trusted or linked or require_account:
        index = {}
        for u in segments:
            if u.role != "正文":
                index.setdefault(u.role, []).append(body[u.field][u.start:u.end].strip())
        task = {"有效范围": "当前原话与仍有效的上轮任务一起交付，当前更正优先。按每项条件对照证据，给出未满足项和可区分的检验。"
                if prior else "逐项核查原话，分别给出支持和未满足项。",
                "逐项核查": index, "来源键": list(trusted)}
        if require_account:
            task["逐段索引"] = [[i, u.field, body[u.field][u.start:u.end]] for i, u in enumerate(segments)]
            task["核对"] = ("coverage 按编号逐项关联正文中的唯一连续短引文 passage。"
                          "处理填 addressed，遵守限制或未执行的分支填 withheld，缺材料填 unresolved，"
                          "提供实证填 evidenced 并列出 citations 数组里相应的从零起索引。"
                          "没有证据索引则填空数组。引用只用原文。")
        if linked:
            # A review flag escalates only the suggested links. Original
            # utterances and the evidence manifest remain available verbatim.
            task["核对关系"] = ({"review": True, "issues": linked["issues"]} if linked["review"]
                               else {k: linked[k] for k in ("relation", "links", "retained_limits")})
            task["关系边界"] = "按原文字符位置核对建议关系。保留仍有效的条件，不将任何解释作为授权。"
        if tables:
            task["数值"] = "交付时本机会附核算表。正文仍须逐组解释支持、反例和未过的条件。"
        body["active_task"] = task
        payload = raw[:offset] + _encode(body)
        if len(payload) - len(raw) > budget:
            raise EvidenceGap("task index exceeds budget")
    if tables and len(("\n\n### 已提供数据的核算表\n\n" + "\n\n".join(tables.values())).encode()) > appendix_limit:
        raise EvidenceGap("insufficient reserved table budget")
    packet = prepare(scope, payload, admitted=True)
    return Plan(packet, sha256(payload).hexdigest(), fields, segments,
                tuple(trusted.items()), tuple(tables.items()), appendix_limit, digest(asdict(scope)),
                _encode(linked) if linked else None, require_account)


def _anchors(text):
    # A surface diagnostic, never a truth label. Alphanumeric IDs and complete
    # lexical words avoid single-character coincidences.
    keys = {w.text for w in words(text) if len(w.text) >= 2 and w.tag[0] in "nvai"}
    return keys | set(re.findall(r"[A-Za-z][A-Za-z0-9_.+-]+|\d+(?:\.\d+)?", text))


def _quotes(items, facts, tables):
    if not isinstance(items, list):
        raise EvidenceGap("expected citation list")
    verified, rejected = [], []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            rejected.append(i)
            continue
        key, quote = item.get("source"), item.get("quote")
        if (not isinstance(key, str) or not isinstance(quote, str)
                or sum(c.isalnum() for c in quote) < 2):
            rejected.append(i)
            continue
        # Normalize boundary whitespace only. Never fold internal spaces,
        # signs, digits or punctuation, and locate the actual source span.
        quote = quote.strip()
        matches = []
        ambiguous = False
        for source in facts:
            for prefix, group in (("facts", facts), ("comparisons", tables)):
                if source not in group or key not in {source, prefix+"."+source, "evidence."+prefix+"."+source}:
                    continue
                at = group[source].find(quote)
                if at >= 0 and group[source].find(quote, at + 1) >= 0:
                    # A disambiguating passage is needed for a unique citation.
                    ambiguous = True
                elif at >= 0:
                    matches.append((source, prefix, at, at + len(quote), digest(group[source])))
        if len(matches) == 1 and not ambiguous:
            verified.append((i, *matches[0]))
        else:
            rejected.append(i)
    return verified, rejected


def _account(bound, answer, verified, claims):
    """Check a native clause-to-delivery account, without another generation.

    A disposition is a pointer, never a claim of successful execution.
    Output spans must be unique. Citation indices refer to independently
    located quotes. Missing proof and conflicts are reported, not repaired
    by guessing. Condition/denial must not be passed off as execution.
    """
    if claims is None:
        return None
    if not isinstance(claims, list) or len(claims) > 512:
        raise EvidenceGap("invalid coverage")
    allowed = {r[0] for r in verified}
    used, records, invalid = set(), [], []
    for i, row in enumerate(claims):
        if not isinstance(row, dict) or set(row) != {"unit", "status", "passage", "citations"}:
            invalid.append(i)
            continue
        n = row["unit"]
        refs = row["citations"]
        status = row["status"]
        passage = row["passage"]
        if (type(n) is not int or not 0 <= n < len(bound.segments) or n in used or
                not isinstance(refs, list) or not all(type(j) is int and j in allowed for j in refs) or
                not isinstance(passage, str) or len(passage) > 1024 or
                sum(c.isalnum() for c in passage) < 2 or
                status not in ("addressed", "withheld", "unresolved", "evidenced")):
            invalid.append(i)
            continue
        start = answer.find(passage)
        u = bound.segments[n]
        if (start < 0 or answer.find(passage, start + 1) >= 0 or
                (status == "evidenced" and not refs) or
                (u.role == "限制候选" and status not in ("withheld", "unresolved"))):
            invalid.append(i)
            continue
        used.add(n)
        records.append(dict(unit=n, status=status, span=[start, start+len(passage)], citations=refs))
    return dict(bindings=records, invalid=invalid, missing=sorted(set(range(len(bound.segments)))-used),
                unresolved=[r["unit"] for r in records if r["status"] == "unresolved"])


def verify(bound, response, *, request_hash, append=False):
    """Return the deliverable and a receipt. A missing result never counts as a pass."""
    if request_hash != bound.request_hash or sha256(bound.packet.body).hexdigest() != request_hash:
        raise EvidenceGap("wrong request binding")
    result = _load(response)
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip() or not isinstance(result.get("goal"), str) or not result["goal"].strip():
        raise EvidenceGap("empty response")
    facts, tables = dict(bound.evidence), dict(bound.tables)
    accepted, bad = _quotes(result.get("citations"), facts, tables)
    fields = dict(bound.fields)
    links = _load(bound.reading) if bound.reading else None
    if "turn_reading" in result:
        if links:
            raise EvidenceGap("two competing native readings")
        try:
            links = project(fields["original"], fields["prior"], Reading.model_validate(result["turn_reading"]))
        except ValueError as exc:
            raise EvidenceGap("malformed native reading") from exc
    account = _account(bound, answer, accepted, result.get("coverage"))
    if account is None and bound.require_account:
        account = _account(bound, answer, accepted, [])
    gaps = []
    for idx, u in enumerate(bound.segments):
        anchors = _anchors(fields[u.field][u.start:u.end])
        if anchors and not any(a in answer for a in anchors):
            gaps.append(idx)
    present = [k for k, table in tables.items() if "\n"+table+"\n" in "\n"+answer+"\n"]
    missing = [k for k in tables if k not in present]
    appendix = ""
    if append is True and missing:
        appendix = "\n\n### 已提供数据的核算表\n\n" + "\n\n".join(tables[k] for k in missing)
        if len(appendix.encode()) > bound.appendix_limit:
            raise EvidenceGap("required appendix exceeds authorized budget")
    final = answer + appendix
    covered = {v[1] for v in accepted} | set(present) | (set(missing) if appendix else set())
    uncited = sorted(set(facts) - covered)
    counts = check_artifact(bound, final.encode(), expected=sha256(final.encode()).hexdigest(),
                            require_all=append is True)
    receipt = dict(checked_cells=counts, scope=bound.scope_hash, request=request_hash,
                   source_digest={k: digest(v) for k, v in facts.items()},
                   units=[asdict(v) for v in bound.segments], unmatched_unit_indices=gaps,
                   quotes=accepted, rejected=bad, unaccounted_sources=uncited,
                   boundary_trimmed=[i for i, *_ in accepted
                                     if result["citations"][i]["quote"] != result["citations"][i]["quote"].strip()],
                   required_tables=len(tables), missing_before=missing,
                   missing_after=[] if appendix else missing, appended_bytes=len(appendix.encode()),
                   original_output=sha256(response).hexdigest(), final=sha256(final.encode()).hexdigest(),
                   structural_checks=not (bad or uncited or (missing and not appendix)),
                   semantic_acceptance=None)
    if uncited:
        receipt["review_locations"] = locate(answer, facts, uncited)
    if links:
        receipt["turn_semantics"] = links
    if account is not None:
        receipt["coverage"] = account
    receipt["needs_review"] = bool(not receipt["structural_checks"] or gaps
        or (links and links["review"]) or (account and any(account[k] for k in ("missing", "invalid", "unresolved"))))
    return final.encode(), receipt


def run_checked(native, bound, *, admitted, scope, monitor, rubric, family, active, append=False):
    """Deliver at most once and bind feedback to the actual post-check artifact."""
    if admitted is not True or bound.scope_hash != digest(asdict(scope)):
        raise PermissionError("missing or mismatched scope")
    receipt = {}

    def execute(payload):
        if sha256(payload).hexdigest() != bound.request_hash:
            raise EvidenceGap("changed input")
        result, trace = verify(bound, native(payload), request_hash=sha256(payload).hexdigest(), append=append)
        receipt.update(trace)
        return result
    run = dispatch(execute, bound.packet, monitor, scope, rubric, family, active=active)
    return run, receipt



def check_artifact(bound, artifact, *, expected, require_all=True):
    """Re-read actual UTF-8 delivery, re-derive numeric truth without the renderer.

    expected comes from a separate trusted receipt when reopening an artifact.
    This checks the required tables only. It cannot validate free prose.
    """
    if not isinstance(artifact, bytes) or sha256(artifact).hexdigest() != expected:
        raise EvidenceGap("artifact changed")
    facts = dict(bound.evidence)
    text = "\n" + artifact.decode() + "\n"
    counts = {}
    for key, table in bound.tables:
        blocks = text.count("\n" + table + "\n")
        if not blocks and not require_all:
            continue
        if blocks != 1:
            raise EvidenceGap("missing or repeated table")
        data = _load(facts[key])
        start = text.index("\n" + table + "\n") + 1
        lines = text[start:start + len(table)].splitlines()
        header = lines[2].strip("|").split("|")
        metrics = [m.strip() for m in header[1:]]
        if metrics != data["metrics"] or data["columns"] != "/".join(metrics):
            raise EvidenceGap("wrong column order")
        rows = data["rows"]
        seen = set()
        for line in lines[4:-2]:
            group, *cells = [s.strip() for s in line.strip("|").split("|")]
            if group not in data["pools"] or group in seen or len(cells) != len(metrics):
                raise EvidenceGap("incomplete or duplicate group")
            seen.add(group)
            pair = data["pools"][group]
            old, new = (rows[pair[name]].split("/") for name in ("control", "intervention"))
            for i, cell in enumerate(cells):
                x, y = number(old[i]), number(new[i])
                if data["parallel_groups"]:
                    a, b = cell.split(" / ")
                else:
                    a, tail = cell.split(" → ")
                    b, diff = tail.split(" (")
                    with localcontext() as ctx:
                        ctx.prec = 60
                        if not diff.endswith(")") or Decimal(diff[:-1]) != y - x:
                            raise EvidenceGap("incorrect difference")
                if number(a) != x or number(b) != y:
                    raise EvidenceGap("incorrect number or row")
        if seen != set(data["pools"]):
            raise EvidenceGap("required group missing")
        counts[key] = len(seen) * len(metrics)
    return counts
