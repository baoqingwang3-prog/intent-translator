"""Reconcile authenticated live host events against the actual native output."""
from contextlib import closing

from .feedback_window import Correction, finalize_window
from .passive import WEEK
from .reliability import digest


def reconcile_journal(monitor, journal, scope, rubric, family, packet, delivery, *,
                      through_ns, confirmed, uninterrupted):
    """Read existing host-verified Delivery/Signal records without opening chat.

    The host registers the actual output with run=delivery.key and the same
    delivery second. Only an explicit final acceptance closes the window.
    Earlier versions, replay receipts and inferred user reactions stay out.
    """
    from .longitudinal import Delivery, Signal, _connect

    if (scope.cohort != "live" or confirmed is not True or uninterrupted is not True
            or type(through_ns) is not int or through_ns > monitor.clock()):
        raise ValueError("no verified live interval")
    monitor.queue.join()
    with closing(monitor._connect()) as db:
        row = db.execute("SELECT at_ns FROM delivery WHERE id=? AND proof=?",
                         (delivery.key, delivery.proof)).fetchone()
    if not row or through_ns < row[0] + WEEK:
        raise ValueError("unclosed interval")
    moment = row[0] // 10**9
    with _connect(journal) as db:
        rec = db.execute("SELECT body FROM deliveries WHERE owner=? AND run=? AND seen<=?",
                         (scope.owner, delivery.key, through_ns // 10**9)).fetchone()
        if not rec:
            raise ValueError("missing delivery")
        item = Delivery.model_validate_json(rec[0])
        if ((item.owner, item.run, item.project, item.thread, item.version, item.kind, item.when, item.cohort)
                != (scope.owner, delivery.key, scope.project, digest(scope.thread),
                    scope.version, family, moment, "live")
                or digest([delivery.key, item.artifact]) != delivery.proof):
            raise ValueError("different user, build, task or output")
        signals = [Signal.model_validate_json(data) for data, in db.execute(
            "SELECT body FROM signals WHERE owner=? AND run=? AND seen<=?",
            (scope.owner, delivery.key, through_ns // 10**9))]
    if any((s.owner, s.run, s.project, s.artifact, s.thread) !=
           (item.owner, item.run, item.project, item.artifact, item.thread)
           or s.when < moment or s.when > through_ns // 10**9 for s in signals):
        raise ValueError("unrelated feedback")
    removed = {s.supersedes for s in signals if s.outcome == "withdraw"}
    active = [s for s in signals if s.source_id not in removed
              and s.outcome not in ("withdraw", "change_request")
              and s.when < moment + WEEK // 10**9]
    if not active:
        raise ValueError("unobserved")
    last = max(s.when for s in active)
    closed = [s for s in active if s.when == last]
    if len(closed) != 1 or closed[0].outcome != "accepted":
        raise ValueError("no unambiguous final acceptance")
    events = [Correction(s.source_id, delivery.proof, max(row[0], s.when*10**9))
              for s in active if s.outcome == "correction"]
    return finalize_window(monitor, scope, rubric, family, packet, delivery,
                           source_id=closed[0].source_id, start_ns=row[0], through_ns=through_ns,
                           events=events, confirmed=True, uninterrupted=True)
