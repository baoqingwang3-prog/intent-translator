import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import p19t
from intent_translator_mcp import research_host as host


class DeliveryTests(unittest.TestCase):
    def test_wire_schema_does_not_silently_shorten_the_report(self):
        shape=p19t.answer_schema()
        self.assertNotIn("maxLength",shape["properties"]["answer"])
        self.assertEqual(set(shape["required"]),{"goal","answer"})

    def test_method_query_and_failed_references(self):
        view=dict(id="E5",op="describe",output={"d4":"doc","t1":{"rows":12}})
        result=host.reply(view,5)
        self.assertEqual(result["cite"],["E5"])
        self.assertEqual(result["remaining_calls"],27)
        self.assertFalse(host.reply(dict(view,output={"error":"too large"}),5)["cite"])
        rows=dict(id="E32",op="query",output=[{"error":"bad"},{"rows":[[3]]}])
        self.assertEqual(host.reply(rows,32)["cite"],["E32.2"])
        self.assertEqual(host.reply(rows,32)["remaining_calls"],0)

    def test_reconcile_denied_attempts(self):
        log="mcp: lab/recall started\nmcp: lab/recall (completed)\nmcp: lab/query started\nmcp: lab/query (failed)\n"
        events=[{"op":"recall"}]
        report=p19t.activity(log,events,[{"operation":"query"}])
        self.assertTrue(report["reconciled"])
        self.assertEqual((report["attempts"],report["recorded"]),(2,1))
        self.assertFalse(p19t.activity(log,events,[])["reconciled"])
        self.assertFalse(p19t.activity(log,[{"op":"describe"}],[{"operation":"query"}])["reconciled"])
