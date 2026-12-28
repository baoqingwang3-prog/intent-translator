import importlib.util
from pathlib import Path
from dataclasses import replace
from hashlib import sha256
import unittest
import json

from intent_translator_mcp.continuity import Event, History
from intent_translator_mcp.reliability import Scope
from intent_translator_mcp.passive import EvidenceGap

spec = importlib.util.spec_from_file_location("demo", Path(__file__).resolve().parents[1]/"p19s_demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("A","session","blue","native","s","replay",50)
        self.auth = dict(scope=self.scope, admitted=True)
        h = History.start(self.scope,"read")
        for i, a in enumerate(("user","proposal","user","proposal","user"), 1):
            h = h.append(self.scope,"read",Event(i,i,a,"原话"+str(i)),admitted=True)
        self.h = h

    def test_long_history_revision_and_pins(self):
        h = self.h
        self.assertEqual(demo.ongoing("read",h,resume=True).select(h,**self.auth)[1]["used"],[1,3,4,5])
        h = h.append(self.scope,"read",Event(6,6,"user","撤销旧要求",(1,)),admitted=True,
                     confirmed_revision=True)
        s = demo.ongoing("read",h,resume=True)
        self.assertEqual(s.select(h,**self.auth)[1]["used"],[3,4,5,6])
        with self.assertRaises(EvidenceGap):
            demo.ongoing("read",h,resume=True,pins=(1,)).select(h,**self.auth)
        with self.assertRaises(EvidenceGap):
            demo.ongoing("read",h,resume=True,budget=4).select(h,**self.auth)

    def test_replacement(self):
        self.assertEqual(demo.ongoing("read",self.h,resume=False).select(self.h,**self.auth)[0],[])
        with self.assertRaises(EvidenceGap):
            demo.ongoing("read",self.h,resume=False,pins=(1,))

    def test_readback(self):
        args = dict(materials={},**self.auth)
        req = demo.nd.plan(original="原请求",**args)
        reply = json.dumps(dict(goal="摘要",answer="尚无证据")).encode()
        output,t = demo.nd.finish(req,reply,**args)
        cfg = dict(reply=reply, sealed_reply=t["reply"], artifact=output, sealed_request=req.signature,
                   sealed_output=t["delivery"], **args)
        result = demo.audit_written(req,**cfg)
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["semantic_acceptance"])
        for edit in (dict(reply=reply+b" "),dict(sealed_request="another"),dict(artifact=b"OK",
                     sealed_output=sha256(b"OK").hexdigest()),dict(scope=replace(self.scope,project="red"))):
            with self.assertRaises((PermissionError,EvidenceGap)):
                demo.audit_written(req,**(cfg|edit))
