# tests/planning/test_unchanged_promises.py
# Purpose: Checks how the task check reads a promise that files stay unchanged when the same
#   sentence names the files the task changes, from the sentence up to the planner's turn.
# Used by: pytest (scripts/run_tests.py collects it).
# One sentence may name the files a task changes and the files it leaves as they are ("touches
# only X and Y, with Z unchanged"). The promise holds for the files its own phrase governs
# (harness.decide.ticket_gate.protected_problems), so equivalent formulations pass. A file both
# changed (by the ticket's lists or in so many words) and promised unchanged is still refused as
# `unchanged_but_changed`. A promise about a part of a changed file ("the signature of `words`
# in X stays unchanged") is not one about the whole file: it passes, unless the proposal also
# changes that part; words that leave open how much of the file is meant are sent back as
# `unchanged_scope_unclear`. The last tests run the planner's turn: with the planner call
# stubbed in spec.advance, then through the real UI server, sandboxed turn and pinned Claude
# Code against the stand-in Anthropic. The repository and the wording are synthetic.

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SetupOut, SpecOut, TicketOut
from harness.config import load_config
from harness.decide import spec_session, ticket_doc, ticket_gate
from harness.models import Ticket

ROOT = Path(__file__).resolve().parents[2]
CHANGES = ("textstats/__init__.py", "tests/test_textstats.py")
PROTECTED = ("README.md", "pyproject.toml", "tests/conftest.py")
A, T, R, P = ("`textstats/__init__.py`", "`tests/test_textstats.py`", "`README.md`",
              "`pyproject.toml`")
# A planner's sentence that a check not reading clauses refuses (synthetic copy).
DK1 = (f"Check that the diff touches only {A} and {T}, with {R} and {P} unchanged and no new "
       "dependency added.")
PROBLEM = "Add unique_words(text) to the textstats package, built on words(), with one test."
# A promise about a part of a changed file, and a part both changed and kept (synthetic).
PART = f"The signature of `words` in {A} stays unchanged."
PART_BAD = "Rename `words` while requiring the function name to remain unchanged."
CRITERIA = ["unique_words('a b a') returns ['a', 'b'] in first-seen order",
            "The suite passes with the new test"]


# Writes a small textstats package, its test, a README, a pyproject and a conftest into `repo`
#   and commits them.
# Errors: subprocess.CalledProcessError from git.
def _write_repo(repo: Path) -> Path:
    files = {"textstats/__init__.py": ("def words(text):\n    return text.split()\n\n\n"
                                       "def count(text, sep=' '):\n"
                                       "    return len(text.split(sep))\n"),
             "tests/test_textstats.py": ("from textstats import words\n\n\ndef test_words():\n"
                                         "    assert words('a b') == ['a', 'b']\n"),
             "tests/conftest.py": "", "README.md": "# textstats\n",
             "pyproject.toml": "[project]\nname = 'textstats'\n", "setup.cfg": "[metadata]\n"}
    for name, body in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body)
    subprocess.run(["git", "-C", str(repo), "add", *files], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "commit", "-qm", "textstats"], check=True, capture_output=True)
    return repo


# Provides a git repository holding the textstats package (_write_repo).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "textstats"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return _write_repo(r)


# Builds the unique_words ticket with `done` as its definition of done, fields overridden by kw.
def _ticket(done: str, **kw) -> Ticket:
    base = {"id": "T-1", "problem": PROBLEM, "definition_of_done": done + " The suite passes.",
            "expected_files": CHANGES, "protected_files": PROTECTED}
    return Ticket(**{**base, **kw})


# Runs ticket_gate.validate on the ticket (at most 10 files).
# Returns: {check: detail} for each problem found (the last detail of a repeated check).
def _problems(ticket: Ticket, repo: Path, promises: str = "") -> dict[str, str]:
    v = ticket_gate.validate(ticket=ticket, repo=repo, max_files=10, promises=promises)
    return {p.check: p.detail for p in v.problems}


