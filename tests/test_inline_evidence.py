import unittest
from intent_translator_mcp.inline_evidence import InlineComparison, check_inline


class InlineTests(unittest.TestCase):
    def setUp(self):
        self.data = dict(project="Cedar", source="table", metrics=["n", "hits"], columns="n/hits",
                         reference="A", candidate="B", parallel_groups=False, constant=["n"],
                         pools={"dev": dict(control="a", intervention="b")},
                         rows={"a": "10/2.34", "b": "10/2.36"})

    def result_for(self, **overrides):
        return check_inline(InlineComparison.model_validate({**self.data, **overrides}))

    def test_numeric_scope(self):
        x = self.result_for()
        self.assertEqual(x["covered"], 2)
        self.assertIn("(+0.02)", x["table"])
        self.assertTrue(x["requires_source_review"])
        self.assertNotIn("→", self.result_for(parallel_groups=True)["table"])

    def test_incomplete_or_inconsistent(self):
        for rows in [{"a": "10/2", "c": "10/3"}, {"a": "10/2", "b": "8/4"},
                     {"a": "10/2", "b": "10/3", "z": "10/2"}, {"a": "10/2", "b": "10/NaN"},
                     {"a": "10/2", "b": "10"}]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.result_for(rows=rows)
        with self.assertRaises(ValueError):
            self.result_for(columns="hits/n")
        with self.assertRaises(ValueError):
            self.result_for(metrics=["n/hits"], constant=[])

    def test_requires_explicit_group_design_and_no_paths(self):
        del self.data["parallel_groups"]
        with self.assertRaises(ValueError):
            self.result_for()
        with self.assertRaises(ValueError):
            self.result_for(parallel_groups=True, path="other.csv")
