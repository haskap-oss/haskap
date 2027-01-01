# harness/host/checks.py
# Purpose: Haskap's candidate checks of a code change a host run made in its working copy:
#   the checks the loop engine's judge gives a candidate, by the same functions, which moved
#   out of the loop engine to harness.checks. The change is committed and frozen into a
#   repository Haskap owns (harness.runtime.git_ops), as the person's own commits
#   (harness.host.commits): the very ones an approval puts on a branch in their repository;
#   the test command runs on its exported tree in the sandbox (harness.runtime.testing), and
#   beside it the tests of code the command does not run (Rust kept beside a Python project:
#   harness.checks.beside); the revert-and-rerun check
#   (harness.checks.efficacy) and the tests the task names as fail-to-pass (failing on the
#   run's base, passing on the change) show what the change does; the secrets scan, the tests
#   check and the dependency view are harness.checks.candidate.automated_checks and
#   dependency_check, which looks up the packages a change adds (harness.host.packages; no
#   model is asked); independent reviews come from models of a family
#   other than the change's authors (each one turn of a host agent, run by the caller, its
#   verdict joined by gate.resolve_consensus); and the final decision is
#   harness.checks.gate.evaluate with the protected paths and the denylist.
#   Each is recorded as the loop records it (verdict, consensus, dependency, gate events).
# Used by: harness.host.graph (a check node over a code change), tests/host.
#
# Where a candidate is kept, in the run's host folder:
#   candidates/<id>/repo.frozen   the change's commit and its history (bare, Haskap's own)
#   candidates/<id>/tree/         its files, exported; the tests and efficacy run here
#   candidates/<id>/base/         the base's files with the named tests (fail-to-pass)
#   candidates/<id>/change.patch  the change from the run's base
#   candidates/<id>/checks.json   every check's result and the gate's findings
#   candidate.json                the latest candidate (what an approval applies)
# The candidate's id is the first 12 hex digits of its commit.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from harness.platform import native
from harness.record import redaction

CANDIDATES = "candidates"
LATEST = "candidate.json"
# The file a reviewing turn writes its verdict to, in its working copy.
REVIEW_FILE = "haskap-review.json"
REVIEW_BYTES = 65536
# The most of the change a reviewer is shown in its task.
PATCH_CHARS = 120_000
TEST_TIMEOUT = 1800
# The reviewer roles, in the order reviewers are given them (one verdict each).
ROLES = ("security_reviewer", "architecture_reviewer")


# Returns: config/pipeline.yaml as data.
def _pipeline() -> dict:
    from harness.paths import harness_root

    return native.yaml((harness_root() / "config" / "pipeline.yaml").read_text("utf-8")) or {}


# Returns: The gate's settings from config/pipeline.yaml (its `gate` section): required
#   checks, denylist, size limits, efficacy exemptions.
def gate_config():
    from harness.config import GateConfig

    return GateConfig.model_validate(_pipeline().get("gate") or {})


# Returns: The families of the models that wrote the change: every entry or agent node that
#   worked in the run's copy, as the results hold them ({family: model}).
def authors(results: dict) -> dict[str, str]:
    from harness.review.families import model_family

    out: dict[str, str] = {}
    for r in results.values():
        if isinstance(r, dict) and r.get("shared") and r.get("model"):
            out.setdefault(model_family(str(r["model"])), str(r["model"]))
    return out


