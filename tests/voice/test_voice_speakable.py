# tests/voice/test_voice_speakable.py
# Purpose: Checks how a reply written for the chat is said on a call (harness.voice.speakable): no Markdown, code or links read out, numbers as words, short sentences, and every word one the speech model's lexicon knows (an unknown word in known pieces, a short acronym by its letters).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.voice import speakable

KNOWN = {"go", "do", "gen", "here", "heres", "the", "plan", "art", "step", "ray", "mon",
         "has", "cap", "caps", "a", "review", "pixel", "tiles", "is", "it", "in", "link",
         "chat", "and", "file", "see", "steps", "three", "for"}


def test_markdown_code_and_links_are_not_read_out():
    text = ("## Plan\nI've added an **art step**.\n- Step 1: pixel tiles\n```py\nprint(1)\n```\n"
            "See [the docs](https://example.com/x) or https://example.org, and `harness/ui/x.py`.")
    shown = [s for s, _ in speakable.prepare(text)]
    joined = " ".join(shown)
    assert "**" not in joined and "#" not in joined and "```" not in joined
    assert "print(1)" not in joined and "(the code is in the chat)" in joined
    assert "https://" not in joined and "the docs" in joined and "a link in the chat" in joined
    # A file's path stays in the captions; it is named, not read, when said.
    said = " ".join(s for _, s in speakable.prepare(text))
    assert "harness/ui/x.py" in joined and "harness/ui" not in said and "a file" in said


def test_numbers_are_words():
    s = speakable.say_numbers
    assert s("3 steps") == "three steps"
    assert s("$5.50") == "five dollars and fifty cents"
    assert s("20%") == "twenty percent"
    assert s("the 2nd and 21st") == "the second and twenty-first"
    assert s("12:05") == "twelve oh five"
    assert s("1,200 or 3.5") == "one thousand two hundred or three point five"
    assert s("16x16") == "sixteen by sixteen"


def test_every_word_is_one_the_lexicon_knows():
    k = speakable.known_form
    assert k("Godogen", KNOWN) == "go-do-gen"
    assert k("plan", KNOWN) == "plan"
    assert k("Here's", KNOWN) == "heres"
    assert k("API", KNOWN) == "a-p-i"
    assert k("Haskap's", KNOWN) == "has-caps"
    assert k("Raymond", KNOWN) == "ray-mon-d"
    assert k("xq", KNOWN) == "x-q"


def test_long_replies_are_said_in_short_sentences():
    text = "Yes. " + ", ".join(["one more clause here"] * 30) + ". Done now, thank you."
    got = speakable.sentences(speakable.plain(text))
    assert all(len(s) <= speakable.MAX_SENTENCE + 1 for s in got)
    assert got[0].startswith("Yes. one more")            # a short one goes with the next
    assert got[-1].endswith("thank you.")
