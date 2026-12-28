"""Opt-in numeric deliverables. Never infer required tables from user keywords.

Use only for host-approved Markdown output. Freeze required views before a call,
keep the original answer intact, and seal the entire final artifact. A verified
table does not imply that the accompanying narrative is correct.
"""
from __future__ import annotations

import json

from .inline_evidence import InlineComparison, check_inline
from .native_bridge import Requirement, _unique
from .passive import EvidenceGap
from .reliability import digest, select_sources


def with_tables(native, scope, *, admitted, required=(), sources=(), budget=0):
    """Build a single-call executor for a host that requires numeric coverage."""
    if admitted is not True:
        raise PermissionError("delivery not authorized")
    if not required:
        return native
    if not isinstance(required, (tuple, list)) or not all(isinstance(x, Requirement) for x in required):
        raise EvidenceGap("expected explicit views")
    need = {r.key: r.content_digest for r in required}
    selected, conflict, _ = select_sources(scope, [s for s in sources if s.key in need])
    if conflict or len(need) != len(required) or set(selected) != set(need):
        raise EvidenceGap("missing, conflicting or duplicate view")
    tables = []
    for key, expected in need.items():
        if digest(selected[key]) != expected:
            raise EvidenceGap("changed data")
        view = InlineComparison.model_validate(json.loads(selected[key], object_pairs_hook=_unique))
        if view.project != scope.project:
            raise EvidenceGap("cross-project view")
        tables.append(check_inline(view)["table"].encode())
    prefix = "\n\n### 已提供数据的核算表\n\n".encode()
    if type(budget) is not int or len(prefix + b"\n\n".join(tables)) > budget:
        raise EvidenceGap("appendix exceeds authorized bytes")

    def render(packet):
        text = native(packet)
        if not isinstance(text, bytes) or not text.strip():
            raise ValueError("empty native response")
        # Deduplicate only complete blocks, not a partial numeric mention.
        missing = [table for table in tables if b"\n"+table+b"\n" not in b"\n"+text+b"\n"]
        if missing:
            return text + prefix + b"\n\n".join(missing)
        return text
    return render