# Commits what the run's working copy holds as the candidate and freezes it into a
# repository Haskap owns, its files exported for the checks. The commit is the one an approval
# puts into the person's repository, so it and those before it are theirs (harness.host.commits).
# Returns: {"id", "commit", "tree" (git tree id), "branch", "base", "author" (whose the commits are),
#   "frozen", "files" (exported folder), "folder"}.
# Errors: git_ops.GitError when there is nothing to commit or git fails; ValueError when
#   the run has no Git working copy or base.
def make_candidate(run, visit: int) -> dict:
    from harness.github import identity, person
    from harness.host import commits
    from harness.runtime import file_lock, git_ops, host_git

    if run.workspace is None or not run.base:
        raise ValueError("the run's copy is not a Git repository, so its change cannot be "
                         "committed and checked")
    git_dir = git_ops.copy_git_dir(run.workspace)
    wt = git_ops.Worktree(path=Path(run.workspace), branch="", base_ref=run.base,
                          git_dir=git_dir)
    who, when, before = person.of(run.repo), int(time.time()), git_ops.head(run.workspace)
    copied = git_ops.commit_all(worktree=wt, message=commits.plain(run),
                                env=identity.commit_env(who, f"@{when} +0000"))
    if copied != before:
        commits.note(run, copied)
    branch = git_ops.opaque_branch_name(run.run_id, "host")
    proc = host_git.run_confined(run.workspace, "branch", "-f", branch, copied,
                                 writable=wt.writable)
    if proc.returncode != 0:
        raise git_ops.GitError(f"git branch failed: {proc.stderr.strip()[:300]}")
    # (Its folder is named after its commit, which is made in the frozen repository.)
    room = Path(run.host_dir) / CANDIDATES / f"visit-{visit}.part"
    file_lock.rmtree(room, ignore_errors=True)
    room.mkdir(parents=True)
    sha, tree = commits.sign(run, git_ops.freeze(repo=Path(run.workspace), branch=branch, expect=copied,
                                                 dest=room / "repo.frozen"),
                             copied, run.base, who, when)
    cid = sha[:12]
    folder = room.with_name(cid)
    file_lock.rmtree(folder, ignore_errors=True)
    room.rename(folder)
    frozen = folder / "repo.frozen"
    files = git_ops.export_tree(frozen, sha, folder / "tree")
    return {"id": cid, "commit": sha, "tree": tree, "branch": branch, "base": run.base,
            "author": identity.author_of(who), "frozen": str(frozen), "files": str(files),
            "folder": str(folder)}


# Returns: What is kept in deliverables.LEFT_OUT for checked change ``cand`` of files ``files``: {"left": [[path, why]] of
#   what changed in the run's working copy and is not in it, or stands otherwise there than in it, "copied": own_view.Look's}.
#   The commit is made of the copy's own index, which is the agents': what git was told there costs the change only what
#   it is about, but is said.
# Errors: As own_view.look's; GitError.
def _left_out(run, cand: dict, files: tuple[str, ...]) -> dict:
    from harness.host import own_view, run_key_files

    look = own_view.look(run.host_dir, run.workspace, run.base, repo=run.repo or "",
                         hidden=(run_key_files.ENV,) if run.run_keys else ())
    taken, there = set(files), set(look.changed)
    held = _blobs(Path(cand["frozen"]), cand["base"], cand["commit"])
    return {"left": [*([p, own_view.NOT_TAKEN] for p in look.changed if p not in taken),
                     *([p, own_view.OTHERWISE] for p in files
                       if p not in there or not _holds(run.workspace, p, held.get(p, ""))),
                     *map(list, look.left)], "copied": look.copied}


# Returns: {path: the name of its content after ("" for none)} of what differs between commits ``base`` and ``sha`` of
#   ``frozen``. Errors: GitError.
def _blobs(frozen: Path, base: str, sha: str) -> dict[str, str]:
    from harness.runtime import host_git

    row = iter(host_git.out(frozen, "diff-tree", "-r", "-z", "--raw", "--no-abbrev", "--no-renames", "--end-of-options",
                            base, sha).split("\0"))
    return {path: about.split()[3].strip("0") and about.split()[3] for about, path in zip(row, row, strict=False)}


# Returns: Whether file ``path`` of working copy ``ws`` holds what git names ``blob`` ("": whether there is none). (One
#   whose lines end as Windows ends them holds the same; so does a folder: its files are another repository's.)
def _holds(ws: Path, path: str, blob: str) -> bool:
    from harness.runtime import anchored

    place = Path(ws) / path
    try:
        if place.is_dir() and not place.is_symlink():
            return True
        data = os.fsencode(os.readlink(place)) if place.is_symlink() else anchored.read_bytes(ws, path)
    except (OSError, ValueError):
        return False
    if data is None or not blob:
        return data is None and not blob
    named = hashlib.sha1 if len(blob) == 40 else hashlib.sha256
    return blob in (named(b"blob %d\0" % len(d) + d).hexdigest() for d in (data, data.replace(b"\r\n", b"\n")))


