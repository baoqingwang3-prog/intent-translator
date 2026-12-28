import hashlib
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from p19s_table import Cell, Question, bind, verified_numbers
finally:
    sys.path.pop(0)
from intent_translator_mcp import native_delivery as nd
from intent_translator_mcp.outcome import View
from intent_translator_mcp.reliability import Scope
from intent_translator_mcp.passive import EvidenceGap


class TestNumericalClaims(unittest.TestCase):
    def setUp(self):
        data = b"id,g,count\n1,A,9\n2,B,6\n3,C,0"
        key = hashlib.sha256(data).hexdigest()
        v = View("lab",key,"site","session",1,("id",),("g",),("count",))
        self.opts = dict(scope=Scope("O","session","site","m","S","replay",2),
                         admitted=True, materials={key:data})
        self.req = nd.plan(original="比值", views=(v,), **self.opts)
        a,b,self.zero = (Cell("lab",(i,),"count") for i in "ABC")
        self.questions = (Question(a),Question(a,"difference",b),Question(a,"ratio",b))
        self.proposed = [(9,1),(3,1),(9,6)]
        self.opts["expected"] = bind(self.req, self.questions)

    def test_integer_and_ratio(self):
        text, trace = verified_numbers(self.req,self.questions,self.proposed,**self.opts)
        self.assertIn(b"3/2",text)
        self.assertEqual(trace["numerical_claims"],3)
        self.assertIsNone(trace["semantic_acceptance"])

    def test_missing_wrong_swapped_and_bools(self):
        for seq in (self.proposed[:2],self.proposed[::-1],[(999,1),*self.proposed[1:]],
                    [(9,True),*self.proposed[1:]]):
            with self.assertRaises(EvidenceGap):
                verified_numbers(self.req,self.questions,seq,**self.opts)
        with self.assertRaises(EvidenceGap):
            verified_numbers(self.req,self.questions[::-1],self.proposed[::-1],**self.opts)

    def test_zero(self):
        items = (Question(self.zero,"ratio",self.zero),)
        with self.assertRaises(EvidenceGap):
            verified_numbers(self.req,items,[(0,1)],**(self.opts|dict(expected=bind(self.req,items))))
