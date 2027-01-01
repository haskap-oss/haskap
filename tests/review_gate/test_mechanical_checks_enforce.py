# tests/review_gate/test_mechanical_checks_enforce.py
# Purpose: Checks that the gate's mechanical checks (harness.checks.gate) refuse what they
#   exist to refuse, each beside a passing control: approval (no person's approval, reviews of
#   another diff), scope (protected inputs, C-quoted denylisted paths, undeclared files shown
#   not refused) and evidence (a missing required result).
# Used by: pytest (scripts/run_tests.py collects it).
#
# No model is asked anything.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.checks.gate import (
    denylisted_paths,
    evaluate,
    matching_none,
    outside_declared,
    protected_hits,
    resolve_consensus,
    unmatched,
)
from harness.models import (
    BuildResult,
    Diff,
    ReviewVerdict,
    Role,
    SuiteResults,
    Verdict,
)
from harness.runtime import git_ops


# Returns a consensus of two passing reviews of the diff with sha `sha`.
def _verdicts(sha: str):
    return resolve_consensus(branch="b", verdicts=[
        ReviewVerdict(role=role, verdict=Verdict.PASS, reasoning="r", model="m", family="f",
                      diff_sha256=sha)
        for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER)])


OK = {"tests": True, "secrets_scan": True, "dependency_scan": True, "efficacy": True}


# Runs the gate on `diff` with all checks passing, human approval and fresh reviews by
# default; `kw` overrides them. Returns: the gate result.
def _gate(config, diff, **kw):
    kw.setdefault("check_results", OK)
    kw.setdefault("human_approved", True)
    kw.setdefault("outcome", _verdicts(diff.sha256))
    return evaluate(diff=diff, config=config.gate, **kw)


# Returns the names of the gate result's failed checks.
def _failed(result) -> set[str]:
    return {f.check for f in result.failures}


# Runs `git -C cwd args...`. Returns: stdout. Errors: CalledProcessError on failure.
def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout


# --------------------------------------------------------------------------
# Approval
# --------------------------------------------------------------------------

# Checks that the gate passes with approval and fails only human_approval without it.
def test_the_gate_refuses_without_a_persons_approval(config, diff):
    assert _gate(config, diff).passed
    assert _failed(_gate(config, diff, human_approved=False)) == {"human_approval"}


# Checks that passes recorded for another diff's sha fail verdict_freshness.
def test_the_gate_refuses_reviews_of_another_diff(config, diff):
    assert "verdict_freshness" in _failed(_gate(config, diff, outcome=_verdicts("0" * 64)))


# --------------------------------------------------------------------------
# Scope
# --------------------------------------------------------------------------

# Checks, per changed path, that a change, move or differently spelled path of a
# protected file or folder fails protected_files, while siblings, longer folder names
# and glob-like non-matches do not; a name with *, ? or [ in it is a glob and that very name.
@pytest.mark.parametrize("files, hit", [
    (("data/a.zip",), True),                     # changed
    (("data/a.zip", "data/b.zip"), True),        # moved (--no-renames: old path deleted)
    (("inputs/raw/x.step",), True),              # under a protected folder
    (("./data/a.zip",), True),                   # spelled differently
    (("data/a.zip.bak",), False),                # a sibling, not the file
    (("inputs/rawer/x.step",), False),           # a folder with a longer name
    (("data/a[1].zip",), True),                  # literal, not a glob
    (("data/a1.zip",), True),                    # ... and a set of characters: both are refused
    (("data/a2.zip",), False),
    (("gen/a/b.py",), True),                     # matched by a glob
    (("gen/a\nb/c\n.py",), True),                # ... with line ends in the name
    (("gen",), True),
    (("generated/a.py",), False),
    (("lib/x.lock",), True),
    (("lib/x.locks",), False),
])
def test_a_protected_input_is_refused_whenever_it_changes(config, files, hit):
    protected = ("data/a.zip", "inputs/raw", "data/a[1].zip", "./gen/**", "*.lock")
    d = Diff(patch="p", files=files, lines_changed=1)
    r = _gate(config, d, protected_files=protected)
    assert ("protected_files" in _failed(r)) is hit, r.findings
    assert bool(protected_hits(files, protected)) is hit