# Makes candidate ``cand``, checked by an older Haskap that signed its commits itself, again as the
# person's commits: the same files on the same base, in a folder of its own beside the first, which stays
# as it was checked. The run's candidate.json is written last, so one stopped on the way changes nothing.
# Returns: The candidate, now the run's: ``cand`` with its new "id", "commit", "author" and places, and
#   "checked_commit", the commit the checks were of.
# Errors: git_ops.GitError; OSError.
def signed_again(run, cand: dict) -> dict:
    from harness.github import identity, person
    from harness.host import commits, run_files
    from harness.runtime import file_lock, git_ops, host_git

    old, who = Path(cand["folder"]), person.of(run.repo)
    # (Read first: a frozen repository's modes are put right when git reads it.)
    host_git.out(Path(cand["frozen"]), "rev-parse", "--verify", f"{cand['commit']}^{{commit}}")
    room = Path(run.host_dir) / CANDIDATES / f"{cand['id']}.part"
    file_lock.rmtree(room, ignore_errors=True)
    shutil.copytree(old, room, symlinks=True)
    sha, tree = commits.sign(run, room / Path(cand["frozen"]).relative_to(old), cand["commit"], cand["base"],
                             who, int(time.time()))
    if tree != cand["tree"]:
        raise git_ops.GitError("the change's files are not the checked ones")
    # (The older Haskap that checked it did not read each commit for keys.)
    if held := commits.held_keys(run, room / Path(cand["frozen"]).relative_to(old), sha, cand["base"]):
        file_lock.rmtree(room, ignore_errors=True)
        raise git_ops.GitError(commits.keys_words(held))
    folder = room.with_name(sha[:12])
    file_lock.rmtree(folder, ignore_errors=True)
    room.rename(folder)
    new = {"id": sha[:12], "commit": sha, "author": identity.author_of(who), "folder": str(folder),
           "checked_commit": cand["commit"],
           **{k: str(folder / Path(cand[k]).relative_to(old)) for k in ("frozen", "files")}}
    record = run_files.read_json(folder / "checks.json")
    if isinstance(record, dict):
        run_files.write_json(folder / "checks.json", {**record, **new})
    run_files.write_json(Path(run.host_dir) / LATEST, {**cand, **new})
    return {**cand, **new}


