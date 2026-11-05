"""The optional embedding router must never take down the deterministic path."""

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import ilang_distill_router as router  # noqa: E402
import ilang_semantic_main as semantic_main  # noqa: E402


class SemanticAdapterDegradationTests(unittest.TestCase):
    def test_missing_backend_raises_a_typed_unavailable_error(self):
        with patch.dict(sys.modules, {"fastembed": None}):
            with patch.object(router, "_MODEL_CACHE", {}):
                with self.assertRaises(router.EmbeddingRouterUnavailable) as caught:
                    router._load_encoder()
        self.assertIn("fastembed", str(caught.exception))

    def test_unavailable_error_is_distinct_from_a_router_bug(self):
        self.assertTrue(issubclass(router.EmbeddingRouterUnavailable, RuntimeError))
        self.assertFalse(issubclass(router.EmbeddingRouterUnavailable, ImportError))

    def test_cascade_degrades_when_the_embedding_backend_is_unavailable(self):
        unavailable = router.EmbeddingRouterUnavailable("no local embedding backend")
        stderr = io.StringIO()
        with patch.object(router, "route", side_effect=unavailable):
            with contextlib.redirect_stderr(stderr):
                mode, decider, confidence = semantic_main.cascade_mode(
                    "不要发布公告；解释一下风险。", pending_action="发布公告"
                )
        self.assertEqual(mode, "answer")
        self.assertEqual(decider, "kw-only")
        self.assertGreater(confidence, 0.0)
        self.assertIn("deterministic", stderr.getvalue())

    def test_a_real_router_failure_is_not_swallowed(self):
        with patch.object(router, "route", side_effect=ValueError("bad intents file")):
            with self.assertRaisesRegex(ValueError, "bad intents file"):
                semantic_main.cascade_mode("解释一下风险。")


if __name__ == "__main__":
    unittest.main()
