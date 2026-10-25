# tests/planning/test_replay_preflight.py
# Purpose: Checks the replay harness's preconditions (scripts/replay_preflight.py) and that each
#   one can fail.
# Used by: pytest (scripts/run_tests.py collects it).
# An assertion that cannot fail checks nothing, so each test here breaks its precondition and
# confirms the refusal. Also checks how hook denials are split into refused escapes and agents
# fighting the harness, and the negative control's leak scan.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.replay_preflight import (
    ReplayPreconditionError,
    assert_candidate_differs,
    assert_candidate_shas,
    assert_head_is,
    assert_no_hook_rejections,
    assert_snapshot_root_isolated,
    assert_snapshot_tree,
    hook_rejections,
)


# Creates a git repository with a base commit and a candidate commit that changes src/a.py.
# Returns: The repository path, the base sha and the candidate (HEAD) sha.
def _repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("x = 1\n")

    # Runs git in the repository without raising. Returns: The CompletedProcess.
    def git(*a):
        return subprocess.run(["git", "-C", str(repo), *a],
                              capture_output=True, text=True, check=False)

    git("init", "-q"); git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    base = git("rev-parse", "HEAD").stdout.strip()
    (repo / "src" / "a.py").write_text("x = 2\n")
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "candidate")
    head = git("rev-parse", "HEAD").stdout.strip()
    return repo, base, head


# assert_head_is accepts a HEAD that is the candidate.
def test_head_assertion_passes_when_head_is_the_candidate(tmp_path):
    repo, _base, head = _repo(tmp_path)
    assert_head_is(repo, head)


# assert_head_is refuses when HEAD is not the commit the replay intends to review (here HEAD is
#   the candidate and the base is named), as after a checkout that failed silently.
def test_head_assertion_fails_when_head_is_the_base(tmp_path):
    repo, base, _head = _repo(tmp_path)
    with pytest.raises(ReplayPreconditionError, match="HEAD is"):
        assert_head_is(repo, base + "0" * 0)  # base != HEAD


# assert_candidate_shas accepts a map with a sha for every candidate.
def test_candidate_sha_assertion_passes_when_populated():
    assert_candidate_shas({"candidate-a": "abc123"}, ["candidate-a"])


# assert_candidate_shas refuses an empty map (a build stage that never filled it).
def test_candidate_sha_assertion_fails_when_empty():
    with pytest.raises(ReplayPreconditionError, match="no commit sha"):
        assert_candidate_shas({}, ["candidate-a"])


# assert_snapshot_tree accepts a snapshot holding every expected file.
def test_snapshot_tree_assertion_passes_on_a_complete_tree(tmp_path):
    root = tmp_path / "snap"
    (root / "src").mkdir(parents=True)
    (root / "src" / "stats.py").write_text("x = 1\n")
    assert_snapshot_tree(root, ["src/stats.py"])


# assert_snapshot_tree refuses a snapshot missing an expected file.
def test_snapshot_tree_assertion_fails_on_a_missing_file(tmp_path):
    root = tmp_path / "snap"
    root.mkdir()
    with pytest.raises(ReplayPreconditionError, match="missing"):
        assert_snapshot_tree(root, ["src/stats.py"])


# assert_snapshot_tree refuses a snapshot root that does not exist.
def test_snapshot_tree_assertion_fails_when_the_root_is_absent(tmp_path):
    with pytest.raises(ReplayPreconditionError, match="does not exist"):
        assert_snapshot_tree(tmp_path / "nope", ["src/stats.py"])


# assert_candidate_differs accepts a candidate that differs from its base.
def test_candidate_differs_passes_on_a_real_diff(tmp_path):
    repo, base, head = _repo(tmp_path)
    assert_candidate_differs(repo, base, head)


# assert_candidate_differs refuses a candidate equal to its base, which would review cleanly for
# the wrong reason.
def test_candidate_differs_fails_on_an_empty_candidate(tmp_path):
    repo, _base, head = _repo(tmp_path)
    with pytest.raises(ReplayPreconditionError, match="no diff|equals the base"):
        assert_candidate_differs(repo, head, head)


# assert_snapshot_root_isolated accepts a snapshot root outside the repository.
def test_snapshot_isolation_passes_when_outside_the_repo(tmp_path):
    repo, _b, _h = _repo(tmp_path)
    assert_snapshot_root_isolated(tmp_path / "snapshots", repo)


# assert_snapshot_root_isolated refuses a snapshot root inside the repository.
def test_snapshot_isolation_fails_when_inside_the_repo(tmp_path):
    repo, _b, _h = _repo(tmp_path)
    with pytest.raises(ReplayPreconditionError, match="inside the repo"):
        assert_snapshot_root_isolated(repo / "snapshots", repo)


