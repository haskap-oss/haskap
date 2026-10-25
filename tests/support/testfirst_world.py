# tests/support/testfirst_world.py
# Purpose: A scripted scenario for a new application built test-first on the stand-ins.
# Used by: tests/execution/test_test_first_journey.py.
# An empty repository, a task for a word counter that does not exist yet, and scripted models
# (tests/support/standin.py) for the Task Planner, the test engineer, the builder and the
# reviewers. SCENARIO is added to the UI's scripted CLI (install). Switch files beside the
# script choose how the test engineer works:
# * none: it defines the interface (`wordcount.core.tally` and `python -m wordcount`), records a
#   decision the task left open (how ties are ordered), and writes tests that run the code
#   through that interface; they fail until the builder writes it.
# * `shallow`: it writes tests that only look for files and lists the command as untestable
#   because no code exists yet, and answers the same when sent back.
# * `fixes`: shallow first; told what is wrong, it corrects itself.
# * `defective` and `overreach`: tests with a defect of their own, or an assertion the criterion
#   does not ask for, corrected when the correction turn names it.
# The builder implements the function the contract names, read from its own brief; given no
# contract, it guesses another name (`count_words`), as a builder left to guess would. The
# `bugged` and `collide` switches give it a wrong first order and colliding test names.

from __future__ import annotations

from pathlib import Path

TASK = "Build a wordcount package: a word counter for text files"

