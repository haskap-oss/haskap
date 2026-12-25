# tests/test_word_count.py
# Purpose: The tool's own tests. Haskap runs every tests/test_*.py with unittest in the sandbox,
#   with tool/ importable and no network.

import tempfile
import unittest
from pathlib import Path

import word_count


class WordCount(unittest.TestCase):
    def test_words_are_counted_whatever_their_case(self):
        self.assertEqual(word_count.words("One two, TWO 3"), ["one", "two", "two"])

    def test_short_words_can_be_left_out(self):
        self.assertEqual(word_count.words("a big apple", shortest=4), ["apple"])

    def test_only_text_files_count(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("one two", encoding="utf-8")
            (Path(d) / "b.bin").write_text("three", encoding="utf-8")
            self.assertEqual(word_count.count(Path(d))["words"], 2)
