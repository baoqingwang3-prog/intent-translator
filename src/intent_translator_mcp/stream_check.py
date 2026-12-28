"""Off-path monitoring for one predeclared outcome stream.

For predictably issued probabilities p and binary outcomes Y, under the
conditional null E[Y|past]=p, 1+b*(Y-p) is nonnegative with mean one.
The two fixed bets below bound their mixture from below for every possible
completion of missing labels. No alarms change policy or permissions.
"""
from contextlib import closing
import json
from math import exp, log, log1p

from .passive import _group
from .reliability import EVENTS


def diagnostic(pairs, *, alpha=.05):
    """Time-uniform diagnostic in forecast order. Requires a fixed stream.

    Missing outcomes are bounded separately for each bet, never imputed as
    successes. Do not interpret absence of a warning as proof of calibration.
    """
    if not 0 < alpha < 1:
        raise ValueError("invalid stream alpha")
    n = reviewed = hits = 0
    positive = negative = peak = forecast = brier = 0.
    for p, outcome in pairs:
        if (type(p) not in (float, int) or not 0 <= p <= 1
                or outcome is not None and type(outcome) is not bool):
            raise ValueError("probability and optional Boolean outcome required")
        n += 1
        forecast += p
        if outcome is not None:
            reviewed += 1
            hits += int(outcome)
            brier += (outcome - p)**2
        positive += log1p(.5 * ((False if outcome is None else outcome) - p))
        negative += log1p(-.5 * ((True if outcome is None else outcome) - p))
        high, low = max(positive, negative), min(positive, negative)
        peak = max(peak, high + log1p(exp(low-high)) - log(2))
    return dict(predictions=n, reviewed=reviewed, missing=n-reviewed,
                expected_rate=forecast/n if n else None,
                possible_rate=[hits/n, (hits+n-reviewed)/n] if n else None,
                observed_brier=brier/reviewed if reviewed else None,
                log_peak_lower_bound=peak, alpha=alpha,
                warning=peak >= -log(alpha), advisory_only=True)


def check_stream(monitor, scope, rubric, family, action, event="understanding", *, alpha=.05):
    """Use first forecast per thread, including failures and missing labels."""
    if event not in EVENTS or event not in dict(rubric.criteria):
        raise ValueError("unregistered outcome")
    monitor.queue.join()
    pool = _group(scope, rubric, family, action)
    with closing(monitor._connect()) as db:
        rows = db.execute("""SELECT p.thread, p.snapshot, v.labels
            FROM prediction p LEFT JOIN verdict v USING(id)
            WHERE p.pool=? ORDER BY p.rowid""", (pool,))
        seen, pairs = set(), []
        for thread, snapshot, raw in rows:
            if thread in seen:
                continue
            seen.add(thread)
            p = json.loads(snapshot)[event]["probability"]
            if p is not None:
                pairs.append((p, json.loads(raw).get(event) if raw else None))
    report = diagnostic(pairs, alpha=alpha)
    report.update(threads=len(seen), cold=len(seen)-len(pairs))
    return report