# Each names the files the task changes and the files it leaves unchanged in one sentence;
# a check that does not read clauses refuses every one as unchanged_but_changed.
ACCEPTED = {
    "touches-only-with-unchanged": DK1,
    "change-comma-stays": f"{A} and {T} change, {R} stays unchanged.",
    "leave-and-modify": f"Leave {R} untouched and modify {A}.",
    "parenthesis": f"Do not modify {R} (only {A} and {T} change).",
    "while-remain": f"{A} is updated while {R} and {P} remain as they are.",
    "other-than": f"Every file other than {A} and {T} stays unchanged.",
    "but-keep": f"Change {A} but keep {R} byte-for-byte unchanged.",
    "keeping-a-list": f"Modify {A} and {T}, keeping {R}, {P} unchanged.",
    "unchanged-first": f"{R} and {P} stay unchanged and only {A} and {T} change.",
    "comma-splice": f"Modify {A}, {R} stays unchanged.",
    "everything-but": f"Leave everything but {A} and {T} unchanged.",
    "after": f"Ensure {R} is unchanged after {A} is updated.",
    "which-aside": f"Add unique_words to {A} and a test to {T}; {R}, which documents the API, "
                   "must stay unchanged.",
    # Another Python file promised unchanged is not read as naming every changed .py file.
    "another-py-file": f"Keep `tests/conftest.py` unchanged and modify {A}.",
}


