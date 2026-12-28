"""Local planning tools. No calendar changes, task approval or execution."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import BoundedSemaphore
from typing import Any

from mcp.types import ToolAnnotations
from pydantic import Field

from . import research_cycle as checkpoints
from .portfolio import Block, Digest, Key, Portfolio, Strict, Tick, schedule

CAPACITY = BoundedSemaphore(1)
FORMAT = "local-portfolio-v1"


def plan_store() -> Path:
    # Stateless MCP operations must also work in a host without a home directory.
    return Path.home() / ".intent-translator" / "p19u" / "plans"


class Schedule(Strict):
    owner: Key
    plan: Portfolio | None = None
    checkpoint: Digest | None = None
    replace_busy: list[Block] | None = Field(default=None, max_length=256)
    elapsed_ticks: Tick = 0


def solve(plan: Portfolio, now: int) -> dict:
    """Keep native solver imports and blocking I/O away from MCP's stdio threads."""
    if not CAPACITY.acquire(timeout=4):
        raise ValueError("Solver is busy. No plan saved.")
    try:
        command = [sys.executable, "-I", "-B", "-X", "utf8", "-m", "intent_translator_mcp.schedule_bridge"]
        allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "COMSPEC"}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        run = subprocess.run(
            command, input=json.dumps([plan.model_dump(), now]).encode(), capture_output=True,
            timeout=23, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if run.returncode:
            raise ValueError("Isolated solver failed. Check the planning installation. No plan saved.")
        return json.loads(run.stdout)
    except subprocess.TimeoutExpired:
        raise ValueError("Solver timed out. No plan saved.") from None
    finally:
        CAPACITY.release()


def calculate(request: Schedule, save: bool) -> dict:
    if (request.plan is None) == (request.checkpoint is None):
        raise ValueError("Supply either plan or checkpoint")
    if request.checkpoint:
        try:
            prior = checkpoints.restore(plan_store(), request.checkpoint)
            if prior["format"] != FORMAT or prior["plan"]["owner"] != request.owner:
                raise ValueError("scope")
            if request.elapsed_ticks < prior["elapsed"]:
                raise ValueError("clock")
            plan = Portfolio.model_validate(prior["plan"])
        except (OSError, KeyError, TypeError, ValueError):
            raise ValueError("Unavailable checkpoint, owner mismatch or invalid elapsed time") from None
    else:
        plan = request.plan
    if (plan.owner != request.owner or plan.bindings or plan.store_digest is not None
            or request.elapsed_ticks > plan.horizon
            or any(t.approved_read or t.expected_sha256 is not None for t in plan.tasks)):
        raise ValueError("Scheduling accepts only an unprivileged plan for this owner")
    if request.replace_busy is not None:
        plan = Portfolio.model_validate({**plan.model_dump(), "busy": [b.model_dump() for b in request.replace_busy]})
    result = solve(plan, plan.origin + request.elapsed_ticks * plan.seconds_per_tick)
    result.update(mode="proposal_only", seconds_per_tick=plan.seconds_per_tick,
                  titles={t.key: t.title for t in plan.tasks}, assumes_all_unfinished=True)
    if save:
        result["checkpoint"] = checkpoints.persist(plan_store(), dict(
            format=FORMAT, nonce=secrets.token_hex(16), elapsed=request.elapsed_ticks,
            parent=request.checkpoint, plan=plan.model_dump(),
        ))
    return result


async def intent_schedule(request: Schedule) -> dict[str, Any]:
    """Propose a human/AI schedule. Supply owner and matching plan (origin=0 for relative
    time, seconds_per_tick=60 for minutes). Mark external actions external. To replan
    use owner and checkpoint instead of plan, optionally replace_busy (ALL intervals)
    and elapsed_ticks. All tasks are assumed unfinished. For completed work submit a
    new remaining plan. Never changes calendars, tasks or permissions."""
    return await asyncio.to_thread(calculate, request, False)


async def intent_save_schedule(request: Schedule) -> dict[str, Any]:
    """Only when asked to save a local plan. Same as intent_schedule but saves an
    immutable plaintext plan for this OS account and returns a private checkpoint.
    Do not include secrets. Never schedules execution."""
    return await asyncio.to_thread(calculate, request, True)


def register(mcp):
    for func, readonly in [(intent_schedule, True), (intent_save_schedule, False)]:
        mcp.add_tool(func, name=func.__name__, structured_output=True, annotations=ToolAnnotations(
            readOnlyHint=readonly, destructiveHint=False, idempotentHint=readonly, openWorldHint=False,
        ))


if __name__ == "__main__":
    raw, clock = json.load(sys.stdin)
    print(json.dumps(schedule(Portfolio.model_validate(raw), {}, clock)))
