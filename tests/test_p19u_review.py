"""Review is additive, bounded and optional. No model calls or real sessions."""
from pathlib import Path
import tempfile
import unittest

from intent_translator_mcp import obligation_review as host, research_cycle as cy
from intent_translator_mcp.research import Gap, seal


class ObligationReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        identity = ["p","thread","task","owner"]

        def row(text, source):
            return {seal([identity, text])[:20]: dict(text=text,source=source,authority=False)}

        first = row("等完整回传后核对两个库", "old")
        self.kept = next(iter(first))
        first.update(row("核对来源", "old"))
        prior = dict(identity=identity, parent=None, cutoff=10, turns=1, issues=first)
        self.parent = cy.persist(self.root, prior)
        more = row("回传完毕再做双库对账", "new")
        self.same = next(iter(more))
        self.state = dict(prior,parent=self.parent,turns=3,cutoff=20,facts={"R":"example"},
                          issues=first | more | row("另核第三库", "new"))
        self.key = cy.persist(self.root, self.state)
        self.link = dict(retain=self.kept,restatement=self.same,relation="same-obligation",
                         basis="相同的两库与回传条件")
        self.review = dict(checkpoint=self.key, reviewer="host", executor="solver", links=[self.link])

    def apply(self, **changes):
        return host.consolidate(self.root,self.key,dict(self.review,**changes),
                                reviewer="host",executor="solver",admitted=True)

    def test_roundtrip_preserves_unrelated_action_and_evidence(self):
        key, ticket = self.apply()
        state = host.recheck(self.root, self.key, key, ticket, admitted=True)
        self.assertEqual(state["facts"], self.state["facts"])
        self.assertEqual(set(self.state["issues"])-{self.same}, set(state["issues"]))
        self.assertEqual(cy.restore(self.root,self.key), self.state)
        self.assertIn("另核第三库", [v["text"] for v in state["issues"].values()])
        self.assertTrue(all(not v["authority"] for v in state["issues"].values()))
        self.assertEqual((key,ticket),self.apply())

    def test_refuses_changed_target_missing_basis_and_repeat(self):
        for changes in (dict(relation="broader"),dict(basis="  "),dict(retain=self.same),
                        dict(restatement=self.kept),dict(restatement="unknown")):
            with self.assertRaises(Gap):
                self.apply(links=[dict(self.link,**changes)])
        with self.assertRaises(Gap):
            self.apply(links=[self.link,self.link])

    def test_unbound_or_self_review_is_rejected(self):
        for kwargs in (dict(executor="host"),dict(reviewer="solver"),dict(checkpoint=self.parent)):
            with self.assertRaises(Gap):
                self.apply(**kwargs)
        with self.assertRaises(Gap):
            host.consolidate(self.root,self.key,self.review,reviewer="host",executor="solver")

    def test_history_tampering_is_detected(self):
        key,ticket = self.apply()
        with self.assertRaises(Gap):
            host.recheck(self.root,self.key,self.key,ticket,admitted=True)
        (self.root/"reviews"/(ticket+".json")).write_bytes(b"{}")
        with self.assertRaises(Gap):
            host.recheck(self.root,self.key,key,ticket,admitted=True)

    def test_existing_status_or_permission_cannot_be_rewritten(self):
        for item in (self.kept,self.same):
            self.state["issues"][item]["authority"]=True
            self.key=cy.persist(self.root,self.state)
            with self.assertRaises(Gap):
                self.apply(checkpoint=self.key)
            self.state["issues"][item]["authority"]=False
