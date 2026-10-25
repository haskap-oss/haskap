# tests/storage/test_snapshot.py
# Purpose: Checks the blind review snapshot (harness.review.snapshot): no git history, CI
#   config or identifying text reaches a reviewer's tree, the scrub is verified and fails
#   loudly, each reviewer gets its own snapshot, and candidate ids are opaque.
# Used by: pytest (scripts/run_tests.py collects it).
# Path-name redaction is scoped to the paths the candidate changed; file contents are always
#   checked in full.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.review import snapshot
from harness.review.snapshot import (
    ScrubVerificationFailed,
    assign_candidate_ids,
    create,
    verify_scrubbed,
)

TOKENS = ["builder-a", "DeepSeek-V3.1", "deepseek", "deepinfra", "Qwen"]


# Runs git -C cwd with args.
# Errors: Raises subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Per test: a committed repository whose author, commit message and CI config name the
#   builder, model and branch, with an export-subst .gitattributes.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    (r / "src").mkdir(parents=True)
    (r / ".github" / "workflows").mkdir(parents=True)
    (r / "src" / "app.py").write_text("def f():\n    return 1\n")
    (r / ".github" / "workflows" / "ci.yml").write_text(
        "on:\n  push:\n    branches: [harness/run-1/abc1234567]\n"
    )
    (r / ".gitattributes").write_text("*.py export-subst\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "builder-a")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "work by builder-a using DeepSeek-V3.1")
    return r


# Returns: the HEAD commit of repo.
def _sha(repo):
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


# Returns: a snapshot of repo's HEAD for candidate-a in the reviewer slot, with forbidden
#   tokens (TOKENS by default).
def _snap(repo, tmp_path, slot="sec", tokens=None):
    return create(
        repo=repo, sha=_sha(repo), candidate_id="candidate-a", reviewer_slot=slot,
        root=tmp_path / "snapshots", forbidden_tokens=tokens or TOKENS,
    )


# Checks that the snapshot has no .git or .gitattributes and no file names the branch.
def test_snapshot_contains_no_git_history(repo, tmp_path):
    snap = _snap(repo, tmp_path)
    assert not (snap.path / ".git").exists()
    assert not (snap.path / ".gitattributes").exists()
    # And nothing anywhere in the tree names the branch.
    for path in snap.path.rglob("*"):
        if path.is_file():
            assert "harness/run-1" not in path.read_text(errors="ignore")


# Checks that the .github directory (whose CI config names the branch) is not in the
#   snapshot.
def test_ci_config_carrying_a_branch_name_is_dropped(repo, tmp_path):
    snap = _snap(repo, tmp_path)
    assert not (snap.path / ".github").exists()


# Checks that the commit's author and message never reach the snapshot (git archive exports
#   a tree only).
def test_commit_message_and_author_never_reach_the_snapshot(repo, tmp_path):
    snap = _snap(repo, tmp_path)
    blob = "\n".join(
        p.read_text(errors="ignore") for p in snap.path.rglob("*") if p.is_file()
    )
    assert "builder-a" not in blob
    assert "DeepSeek" not in blob


# Checks that the source under review survives scrubbing.
def test_source_content_survives_scrubbing(repo, tmp_path):
    snap = _snap(repo, tmp_path)
    assert "def f():" in (snap.path / "src" / "app.py").read_text()


# Checks that a builder and model name in a code comment are replaced by REDACTED and the
#   code is kept.
def test_model_name_in_a_code_comment_is_redacted(repo, tmp_path):
    (repo / "src" / "app.py").write_text(
        "# fixed by builder-a running DeepSeek-V3.1\ndef f():\n    return 2\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "update")
    snap = _snap(repo, tmp_path)
    body = (snap.path / "src" / "app.py").read_text()
    assert "builder-a" not in body and "DeepSeek" not in body
    assert "REDACTED" in body
    assert "def f():" in body


# Checks that verify_scrubbed raises ScrubVerificationFailed for a forbidden token in a
#   file's contents.
def test_scrub_verification_fails_the_run_rather_than_logging(tmp_path):
    root = tmp_path / "leaky"
    (root / "src").mkdir(parents=True)
    (root / "src" / "x.py").write_text("# produced by DeepSeek-V3.1\n")
    with pytest.raises(ScrubVerificationFailed):
        verify_scrubbed(root, TOKENS)


# Checks that verify_scrubbed raises ScrubVerificationFailed for a forbidden token in a file
#   name.
def test_scrub_verification_catches_a_token_in_a_filename(tmp_path):
    root = tmp_path / "leaky2"
    root.mkdir()
    (root / "deepseek_notes.md").write_text("nothing here\n")
    with pytest.raises(ScrubVerificationFailed):
        verify_scrubbed(root, TOKENS)


# Checks that every file in the snapshot has the same modification time, so build order does
#   not leak.
def test_timestamps_are_flattened(repo, tmp_path):
    snap = _snap(repo, tmp_path)
    times = {p.stat().st_mtime for p in snap.path.rglob("*") if p.is_file()}
    assert len(times) == 1, f"staggered mtimes leak build order: {times}"


# Checks that two reviewer slots get separate snapshot directories and a file written in one
#   is not visible in the other.
def test_each_reviewer_gets_its_own_snapshot(repo, tmp_path):
    a = _snap(repo, tmp_path, slot="sec")
    b = _snap(repo, tmp_path, slot="arch")
    assert a.path != b.path

    # A file one reviewer writes while testing is invisible to the other.
    (a.path / "reviewer_scratch.txt").write_text("my verdict: block\n")
    assert not (b.path / "reviewer_scratch.txt").exists()


# Checks that candidate ids are candidate-a to candidate-c and the mapping is deterministic
#   for a ticket (so a resumed run agrees with itself).
def test_candidate_ids_are_opaque_and_shuffled_per_ticket():
    builders = ["builder-a", "builder-b", "builder-c"]
    m1 = assign_candidate_ids(builders, ticket_id="T-1")
    assert set(m1.values()) == {"candidate-a", "candidate-b", "candidate-c"}
    # Deterministic for a given ticket, so a resumed run agrees with itself.
    assert m1 == assign_candidate_ids(builders, ticket_id="T-1")
    # That the mapping actually varies across tickets is asserted in
    # test_candidate_labels_do_not_encode_builder_order.


# Checks that across 40 tickets candidate-a is not always the same builder.
def test_candidate_labels_do_not_encode_builder_order():
    builders = ["builder-a", "builder-b", "builder-c"]
    firsts = {
        next(b for b, label in assign_candidate_ids(builders, ticket_id=f"T-{i}").items()
             if label == "candidate-a")
        for i in range(40)
    }
    assert len(firsts) > 1, "candidate-a is always the same builder"


# --------------------------------------------------------------------------
# Path-name redaction is scoped to what the candidate changed
# --------------------------------------------------------------------------

# Returns: a git repository in tmp_path with one commit holding files (relative path to
#   text).
def _repo_with(tmp_path, files: dict[str, str]):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, body in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True,
                                    capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    run("add", "-A")
    run("commit", "-qm", "one")
    return repo


# Checks that vendored paths naming providers, identical in every candidate's snapshot and
#   outside the changed paths, do not refuse the snapshot and are counted as out of scope.
def test_a_vendored_path_naming_a_provider_does_not_refuse_the_snapshot(tmp_path):
    repo = _repo_with(tmp_path, {
        "vendor/sdk/22_anthropic_thinking.py": "x = 1\n",
        "vendor/sdk/openai_client.py": "y = 2\n",
        "src/thing.py": "z = 3\n",
    })
    snap = snapshot.create(
        repo=repo, sha="HEAD", candidate_id="candidate-a",
        reviewer_slot="security_reviewer", root=tmp_path / "snaps",
        forbidden_tokens=["anthropic", "openai"],
        changed_paths=["src/thing.py"],
    )
    assert snap.verified
    assert snap.paths_out_of_scope == 2, "the skipped hits were not counted"


# Checks that a changed path naming a provider refuses the snapshot, and that the refusal
#   names that path, not an out-of-scope one.
def test_a_path_the_builder_chose_still_refuses_the_snapshot(tmp_path):
    repo = _repo_with(tmp_path, {
        "vendor/sdk/22_anthropic_thinking.py": "x = 1\n",
        "harness/anthropic_helper.py": "z = 3\n",
    })
    with pytest.raises(snapshot.ScrubVerificationFailed) as exc:
        snapshot.create(
            repo=repo, sha="HEAD", candidate_id="candidate-a",
            reviewer_slot="security_reviewer", root=tmp_path / "snaps",
            forbidden_tokens=["anthropic"],
            changed_paths=["harness/anthropic_helper.py"],
        )
    assert "anthropic_helper" in str(exc.value)
    assert "22_anthropic_thinking" not in str(exc.value), \
        "an out-of-scope path was reported as the reason"


# Checks that a forbidden token in file contents refuses the snapshot even in an unchanged
#   file.
def test_content_is_never_out_of_scope(tmp_path):
    root = tmp_path / "snap"
    (root / "vendor").mkdir(parents=True)
    (root / "vendor" / "untouched.py").write_text("# built by anthropic\n")
    with pytest.raises(snapshot.ScrubVerificationFailed) as exc:
        snapshot.verify_scrubbed(root, ["anthropic"], changed=["src/other.py"])
    assert "contains" in str(exc.value)


# Checks that without changed paths every path name in the tree is checked.
def test_omitting_the_scope_keeps_the_whole_tree_rule(tmp_path):
    root = tmp_path / "snap"
    (root / "vendor").mkdir(parents=True)
    (root / "vendor" / "anthropic_thing.py").write_text("x = 1\n")
    with pytest.raises(snapshot.ScrubVerificationFailed):
        snapshot.verify_scrubbed(root, ["anthropic"])


# Checks in harness/agents/sdk_stages.py that both snapshot create() calls (reviewer and
#   evidence rerun) pass changed_paths.
def test_both_snapshot_call_sites_pass_the_scope():
    import re
    src = (Path(__file__).resolve().parents[2]
           / "harness/agents/sdk_stages.py").read_text()
    calls = re.findall(r"snapshot_mod\.create\((.*?)\n        \)", src, re.DOTALL)
    assert len(calls) == 2, f"expected two create() call sites, found {len(calls)}"
    for c in calls:
        assert "changed_paths=" in c, "a snapshot is built without its scope"
