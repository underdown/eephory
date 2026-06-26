"""Unit tests for eephory v1.2 modules."""
import sys
import os
import unittest

# Add parent dir to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from plugin.preprocess import extract_topic, is_substantive
from plugin.read_tracker import (
    decay_factor,
    apply_decay_to_hits,
    record_injections,
    get_top_repeated,
    _save_counts as rt_save,
)


class TestPreprocess(unittest.TestCase):
    """Test query preprocessing extracts clean topic phrases."""

    def test_strips_discord_prefix(self):
        result = extract_topic("[Ryan] what's the kokoro server status")
        self.assertNotIn("[Ryan]", result)
        self.assertIn("kokoro", result.lower())

    def test_strips_different_senders(self):
        result = extract_topic("[Alice] can you check eephory feedback")
        self.assertNotIn("[Alice]", result)
        self.assertNotIn("[", result)
        self.assertIn("eephory", result.lower())

    def test_strips_filler_words(self):
        result = extract_topic("can you please just check the eephory feedback")
        self.assertNotIn("please", result.lower())
        self.assertNotIn("just", result.lower().split())
        self.assertIn("eephory", result.lower())

    def test_strips_opinion_hedges(self):
        result = extract_topic("i think maybe we should look at kokoro tho")
        self.assertNotIn("i think", result.lower())
        self.assertNotIn("maybe", result.lower())
        self.assertNotIn(" tho", result.lower())
        self.assertIn("kokoro", result.lower())

    def test_strips_question_framing(self):
        result = extract_topic("what is the tts engine we installed")
        self.assertNotIn("what is", result.lower())
        self.assertIn("tts", result.lower())

    def test_strips_trailing_framing(self):
        result = extract_topic("the kokoro server we just installed")
        # "we just" should be stripped
        self.assertNotIn("we just", result.lower())

    def test_extracts_topic_phrase(self):
        result = extract_topic(
            "honestly I really just want to know about kokoro tts engine quality"
        )
        # Should keep the substantive words
        self.assertIn("kokoro", result.lower())
        self.assertIn("tts", result.lower())

    def test_empty_input(self):
        self.assertEqual(extract_topic(""), "")
        self.assertEqual(extract_topic(None), "")

    def test_substantive_check(self):
        # Trivial
        self.assertFalse(is_substantive("ok"))
        self.assertFalse(is_substantive("thanks"))
        self.assertFalse(is_substantive("yes"))
        self.assertFalse(is_substantive("lol"))
        # Substantive
        self.assertTrue(is_substantive("check the kokoro server status"))
        self.assertTrue(is_substantive("what's the eephory feedback rate"))

    def test_substantive_with_discord_prefix(self):
        self.assertTrue(
            is_substantive("[Ryan] can you check eephory feedback rate")
        )


class TestReadTracker(unittest.TestCase):
    """Test read tracker decay logic."""

    def setUp(self):
        # Clean slate before each test
        rt_save({})

    def tearDown(self):
        rt_save({})

    def test_decay_new_content(self):
        """0-1 injections = full weight."""
        self.assertEqual(decay_factor(0), 1.0)
        self.assertEqual(decay_factor(1), 1.0)

    def test_decay_logarithmic(self):
        """Should decay logarithmically."""
        self.assertGreater(decay_factor(1), decay_factor(2))
        self.assertGreater(decay_factor(2), decay_factor(4))
        self.assertGreater(decay_factor(7), decay_factor(15))

    def test_decay_specific_values(self):
        """Spot-check key values from the design doc."""
        # 1.0 / (1 + log2(n))
        self.assertAlmostEqual(decay_factor(3), 1.0 / (1 + 1.585), places=3)
        self.assertAlmostEqual(decay_factor(7), 1.0 / (1 + 2.807), places=3)

    def test_decay_floor(self):
        """Many injections → small but non-zero decay."""
        self.assertGreater(decay_factor(100), 0.1)
        self.assertLess(decay_factor(100), 0.2)

    def test_apply_decay_scales_scores(self):
        """Apply decay should scale scores correctly."""
        hits = [
            {"slug": "page-a", "score": 1.0},
            {"slug": "page-b", "score": 0.8},
        ]
        # Simulate page-a injected 4 times
        rt_save({"page-a": {"count": 4, "first_seen": 0, "last_seen": 0}})
        apply_decay_to_hits(hits)
        # page-a should be decayed; count=4 → decay = 1/(1+log2(4)) ≈ 0.333
        self.assertLess(hits[0]["score"], 1.0)
        self.assertAlmostEqual(hits[0]["score"], 0.333, places=2)
        # page-b should be untouched
        self.assertEqual(hits[1]["score"], 0.8)
        self.assertEqual(hits[1].get("original_score"), 0.8)

    def test_record_injections_increments(self):
        """Recording should bump the count."""
        record_injections(["test-slug-x"])
        record_injections(["test-slug-x"])
        record_injections(["test-slug-x"])
        repeated = get_top_repeated(limit=50)
        test_slug_count = next(
            (c for s, c in repeated if s == "test-slug-x"), 0
        )
        self.assertEqual(test_slug_count, 3)


class TestTopicTagger(unittest.TestCase):
    """Test topic tagger parsing (without making LLM calls)."""

    def test_parse_tags_response_basic(self):
        from plugin.topic_tagger import _parse_tags_response
        response = """foo: tts audio voice
bar: eephory memory recall"""
        result = _parse_tags_response(response)
        self.assertIn("foo", result)
        self.assertIn("bar", result)
        self.assertEqual(set(result["foo"]), {"tts", "audio", "voice"})

    def test_parse_tags_dedupes(self):
        from plugin.topic_tagger import _parse_tags_response
        response = """foo: tts tts tts audio"""
        result = _parse_tags_response(response)
        self.assertEqual(result["foo"], ["tts", "audio"])

    def test_parse_tags_caps_at_five(self):
        from plugin.topic_tagger import _parse_tags_response
        response = """foo: alpha beta gamma delta epsilon zeta eta theta"""
        result = _parse_tags_response(response)
        self.assertEqual(len(result["foo"]), 5)
        self.assertEqual(
            result["foo"],
            ["alpha", "beta", "gamma", "delta", "epsilon"],
        )

    def test_parse_tags_filters_short(self):
        from plugin.topic_tagger import _parse_tags_response
        response = """foo: ai ok ml data"""
        result = _parse_tags_response(response)
        # "ok" should be filtered (length < 3)
        self.assertNotIn("ok", result["foo"])
        self.assertIn("data", result["foo"])

    def test_get_query_tags_token_overlap(self):
        """Query tags should match via token overlap with stored tags."""
        from plugin import topic_tagger
        topic_tagger._save_sidecar({
            "page-a": {"tags": ["kokoro-tts", "audio"], "tagged_at": 0, "source": "test"},
            "page-b": {"tags": ["eephory", "memory"], "tagged_at": 0, "source": "test"},
        })
        try:
            # Query contains "kokoro" — should match "kokoro-tts"
            result = topic_tagger.get_query_tags(["kokoro"])
            self.assertIn("kokoro-tts", result)
            # Query contains "memory" — should match "memory"
            result = topic_tagger.get_query_tags(["memory"])
            self.assertIn("memory", result)
            # Query "tts" — should match "kokoro-tts"
            result = topic_tagger.get_query_tags(["tts"])
            self.assertIn("kokoro-tts", result)
        finally:
            topic_tagger._save_sidecar({})


if __name__ == "__main__":
    unittest.main(verbosity=2)