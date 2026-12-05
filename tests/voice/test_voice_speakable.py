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


# A sentence in Chinese is kept as written (the engine's Chinese lexicon reads it, its rule FSTs
# say its numbers), ends at a Chinese full stop, and is never joined to an English one; a sentence
# in another script is kept too, not dropped for having no Latin letters.
def test_chinese_and_other_scripts_are_kept_and_kept_apart():
    from harness.voice import speakable

    got = speakable.prepare("你好，我是Haskap。今天有3个任务完成了！ The tests passed, all of them. "
                            "第二句话？", {"the", "tests", "passed", "all", "of", "them", "has", "cap"})
    assert got == [("你好，我是Haskap。 今天有3个任务完成了！", "你好，我是has-cap。 今天有3个任务完成了！"),
                   ("The tests passed, all of them.", "The tests passed, all of them."),
                   ("第二句话？", "第二句话？")]
    assert [speakable.language_of(s) for s, _ in got] == ["zh", "en", "zh"]
    assert speakable.prepare("Привет, мир.") == [("Привет, мир.", "Привет, мир.")]
    assert speakable.prepare("Ready in 42 seconds.")[0][1] == "Ready in forty-two seconds."


# The engine is given English's lexicon then Chinese's, and the Chinese rule FSTs; a Mandarin voice
# says Chinese sentences.
def test_the_speaker_loads_chinese_beside_english(monkeypatch, tmp_path):
    from harness.voice import speech

    decl = speech.declared()
    assert {v.lang for v in speech.voices()} == {"en", "zh", "es", "fr", "hi", "it", "pt", "ja"}
    assert speech._voices_by_lang() == {"zh": 47, "es": 28, "fr": 30, "hi": 34, "it": 35,
                                        "pt": 42, "ja": 38}
    home = tmp_path / "home"
    parts = speech._more_parts(home, decl)
    assert [p.name for p in parts["lexicons"]] == ["lexicon-zh.txt"]
    assert [p.name for p in parts["rule_fsts"]] == ["phone-zh.fst", "date-zh.fst", "number-zh.fst"]
    seen = {}

    class FakeWorker:
        def __init__(self, name, **kw):
            seen.update(kw)

        def start(self):
            pass

    monkeypatch.setattr("harness.voice.worker.Worker", FakeWorker)
    inst = speech._installed_at(home, decl)
    speech.Speaker(type("Rt", (), {"engine": tmp_path})(), inst)
    tts = seen["tts"]
    assert tts["lexicon"].split(",") == [str(inst.lexicon), *map(str, inst.lexicons)]
    assert tts["rule_fsts"].split(",") == [str(p) for p in inst.rule_fsts]
    assert tts["voices_by_lang"] == speech._voices_by_lang()
    # (eSpeak NG is not installed here, so no language is said from its phonemes.)
    assert tts["espeak"] == {} and inst.phonemizer is None
    assert set(inst.files()) >= {*inst.lexicons, *inst.rule_fsts}
