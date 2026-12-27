"""Finite-horizon personal scheduling. No execution or system permissions here."""
from __future__ import annotations
from typing import Literal, Annotated
from pydantic import Field, ConfigDict, BaseModel, StringConstraints, model_validator

Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=90)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Tick = Annotated[int, Field(ge=0, le=86400)]
Actor = Literal["human", "ai", "both"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Goal(Strict):
    project: Key
    title: Key
    weight: int = Field(ge=1, le=100)
    suspended: bool = False


class Task(Strict):
    key: Key
    goal: Key
    title: Key
    actor: Actor
    earliest: Tick = 0
    deadline: Tick
    duration: int = Field(ge=1, le=86400)
    value: int = Field(ge=1, le=100)
    depends: list[Key] = Field(default_factory=list, max_length=50)
    action: Literal["read", "review", "external"] = "review"
    approved_read: bool = False
    expected_sha256: Digest | None = None
    kind: Key = "default"


class Block(Strict):
    actor: Actor
    start: Tick
    end: Tick


class Binding(Strict):
    project: Key
    event_ids: list[Key] = Field(max_length=256)
    expires: int = Field(gt=0)
    purpose: Literal["recall", "disabled"] = "disabled"


class Portfolio(Strict):
    owner: Key
    origin: int = Field(ge=0, le=10**11)
    seconds_per_tick: int = Field(ge=1, le=86400)
    horizon: int = Field(ge=1, le=86400)
    goals: dict[Key, Goal] = Field(min_length=1, max_length=64)
    tasks: list[Task] = Field(max_length=64)
    busy: list[Block] = Field(default_factory=list, max_length=256)
    bindings: dict[Key, Binding] = Field(default_factory=dict, max_length=128)
    store_digest: Digest | None = None

    @model_validator(mode="after")
    def valid(self):
        keys = {t.key for t in self.tasks}
        if len(keys) != len(self.tasks):
            raise ValueError("duplicate task")
        for task in self.tasks:
            if task.goal not in self.goals or task.deadline > self.horizon or task.earliest >= task.deadline:
                raise ValueError("invalid task")
            if task.approved_read and (task.action != "read" or task.actor != "ai"):
                raise ValueError("auto dispatch only supports local AI reads")
        for b in self.busy:
            if not b.start < b.end <= self.horizon:
                raise ValueError("invalid block")
        if self.bindings and (not self.store_digest or any(
            v.project not in {g.project for g in self.goals.values()} for v in self.bindings.values()
        )):
            raise ValueError("unbound project")
        done = set()
        while done != keys:
            more = {t.key for t in self.tasks if set(t.depends) <= done} - done
            if not more:
                raise ValueError("cycle or missing dependency")
            done.update(more)
        return self


def lanes(actor):
    return ("human", "ai") if actor == "both" else (actor,)


def schedule(p: Portfolio, status: dict, now: int, *, reservations=(), observations=None):
    """Choose tasks first by weighted value then earliest weighted completion.

    External actions and failed reviews are never authorized by this solver.
    Reservations reflect actual leased work. Released time is usable on replan.
    """
    from ortools.sat.python import cp_model
    model = cp_model.CpModel()
    variables, excluded = {}, {}
    jobs = {t.key:t for t in p.tasks}
    h = p.horizon
    tick = max(0, (now - p.origin) // p.seconds_per_tick)
    partial = now > p.origin and (now-p.origin) % p.seconds_per_tick != 0
    intervals = {"ai": [], "human": []}
    # Merge overlapping unavailability windows before posting NoOverlap.
    for lane in intervals:
        blocks = sorted((b.start, b.end) for b in [*p.busy, *reservations] if lane in lanes(b.actor))
        segments = []
        for a,b in blocks:
            if segments and a <= segments[-1][1]:
                segments[-1][1] = max(segments[-1][1], b)
            else:
                segments.append([a,b])
        for a,b in segments:
            intervals[lane].append(model.new_fixed_size_interval_var(a,b-a,"busy"))
    weights, completions, total = [], [], 0
    for t in p.tasks:
        state = status.get(t.key, "pending")
        g = p.goals[t.goal]
        if state != "pending" or g.suspended or t.action == "external":
            excluded[t.key] = state if state != "pending" else "paused" if g.suspended else "authorization"
            continue
        d = max(t.duration, (observations or {}).get((g.project,t.kind,t.actor), 0))
        lo = max(tick, t.earliest)
        if lo + d > t.deadline:
            excluded[t.key] = "window"
            continue
        take = model.new_bool_var(t.key)
        start = model.new_int_var(lo, t.deadline-d, "start")
        if partial and lo == tick:
            # Starting midway through a slot consumes an extra partial tick.
            # Defer to the next boundary if it fits. Never start in a busy slot.
            model.add(start >= tick+1).only_enforce_if(take)
        end = model.new_int_var(0, t.deadline, "end")
        interval = model.new_optional_interval_var(start, d, end, take, t.key)
        model.add(end == 0).only_enforce_if(take.Not())
        for lane in lanes(t.actor):
            intervals[lane].append(interval)
        w = g.weight * t.value
        total += w
        weights.append(w*take)
        completions.append(w*end)
        variables[t.key] = take,start,end
    for key,(take,start,_) in variables.items():
        for dep in jobs[key].depends:
            if status.get(dep) == "accepted":
                continue
            if dep not in variables:
                model.add(take == 0)
                excluded[key] = "dependency"
            else:
                other,_,finish = variables[dep]
                model.add(take <= other)
                model.add(start >= finish).only_enforce_if(take)
    for row in intervals.values():
        model.add_no_overlap(row)
    # h * total bounds every secondary cost. One point of value dominates it.
    model.maximize((h * total + 1)*sum(weights) - sum(completions))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = 0.5
    result = solver.solve(model)
    if result not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("no verified feasible schedule")
    selected = []
    value = 0
    for key,(take,start,end) in variables.items():
        if not solver.value(take):
            excluded.setdefault(key, "capacity_or_dependency")
            continue
        t = jobs[key]
        value += t.value*p.goals[t.goal].weight
        s = solver.value(start)
        planned_start = p.origin + s*p.seconds_per_tick
        use_partial = partial and s == tick+1 and t.earliest <= tick and not any(
            b.start<=tick<b.end and set(lanes(t.actor)) & set(lanes(b.actor)) for b in [*p.busy,*reservations])
        ready = ((planned_start <= now or use_partial) and
                 all(status.get(dep) == "accepted" for dep in t.depends))
        selected.append(dict(key=key, project=p.goals[t.goal].project, actor=t.actor,
                             start=tick if use_partial and ready else s, end=solver.value(end), ready=ready,
                             auto_read=ready and t.approved_read))
    return dict(optimal=result==cp_model.OPTIMAL, tick=tick, value=value,
                planned=sorted(selected,key=lambda item:(item["start"], item["key"])),
                excluded=excluded)
