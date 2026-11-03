"""Tests for the v11 streaming cascade helpers (no network)."""
import unittest

from staff.discord_voice import _sse_text_chunks, extract_complete_sentences


class ExtractSentencesTests(unittest.TestCase):
    def test_single_complete_sentence(self):
        sentences, rest = extract_complete_sentences("Hello world. This is")
        self.assertEqual(sentences, ["Hello world."])
        self.assertEqual(rest, "This is")

    def test_two_sentences_then_remainder(self):
        sentences, rest = extract_complete_sentences(
            "First one. Second one! Still going")
        self.assertEqual(sentences, ["First one.", "Second one!"])
        self.assertEqual(rest, "Still going")

    def test_no_punctuation_yields_nothing(self):
        sentences, rest = extract_complete_sentences("no ending here")
        self.assertEqual(sentences, [])
        self.assertEqual(rest, "no ending here")

    def test_trailing_sentence_without_space_stays_buffered(self):
        # A sentence at the very end may still continue in the next
        # chunk, so it must not be spoken early.
        sentences, rest = extract_complete_sentences("Hello world.")
        self.assertEqual(sentences, [])
        self.assertEqual(rest, "Hello world.")

    def test_question_mark_counts(self):
        sentences, rest = extract_complete_sentences("What is 2+2? Four")
        self.assertEqual(sentences, ["What is 2+2?"])
        self.assertEqual(rest, "Four")


class SseChunksTests(unittest.TestCase):
    def test_sse_data_lines(self):
        lines = [
            b'data: {"candidates": [{"content": {"parts": [{"text": "Hello "}]}}]}',
            b'data: {"candidates": [{"content": {"parts": [{"text": "world."}]}}]}',
            b"",
            b"data: [DONE]",
        ]
        self.assertEqual(list(_sse_text_chunks(lines)), ["Hello ", "world."])

    def test_bare_json_lines_and_bad_lines_ignored(self):
        lines = [
            b'{"candidates": [{"content": {"parts": [{"text": "Hi"}]}}]}',
            b"not json at all",
            b'data: {"candidates": []}',
        ]
        self.assertEqual(list(_sse_text_chunks(lines)), ["Hi"])


if __name__ == "__main__":
    unittest.main()
