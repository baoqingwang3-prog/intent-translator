"""The host hook must carry a one-time confirmation receipt across turns.

The compiler already verifies action-bound receipts. What was missing was the
hook: it issued a challenge on every PreToolUse and never presented the receipt
on the retry, so `receipt_verified` could not become true in a real deployment.
These tests pin the continuity contract and, more importantly, the ways it must
refuse to spend an approval.
"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from intent_translator_mcp import host_hook  # noqa: E402
from intent_translator_mcp.host_hook import (  # noqa: E402
    PRE_TOOL_EVENT,
    SESSION_END_EVENT,
    SessionStore,
    _challenge_matches,
    handle,
)


ACTION = "git push origin main"
CWD = "/work/project"


class HookReceiptContinuityTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self._original = {
            key: os.environ.get(key)
            for key in (
                "INTENT_TRANSLATOR_DATA_DIR",
                "INTENT_TRANSLATOR_PROFILE",
                "INTENT_TRANSLATOR_MEMORY_DB",
                "INTENT_TRANSLATOR_HOOK_ON_ERROR",
                "INTENT_TRANSLATOR_ACTOR",
                "INTENT_TRANSLATOR_RECEIPT_SECRET",
            )
        }
        root = Path(self._temp.name)
        self.data_dir = root / "data"
        os.environ["INTENT_TRANSLATOR_DATA_DIR"] = str(self.data_dir)
        os.environ["INTENT_TRANSLATOR_PROFILE"] = str(root / "profile.json")
        os.environ["INTENT_TRANSLATOR_MEMORY_DB"] = str(root / "memory.db")
        for key in (
            "INTENT_TRANSLATOR_HOOK_ON_ERROR",
            "INTENT_TRANSLATOR_ACTOR",
            "INTENT_TRANSLATOR_RECEIPT_SECRET",
        ):
            os.environ.pop(key, None)
        host_hook._MEMORY_SESSIONS.clear()
        host_hook._MEMORY_CHALLENGES.clear()
        self.store = SessionStore()

    def tearDown(self):
        for key, value in self._original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        host_hook._MEMORY_SESSIONS.clear()
        host_hook._MEMORY_CHALLENGES.clear()
        self._temp.cleanup()

    def prompt(self, text, *, session="s", host="claude-code", **extra):
        if host == "cursor":
            event = {
                "hook_event_name": "beforeSubmitPrompt",
                "conversation_id": session,
                "cwd": CWD,
                "prompt": text,
            }
        else:
            event = {
                "hook_event_name": "UserPromptSubmit",
                "session_id": session,
                "cwd": CWD,
                "prompt": text,
            }
        event.update(extra)
        return handle(event, self.store)

    def tool(self, command=ACTION, *, session="s", host="claude-code", **extra):
        if host == "cursor":
            event = {
                "hook_event_name": "beforeShellExecution",
                "conversation_id": session,
                "cwd": CWD,
                "command": command,
                "user_email": "",
            }
        else:
            event = {
                "hook_event_name": PRE_TOOL_EVENT,
                "session_id": session,
                "cwd": CWD,
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "tool_use_id": "toolu_receipt",
            }
        event.update(extra)
        return handle(event, self.store)

    @staticmethod
    def permission(outcome) -> str:
        if outcome.payload is None:
            return "allow"
        if "permission" in outcome.payload:
            return outcome.payload["permission"]
        return outcome.payload["hookSpecificOutput"]["permissionDecision"]

    def review(self, *, host="claude-code", **tool_extra):
        self.prompt("继续", host=host)
        outcome = self.tool(host=host, **tool_extra)
        self.assertEqual(self.permission(outcome), "ask", "the first review must ask")
        return outcome

    # --- the happy path -------------------------------------------------

    def test_explicit_confirmation_of_the_exact_action_spends_the_receipt_once(self):
        outcome = self.review()
        self.assertIn("short confirmation", outcome.payload["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNotNone(self.store.recall_challenge("s"))

        self.prompt("继续")
        self.assertEqual(self.permission(self.tool()), "allow")
        self.assertIsNone(self.store.recall_challenge("s"), "the receipt must be spent")

        # Replaying the same action must not inherit the earlier approval.
        self.assertEqual(self.permission(self.tool()), "ask")

    def test_cursor_events_follow_the_same_continuity(self):
        self.review(host="cursor")
        self.assertIsNotNone(self.store.recall_challenge("s"))
        self.prompt("继续", host="cursor")
        self.assertEqual(self.permission(self.tool(host="cursor")), "allow")
        self.assertIsNone(self.store.recall_challenge("s"))

    # --- every way an approval must NOT be spent ------------------------

    def test_a_changed_action_cannot_spend_the_receipt(self):
        self.review()
        self.prompt("继续")
        self.assertEqual(self.permission(self.tool("git push origin release")), "ask")
        renewed = self.store.recall_challenge("s")
        self.assertIsNotNone(renewed)
        self.assertEqual(renewed["action"], "Bash: git push origin release")

    def test_a_changed_scope_cannot_spend_the_receipt(self):
        self.review()
        self.prompt("继续")
        self.assertEqual(self.permission(self.tool(cwd="/work/other")), "ask")

    def test_a_different_actor_cannot_spend_the_receipt(self):
        self.review(actor="alice")
        self.prompt("继续")
        self.assertEqual(self.permission(self.tool(actor="bob")), "ask")

    def test_a_non_explicit_utterance_cannot_spend_the_receipt(self):
        self.review()
        self.prompt("顺便把日志也发给我看看")
        self.assertEqual(self.permission(self.tool()), "ask")

    def test_an_unrelated_read_does_not_consume_the_pending_receipt(self):
        self.review()
        read = handle(
            {
                "hook_event_name": PRE_TOOL_EVENT,
                "session_id": "s",
                "cwd": CWD,
                "tool_name": "Read",
                "tool_input": {"file_path": "README.md"},
                "tool_use_id": "toolu_read",
            },
            self.store,
        )
        self.assertEqual(self.permission(read), "allow")
        self.assertIsNotNone(self.store.recall_challenge("s"))
        self.prompt("继续")
        self.assertEqual(self.permission(self.tool()), "allow")

    def test_session_end_discards_the_pending_receipt(self):
        self.review()
        self.assertIsNotNone(self.store.recall_challenge("s"))
        handle({"hook_event_name": SESSION_END_EVENT, "session_id": "s"}, self.store)
        self.assertIsNone(self.store.recall_challenge("s"))
        self.prompt("继续")
        self.assertEqual(self.permission(self.tool()), "ask")

    def test_expired_challenge_is_never_presented(self):
        expired = {
            "receipt": "x.y",
            "action": "Bash: " + ACTION,
            "scope": CWD,
            "actor": "",
            "expires_at_unix": int(time.time()) - 1,
        }
        self.assertFalse(
            _challenge_matches(expired, action="Bash: " + ACTION, scope=CWD, actor="")
        )
        self.store.remember_challenge("s", expired)
        self.assertIsNone(self.store.recall_challenge("s"))

    # --- at-rest protection ---------------------------------------------

    @unittest.skipUnless(os.name == "nt", "DPAPI sealing is Windows-only")
    def test_the_receipt_is_not_readable_in_the_session_database(self):
        self.review()
        receipt = self.store.recall_challenge("s")["receipt"].encode("utf-8")
        db = self.data_dir / "hook-sessions.db"
        blobs = [db.read_bytes()]
        wal = Path(str(db) + "-wal")
        if wal.exists():
            blobs.append(wal.read_bytes())
        self.assertTrue(all(receipt not in blob for blob in blobs))

    def test_a_sealed_challenge_round_trips_across_store_instances(self):
        self.review()
        first = self.store.recall_challenge("s")
        reopened = SessionStore()
        self.assertEqual(reopened.recall_challenge("s")["receipt"], first["receipt"])
        reopened.forget_challenge("s")
        self.assertIsNone(self.store.recall_challenge("s"))


if __name__ == "__main__":
    unittest.main()
