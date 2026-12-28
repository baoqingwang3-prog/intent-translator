"""Independent, host-verified seven-day correction windows. No transcript scraping.

Use this when a reviewed delivery gets real feedback later. A gap in observation
is unknown. Require an explicit complete window even to record zero corrections.
"""
from contextlib import closing
from dataclasses import dataclass

from .passive import WEEK, _group
from .reliability import digest


@dataclass(frozen=True)
class Correction:
    event_id: str
    proof: str
    at_ns: int


def finalize_window(monitor, scope, rubric, family, packet, delivery, *,
                    source_id, start_ns, through_ns, events, confirmed, uninterrupted):
    """Local evaluator delivers authenticated, deduplicated first-party events.

    A positive confirmation concerns the coverage of this specific period;
    no user action or decision is inferred by this function.
    """
    if (scope.cohort != "live" or confirmed is not True or uninterrupted is not True
            or not isinstance(source_id, str) or not source_id.strip()
            or type(start_ns) is not int or type(through_ns) is not int
            or not delivery.recorded or not isinstance(events, (tuple, list))):
        raise ValueError("complete, verified live window required")
    group = _group(scope, rubric, family, packet.action)
    monitor.queue.join()
    with closing(monitor._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT d.at_ns,v.corrections FROM prediction p
            JOIN delivery d USING(id) LEFT JOIN verdict v USING(id)
            WHERE p.id=? AND p.pool=? AND p.cohort='live' AND p.binding=? AND d.proof=?
              AND p.thread=? AND p.request=? AND p.forecast<=d.at_ns""",
            (delivery.key, group, packet.binding, delivery.proof, digest(scope.thread),
             packet.request_id)).fetchone()
        if (not row or row[1] is not None or not 0 < start_ns <= row[0]
                or not row[0] + WEEK <= through_ns <= monitor.clock()):
            raise ValueError("unmatched, duplicate, incomplete or future window")
        db.execute("INSERT INTO feedback_window VALUES(?,?,?,?)",
                   (delivery.key, digest([scope.owner, source_id]), through_ns, len(events)))
        for event in events:
            if (event.proof != delivery.proof or not isinstance(event.event_id, str)
                    or not event.event_id.strip() or type(event.at_ns) is not int
                    or not row[0] <= event.at_ns < row[0] + WEEK):
                raise ValueError("unbound or out of window correction")
            db.execute("INSERT INTO feedback_event VALUES(?,?,?)",
                       (digest([scope.owner, event.event_id]), delivery.key, event.at_ns))
    return len(events)
