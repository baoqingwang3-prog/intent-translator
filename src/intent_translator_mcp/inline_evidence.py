"""Stateless MCP adapter for the P19N numeric panel. No storage or external calls."""
from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints

from .panels import Comparison, Pair, Tag, materialize, render, stamp
from .portfolio import Strict


class InlineComparison(Strict):
    project: Tag
    source: Tag
    columns: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    metrics: list[Tag] = Field(min_length=1, max_length=8)
    constant: list[Tag] = Field(default_factory=list, max_length=8)
    reference: Tag
    candidate: Tag
    parallel_groups: bool
    pools: dict[Tag, Pair] = Field(min_length=1, max_length=7)
    rows: dict[Tag, Annotated[str, StringConstraints(min_length=1, max_length=352)]] = Field(
        min_length=2, max_length=14
    )


def check_inline(request: InlineComparison) -> dict:
    """Verify supplied coordinates, without implying independent source validation."""
    expected = {k for pair in request.pools.values() for k in (pair.control, pair.intervention)}
    if expected != request.rows.keys() or request.columns != "/".join(request.metrics):
        raise ValueError("unmapped rows or inconsistent column order")
    if any("/" in name for name in request.metrics):
        raise ValueError("ambiguous metric delimiter")
    header = next(f"_h{i}" for i in range(23)
                  if f"_h{i}" not in expected and f"_h{i}" not in request.metrics)
    # Logical time zero represents an inline observation with no historical lookup.
    record = dict(at=0, topic="inline", source=request.source, facts={header: request.columns, **request.rows})
    spec = Comparison(**request.model_dump(exclude={"columns", "rows"}), header=header,
                      observed=0, as_of=0, record_digest=stamp(record))
    packet = dict(project=request.project, records=[record], advisory_only=True)
    proof = materialize(spec, packet)
    return dict(scope="supplied_numbers_only", covered=len(proof["cells"]), table=render(proof),
                input_digest=stamp(request.model_dump()), requires_source_review=True)