# Checks an entry in each way a person writes it: a pattern, the exact name of a file that looks like one, a folder with and
# without its "/", "./", Windows's "\\", and other letters.
@pytest.mark.parametrize("entry, hit, free", [
    ("src/[ab].py", ["src/a.py", "src/[ab].py"], ["src/c.py"]), ("src/[!a-c].py", ["src/d.py"], ["src/b.py", "src//.py"]),
    ("app/[id]/page.tsx", ["app/[id]/page.tsx"], ["app/x/page.tsx"]), ("a[]b].c", ["a].c", "a[]b].c"], ["ab]b].c"]),
    ("a[z-b]c", ["a[z-b]c"], ["abc"]), ("a[b", ["a[b"], ["ab"]), ("what?.md", ["what?.md", "whats.md"], ["what.md"]),
    ("a*b", ["a*b", "x/ab", "a1b/in.txt"], ["ba"]), ("tests/", ["tests/a.py", "tests"], ["tests2/a.py"]),
    ("./tests", ["tests/a/b.py"], ["x/tests/b.py"]), ("tests\\unit\\", ["tests/unit/a.py"], ["tests/a.py"]),
    ("tests\\*.py", ["tests/a.py"], ["a.py"]), ("Tests/**", ["tESTS/A.py"], ["a.py"]), ("gen*/", ["gen1/a/b.py"], ["a/gen.py/.."]),
    ("lib/keep/a.txt", ["lib/keep/a.txt", "lib"], ["lib/keep.txt", "li"]),
    # (An accent in either of its two forms; the project's own folder is all of it.)
    ("Caf\u00e9/**", ["Cafe\u0301/a.py", "CAF\u00c9/a.py"], ["Cafe/a.py"]), ("cafe\u0301.txt", ["Caf\u00e9.txt"], ["cafe.txt"]),
    ("**/Caf?.md", ["x/Cafe\u0301.md", "Caf\u00e9.md"], ["Caf.md"]),
    (".", ["a.py", "src/b/c.py"], []), ("/", ["a.py"], []), ("./", ["a.py"], []), ("package-lock.json", ["package-lock.json"], ["web/package-lock.json"]),
    ("**/package-lock.json", ["package-lock.json", "web/app/package-lock.json"], ["package-lock.json5"]),
])
def test_a_protected_entry_protects_however_it_is_written(entry, hit, free):
    for path in hit:
        assert protected_hits([path], [entry]), path
    for path in free:
        assert not protected_hits([path], [entry]), path
    assert unmatched(hit, [entry]) == "" and repr(entry) in unmatched([], [entry])


# Checks that many entries against many files say what each says alone: the first one that is for a file is named.
def test_many_entries_say_what_each_says_alone():
    files = ["a.py", "src/a.py", "src/deep/er/b.ts", "Docs/Cafe\u0301.md", "web/package-lock.json", "x[1].c"]
    entries = ["none/**", "src/deep", "*.PY", "docs/caf\u00e9.md", "**/er/*", " ", "web/**", "x[1].c", "src", "later.txt"]
    alone = [(f, next((e for e in entries if protected_hits([f], [e])), None)) for f in files]
    assert list(protected_hits(files, entries)) == alone
    idle = [e for e in entries if not any(protected_hits([f], [e]) for f in files)]
    assert matching_none(files, entries) == idle == ["none/**", " ", "later.txt"]
    # (A file put very deep down is looked at like any other.)
    deep = "/".join(["d"] * 3000) + "/a.lock"
    assert protected_hits([deep], ["*.lock"]) and matching_none([deep], ["d/d", "e"]) == ["e"]


