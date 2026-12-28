import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import p19t_accept as gate
lab = gate.lab


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(original="check", snapshot=dict(project="x", files={}, as_of=2),
                        memory=dict(project="x", task="t", cutoff=2, events=[]), access_until=2)
        self.answer = lab.encode(dict(goal="check", answer="7"))
        self.rc = dict(job=lab.seal(self.job), receipts=lab.seal([]),
                       delivered=lab.sha(self.answer), session="solver")
        self.contract = dict(job=self.rc["job"], required=["a"], empirical=[],
                             checks=[dict(id="q", question="count", evidence={"count":7})])
        self.opinion = dict(key=lab.seal([self.rc[k] for k in ("job","receipts","delivered")]),
                            items=[dict(criterion="a", why="verified", refs=[], state="pass")])

    def evaluate(self, state, reviewer="independent"):
        def callback(data):
            return {"q":dict(quote="7", why="checked", state=state)}
        return gate.verify(self.job, ".", [], self.answer, self.rc, contract=self.contract,
                           expected_contract=lab.seal(self.contract), verdict=self.opinion,
                           reviewer=reviewer, callback=callback, admitted=True)

    def test_joint_review(self):
        for state, expected in (("supported","pass"), ("contradicted","fail"), ("unknown","unknown")):
            result = self.evaluate(state)
            self.assertFalse(result["authorizes"])
            self.assertEqual(result["judgment"], expected)
        self.contract["empirical"] = ["a"]
        self.assertEqual(self.evaluate("supported")["judgment"], "unknown")
        self.opinion["items"][0]["state"] = "fail"
        self.assertEqual(self.evaluate("unknown")["judgment"], "fail")

    def test_mismatched_or_self_review(self):
        with self.assertRaises(lab.Gap):
            self.evaluate("supported", "solver")
        self.contract["job"] = "other"
        with self.assertRaises(lab.Gap):
            self.evaluate("supported")
