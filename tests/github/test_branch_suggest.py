# tests/github/test_branch_suggest.py
# Purpose: Checks the suggested feature branch (harness.github.branches.suggest and the Git plan):
#   concise, from the actual change (its source file, else the commit subject, else the task),
#   a valid ref, unique per run, moved past taken names, cut at a word, and never replacing a
#   branch an earlier approval named.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The plan runs through the real stages on the published-run world (tests/support/github_world.py:
# a bare repository and FakeGitHub stand in for GitHub).

from __future__ import annotations

import pytest

from harness.github import branches, stages
from tests.support.github_world import _authorize

RUN = "run-4150d63723b1"
TASK = ("The repository is empty. Add a small self-contained Python module with unittest tests "
        "at the repository root.")


# Checks the topic's sources in order: the change's one or two source files (tests, docs,
# configuration and packaging aside), else the approved or drafted commit subject without its
# Conventional Commits prefix, else the task; filler words left out; 6 characters of the run id.
@pytest.mark.parametrize(("files", "subject", "want"), [
    (["wordstats.py", "tests/test_wordstats.py", "tests/__init__.py", "README.md"], "",
     "haskap/wordstats-4150d6"),
    (["src/pager.py", "src/slugs.py", "pyproject.toml"], "", "haskap/pager-slugs-4150d6"),
    (["a.py", "b.py", "c.py"], "feat(cli): add a dry-run flag to the export command",
     "haskap/dry-run-flag-4150d6"),
    (["src/app.py"], "fix: total() adds one", "haskap/total-one-4150d6"),
    # Every word of the task is filler.
    ([], "", "haskap/change-4150d6"),
])
def test_the_suggestion_comes_from_the_change(files, subject, want):
    got = branches.suggest(TASK, RUN, files=files, subject=subject)
    assert got == want and not branches.problem(got)


# Checks the cut: at most three words and 24 characters, cut at a word, never mid-word; an
# unusable title gives "change"; the name is always a branch GitHub accepts.
def test_long_words_are_cut_at_a_word_and_the_name_is_valid():
    assert branches.suggest("Rename the export pipeline flag", RUN) == \
        "haskap/rename-export-pipeline-4150d6"
    # "internationalization-configuration" is longer than 24 characters: the second word goes.
    assert branches.suggest("Support internationalization of configuration loading", RUN) == \
        "haskap/internationalization-4150d6"
    assert branches.suggest("!!! ???", RUN) == "haskap/change-4150d6"
    for title in ("feat: ..lock", "x" * 300, "a/b c\\d", "HEAD", "-x", "refs/heads/x"):
        got = branches.suggest(title, RUN)
        assert got.startswith("haskap/") and got.endswith("-4150d6") and not branches.problem(got)


# Checks collisions: a taken name moves to -2, -3; one git refuses is skipped the same way; past
# 999 the whole run id names it.
def test_taken_names_are_never_suggested():
    first = branches.suggest(TASK, RUN, files=["wordstats.py"])
    assert branches.suggest(TASK, RUN, {first}, files=["wordstats.py"]) == first + "-2"
    assert branches.suggest(TASK, RUN, {first, first + "-2"}, files=["wordstats.py"]) == \
        first + "-3"
    taken = {first, *(f"{first}-{n}" for n in range(2, 1001))}
    assert branches.suggest(TASK, RUN, taken, files=["wordstats.py"]) == "haskap/4150d63723b1"


# Checks the plan: a new run is offered the short name from its change; once an approval named a
# branch (the person's own name), the plan offers that name again, never a new suggestion.
def test_the_plan_keeps_a_branch_an_approval_named(world):
    p = stages.plan(world["run_dir"], where=world["where"], client=world["client"],
                    git_base=world["git_base"])
    assert p["suggested_branch"] == "haskap/total-one-1"
    _authorize(world, operation="prepare_commit", head_branch="my/own-name")
    p = stages.plan(world["run_dir"], where=world["where"], client=world["client"],
                    git_base=world["git_base"])
    assert p["suggested_branch"] == "my/own-name"