# Runs the named tests (pytest ids) on the base's files with the candidate's copies of
# their test files laid over them, then on the candidate's files.
# Returns: (passed, words, {"base": SuiteResults dump, "candidate": ...}): passed when they
#   failed (a genuine failure, not a runner error or an empty collection) on the base and
#   passed on the candidate.
def fail_to_pass(ids: list[str], cand: dict) -> tuple[bool, str, dict]:
    from harness.runtime import git_ops, testing

    tree = Path(cand["files"])
    base = git_ops.export_tree(Path(cand["frozen"]), cand["base"],
                               Path(cand["folder"]) / "base")
    for rel in sorted({i.split("::", 1)[0] for i in ids}):
        src, dst = (tree / rel), (base / rel)
        inside = tree.resolve() in src.resolve().parents and base.resolve() in \
            dst.resolve().parents
        if inside and src.is_file() and not src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    cmd = shlex.join(["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *ids])
    before = testing.run_tests(command=cmd, cwd=base, timeout=TEST_TIMEOUT)
    after = testing.run_tests(command=cmd, cwd=tree, timeout=TEST_TIMEOUT)
    failed_before = not before.passed and not before.runner_error \
        and not before.collected_nothing
    passed_after = after.passed and not after.collected_nothing
    named = ", ".join(ids)
    if failed_before and passed_after:
        words = (f"the tests the task names ({named}) fail on the run's base and pass on "
                 "this candidate")
    elif not failed_before:
        words = (f"the tests the task names ({named}) did not fail on the run's base ("
                 + ("they passed" if before.passed else before.runner_error
                    or "they collected nothing") + "), so they show nothing of this change")
    else:
        words = f"the tests the task names ({named}) do not pass on this candidate: " + (
            after.runner_error or redaction.hiding()(after.summary)[-600:] or "they failed")
    return failed_before and passed_after, words, {
        "base": before.model_dump(mode="json"), "candidate": after.model_dump(mode="json")}


# Returns: The task a reviewer's host-agent turn is given: what the change is for, the
#   person's own notes to the steps that made it (``notes``, harness.entries.steering.
#   for_reviewer: context only, "" for none), the change itself (scrubbed of who made it), its
#   test results, and how to answer.
def review_task(goal: str, patch: str, withheld: tuple, tests: str, notes: str = "") -> str:
    shown = patch[:PATCH_CHARS] + ("\n[... the rest of the change is not shown ...]\n"
                                   if len(patch) > PATCH_CHARS else "")
    return "\n\n".join(p for p in (
        ("You are an independent reviewer of a code change. Your working folder holds the "
         "repository with the change applied. Read it and the change below, and decide "
         "whether the change is correct, complete for what it is for, and safe. Do not "
         "change, add or remove any file other than the verdict file below."),
        f"What the change is for:\n{goal.strip() or '(not stated)'}",
        (f"The person's notes while the change was made:\n{notes}" if notes else ""),
        f"The change (unified diff from the base):\n```diff\n{shown}```",
        (f"Files left out of what you are shown: {', '.join(withheld)}" if withheld else ""),
        f"Haskap's run of the tests on it:\n{tests.strip() or '(no test command)'}",
        (f"When you have decided, write the file {REVIEW_FILE} in your working folder's top "
         'level, containing only JSON: {"verdict": "pass" | "block", "reasoning": "<why, '
         'specific to this change>", "findings": ["<each defect, for a block>"], "checked": '
         '["<what you checked>"]}. Then reply with one sentence giving your verdict, and '
         'stop.')) if p)


# Reads a reviewer's verdict file from its working folder.
# Returns: (the verdict document, "") or (None, why it has none).
def read_review(workspace: Path) -> tuple[dict | None, str]:
    p = Path(workspace) / REVIEW_FILE
    if p.is_symlink() or not p.is_file():
        return None, f"it wrote no {REVIEW_FILE}"
    try:
        raw = p.read_bytes()[:REVIEW_BYTES + 1]
        doc = json.loads(raw) if len(raw) <= REVIEW_BYTES else None
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or doc.get("verdict") not in ("pass", "block"):
        return None, f"its {REVIEW_FILE} gives no verdict of pass or block"
    return doc, ""


def _strings(v, cap: int = 50) -> tuple[str, ...]:
    return tuple(str(x)[:2000] for x in (v if isinstance(v, list) else [])[:cap])


# Returns: The test command the change itself sets up when the run was given none (a project
#   that had no tests before, such as a new JavaScript game): its package.json test script, a Go
#   or Rust suite, Haskap's own command for pytest (config/pipeline.yaml) when it adds Python tests
#   or pytest's configuration, or Node's built-in runner when it adds
#   *.test.js / *.test.mjs files; "" when it sets up none (the check then says so).
def tests_of_change(tree: Path) -> str:
    from harness.checks.environment import detect_test_command

    tree = Path(tree)
    try:
        found = detect_test_command(tree, str(_pipeline().get("test_command") or ""))
    except Exception:  # noqa: BLE001 - a tree that cannot be read: its test files below
        found = {}
    if found.get("source") == "detected" and found.get("command"):
        return str(found["command"])
    skip = {"node_modules", ".git"}
    for pattern in ("*.test.mjs", "*.test.js", "*.test.cjs"):
        for f in tree.rglob(pattern):
            if not skip & set(f.relative_to(tree).parts):
                return "node --test"
    return ""

# Runs the tests of candidate ``cand`` (its changed ``files``) and the revert-and-rerun check: with
#   the project's test ``command`` and, for a part of the change that is code in a language the
#   command does not run (Rust beside a Python project: harness.checks.beside), with that
#   language's own suite, on an export of its own. A command that may run that code itself (a
#   script or make whose files name its tools) decides alone, as for any change, unless only the
#   revert-and-rerun check fails: then the part is shown by its own suite. ``docs`` as
#   harness.checks.efficacy.check's documentation.
# Returns: ([(language, "" for the project's command; its SuiteResults)], the project's first; the
#   EfficacyResult; [(language, EfficacyResult)] of each part told apart, [] for one answer).
# Side effects: runs the tests in the sandbox; removes what the other suites built.
def run_suites(cand: dict, files: tuple[str, ...], command: str, docs: str) -> tuple[list, object, list]:
    from harness.checks import beside
    from harness.checks import efficacy as eff_mod
    from harness.runtime import file_lock, git_ops, host_git, testing

    frozen, tree, folder = Path(cand["frozen"]), Path(cand["files"]), Path(cand["folder"])
    same = {"base_ref": cand["base"], "timeout": TEST_TIMEOUT, "git_dir": frozen}

    # Returns: The text of file ``path`` before the change, "" when there was none.
    def before(path: str) -> str:
        got = host_git.run(frozen, "show", f"{cand['base']}:{path}")
        # (A line may end there as Windows ends one.)
        return got.stdout.replace("\r\n", "\n") if got.returncode == 0 else ""

    # Returns: The revert-and-rerun answer of the project's command for changed ``part``.
    def project(part) -> object:
        return eff_mod.check(worktree=tree, files=part, test_command=command, documentation=docs, **same)

    # (Told apart before anything of the change runs.)
    rest, parts = list(files), []
    may = False
    for language in beside.LANGUAGES:
        runs = beside.runs(command, language, before)
        left, part = beside.split(rest, tree, language)
        if part is not None and runs is not True:
            rest, may = left, may or runs is None
            parts.append(part)
    ran = [(beside.PROJECT, testing.run_tests(command=command, cwd=tree, timeout=TEST_TIMEOUT))]
    if not parts or may:
        whole = project(files)
        if not parts or whole.outcome != "unverified":
            return ran, whole, []
    shown = []
    if any(eff_mod.partition(rest)) and (eff_mod.partition(rest)[0] or not any(
            eff_mod.partition(p.files)[0] for p in parts)):
        shown.append((beside.PROJECT, project(rest)))
    for part in parts:
        name = part.language.name
        work = folder / name.lower()
        try:
            suite = beside.suite_of(part, git_ops.export_tree(frozen, cand["commit"], work / "tree"), work)
            ran.append((name, suite.results(TEST_TIMEOUT)))
            if eff_mod.partition(part.files)[0]:
                shown.append((name, eff_mod.check(worktree=suite.tree, files=part.files, suite=suite,
                                                  test_command=suite.command, **same)))
        finally:
            file_lock.rmtree(work, ignore_errors=True)
    return ran, beside.efficacy(shown) if shown else project(files), shown


# Returns: Why the host agent that reviews on ``model`` (its route's own client, as
#   workflow.host_agent_for picks it) cannot run on this computer ("" when it can, or when that
#   cannot be told).
def _reviewer_refusal(model: str) -> str:
    from harness.entries import registry, support
    from harness.host.workflow import host_agent_for

    route = model.split("/", 1)[0]
    try:
        m = registry.get(host_agent_for(route)).manifest
        return support.here_refusal(m, support.connection_of(route))
    except Exception:  # noqa: BLE001 - an unknown route or entry: the review says why itself
        return ""


# Runs Haskap's candidate checks of the change the run's copy holds for check node `node`.
# Inputs: results are the run's node results (whose shared nodes are the change's authors);
#   review(model, role, task, cand, beside=families) runs one reviewing turn (beside: the other
#   reviewers' families, which may not take its place) and returns (verdict document
#   or None, why none).
# Returns: {"passed" (the gate passed but for a person's approval), "problems" (each failed
#   check, in the gate's words), "candidate" (make_candidate's record with the gate's
#   result), "checks" ({check: passed, failed, incomplete or not applicable}),
#   "not_reviewed" (why no model of another family reviewed it, or ""), "unprotected" (which
#   protected paths matched no file the run began with, or "")}. The reviewers are
#   the first of the check's, the run's, its second connection, its own and then the
#   connected plans whose family wrote none of it; when there is none, the other checks
#   decide and the change is marked not reviewed, never passed as reviewed.
# Side effects: commits and freezes the candidate; runs the tests in the sandbox; reviewing
#   turns (model requests); verdict, consensus, dependency and gate events; the files in
#   the header. ``run_entry`` runs a catalog entry's scan (harness.host.packages.RunEntry), and
#   ``fixed_first`` says a step works again when these checks fail.
def run_checks(run, node, visit: int, results: dict,
               review: Callable[[str, str, str, dict], tuple[dict | None, str]],
               run_entry: Callable[[str, str, dict], tuple[dict, Path]], *, fixed_first: bool = False) -> dict:
    from harness.checks import beside, candidate, gate
    from harness.checks import efficacy as eff_mod
    from harness.checks import packages as package_rules
    from harness.host import commits, deliverables, packages, protected_links, run_files
    from harness.models import BuildResult, ReviewVerdict, Role, SuiteResults
    from harness.record import events
    from harness.review import blind
    from harness.review.families import (
        FamilySeparationError,
        assert_reviewer_separation,
        independence_problem,
        model_family,
    )
    from harness.runtime import git_ops

    try:
        cand = make_candidate(run, visit)
    except (ValueError, OSError, git_ops.GitError) as exc:
        return {"passed": False, "problems": [f"the change cannot be checked: {exc}"],
                "candidate": {}, "checks": {}}
    gate_cfg = gate_config()
    frozen, tree = Path(cand["frozen"]), Path(cand["files"])
    diff = git_ops.diff_between(frozen, cand["base"], cand["commit"])
    (Path(cand["folder"]) / "change.patch").write_text(diff.patch, encoding="utf-8", newline="")
    with contextlib.suppress(OSError, git_ops.GitError, subprocess.SubprocessError):
        run_files.write_json(Path(cand["folder"]) / deliverables.LEFT_OUT, _left_out(run, cand, diff.files))
    command = node.tests or run.tests or tests_of_change(tree)
    by = authors(results)
    builder = next(iter(by.values()), run.model)
    ran, answered, by_part = [], None, []
    if command:
        # A task limited to documentation (the check's documentation, from the plan) whose
        # change is only documentation has no source change for a test to catch.
        docs = eff_mod.documentation_task(
            SimpleNamespace(expected_files=tuple(getattr(node, "documentation", ()) or ())))
        ran, eff, by_part = run_suites(cand, diff.files, command, docs)
        suite = beside.together(ran) if len(ran) > 1 else ran[0][1]
        answered = beside.tests_check(ran) if len(ran) > 1 else None
    else:
        why = ("no test command was given (the check's tests, or the run's --test-command), "
               "so the change's tests were not run")
        suite = SuiteResults(passed=False, command="", summary=why, runner_error=why)
        eff = eff_mod.EfficacyResult(outcome="could_not_run", reason=why)
    build = BuildResult(
        builder_id="host", approach_id=cand["id"], branch=cand["branch"], model=builder,
        family=model_family(builder), diff=diff, test_results=suite,
        worktree_path=str(tree), base_ref=cand["base"], candidate_id=cand["id"],
        commit_sha=cand["commit"], efficacy_outcome=eff.outcome, efficacy_detail=eff.reason,
        efficacy_already_failing=tuple(eff.already_failing),
        base_has_no_suite=eff.base_has_no_suite)
    checks = candidate.automated_checks(build, gate_cfg, (), tests=answered)
    # A key that a commit of the change holds, though the whole change does not: it would stay in the history.
    try:
        held = commits.held_keys(run, frozen, cand["commit"], cand["base"])
        said = commits.keys_words(held) if held else ""
    except (OSError, ValueError, git_ops.GitError) as exc:
        held, said = [], f"the change's commits could not be read for passwords and keys: {exc}"
    if said and checks["secrets_scan"]:
        checks["secrets_scan"], checks["_details"]["secrets_scan"] = False, said
        checks["_secret_findings"] = [f for _s, f in held]
    ticket = SimpleNamespace(id=run.run_id)
    audit = SimpleNamespace(record=run.record, dir=Path(run.run_dir))
    candidate.dependency_check(build, ticket, checks, audit, visit, assess=lambda changes, read: (
        package_rules.assess(changes, read, scan=lambda releases: packages.scan(releases, run_entry),
                             allow=lambda held: packages.allowed(run, node.id, held, fixed_first=fixed_first))))
    required: dict[str, tuple[bool | None, str]] = {}
    ids = list(node.fail_to_pass) + [t for t in run.fail_to_pass if t not in node.fail_to_pass]
    f2p: dict = {}
    if ids:
        ok, words, f2p = fail_to_pass(ids, cand)
        required["fail_to_pass"] = (ok, words)
        if ok and not checks.get("efficacy"):
            # As the judge does: the named tests failing on the base and passing on the
            # candidate stand for revert-and-rerun, said so in the finding. They are the
            # project's command's: a part another suite covers has to be shown by that suite.
            others = [x for x in by_part if x[0] != beside.PROJECT]
            met, why = True, words
            if others:
                e = beside.efficacy(others)
                met, why = candidate.efficacy_check_result(build.model_copy(update={
                    "efficacy_outcome": e.outcome, "efficacy_detail": e.reason,
                    "efficacy_already_failing": tuple(e.already_failing),
                    "base_has_no_suite": e.base_has_no_suite}), gate_cfg)
            checks["efficacy"], checks["_details"]["efficacy"] = met, words if met else why
    # Independent reviews: each named reviewer of a family no author of the change is.
    reviewable, withheld = blind.diff_for_review(diff, gate_cfg.denylist_paths)
    tokens = sorted({t for m in by.values() for t in (m, m.split("/", 1)[-1])}
                    | {str(r.get("entry")) for r in results.values()
                       if isinstance(r, dict) and r.get("shared") and r.get("entry")},
                    key=len, reverse=True)
    shown = blind.scrub(blind.told(reviewable.patch), [t for t in tokens if len(t) > 2])
    # A key for runs' value never reaches a reviewer: its name stands in for it (the change is
    # refused for it anyway: the secrets scan names it).
    from harness.checks.secrets import _run_key_values

    for value, name in _run_key_values().items():
        if value:
            shown = shown.replace(value, f"[your key {name}]")
    shown = deliverables.visible(shown)
    # The same pool, in the same order, as every other result's review
    # (harness.checks.review.choose): the check's reviewers, the run's, its second
    # connection, its own connection, then the connected plans' light models.
    from harness.checks import review as result_review

    pool = list(dict.fromkeys(m for m in [*node.reviewers, *run.reviewers, run.second_model,
                                          run.model] if m and "/" in m))
    # A reviewer whose agent cannot run here (on a Mac, Claude Code on the Claude plan, whose
    # sign-in the sandbox cannot reach) would only end failed: it is passed over, and said so
    # when no other reviewer is left.
    refused: dict[str, str] = {}

    def usable(m: str) -> bool:
        if independence_problem(m, by):
            return False
        why = _reviewer_refusal(m)
        if why:
            refused[m] = why
        return not why

    chosen = [m for m in pool if usable(m)][:len(ROLES)]
    if not chosen:
        chosen = [m for m in dict.fromkeys(result_review.connected()) if usable(m)][:len(ROLES)]
    problems_before: list[str] = []
    not_reviewed = "" if chosen else (
        "No model of another family than the one that made the change ("
        + (", ".join(sorted(by)) or "unknown") + ") is connected or named, so no independent "
        "review was made. Connect another plan, or name a reviewer, to have it reviewed."
        + ("".join(f" {m} could not review here: {why}." for m, why in refused.items())))
    roles = {ROLES[k]: m for k, m in enumerate(chosen)}
    try:
        if roles:
            assert_reviewer_separation(builder_model=builder, reviewer_models=roles,
                                       branch=cand["branch"])
    except FamilySeparationError as exc:
        problems_before.append(str(exc))
        roles = {}
    # The person's own notes to the steps whose change this is (the check's, and each that
    # worked in the copy): context for the reviewers, who still decide; no other check reads
    # them.
    from harness.entries import steering

    told = steering.given_by_person(Path(run.run_dir), [
        *node.of, *(k for k, r in results.items() if isinstance(r, dict) and r.get("shared"))])
    task = review_task(run.goal or node.label or "", shown, withheld,
                       f"{suite.command}: {suite.summary}" if command else suite.summary,
                       notes=steering.for_reviewer(told, scrub=lambda t: blind.scrub(
                           t, [k for k in tokens if len(k) > 2])))
    verdicts, missing, reviews = [], [], {}
    for role, model in roles.items():
        doc, why = review(model, role, task, cand,
                          beside=[model_family(m) for m in roles.values() if m != model])
        model = str((doc or {}).pop("reviewed_by", "") or model)
        reviews[role] = {"model": model, "family": model_family(model),
                         **({"verdict": doc.get("verdict")} if doc else {"missing": why})}
        if doc is None:
            missing.append(Role(role))
            continue
        ev = doc.get("evidence") if isinstance(doc.get("evidence"), dict) else None
        evidence = None
        if ev and all(isinstance(ev.get(k), str) for k in ("claim", "test_path", "command",
                                                            "observed")):
            from harness.models import EvidenceRecord

            evidence = EvidenceRecord(claim=ev["claim"], test_path=ev["test_path"],
                                      command=ev["command"], observed=ev["observed"])
        rv = ReviewVerdict(role=Role(role), verdict=doc["verdict"],
                           reasoning=str(doc.get("reasoning") or "")[:8000], model=model,
                           family=model_family(model), diff_sha256=reviewable.sha256,
                           presented_sha256=hashlib.sha256(shown.encode()).hexdigest(),
                           candidate_id=cand["id"], evidence=evidence,
                           checked=_strings(doc.get("checked")),
                           findings=_strings(doc.get("findings")))
        verdicts.append(rv)
        run.record(candidate._verdict_event(ticket, visit, build, rv,
                                            partial_set=bool(missing)))
    outcome = gate.resolve_consensus(branch=cand["branch"], verdicts=verdicts,
                                     expected=len(roles), missing_roles=missing)
    run.record(candidate._consensus_event(ticket, visit, build, outcome))
    named = list(dict.fromkeys([*node.protected, *run.protected]))
    protected = protected_links.with_targets(named, run.protected_links)
    result = gate.evaluate(
        diff=diff, outcome=outcome, reviewed_diff=reviewable,
        check_results={**{k: v for k, v in checks.items() if not k.startswith("_")},
                       **{r: ok for r, (ok, _) in required.items()}},
        check_details={**checks["_details"], **{r: why for r, (_, why) in required.items()}},
        human_approved=False, config=gate_cfg, also_required=tuple(required),
        protected_files=tuple(protected), declared_files=None,
        # A change no model of another family could review is decided by every other check
        # and marked not reviewed (only the person can then approve it).
        review_expected=not not_reviewed)
    run.record(events.Gate(ticket_id=run.run_id, round=visit, branch=cand["branch"],
                           passed=result.passed, failures=[f.check for f in result.failures],
                           findings=[f.model_dump() for f in result.findings],
                           reviewed=not not_reviewed,
                           commit=cand["commit"], tree=cand["tree"]))
    if not_reviewed:
        run.record(events.HostResultCheck(node=node.id, visit=visit, check="review",
                                          status="not_reviewed", detail=not_reviewed))
    failed = {f.check for f in result.failures}
    passed = result.passed or failed == {"human_approval"}
    problems = problems_before + [f"{f.check}: {f.detail[:600]}" for f in result.failures
                                  if f.check != "human_approval"]
    words = {}
    for f in result.findings:
        head = str(f.detail).split(" — ")[0]
        words[f.check] = ("awaiting the person" if f.check == "human_approval" and not f.passed
                          else "passed" if f.passed and "not applicable" not in head
                          else "not applicable" if f.passed else
                          "incomplete" if ": incomplete" in head else "failed")
    cand.update(gate_passed=passed, failures=sorted(failed), checked_at=visit, node=node.id,
                not_reviewed=not_reviewed,
                workspace_sha256=hashlib.sha256(json.dumps(
                    run_files.snapshot(run.workspace), sort_keys=True).encode()).hexdigest())
    record = {**cand, "findings": [f.model_dump() for f in result.findings],
              "tests": suite.model_dump(mode="json"),
              # Each suite's own results, when more than the project's ran (harness.checks.beside).
              "suites": [{"language": n, **r.model_dump(mode="json")} for n, r in ran] if len(ran) > 1 else [],
              "efficacy": {"outcome": eff.outcome, "reason": eff.reason},
              "fail_to_pass": f2p, "reviews": reviews, "protected": protected,
              "person_notes_shown": [n["id"] for n in told],
              "authors": by, "files_changed": list(diff.files)}
    run_files.write_json(Path(cand["folder"]) / "checks.json", record)
    run_files.write_json(Path(run.host_dir) / LATEST, cand)
    if not_reviewed:
        words["review"] = "not reviewed"
    if len(ran) > 1:
        words.update({beside.named(n): "passed" if r.passed and not r.collected_nothing else "failed" for n, r in ran})
    return {"passed": passed and not problems_before, "problems": problems,
            "candidate": cand, "checks": words, "not_reviewed": not_reviewed,
            "unprotected": gate.unmatched(git_ops.files_at(frozen, cand["base"]), named) if named else ""}
