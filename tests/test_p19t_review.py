import importlib.util
from pathlib import Path
import unittest

s=importlib.util.spec_from_file_location("review",Path(__file__).resolve().parents[1]/"p19t_review.py")
review=importlib.util.module_from_spec(s)
s.loader.exec_module(review)
lab=review.lab


class ReviewTests(unittest.TestCase):
    def setUp(self):
        job={"original":"核数"}
        data=lab.encode({"answer":"合计 7 张。"})
        self.receipt=dict(delivered=lab.sha(data),job=lab.seal(job),receipts=lab.seal([]))
        self.report=dict(key=lab.seal([self.receipt[k]for k in ("job","receipts","delivered")]),invalid=[])
        self.inputs=(job,data,self.report,self.receipt,[dict(question="数量对吗",id="x",evidence={"n":7})])
        self.ctx,self.key=review.envelope(*self.inputs)

    def propose(self,verdict,owner="judge"):
        return review.assess(self.ctx,expected=self.key,reviewer=owner,executor="generator",
                             callback=lambda b:verdict)

    def test_unknown_and_supported(self):
        result=self.propose({"x":dict(quote="7 张",why="same count",state="supported")})
        self.assertEqual(result["evidence_state"],"corroborated")
        self.assertIsNone(result["semantic_acceptance"])
        self.assertFalse(result["authorizes"])
        self.assertEqual(self.propose({"x":dict(quote="",why="missing",state="unknown")})[
            "evidence_state"],"unknown")

    def test_self_review_and_missing_evidence(self):
        bad={"x":dict(quote="8 张",why="missing attribution",state="contradicted")}
        with self.assertRaises(lab.Gap):
            self.propose(bad)
        with self.assertRaises(lab.Gap):
            self.propose({},"generator")
        with self.assertRaises(lab.Gap):
            self.propose({})
        self.ctx["checks"][0]["question"]="changed"
        with self.assertRaises(lab.Gap):
            self.propose(bad)

    def test_readback_invalidation(self):
        with self.assertRaises(lab.Gap):
            review.envelope(self.inputs[0],b"changed",*self.inputs[2:])
        self.report["invalid"]=["E9"]
        with self.assertRaises(lab.Gap):
            review.envelope(*self.inputs)
