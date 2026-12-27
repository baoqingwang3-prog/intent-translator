"""Portable P19L regression cases. Only fabricated project evidence."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from intent_translator_mcp.models import CompileRequest
from intent_translator_mcp.personal_context import (
    MAX_CONTEXT, STORE_ENV, build, optional_context, retrieve,
)
from intent_translator_mcp.server import intent_compile


def event(key="event-one", **kw):
    return dict({"id": key, "session": "alpha", "at": 10, "share": True,
                 "topic": "检查批次质量", "source": "report-01", "terms": "漏项率 match-private",
                 "facts": {"observed": 14, "total": 20}}, **kw)


def project(name, *records):
    return {"name": name, "cues": ["漏项率"], "events": list(records or [event()])}


class PersonalContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.source = self.home / "input.json"
        self.store = self.home / "local.sqlite"
        self.env = {STORE_ENV: str(self.store),
                    "INTENT_TRANSLATOR_PROFILE": str(self.home / "profile.json"),
                    "INTENT_TRANSLATOR_MEMORY_DB": str(self.home / "memory.db")}

    def write(self, *items, replace=False):
        self.source.write_text(json.dumps({"version": 1, "projects": items}), encoding="utf-8")
        build(self.source, self.store, replace=replace)

    def test_projection_has_provenance_and_no_private_search_terms(self):
        self.write(project("Cedar"))
        hit = retrieve(self.store, "上次漏项率如何？")
        self.assertEqual(hit["basis"], "candidate")
        self.assertTrue(hit["advisory_only"])
        self.assertEqual(hit["records"][0]["source"], "report-01")
        self.assertNotIn("match-private", json.dumps(hit))
        self.assertNotIn("alpha", json.dumps(hit))
        self.assertEqual(retrieve(self.store, "继续", "Cedar")["basis"], "conversation")
        self.assertIsNone(retrieve(self.store, "继续"))
        self.assertIsNone(retrieve(self.store, "5 + 3", "Cedar"))
        self.assertIsNone(retrieve(self.store, "Cedarwood"))
        self.assertIsNone(retrieve(self.store, "Cedar 不用历史记录"))
        self.assertIsNone(retrieve(self.store, "Cedar without memory"))

    def test_ambiguous_or_conflicting_refs(self):
        self.write(project("Cedar"), project("Marble"))
        self.assertIsNone(retrieve(self.store, "上次漏项率"))
        self.assertIsNone(retrieve(self.store, "Marble and Cedar"))
        self.assertEqual(retrieve(self.store, "Marble", "Cedar")["project"], "Marble")
        with self.assertRaises(ValueError):
            self.write(project("Cedar"), project("CEDAR"), replace=True)

    def test_time_and_revocation_do_not_revive_old_records(self):
        self.write(project("Cedar", event(slot="current"),
                           event("new", slot="current", at=12, seen=15, session="beta", until=18, topic="revised"),
                           event("later", slot="current", at=22, share=False, terms="forgotten", topic="withdrawn")))
        self.assertEqual(retrieve(self.store, "Cedar", now=13)["records"][0]["at"], 10)
        self.assertEqual(retrieve(self.store, "Cedar", now=15)["records"][0]["topic"], "revised")
        self.assertIsNone(retrieve(self.store, "Cedar", now=18))
        self.assertIsNone(retrieve(self.store, "Cedar", now=23))
        self.assertNotIn(b"forgotten", self.store.read_bytes())

    def test_no_consent_or_corrupt_store(self):
        self.write(project("Cedar", event(share=False)))
        self.assertIsNone(retrieve(self.store, "Cedar"))
        with sqlite3.connect(self.store) as conn:
            conn.execute("UPDATE snapshot SET digest = 'changed'")
        conn.close()
        with patch.dict(os.environ, self.env):
            self.assertIsNone(optional_context("Cedar", ""))
            request = CompileRequest(utterance="Cedar", semantic_mode="off")
            result = intent_compile(request)
            self.assertIn("intent_contract", result)
            self.assertNotIn("p19l", result)

    def test_atomic_rebuild_and_validation(self):
        self.write(project("Cedar"))
        before = self.store.read_bytes()
        with self.assertRaises(FileExistsError):
            self.write(project("Marble"))
        with self.assertRaises(ValueError):
            self.write(project("Marble", event(facts={"link": "https://example.invalid"})), replace=True)
        self.assertEqual(before, self.store.read_bytes())
        self.write(project("Marble"), replace=True)
        self.assertIsNone(retrieve(self.store, "Cedar"))
        self.store.write_bytes(b"unrelated data")
        with self.assertRaises(sqlite3.Error):
            self.write(project("Cedar"), replace=True)
        self.assertEqual(self.store.read_bytes(), b"unrelated data")

    def test_budget_and_relevance(self):
        self.write(project("Cedar", *(event(f"row-{i}", at=i, topic="calibration" if i==2 else "summary",
                                             facts={"comment": "z"*180}) for i in range(9))))
        out = retrieve(self.store, "Cedar calibration")
        self.assertEqual(out["records"][0]["at"], 2)
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=False)), MAX_CONTEXT)
        self.assertEqual(len(retrieve(self.store, "Cedar")["records"]), 3)

    def test_mcp_projection_preserves_exact_request_and_contract(self):
        self.write(project("Cedar"))
        q = "  Cedar 上次漏项率？\n"
        request = CompileRequest(utterance=q, semantic_mode="off")
        with patch.dict(os.environ, {**self.env, STORE_ENV: ""}):
            base = intent_compile(request)
        with patch.dict(os.environ, self.env):
            result = intent_compile(request)
        self.assertEqual(request.utterance, q)
        self.assertEqual(result["p19l"]["project"], "Cedar")
        self.assertNotIn("p19l", base)
        self.assertEqual(result["intent_contract"], base["intent_contract"])
        self.assertEqual(result["risk"], base["risk"])
        self.assertEqual(result["normalized_goal"], base["normalized_goal"])

    def test_reference_does_not_fall_back_to_another_version(self):
        self.write(project("Cedar", event(topic="第12轮 v1.3"),
                           event("revised", topic="第13轮 v1.31", at=20)))
        self.assertIsNone(retrieve(self.store, "Cedar 第14轮"))
        self.assertIsNone(retrieve(self.store, "Cedar v1.30"))
        self.assertIsNone(retrieve(self.store, "Cedar 第12轮 v1.31"))
        self.assertIsNone(retrieve(self.store, "Cedar 第12轮与第14轮"))
        self.assertEqual(retrieve(self.store, "Cedar v1.3")["records"][0]["at"], 10)
        self.assertEqual(retrieve(self.store, "Cedar 第13轮")["records"][0]["at"], 20)
        self.assertIsNone(retrieve(self.store, "Cedar 不要使用\n上次的记忆"))

    def test_pending_project_does_not_override_conflicting_context(self):
        self.write(project("Cedar"), project("Marble"))
        with patch.dict(os.environ, self.env):
            result = intent_compile(CompileRequest(utterance="继续", pending_action="Cedar"))
            self.assertEqual(result["p19l"]["basis"], "conversation")
            conflict = intent_compile(CompileRequest(utterance="继续", context="Marble", pending_action="Cedar"))
            self.assertNotIn("p19l", conflict)

    def test_control_and_confirmation_do_not_attach(self):
        self.write(project("Cedar"))
        with patch.dict(os.environ, self.env):
            request = CompileRequest(utterance="Delete all files in Cedar", semantic_mode="off")
            result = intent_compile(request)
            self.assertTrue(result["risk"]["confirmation_required"])
            self.assertNotIn("p19l", result)


if __name__ == "__main__":
    unittest.main()
