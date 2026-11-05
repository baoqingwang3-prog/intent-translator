"""Hook prompts must survive across processes without leaving readable text on disk."""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from intent_translator_mcp.host_hook import SessionStore  # noqa: E402
from intent_translator_mcp.observability import receipt_state, routing_state  # noqa: E402
from intent_translator_mcp.session_crypto import DPAPI_USER, seal, open_sealed  # noqa: E402

MARKER = "PRIVATE-UTTERANCE-DO-NOT-PERSIST-9f3a"


class SessionPromptPrivacyTests(unittest.TestCase):
    def test_roundtrip_across_separate_process_instances(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            SessionStore(path=root / "hook-sessions.db").remember(
                "session-1", f"Please send the file {MARKER}"
            )
            second = SessionStore(path=root / "hook-sessions.db")
            self.assertIn(MARKER, second.recall("session-1"))

    @unittest.skipUnless(os.name == "nt", "DPAPI sealing is Windows-only")
    def test_database_never_contains_plaintext_utterance(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = root / "hook-sessions.db"
            SessionStore(path=db).remember("session-2", f"Do not publish {MARKER}")
            self.assertNotIn(MARKER.encode("utf-8"), db.read_bytes())
            connection = sqlite3.connect(db)
            try:
                scheme = connection.execute("SELECT scheme FROM session_prompts").fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(scheme, DPAPI_USER)

    def test_legacy_plaintext_rows_are_dropped_on_open(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = root / "hook-sessions.db"
            connection = sqlite3.connect(db)
            connection.execute(
                "CREATE TABLE session_prompts (session_id TEXT PRIMARY KEY,"
                " prompt TEXT NOT NULL, expires_at INTEGER NOT NULL)"
            )
            connection.execute(
                "INSERT INTO session_prompts VALUES (?, ?, ?)",
                ("old", f"legacy {MARKER}", 4102444800),
            )
            connection.commit()
            connection.close()

            store = SessionStore(path=db)
            self.assertEqual(store.recall("old"), "")
            connection = sqlite3.connect(db)
            try:
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(session_prompts)")
                }
                remaining = connection.execute("SELECT COUNT(*) FROM session_prompts").fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(
                columns, {"session_id", "prompt_blob", "scheme", "expires_at"}
            )
            self.assertEqual(remaining, 0)
            for leftover in (db, Path(str(db) + "-wal")):
                if leftover.exists():
                    self.assertNotIn(MARKER.encode("utf-8"), leftover.read_bytes())

    def test_expired_rows_are_purged_on_open(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db = root / "hook-sessions.db"
            store = SessionStore(path=db)
            store.remember("current", f"current {MARKER}")
            connection = sqlite3.connect(db)
            connection.execute(
                "INSERT OR REPLACE INTO session_prompts VALUES (?, ?, ?, ?)",
                ("stale", b"stale", "dpapi-user", 1),
            )
            connection.commit()
            connection.close()

            SessionStore(path=db)
            connection = sqlite3.connect(db)
            try:
                rows = connection.execute(
                    "SELECT session_id FROM session_prompts"
                ).fetchall()
            finally:
                connection.close()
            self.assertEqual([row[0] for row in rows], ["current"])

    def test_forget_removes_the_sealed_blob(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SessionStore(path=root / "hook-sessions.db")
            store.remember("session-3", f"delete this {MARKER}")
            store.forget("session-3")
            self.assertEqual(SessionStore(path=root / "hook-sessions.db").recall("session-3"), "")

    def test_seal_roundtrip_never_returns_the_input_bytes(self):
        blob, scheme = seal(MARKER)
        self.assertEqual(open_sealed(blob, scheme), MARKER)
        if os.name == "nt":
            self.assertNotIn(MARKER.encode("utf-8"), blob)


class DecisionStateClassificationTests(unittest.TestCase):
    def test_receipt_state_distinguishes_the_cases(self):
        self.assertEqual(receipt_state({"receipt_verified": True}), "verified")
        self.assertEqual(
            receipt_state({"receipt_status": {"reason": "not required"}}), "not_required"
        )
        self.assertEqual(
            receipt_state({"confirmation_challenge": {"token": "x"}}), "issued_pending"
        )
        self.assertEqual(
            receipt_state({"confirmation_required": True}), "awaiting_confirmation"
        )
        self.assertEqual(
            receipt_state({"receipt_status": {"reason": "expired receipt"}}),
            "presented_invalid",
        )
        self.assertEqual(
            receipt_state({"receipt_status": {"verified": True}}), "presented_not_applied"
        )

    def test_routing_state(self):
        self.assertEqual(routing_state({"primary_skill": "pdf"}), "selected")
        self.assertEqual(routing_state({"abstained": True}), "abstained")
        self.assertEqual(routing_state({}), "none")


if __name__ == "__main__":
    unittest.main()