SCENARIO = r'''
# ---------------------------------------------------------------- test-first new application
import re as _tf_re
import shlex as _tf_shlex
from pathlib import Path as _TfPath

_tf_base = llm_mod.litellm_acompletion
_TF_DIR = _TfPath(__file__).resolve().parent


def _tf_write(path, text):
    return ("mkdir -p " + _tf_shlex.quote(path.rsplit("/", 1)[0] if "/" in path else ".")
            + " && printf %b " + _tf_shlex.quote(text.replace("\\", "\\\\").replace("\n", "\\n"))
            + " > " + path)


def _tf_acted(kw):
    return any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
               for m in kw.get("messages") or [])


def _tf_finish(**fields):
    return scripted_model.tool_call("finish", {"message": "done", **fields})


_TF_TICKET = {
    "id": "T-1",
    "problem": "Build a new Python package `wordcount`: a word counter for text files, as a "
               "function and as a command. The repository is empty.",
    "expected_files": [],
    "new_files": ["wordcount/__init__.py", "wordcount/core.py", "wordcount/__main__.py"],
    "new_symbols": ["wordcount"],
    "definition_of_done": "1. Counting the words of 'A b a' gives a: 2 and b: 1, ignoring case. "
                          "2. Running the package on a file prints one line per word as "
                          "`word count`, the most frequent first. 3. An empty text has no words.",
    "acceptance_criteria": [
        "Counting the words of 'A b a' gives a: 2 and b: 1, ignoring case",
        "Running the package on a file prints one line per word as `word count`, the most "
        "frequent first",
        "An empty text has no words"],
}

_TF_GOOD = """\"\"\"Acceptance tests for T-1, written before the code exists.\"\"\"
import subprocess
import sys


def test_counts_words_ignoring_case():
    # covers: AC1
    from wordcount.core import tally
    assert tally("A b a") == {"a": 2, "b": 1}


def test_the_command_prints_the_most_frequent_first(tmp_path):
    # covers: AC2
    f = tmp_path / "words.txt"
    f.write_text("b a a c")
    out = subprocess.run([sys.executable, "-m", "wordcount", str(f)], capture_output=True,
                         text=True, check=True).stdout
    assert out.splitlines() == ["a 2", "b 1", "c 1"]


def test_an_empty_text_has_no_words():
    # covers: AC3
    from wordcount.core import tally
    assert tally("") == {}
"""

# The good tests with one defect of the test's own: the command's output is fetched with a
# relative URL, which urllib refuses before anything is asked of the candidate.
_TF_DEFECTIVE = _TF_GOOD.replace(
    """    f.write_text("b a a c")
    out = subprocess.run(""",
    """    f.write_text("b a a c")
    import urllib.request
    urllib.request.urlopen("/count?file=" + str(f))
    out = subprocess.run(""")

# As in a live run, the AC2 test also asserts HOW the command is written (with
# argparse), which AC2 does not ask. Every candidate fails it at that assertion.
_TF_OVERREACH = _TF_GOOD.replace(
    """    assert out.splitlines() == ["a 2", "b 1", "c 1"]
""",
    """    assert out.splitlines() == ["a 2", "b 1", "c 1"]
    from pathlib import Path
    assert "argparse" in Path("wordcount/__main__.py").read_text()
""")

_TF_SHALLOW = """\"\"\"Acceptance tests for T-1 (layout-agnostic).\"\"\"
import importlib.util
from pathlib import Path


def test_ac1_package_present():
    # covers: AC1
    assert importlib.util.find_spec("wordcount") is not None


def test_ac3_module_present():
    # covers: AC3
    assert Path("wordcount/core.py").is_file()
"""

_TF_CONTRACT = [
    {"surface": "python", "name": "wordcount.core.tally", "signature": "tally(text: str) -> dict[str, int]",
     "behaviour": "how often each word occurs, words lower-cased", "criteria": ["AC1", "AC3"]},
    {"surface": "cli", "name": "python -m wordcount FILE",
     "signature": "prints `word count` lines to standard output",
     "behaviour": "the most frequent first, ties in alphabetical order", "criteria": ["AC2"]}]


def _tf_engineer(kw, text):
    shallow = (_TF_DIR / "shallow").exists() or (
        (_TF_DIR / "fixes").exists() and "THESE PROBLEMS REMAIN" not in text)
    defective = ((_TF_DIR / "defective").exists()
                 and "SOME OF YOUR ACCEPTANCE TESTS FAIL IN THEIR OWN CODE" not in text)
    overreach = (_TF_DIR / "overreach").exists()
    reviewing = "FAILED AT THE SAME ASSERTION" in text
    if not _tf_acted(kw):
        body = _TF_SHALLOW if shallow else _TF_DEFECTIVE if defective else _TF_GOOD
        if overreach:
            # Told it failed at the same assertion round after round: it corrects the
            # assertion the criterion does not ask for.
            body = _TF_OVERREACH if not reviewing else _TF_GOOD
        return scripted_model.tool_call("terminal", {"command": _tf_write(
            "tests/test_acceptance_wordcount.py", body) + " && (python -m pytest -q -p no:cacheprovider "
            "tests/test_acceptance_wordcount.py || true)"})
    if shallow:
        return _tf_finish(tests=[
            {"test_id": "tests/test_acceptance_wordcount.py::test_ac1_package_present",
             "file": "tests/test_acceptance_wordcount.py", "covers": "AC1",
             "expectation": "a wordcount package exists"},
            {"test_id": "tests/test_acceptance_wordcount.py::test_ac3_module_present",
             "file": "tests/test_acceptance_wordcount.py", "covers": "AC3",
             "expectation": "the counting module exists"}],
            untestable=[{"item": "AC2", "reason": "The repository has no application code yet, so "
                                                  "there is no command to run.",
                         "cause": "external_dependency", "verification": "a reviewer"}])
    return _tf_finish(
        tests=[{"test_id": "tests/test_acceptance_wordcount.py::" + n,
                "file": "tests/test_acceptance_wordcount.py", "covers": c, "expectation": e,
                "behaviour": b} for n, c, e, b in (
            ("test_counts_words_ignoring_case", "AC1", "counts ignoring case",
             "tally('A b a') returns {'a': 2, 'b': 1}"),
            ("test_the_command_prints_the_most_frequent_first", "AC2", "most frequent first",
             "python -m wordcount on 'b a a c' prints a 2, b 1, c 1"),
            ("test_an_empty_text_has_no_words", "AC3", "empty", "tally('') returns {}"))],
        contract=_TF_CONTRACT,
        decisions=[{"criterion": "AC2", "question": "How are words with the same count ordered?",
                    "decision": "alphabetically, so the output is the same on every run"}])


def _tf_builder(kw, text):
    named = _tf_re.search(r"\[python\] wordcount\.core\.([A-Za-z_]+)", text)
    fn = named.group(1) if named else "count_words"       # a builder left to guess
    if not _tf_acted(kw):
        core = ("def " + fn + "(text):\n"
                "    out = {}\n"
                "    for word in text.lower().split():\n"
                "        out[word] = out.get(word, 0) + 1\n"
                "    return out\n")
        guard = ("if len(sys.argv) != 2:\n    sys.exit('usage: python -m wordcount FILE')\n"
                 if "REVISION INSTRUCTIONS" in text else "")
        # ``bugged``: its first change prints the least frequent first; sent back with
        # the failing acceptance test, it fixes the order.
        order = ("(kv[1], kv[0])" if (_TF_DIR / "bugged").exists()
                 and "FINDINGS FROM THE LAST ROUND" not in text else "(-kv[1], kv[0])")
        main = ("import sys\n\nfrom wordcount.core import " + fn + "\n\n" + guard
                + "counts = " + fn + "(open(sys.argv[1]).read())\n"
                "for word, n in sorted(counts.items(), key=lambda kv: " + order + "):\n"
                "    print(word, n)\n")
        # And a test of its own, as a builder writes (it names no criterion).
        own = ("from wordcount.core import " + fn + "\n\n\n"
               "def test_runs_of_spaces_separate_words():\n"
               "    assert " + fn + "(\"x  y\") == {\"x\": 1, \"y\": 1}\n")
        # ``collide``: its own tests go in the file the test engineer's acceptance tests
        # are in (as a live run's builder did), one of them under the same test name.
        own_path = "tests/test_core.py"
        if (_TF_DIR / "collide").exists():
            own_path = "tests/test_acceptance_wordcount.py"
            own += ("\n\ndef test_counts_words_ignoring_case():\n    # covers: AC1\n"
                    "    assert " + fn + "(\"B b\") == {\"b\": 2}\n")
        return scripted_model.tool_call("terminal", {"command": _tf_write("wordcount/__init__.py", "")
                                                     + " && " + _tf_write("wordcount/core.py", core)
                                                     + " && " + _tf_write("wordcount/__main__.py", main)
                                                     + " && " + _tf_write(own_path, own)})
    return _tf_finish(implemented=True, what_changed="Added the wordcount package: " + fn
                      + " and the command.", test_added="tests/test_core.py")


async def _testfirst(**kw):
    props, text = finish_props(kw), text_of(kw)
    if "wordcount" not in text:
        return await _tf_base(**kw)
    if "ready" in props and "reply" in props:
        return _tf_finish(ready=True, reply="**The task is ready.** A new `wordcount` package.",
                          ticket=_TF_TICKET)
    if "tests" in props and "untestable" in props:
        return _tf_engineer(kw, text)
    if "implemented" in props:
        return _tf_builder(kw, text)
    if "verdict" in props:
        if not _tf_acted(kw):
            return scripted_model.tool_call("terminal", {"command": "cat wordcount/core.py"})
        if (_TF_DIR / "defective").exists() and "usage: python -m wordcount FILE" not in text:
            # A finding of its own (the command's arguments are not checked): a second round.
            return _tf_finish(verdict="block", reasoning="`wordcount/__main__.py` reads sys.argv[1] "
                              "without checking it is there: with no argument it fails with an "
                              "IndexError instead of a usage message.",
                              findings=["no usage message when the file argument is missing"],
                              checked=["wordcount/__main__.py"],
                              evidence_claim="python -m wordcount with no argument raises IndexError",
                              evidence_command="python -m wordcount",
                              evidence_observed="IndexError: list index out of range")
        return _tf_finish(verdict="pass", reasoning="`wordcount/core.py` counts lower-cased words "
                                                    "and `wordcount/__main__.py` prints them, most "
                                                    "frequent first; no input is trusted beyond a file.",
                          checked=["wordcount/core.py", "wordcount/__main__.py"])
    if "action" in props:
        if (_TF_DIR / "defective").exists() and _tf_re.search(r"This is round 1\b", text):
            # It reads the acceptance test failure as suspected in the test, and sends the
            # work round again rather than selecting a change measured against it.
            return _tf_finish(action="revise", rationale="An acceptance test is suspected to be "
                              "defective; measure the change again once it is corrected.",
                              revision_instructions="Print a usage message when the file argument "
                                                    "is missing.")
        branch = _tf_re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)[0]
        return _tf_finish(action="select", selected_branches=[branch],
                          rationale="It implements the counter and passes its checks.")
    return await _tf_base(**kw)

llm_mod.litellm_acompletion = _testfirst
'''


# Adds SCENARIO to a UI's scripted CLI (start_ui's `script`) where standin.write_script puts a
# scenario: before the key report and the egress proxy, which send its replies on as a provider's.
# Errors: AssertionError when the script does not hold standin.KEY_REPORT exactly once.
# Side effects: rewrites the script file.
def install(script: Path) -> None:
    from tests.support.standin import KEY_REPORT

    text = script.read_text()
    assert text.count(KEY_REPORT) == 1, "the scripted CLI is not as standin.write_script makes it"
    script.write_text(text.replace(KEY_REPORT, SCENARIO + KEY_REPORT))
