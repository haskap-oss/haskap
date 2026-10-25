# tests/github/test_new_files.py
# Purpose: Checks tasks that create files and names, and repositories with no commits: the
#   ticket gate and the efficacy check judge each by its declared intent, and nothing is
#   refused only because it does not exist yet.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.decide import efficacy, ticket_doc, ticket_gate
from harness.models import Ticket

DONE = "1. `SnakeGame` moves one cell per `step()`. 2. The suite passes, with the new tests."


# Returns: the stripped stdout of git -C repo with args.
# Errors: Raises subprocess.CalledProcessError when git fails.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


# Per test: a committed repository with one module (durations.py) and a tests directory.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "tests").mkdir(parents=True)
    (r / "durations.py").write_text("def parse_duration(text):\n    return 0\n")
    (r / "tests" / "test_durations.py").write_text("def test_x():\n    pass\n")
    _git(r.parent, "init", "-q", "-b", "main", str(r))
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    return r


# Returns: ticket_gate.validate's verdict for ticket on repo with a 20-file limit and a
#   denylist.
def _check(ticket, repo):
    return ticket_gate.validate(ticket=ticket, repo=repo, max_files=20,
                                denylist=(".github/**", "**/*.pem"))


# Returns: a ticket that declares new files snake.py and tests/test_snake.py and the new
#   symbol SnakeGame, with kw overriding fields.
def _new(**kw) -> Ticket:
    return Ticket(**{"id": "T-1", "problem": "Add a snake game with `SnakeGame`.",
                     "definition_of_done": DONE, "new_files": ("snake.py", "tests/test_snake.py"),
                     "new_symbols": ("SnakeGame",), **kw})


# Checks that a ticket declaring new files and a new symbol is valid and reports what it
#   creates and introduces.
def test_a_declared_creation_passes_and_says_what_it_creates(repo):
    v = _check(_new(), repo)
    assert v.valid, v.report()
    assert v.creates == ("snake.py", "tests/test_snake.py") and "SnakeGame" in v.introduces


# Checks that builtins, standard library modules and key names mentioned in the definition
#   of done (print, input, curses, q) are not required to exist in the repository.
def test_standard_library_builtins_and_keys_are_not_the_repository_s_to_define(repo):
    t = _new(definition_of_done=DONE + " 3. No `print`, `input` or `curses` usage in "
             "`SnakeGame`; the UI uses `curses.wrapper`, quits with `q`, and food comes "
             "from `random.Random`.")
    assert _check(t, repo).valid, _check(t, repo).report()


# Checks that a file to modify that does not exist is refused and the problem names the
#   existing file it probably meant.
def test_a_missing_file_to_modify_is_refused_with_what_it_probably_meant(repo):
    v = _check(Ticket(id="T-1", problem="p", definition_of_done=DONE,
                      expected_files=("tests/durations.py",)), repo)
    [missing] = [p for p in v.problems if p.check == "files_exist"]
    assert not v.valid and "durations.py" in missing.detail.replace("tests/durations.py", ""), (
        "what it meant")


# Checks that a missing file listed as existing (format 2) is refused, not taken for a
#   creation.
def test_a_file_named_as_existing_that_does_not_exist_is_not_taken_for_a_new_one(repo):
    v = _check(Ticket(id="T-1", problem="p", definition_of_done=DONE,
                      expected_files=("snake.py",)), repo)
    [missing] = [p for p in v.problems if p.check == "files_exist"]
    assert not v.valid and missing.detail.startswith("snake.py") and "snake.py" not in v.creates


# Checks that new files outside the repository, absolute, inside .git, directories, existing
#   files or denylisted paths are refused with the reason.
@pytest.mark.parametrize(("path", "why"), [
    ("../escape.py", "leaves the repository"), ("/etc/passwd", "absolute path"),
    (".git/hooks/pre-commit", "inside .git"), ("~/x.py", "absolute path"),
    ("snake/", "a directory"), ("durations.py", "already exists"),
    (".github/workflows/ci.yml", "may not modify"),
])
def test_unsafe_or_colliding_creations_are_refused(repo, path, why):
    v = _check(_new(new_files=(path,)), repo)
    assert not v.valid and why in v.report(), v.report()


# Checks that a modification ticket naming a symbol the repository lacks is refused for that
#   name only.
def test_a_name_referenced_as_existing_in_a_modification_must_exist(repo):
    v = _check(Ticket(id="T-1", problem="Fix `parse_duration` and `no_such_helper`.",
                      definition_of_done=DONE.replace("`SnakeGame`", "the parser").replace("`step()`", "call"),
                      expected_files=("durations.py",)), repo)
    assert not v.valid and "no_such_helper" in v.report() and "parse_duration" not in v.report()


# Checks that a ticket listing files the repository lacks as existing files is refused for
#   them, never read as creating them.
def test_missing_existing_files_are_refused_never_inferred_as_creations(repo):
    v = _check(Ticket(id="T-1", problem="Add `SnakeGame`.", definition_of_done=DONE,
                      expected_files=("snake.py", "tests/test_snake.py")), repo)
    assert not v.valid and "snake.py does not exist" in v.report(), v.report()
    assert v.creates == ()