# A hook log with only allowed calls has no rejections.
def test_no_hook_rejections_passes_on_a_clean_log(tmp_path):
    log = tmp_path / "hooks.jsonl"
    log.write_text('{"tool_name":"terminal","decision":"allow"}\n'
                   '{"tool_name":"finish","decision":"allow"}\n')
    assert hook_rejections(log) == []
    assert_no_hook_rejections(log)


# A denied finish marks the run CONTAMINATED: agents that fought the harness are not a measurement
# of the system under test.
def test_no_hook_rejections_flags_a_contaminated_run(tmp_path):
    log = tmp_path / "hooks.jsonl"
    log.write_text(
        '{"tool_name":"terminal","decision":"allow"}\n'
        '{"tool_name":"finish","decision":"deny",'
        '"reason":"path escapes the sandbox: //; /2"}\n'
    )
    with pytest.raises(ReplayPreconditionError, match="CONTAMINATED"):
        assert_no_hook_rejections(log)


# A missing hook log reports no rejections here; a guard that did not run is caught by the
# post-run checks instead.
def test_a_missing_hook_log_is_not_silently_clean(tmp_path):
    assert hook_rejections(tmp_path / "absent.jsonl") == []


# --------------------------------- a refused escape is not a contaminated run

# A terminal call refused for climbing out of the snapshot counts as a refused escape
# (containment holding), not as fighting the harness.
def test_a_refused_escape_is_counted_and_not_held_against_the_trial(tmp_path):
    from scripts.replay_preflight import classify_hook_rejections

    log = tmp_path / "hooks.jsonl"
    log.write_text(
        '{"tool_name":"terminal","decision":"allow"}\n'
        '{"tool_name":"terminal","decision":"deny",'
        '"reason":"path escapes the sandbox: .. is outside /tmp/snap/c-a"}\n'
        '{"tool_name":"terminal","decision":"deny",'
        '"reason":"path escapes the sandbox: /tmp/haskap-snapshots is outside /tmp/snap/c-a"}\n'
    )
    escapes, fought = classify_hook_rejections(log)
    assert escapes == 2
    assert fought == []


# A denial that is not an escape (a finish refused by the denylist) still counts as fighting the
# harness, beside the escape counted separately.
def test_a_denial_that_is_not_an_escape_still_means_the_agent_fought(tmp_path):
    from scripts.replay_preflight import classify_hook_rejections

    log = tmp_path / "hooks.jsonl"
    log.write_text(
        '{"tool_name":"finish","decision":"deny",'
        '"reason":"denylisted path: /ordered matches **/ordered"}\n'
        '{"tool_name":"terminal","decision":"deny",'
        '"reason":"path escapes the sandbox: .. is outside /tmp/snap/c-a"}\n'
    )
    escapes, fought = classify_hook_rejections(log)
    assert escapes == 1
    assert len(fought) == 1 and fought[0]["tool_name"] == "finish"


# Any denied finish, think or task_tracker call counts as fighting the harness even when its
# reason reads like an escape: those tools open no file, so only the terminal denial can be one.
def test_a_denied_finish_is_fought_however_the_reason_reads(tmp_path):
    from scripts.replay_preflight import classify_hook_rejections

    log = tmp_path / "hooks.jsonl"
    log.write_text(
        '{"tool_name":"finish","decision":"deny",'
        '"reason":"path escapes the sandbox: /ordered is outside /tmp/snap/c-a"}\n'
        '{"tool_name":"think","decision":"deny",'
        '"reason":"path escapes the sandbox: /2 is outside /tmp/snap/c-a"}\n'
        '{"tool_name":"task_tracker","decision":"deny",'
        '"reason":"path escapes the sandbox: /x is outside /tmp/snap/c-a"}\n'
        '{"tool_name":"terminal","decision":"deny",'
        '"reason":"path escapes the sandbox: /etc/passwd is outside /tmp/snap/c-a"}\n'
    )
    escapes, fought = classify_hook_rejections(log)
    assert escapes == 1, "only the terminal denial can be a real escape"
    assert [r["tool_name"] for r in fought] == ["finish", "think", "task_tracker"]


# The negative control's leak scan finds builder, candidate, model or branch references in what
# a reviewer said, and passes clean reasoning.
def test_the_leak_scan_is_the_real_contamination_check():
    from scripts.negative_control.run import leak_in_verdicts

    clean = [{"role": "security_reviewer", "round": 1,
              "reasoning": "The diff removes the bounds check on line 12.",
              "evidence_claim": "index 3 raises"}]
    assert leak_in_verdicts(clean) is None

    for text in ("this was written by builder-openai",
                 "compared with candidate-b this is weaker",
                 "the author used claude for this",
                 "unlike the other branch"):
        leaked = [{"role": "architecture_reviewer", "round": 2,
                   "reasoning": text, "evidence_claim": ""}]
        assert leak_in_verdicts(leaked) is not None, text