# Checks that a protected file is refused whatever a commit does to it: taken away, moved, made a program, or put behind a
# link, itself or its folder.
@pytest.mark.parametrize("entry", ["keep/a.txt", "keep", "keep/", "keep/**", "**/a.txt", "k*/[ab].txt"])
@pytest.mark.parametrize("does", ["delete", "move", "mode", "link", "folder", "case"])
def test_a_protected_file_is_refused_whatever_is_done_to_it(tmp_path, entry, does):
    _git(tmp_path, "init", "-q")
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "a.txt").write_text("one\n")
    (tmp_path / "b.txt").write_text("two\n")
    commit = ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    shas = []
    for turn in (0, 1):
        if turn and does == "mode":
            (tmp_path / "keep" / "a.txt").chmod(0o755)
        elif turn:
            (tmp_path / "keep" / "a.txt").rename(tmp_path / ("keep/A.txt" if does == "case" else "c.txt"))
        if turn and does == "delete":
            (tmp_path / "c.txt").unlink()
        if turn and does == "link":
            (tmp_path / "keep" / "a.txt").symlink_to("../c.txt")
        if turn and does == "folder":
            (tmp_path / "keep").rmdir()
            (tmp_path / "other").mkdir()
            (tmp_path / "c.txt").rename(tmp_path / "other" / "a.txt")
            (tmp_path / "keep").symlink_to("other")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, *commit)
        shas.append(_git(tmp_path, "rev-parse", "HEAD").strip())
    diff = git_ops.diff_between(tmp_path, *shas)
    assert protected_hits(diff.files, [entry]) and not protected_hits(diff.files, ["b.txt"]), diff.files
    assert unmatched(git_ops.files_at(tmp_path, shas[0]), [entry, "b.txt"]) == ""


# Checks that a line end in a name takes no file off the denylist, and that each hit is given by the file's own name.
@pytest.mark.parametrize("path, glob", [
    (".github/workflows/a\nb.yml", ".github/**"), ("a\nb/secrets/x", "**/secrets/*"), ("a\nb/s.pem", "*.pem"),
    ("a\n/b.key", "**/*.key"), ("\n/x/Jenkinsfile", "Jenkinsfile"), ("a\nb.pem ", "*.pem"), ("a\\b.pem", "a/*.pem"),
])
def test_a_line_end_in_a_name_hides_nothing_from_the_denylist(path, glob):
    assert denylisted_paths([path, "a.txt"], ["none", glob]) == ((path, glob),)


# Checks that the gate adds no protected_files finding when no inputs are protected.
def test_no_protected_finding_without_protected_inputs(config, diff):
    assert not any(f.check == "protected_files" for f in _gate(config, diff).findings)


# Checks that files outside the ticket's declared files give a ticket_scope finding
# without failing the gate, and outside_declared lists them.
def test_files_outside_the_tickets_lists_are_shown_not_refused(config, diff):
    d = Diff(patch="p", files=("src/paginate.py", "tests/test_paginate.py"), lines_changed=4)
    r = _gate(config, d, declared_files=("src/paginate.py",))
    scope = [f for f in r.findings if f.check == "ticket_scope"]
    assert r.passed and len(scope) == 1 and "tests/test_paginate.py" in scope[0].detail
    assert not [f for f in _gate(config, d, declared_files=d.files).findings
                if f.check == "ticket_scope"]
    assert outside_declared(("src/x/y.py", "a.py"), ("src/x",)) == ("a.py",)


# Provides a committed project with a buggy src/paginate.py and a data/input.zip.
@pytest.fixture
def project(tmp_path) -> Path:
    r = tmp_path / "project"
    (r / "src").mkdir(parents=True)
    (r / "data").mkdir()
    (r / "src" / "paginate.py").write_text("def last_page(n, per):\n    return (n // per) - 1\n", encoding="utf-8")
    (r / "data" / "input.zip").write_bytes(b"PK\x03\x04original")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    _git(r, "config", "user.email", "t@t"); _git(r, "config", "user.name", "t")
    _git(r, "add", "-A"); _git(r, "commit", "-qm", "init")
    return r


# --------------------------------------------------------------------------
# Evidence
# --------------------------------------------------------------------------

# Returns a BuildResult for `diff` whose suite results are `suite`.
def _build(diff, **suite) -> BuildResult:
    return BuildResult(builder_id="builder-a", approach_id="A1", branch="b", model="m",
                       family="f", diff=diff, worktree_path="/nowhere",
                       test_results=SuiteResults(command="pytest", summary="", **suite))


# Checks that a required check missing from the results fails the gate.
def test_a_required_check_with_no_result_is_refused(config, diff):
    r = _gate(config, diff, check_results={k: v for k, v in OK.items() if k != "tests"},
              also_required=("tests",))
    assert "required_check:tests" in _failed(r)