# Checks that a rendered ticket round-trips new files, new symbols and external names, and
#   that a file of another format (v1, or the earlier product name's marker) is refused, not
#   read.
def test_the_ticket_file_carries_new_files_and_other_formats_are_refused():
    t = _new(expected_files=("durations.py",), external_names=("pygame.init",))
    text = ticket_doc.render(t)
    parsed, _ = ticket_doc.parse(text)
    assert (parsed.new_files, parsed.new_symbols, parsed.external_names) == (
        t.new_files, t.new_symbols, t.external_names)
    from harness.runtime.legacy_names import LEGACY

    for marker in ("haskap-ticket v1", f"{LEGACY}-ticket v2"):
        with pytest.raises(ticket_doc.TicketDocError):
            ticket_doc.parse(text.replace("haskap-ticket v2", marker))


# Writes files (relative path to text) into repo.
def _candidate(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)


# Checks that a candidate adding a new module and its test has efficacy outcome new_code
#   (the test fails to import at base), and that the candidate's files are left in place.
def test_new_code_is_not_reported_as_a_reproduced_defect(repo):
    base = _git(repo, "rev-parse", "HEAD")
    _candidate(repo, {"snake.py": "def step():\n    return 1\n",
                      "tests/test_snake.py": "from snake import step\n\ndef test_step():\n    assert step() == 1\n"})
    r = efficacy.check(worktree=repo, base_ref=base, files=("snake.py", "tests/test_snake.py"),
                       test_command="python -m pytest -q")
    assert r.outcome == "new_code" and "new" in r.reason
    assert (repo / "snake.py").exists(), "the candidate's files are left as they were"


# Checks that a candidate modifying an existing file and adding new ones is verified by
#   reverting only the modified file.
def test_a_change_to_existing_code_with_new_files_still_measures_the_change(repo):
    base = _git(repo, "rev-parse", "HEAD")
    _candidate(repo, {"durations.py": "from units import SECONDS\n\ndef parse_duration(text):\n    return SECONDS\n",
                      "units.py": "SECONDS = 5\n",
                      "tests/test_units.py": "from durations import parse_duration\n\n"
                                             "def test_parse():\n    assert parse_duration('5s') == 5\n"})
    r = efficacy.check(worktree=repo, base_ref=base,
                       files=("durations.py", "units.py", "tests/test_units.py"),
                       test_command="python -m pytest -q")
    assert r.outcome == "verified", r.reason
    assert r.reverted_files == ("durations.py",)


# Checks that an empty repository is cloned with HEAD on an unborn main branch and no
#   invented commit, and that updating the still-empty clone changes nothing.
def test_an_empty_github_repository_is_cloned_with_its_branch_unborn(tmp_path):
    from harness.github.clones import ensure_clone

    gh = tmp_path / "gh"
    bare = gh / "acme" / "empty.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    clone = ensure_clone("acme/empty", "main", token=None, root=tmp_path / "clones",
                         git_base=f"file://{gh}")
    assert _git(clone, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert subprocess.run(["git", "-C", str(clone), "rev-parse", "--verify", "HEAD"],
                          capture_output=True, check=False).returncode != 0, "no commit was invented in the clone"
    assert ensure_clone("acme/empty", "main", token=None, root=tmp_path / "clones",
                        git_base=f"file://{gh}") == clone, "updating a still-empty clone is a no-op"


# Checks that a diff touching no new source is measured by the regression check (here
#   unverified), whatever the ticket declares.
def test_a_diff_that_only_modifies_existing_code_keeps_the_regression_check(repo):
    base = _git(repo, "rev-parse", "HEAD")
    _candidate(repo, {"durations.py": "def parse_duration(text):\n    return 0\n\n# touched\n",
                      "tests/test_extra.py": "def test_always():\n    assert True\n"})
    r = efficacy.check(worktree=repo, base_ref=base,
                       files=("durations.py", "tests/test_extra.py"),
                       test_command="python -m pytest -q")
    assert r.outcome == "unverified", r.reason


# Returns: a BuildResult whose efficacy outcome is new_code, with suite overriding its test
#   results.
def _new_code_build(**suite):
    from harness.models import BuildResult, Diff, SuiteResults
    return BuildResult(
        base_ref="0" * 40, builder_id="b", approach_id="A", branch="br", model="m",
        family="f", diff=Diff(patch="p", files=("snake.py",), lines_changed=1),
        test_results=SuiteResults(**{"passed": True, "command": "t", "summary": "s", **suite}),
        worktree_path="/tmp/x", efficacy_outcome="new_code", efficacy_detail="new")


# Checks that new code is not verified by a failing suite, an empty collection or a runner
#   error, and is verified by a suite that ran and passed.
@pytest.mark.parametrize(("suite", "why"), [
    ({"passed": False}, "did not pass"),
    ({"passed": False, "collected_nothing": True}, "collected no tests"),
    ({"passed": True, "collected_nothing": True}, "collected no tests"),
    ({"passed": False, "runner_error": "No module named pytest"}, "did not run"),
])
def test_new_code_is_verified_only_by_tests_that_ran_and_passed(suite, why):
    from harness.config import load_config
    from harness.pipeline import automated_checks, efficacy_check_result
    gate = load_config(Path(__file__).resolve().parents[2] / "config/pipeline.yaml").gate
    ok, reason = efficacy_check_result(_new_code_build(**suite), gate)
    assert not ok and why in reason
    assert not automated_checks(_new_code_build(**suite), gate)["efficacy"]
    good, _ = efficacy_check_result(_new_code_build(), gate)
    assert good
