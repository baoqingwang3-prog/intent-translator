"""Replayable, task-local dialogue state. Host input only, never a grant.

Events carry a source, not a semantic label. User turns stay verbatim. Link
proposals and advisory material cannot retire a condition. Host-confirmed
revisions are explicit and confined to a single task and source span.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import json

from .checked_delivery import units
from .passive import EvidenceGap
from .reliability import digest


@dataclass(frozen=True)
class Event:
    ordinal: int
    at: int
    actor: str
    text: str
    supersedes: tuple[int, ...] = ()


@dataclass(frozen=True)
class History:
    identity: tuple[str, str, str, str, str]
    events: tuple[Event, ...] = ()

    @classmethod
    def start(cls, scope, task):
        if not isinstance(task, str) or not task.strip():
            raise EvidenceGap("missing active task")
        return cls((scope.owner, scope.project, scope.thread, scope.cohort, task))

    def check(self, scope, task):
        if self.identity != self.start(scope, task).identity:
            raise EvidenceGap("unrelated task")
        if self.events and self.events[-1].at > scope.as_of:
            raise EvidenceGap("future turn")

    def append(self, scope, task, event, *, admitted, confirmed_revision=False):
        self.check(scope, task)
        if admitted is not True:
            raise PermissionError("host admission required")
        if (not isinstance(event, Event) or type(event.ordinal) is not int or event.ordinal != len(self.events)+1
                or type(event.at) is not int or not 0 < event.at <= scope.as_of
                or (self.events and event.at < self.events[-1].at)
                or event.actor not in ("user", "proposal", "observation")
                or not isinstance(event.text, str) or not event.text.strip()
                or type(event.supersedes) is not tuple):
            raise EvidenceGap("invalid event or order")
        if event.supersedes:
            if confirmed_revision is not True or event.actor != "user":
                raise PermissionError("only an explicitly confirmed user revision can retire context")
            live = {e.ordinal for e in self.active()}
            if (any(type(i) is not int or i not in live for i in event.supersedes)
                    or len(set(event.supersedes)) != len(event.supersedes)):
                raise EvidenceGap("stale revision target")
        return replace(self, events=self.events+(event,))

    def active(self):
        retired = {old for event in self.events for old in event.supersedes}
        return tuple(e for e in self.events if e.ordinal not in retired)

    def checkpoint(self):
        frame = dict(task=self.identity, events=[asdict(x) for x in self.events])
        return json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode(), digest(frame)

    @classmethod
    def restore(cls, raw, scope, task, *, expected, admitted):
        """Expected fingerprint must come from a separate trusted host record."""
        if admitted is not True:
            raise PermissionError("host admission required")
        frame = json.loads(raw)
        state = cls.start(scope, task)
        if digest(frame) != expected or tuple(frame["task"]) != state.identity:
            raise EvidenceGap("wrong checkpoint")
        for e in frame["events"]:
            row = Event(**{**e, "supersedes": tuple(e["supersedes"])})
            state = state.append(scope, task, row, admitted=True, confirmed_revision=True)
        if state.checkpoint()[1] != expected:
            raise EvidenceGap("checkpoint not canonical")
        return state

    def window(self, scope, task, *, prior, budget, admitted):
        """Keep all live user turns, allocate the remainder to proposals.

        An observation belongs in the evidence channel, not among instructions.
        No lossy truncation of a mandatory turn, and no silent substitution
        of an older proposal for one that does not fit.
        """
        if admitted is not True:
            raise PermissionError("host admission required")
        self.check(scope, task)
        if type(budget) is not int or budget < 0:
            raise EvidenceGap("bad history budget")
        active = self.active()
        speakers = [e for e in active if e.actor == "user"]
        if (speakers[-1].text if speakers else "") != prior:
            raise EvidenceGap("stale prior")
        chosen, skipped = {}, []
        for e in speakers + [v for v in reversed(active) if v.actor == "proposal"]:
            cost = len(e.text.encode()) + 32
            if cost > budget and e.actor == "user":
                raise EvidenceGap("live user history exceeds budget")
            if cost > budget or skipped:
                skipped.append(e.ordinal)
                continue
            chosen[e.ordinal] = e
            budget -= cost
        return Window(tuple(chosen[i] for i in sorted(chosen)), tuple(skipped),
                      self.checkpoint()[1], digest(asdict(scope)))


@dataclass(frozen=True)
class Window:
    entries: tuple[Event, ...]
    omitted: tuple[int, ...]
    checkpoint: str
    scope: str

    def present(self):
        return [[e.ordinal, e.actor, e.text] for e in self.entries]

    def audit(self, references):
        """Ground the native model's chosen antecedents; truth stays ungraded."""
        index = {e.ordinal: e for e in self.entries}
        linked, issues = [], []
        if self.omitted:
            issues.append("incomplete_proposals")
        if not references:
            issues.append("unresolved")
        for pair in references:
            at, phrase = pair["turn"], pair["anchor"]
            e = index.get(at)
            if not e or not phrase.strip() or e.text.count(phrase) != 1:
                issues.append("ambiguous_or_invented_reference")
                continue
            start = e.text.index(phrase)
            linked.append([at, start, start+len(phrase), e.actor])
        limits = []
        for e in self.entries:
            if e.actor == "user":
                limits.extend([e.ordinal, u.start, u.end, u.role] for u in units("prior", e.text)
                              if u.role != "正文")
        return dict(checkpoint=self.checkpoint, links=linked, context_candidates=limits,
                    issues=sorted(set(issues)), authorizes=False, acceptance=None)