# Every formulation in ACCEPTED passes the task check, in the definition of done and in the
# recommended verification alike.
@pytest.mark.parametrize("sentence", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_a_sentence_naming_changed_and_unchanged_files_passes(repo, sentence):
    assert _problems(_ticket(sentence), repo) == {}
    assert _problems(_ticket("Each word is counted once."), repo, promises=sentence) == {}


# The same file required to change and to stay unchanged: (sentence, ticket fields, the file the
# reason names). Fields the case leaves out are the ticket's usual ones.
REFUSED = {
    "listed-and-promised": (f"Modify {R} and keep {R} unchanged.",
                            {"expected_files": (*CHANGES, "README.md"),
                             "protected_files": ("pyproject.toml",)}, "README.md"),
    "said-to-change-and-promised": (f"Modify {R} and keep {R} unchanged.", {}, "README.md"),
    "in-the-unchanged-list": (f"Keep {A} and {R} unchanged.", {}, "textstats/__init__.py"),
    "while-remain": (f"{T} is updated while {R} and {A} remain as they are.", {},
                     "textstats/__init__.py"),
    "parenthesis": (f"Do not modify {A} (only {T} changes).", {}, "textstats/__init__.py"),
    "touches-only-with-unchanged": ((f"Check that the diff touches only {A}, with {T} and {R} "
                                     "unchanged."), {}, "tests/test_textstats.py"),
    "across-sentences": (f"Update {R}. {R} stays byte-for-byte unchanged.", {}, "README.md"),
    "a-new-file": ("The new `textstats/extra.py` stays unchanged after the run.",
                   {"new_files": ("textstats/extra.py",)}, "textstats/extra.py"),
    "too": (f"Every file except {A} stays unchanged, and {T} too.", {},
            "tests/test_textstats.py"),
}


# Each contradiction in REFUSED is refused as unchanged_but_changed, naming the file.
@pytest.mark.parametrize("sentence,fields,named", REFUSED.values(), ids=REFUSED.keys())
def test_a_file_required_to_change_and_to_stay_unchanged_is_refused(repo, sentence, fields,
                                                                     named):
    found = _problems(_ticket(sentence, **fields), repo)
    assert "unchanged_but_changed" in found, found
    assert named in found["unchanged_but_changed"]
    assert "protected_files" in found["unchanged_but_changed"], "the reason names the fix"


# A file promised unchanged in a sentence that also names the changed files still has to be
# protected; the changed files get no such problem.
def test_an_unprotected_file_promised_unchanged_beside_the_changes_must_be_protected(repo):
    v = ticket_gate.validate(ticket=_ticket(f"Modify {A} and keep `setup.cfg` unchanged."),
                             repo=repo, max_files=10)
    assert [p.check for p in v.problems] == ["unchanged_not_protected"]
    assert v.problems[0].detail.startswith("the proposal promises setup.cfg stays unchanged")


# A changed file listed under protected files is still refused, whatever the prose says.
def test_a_changed_file_that_is_also_protected_is_still_refused(repo):
    found = _problems(_ticket(DK1, protected_files=(*PROTECTED, "tests/test_textstats.py")), repo)
    assert "protected_conflict" in found and "tests/test_textstats.py" in found["protected_conflict"]


# ------------------------------------------------------------------ parts of a file

# Each promises a part of a file the task changes stays unchanged, or keeps a part the task does
# not change: no promise about the whole changed file. The "req-" ones are the formulations the
# task check must accept.
PART_ACCEPTED = {
    "req-signature-of-f-in-file": f"The signature of `words` in {A} stays unchanged.",
    "req-implementation-keeping-its-signature": (f"Modify the implementation of `words` in {A}, "
                                                 "but keep its signature unchanged."),
    "req-without-changing-the-public-api": f"Refactor {A} without changing the public API.",
    "req-preserving-the-function-arguments": ("Update the parser while preserving the existing "
                                              "function arguments."),
    "req-another-file": f"Modify {A} but do not change {R}.",
    "req-keeping-its-return-type": ("Change the implementation while keeping its return type "
                                    "unchanged."),
    "possessive-public-api": f"{A}'s public API stays unchanged.",
    "exports": f"Keep the {A} exports unchanged.",
    "parameters": f"The parameters of `words` in {A} stay unchanged.",
    "return-type": (f"Change the body of `words` in {A}; the return type of `words` stays "
                    "unchanged."),
    "the-rest-of-the-file": f"Change `words` in {A} and keep the rest of {A} unchanged.",
    "except-for-a-part": f"{A} stays unchanged except for the body of `words`.",
    "a-definition": f"Keep `count` in {A} unchanged while `words` is fixed.",
    "multiple-functions": (f"Change the body of `count` in {A}; the signatures of `words` and "
                           "`count` stay unchanged."),
    "multiple-files": (f"The return type of `words` in {A} and the existing tests in {T} stay "
                       "unchanged."),
    "mixed-change-and-preservation": (f"Add a `sep` parameter to `count` in {A}, keep the "
                                      f"parameters of `words` unchanged and leave {R} untouched."),
    "added-beside-the-existing": f"Add a test to {T}; the existing tests in {T} stay unchanged.",
}


# Every formulation in PART_ACCEPTED passes the task check, in the definition of done and in the
# recommended verification alike.
@pytest.mark.parametrize("sentence", PART_ACCEPTED.values(), ids=PART_ACCEPTED.keys())
def test_a_part_of_a_changed_file_promised_unchanged_passes(repo, sentence):
    assert _problems(_ticket(sentence), repo) == {}
    assert _problems(_ticket("Each word is counted once."), repo, promises=sentence) == {}


# A file or a part required to change and to stay unchanged: (sentence, words the reason
# names). The "req-" ones are the contradictions the task check must refuse.
PART_REFUSED = {
    "req-entire-file": (f"Change {R} and keep the entire {R} file unchanged.", "README.md"),
    "req-rename-keeping-the-function-name": (PART_BAD, "the name of `words`"),
    "req-parameter-list": (("Change `words`'s parameter list while requiring that exact "
                            "parameter list to remain unchanged."), "the parameters of `words`"),
    "return-type": (("Change the return type of `words` and keep the return type of `words` "
                     "unchanged."), "the return type of `words`"),
    "signature-covers-a-parameter": ((f"Add a `sep` parameter to `words` and keep the "
                                      f"signature of `words` in {A} unchanged."),
                                     "the signature of `words`"),
    "a-definition": (f"Modify `words` in {A}; keep `words` unchanged.", "`words`"),
    "across-sentences": ("Rename `words` in the package. The name of `words` stays unchanged.",
                         "the name of `words`"),
    "a-whole-file-beside-a-part": (f"Keep {A}'s signature and {T} unchanged.",
                                   "tests/test_textstats.py"),
    "the-contents": (f"The contents of {A} stay unchanged.", "textstats/__init__.py"),
    "the-code": (f"{A}'s code stays unchanged.", "textstats/__init__.py"),
    "every-line": (f"Every line of {A} stays unchanged.", "textstats/__init__.py"),
}


# Each contradiction in PART_REFUSED is refused as unchanged_but_changed, with a reason that
# names the file or the part.
@pytest.mark.parametrize("sentence,named", PART_REFUSED.values(), ids=PART_REFUSED.keys())
def test_a_part_required_to_change_and_to_stay_unchanged_is_refused(repo, sentence, named):
    found = _problems(_ticket(sentence), repo)
    assert "unchanged_but_changed" in found, found
    assert named in found["unchanged_but_changed"], found


# A read-only task that protects whole folders and says so with a negation that opens a list
# ("No file under X/, Y/ or tests/ is modified"): the negation governs the verb after the list's
# commas, so nothing is read as changing the tests (seen in a real bug-audit proposal, Nov 2026).
READ_ONLY = {
    "no-file-under": "No file under textstats/, docs/ or tests/ is modified.",
    "nothing-under": "Nothing under textstats/, docs/ or tests/ is changed.",
}


@pytest.mark.parametrize("sentence", READ_ONLY.values(), ids=READ_ONLY.keys())
def test_a_negated_list_of_protected_folders_is_no_contradiction(repo, sentence):
    found = _problems(_ticket(sentence, expected_files=(), new_files=("AUDIT.md",),
                              protected_files=("textstats", "tests")), repo)
    assert "unchanged_but_changed" not in found, found


# "Not only X, but also Y is modified" still changes: refused beside a promise to keep the tests.
def test_not_only_still_reads_as_a_change(repo):
    found = _problems(_ticket("Not only textstats/, but also tests/ are modified, while the "
                              "tests stay unchanged."), repo)
    assert "unchanged_but_changed" in found, found


# Words that leave open whether the whole changed file or a part of it stays unchanged.
PART_UNCLEAR = {
    "a-hedge": f"{A} stays largely unchanged.",
    "where-possible": f"Keep {A} unchanged where possible.",
    "a-word-that-names-no-part": f"{A}'s layout stays unchanged.",
    "the-part-of-what": "Rename `words`. The function name stays unchanged.",
}


# Each case in PART_UNCLEAR is sent back as unchanged_scope_unclear for the planner to say
# which is meant, never refused as a contradiction.
@pytest.mark.parametrize("sentence", PART_UNCLEAR.values(), ids=PART_UNCLEAR.keys())
def test_an_unclear_scope_is_sent_back_to_be_said_not_refused_as_a_contradiction(repo, sentence):
    found = _problems(_ticket(sentence), repo)
    assert set(found) == {"unchanged_scope_unclear"}, found
    assert "which part" in found["unchanged_scope_unclear"] or "Name it" in found[
        "unchanged_scope_unclear"]


# A part promised unchanged of a file the task does not change still needs the file protected,
# and a protected file listed as changed is still refused: reading parts weakens no protection.
def test_a_part_promise_leaves_every_protection_as_it_was(repo):
    unprotected = _ticket("The heading of `setup.cfg` stays unchanged.")
    assert set(_problems(unprotected, repo)) == {"unchanged_not_protected"}
    shielded = _ticket(f"The signature of `words` in {A} stays unchanged.",
                       protected_files=(*PROTECTED, "textstats/__init__.py"))
    assert "protected_conflict" in _problems(shielded, repo)
    elsewhere = _ticket(f"The signature of `words` in {A} stays unchanged. {R} stays unchanged.")
    assert _problems(elsewhere, repo) == {}
    assert _problems(elsewhere.model_copy(update={"protected_files": ("pyproject.toml",)}),
                     repo).keys() == {"unchanged_not_protected"}


# Every reason the task check gives has plain words on the planner's page (CHECK_PLAIN in
# harness/ui/index.html), so a person never reads a check's own code.
def test_every_task_check_reason_has_plain_words_on_the_page():
    import re

    codes = set(re.findall(r'TicketProblem\(\s*"([a-z_]+)"',
                           (ROOT / "harness/decide/ticket_gate.py").read_text()))
    page = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    block = page[page.index("const CHECK_PLAIN = {"):]
    plain = set(re.findall(r"^\s*([a-z_]+):", block[:block.index("};")], re.MULTILINE))
    assert {"unchanged_but_changed", "unchanged_scope_unclear"} <= codes
    assert codes <= plain, sorted(codes - plain)


# ------------------------------------------------------------------ the planner's turn

# A spec session whose person asked for unique_words and spoke last.
def _session() -> spec_session.Session:
    s = spec_session.Session(session_id="spec-dk1", objective=PROBLEM)
    spec_session.append(s, "human", PROBLEM)
    return s


# The planner's ready proposal with `done` as definition of done and verification, and the
# ticket's files overridden by kw.
def _proposal(done: str, **kw) -> SpecOut:
    ticket = {"id": "T-1", "problem": PROBLEM, "expected_files": list(CHANGES),
              "protected_files": list(PROTECTED), "definition_of_done": done,
              "acceptance_criteria": CRITERIA, "new_symbols": ["unique_words"], **kw}
    return SpecOut(ready=True, reply="One builder adds unique_words and its test.",
                   ticket=TicketOut(**ticket),
                   setup=SetupOut(stack=["prepare", "implement", "independent-review"],
                                  verification=[done]))


# Runs one spec.advance turn whose planner call (stubbed) returns `out`.
# Returns: the session after the turn.
def _advance(monkeypatch, tmp_path, repo, out: SpecOut) -> spec_session.Session:
    cfg = load_config(ROOT / "config" / "pipeline.yaml").model_copy(update={"repo_path": repo})

    # Stands in for the planner call, returning the proposal.
    async def fake_ask(*a, **k):
        return out, None

    monkeypatch.setattr(spec_mod, "_ask", fake_ask)
    monkeypatch.setattr(spec_mod, "planner_chain", lambda session: [])
    return asyncio.run(spec_mod.advance(session=_session(), config=cfg,
                                        config_path=ROOT / "config/pipeline.yaml",
                                        tickets_root=tmp_path / "tickets"))


# In spec.advance a proposal whose definition of done and verification are the D-K1 sentence is
# accepted: the task is written with its changes and protected inputs, and no task check
# feedback reaches the planner.
def test_the_planner_s_proposal_with_the_dk1_sentence_is_written(monkeypatch, tmp_path, repo):
    after = _advance(monkeypatch, tmp_path, repo, _proposal(DK1))
    assert after.status == "ready" and after.ticket_path, [t.text for t in after.turns]
    assert not any(t.who == "system" for t in after.turns)
    written, _ = ticket_doc.parse(Path(after.ticket_path).read_text())
    assert written.expected_files == CHANGES and written.protected_files == PROTECTED


# In spec.advance a proposal that lists the test file as changed while its sentence promises it
# unchanged is sent back to the planner with unchanged_but_changed, and no task is written.
def test_the_planner_s_contradictory_proposal_is_sent_back(monkeypatch, tmp_path, repo):
    bad = f"Check that the diff touches only {A}, with {T} and {R} unchanged."
    after = _advance(monkeypatch, tmp_path, repo, _proposal(bad))
    assert after.status == "awaiting_human" and after.needs_agent and not after.ticket_path
    feedback = after.turns[-1]
    assert feedback.who == "system" and feedback.text.startswith(spec_session.VALIDATION_FEEDBACK)
    assert "unchanged_but_changed" in feedback.text and "tests/test_textstats.py" in feedback.text


# In spec.advance a proposal promising a part of a changed file stays unchanged is written as
# it is, with no task check feedback; one that renames a function while keeping its name is sent
# back with unchanged_but_changed naming the part; one that leaves open how much of a changed
# file stays unchanged is sent back with unchanged_scope_unclear, and no task is written.
def test_the_planner_s_part_promises_are_written_sent_back_or_asked_about(monkeypatch, tmp_path,
                                                                          repo):
    after = _advance(monkeypatch, tmp_path, repo, _proposal(PART))
    assert after.status == "ready" and after.ticket_path, [t.text for t in after.turns]
    assert not any(t.who == "system" for t in after.turns)
    written, _ = ticket_doc.parse(Path(after.ticket_path).read_text())
    assert written.expected_files == CHANGES and PART in written.definition_of_done
    for done, check, named in ((PART_BAD, "unchanged_but_changed", "the name of `words`"),
                               (PART_UNCLEAR["a-hedge"], "unchanged_scope_unclear", CHANGES[0])):
        after = _advance(monkeypatch, tmp_path, repo, _proposal(done))
        assert after.status == "awaiting_human" and after.needs_agent and not after.ticket_path
        feedback = after.turns[-1]
        assert feedback.who == "system" and feedback.text.startswith(
            spec_session.VALIDATION_FEEDBACK)
        assert check in feedback.text and named in feedback.text, feedback.text


# ------------------------------------------------------------------ the whole path

# The scripted Task Planner's answer: `first` until the task check has sent a proposal back,
# then the D-K1 proposal. Decided from what the request carries, never the test's own state.
def _planner(first: dict):
    from tests.support.claude_standin import answer_schema
    from tests.support.plan_standin import fill
    from tests.support.planner_world import human_part

    good = _proposal(DK1).model_dump()

    # Returns: the stand-in's structured answer to request `body` (`n` unused).
    def reply(body: dict, n: int):
        sent_back = "did not pass validation" in human_part(body)
        return {"structured": fill(good if sent_back else first, answer_schema(body))}

    return reply


# Provides plan_ui_for(route): starts the real UI on that plan's stand-in and stops every UI
# it started after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Marks for the tests that run the real UI, sandboxed turn and pinned Claude Code.
def _whole_path(test):
    from harness.runtime import confine, sandbox
    from tests.support.claude_standin import needs_claude_code

    can, why = sandbox.available()
    for mark in (pytest.mark.slow, pytest.mark.toolchain, needs_claude_code(),
                 pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
                 pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        test = mark(test)
    return test


# Runs one conversation on the Claude subscription stand-in whose planner first answers `first`.
# Returns: the conversation view after its turn, and the task check's feedback turns.
def _conversation(plan_ui_for, first: dict) -> tuple[dict, list[dict]]:
    from tests.support.planner_world import open_conversation, settle

    ui, plan = plan_ui_for("claude-code")
    _write_repo(ui["repo"])
    plan.world.reply = _planner(first)
    view = settle(ui, open_conversation(ui, PROBLEM))
    feedback = [t for t in view["turns"] if t["who"] == "system"
                and t["text"].startswith(spec_session.VALIDATION_FEEDBACK)]
    return view, feedback


# Through the real planner turn, the D-K1 proposal passes the task check the first time: the
# task is ready with no feedback turn.
@_whole_path
def test_through_the_real_planner_turn_the_dk1_proposal_is_accepted(plan_ui_for):
    view, feedback = _conversation(plan_ui_for, _proposal(DK1).model_dump())
    assert view["status"] == "ready", view.get("turn")
    assert feedback == []
    written, _ = ticket_doc.parse(Path(view["ticket_path"]).read_text())
    assert written.expected_files == CHANGES and written.protected_files == PROTECTED


# Through the real planner turn, a contradictory proposal is sent back once with
# unchanged_but_changed naming the file, and the planner's D-K1 correction is accepted.
@_whole_path
def test_through_the_real_planner_turn_a_contradiction_is_sent_back(plan_ui_for):
    bad = _proposal(f"Check that the diff touches only {A}, with {T} and {R} unchanged.")
    view, feedback = _conversation(plan_ui_for, bad.model_dump())
    assert view["status"] == "ready", view.get("turn")
    assert len(feedback) == 1 and "unchanged_but_changed" in feedback[0]["text"]
    assert "tests/test_textstats.py" in feedback[0]["text"]


# Through the real planner turn, a proposal promising the signature of a function in a changed
# file stays unchanged passes the task check the first time: ready, no feedback turn.
@_whole_path
def test_through_the_real_planner_turn_a_part_promise_is_accepted(plan_ui_for):
    view, feedback = _conversation(plan_ui_for, _proposal(PART).model_dump())
    assert view["status"] == "ready", view.get("turn")
    assert feedback == []
    written, _ = ticket_doc.parse(Path(view["ticket_path"]).read_text())
    assert written.expected_files == CHANGES and PART in written.definition_of_done


# Through the real planner turn, a proposal renaming a function while keeping its name is sent
# back once with unchanged_but_changed naming the part, and the planner's correction is accepted.
@_whole_path
def test_through_the_real_planner_turn_a_part_contradiction_is_sent_back(plan_ui_for):
    view, feedback = _conversation(plan_ui_for, _proposal(PART_BAD).model_dump())
    assert view["status"] == "ready", view.get("turn")
    assert len(feedback) == 1 and "unchanged_but_changed" in feedback[0]["text"]
    assert "the name of `words`" in feedback[0]["text"]
