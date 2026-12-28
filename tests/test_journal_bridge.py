import json
from pathlib import Path
import tempfile
import time
import unittest

from intent_translator_mcp.journal_bridge import reconcile_journal
from intent_translator_mcp.longitudinal import Delivery, Signal, register, record
from intent_translator_mcp.passive import WEEK, Monitor, prepare, dispatch
from intent_translator_mcp.reliability import Scope, digest
from intent_translator_mcp.reviewed_turn import Rubric
from intent_translator_mcp.world import fingerprint


class SignalTests(unittest.TestCase):
    def test_import_only_bound_explicit_human_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = root / "journal.db"
            moment = int(time.time()) - 9*86400
            self.clock = moment*10**9+1
            db = Monitor(root/"observed.db", clock=lambda: self.clock)
            scope = Scope("user", "thread", "project", "model", "v1", "live", moment)
            form = Rubric("v1", (("understanding", ("a",)),))
            packet = prepare(scope, b"request", admitted=True)
            def receipt(item, kind):
                path = root / (item.source_id+".json")
                path.write_text(json.dumps(dict(type=kind, digest=digest(item.model_dump()),
                                                source_id=item.source_id, confirmed=True)), "utf8")
                return path
            try:
                result = dispatch(lambda raw: b"delivered", packet, db, scope, form, "task", active=True)
                self.clock += WEEK
                output = root/"answer"
                output.write_bytes(result.answer)
                item = Delivery(owner="user", project="project", run=result.delivery.key, version="v1",
                                kind="task", artifact=fingerprint(output), thread=digest("thread"),
                                when=moment, duration_ms=12, cohort="live", source_id=digest("original"))
                register(journal, item, output, receipt(item, "delivered"))
                self.clock = time.time_ns() + 5*10**9
                def reconcile():
                    return reconcile_journal(db, journal, scope, form, "task", packet, result.delivery,
                                             through_ns=self.clock, confirmed=True, uninterrupted=True)
                def signal(i, outcome, supersedes=None):
                    change = Signal(owner="user", project="project", run=item.run, thread=item.thread,
                                    artifact=item.artifact, when=moment+i, outcome=outcome,
                                    source_id=digest(i), supersedes=supersedes)
                    record(journal, change, receipt(change, "human"))
                signal(1, "correction")
                signal(2, "change_request")
                signal(3, "correction")
                signal(4, "withdraw", digest(1))
                with self.assertRaises(ValueError):
                    reconcile()
                signal(5, "accepted")
                self.assertEqual(reconcile(), 1)
                self.assertEqual(db.coverage(scope, form, "task", "pass")["observed_windows"], 1)
            finally:
                db.close()
