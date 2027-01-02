# tests/security/test_unconfined_git.py
# Purpose: Finds by itself every place where Haskap runs git with its own rights, and fails for one that is not listed
#   here with the reason why no agent decides what that git starts.
# Used by: pytest (scripts/run_tests.py collects it).
#
# git starts programs that a repository's settings name (merge drivers, filters, core.alternateRefsCommand). So git runs
# with Haskap's own rights (harness.runtime.host_git.run and out, or a git started directly) only in a repository
# whose settings no agent's jail and no confined git can write; every other git runs by host_git.run_confined.

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FROZEN = ("a frozen candidate: made by Haskap outside every jail; the confined fetch into it writes objects and refs only "
          "(git_ops.freeze)")
STORE = "the run's commit store, or the base of a pull request in it: made by Haskap, filled from frozen candidates"
PERSON = "the person's own repository, which no jail is given to write"
NEW = "a repository Haskap makes in that call, before anything else can write there"
CLONE = "a managed clone: runs work in copies of it, and no jail is given it to write"
RAW = "; it reads raw blobs, for which git starts nothing"
ALLOWED = {
    "harness/checks/efficacy.py::_git": FROZEN + RAW,
    "harness/checks/efficacy.py::names": FROZEN + RAW,
    "harness/checks/efficacy.py::_write_base": FROZEN + RAW,
    "harness/checks/efficacy.py::check": FROZEN + RAW,
    "harness/checks/repo_target.py::_git": PERSON,
    "harness/config.py::_ignored_data_home": PERSON + " (the folder Haskap's own data is in)",
    "harness/custom_entries/making.py::_fetch": "a clone from GitHub into a new folder, without links or hooks",
    "harness/entries/upstream.py::git": "a pinned source fetched into a new folder",
    "harness/github/branches.py::problem": "checks a branch's name in no repository",
    "harness/github/clones.py::_git": CLONE,
    "harness/github/identity.py::commit_facts": FROZEN + RAW,
    "harness/github/person.py::_configured": PERSON + "; it reads one setting",
    "harness/github/remote.py::origin_url": PERSON + "; it reads one setting",
    "harness/host/apply.py::not_appliable": FROZEN,
    "harness/host/apply.py::_fetch_source": FROZEN,
    "harness/host/checks.py::signed_again": FROZEN,
    "harness/host/checks.py::before": FROZEN + RAW,
    "harness/host/checks.py::_blobs": FROZEN + RAW,
    "harness/host/cli.py::working_copy": NEW,
    "harness/host/cli.py::_merge_base_in": "Windows alone, where a fetch from a folder cannot run confined; before any step has run",
    "harness/host/commits.py::_git": FROZEN,
    "harness/host/commits.py::held_keys": FROZEN,
    "harness/host/commits.py::_with_base": FROZEN,
    "harness/host/commits.py::_planned": FROZEN,
    "harness/host/commits.py::one": FROZEN,
    "harness/host/commits.py::sign": FROZEN,
    "harness/host/own_view.py::_objects_of": PERSON + "; it reads where its objects are",
    "harness/host/own_view.py::_make": NEW + "; no program a working copy names runs with it as its repository",
    "harness/host/publish.py::_not_publishable": FROZEN,
    "harness/host/publish.py::commit_store": NEW,
    "harness/host/publish.py::_prepare": STORE,
    "harness/host/publish.py::_fetch_from_old": STORE,
    "harness/host/publish.py::_fetch_head": STORE,
    "harness/host/publish.py::_push_and_open": STORE,
    "harness/host/publish.py::_push_follow_up": STORE,
    "harness/host/route_copies.py::_settings": NEW,
    "harness/install.py::_commit": "Haskap's own checkout",
    "harness/runtime/git_ops.py::freeze": NEW + ", or its result read; on Windows also the fetch into it",
    "harness/runtime/git_ops.py::export_tree": NEW,
    "harness/runtime/git_ops.py::diff_between": FROZEN + " (its default; what an agent can write is read confined)",
    "harness/runtime/git_ops.py::files_at": FROZEN + " (its default; what an agent can write is read confined)",
    "harness/runtime/changed.py::each": FROZEN + RAW + " (what an agent can write is read confined)",
    "harness/runtime/changed.py::_hunks": "two texts in a folder made in that call, in no repository",
    "harness/runtime/greenfield.py::_git": "a new project, before any run works on it",
    "harness/runtime/greenfield.py::ensure": "a new project, before any run works on it",
    "harness/runtime/rust_tests.py::added_names": FROZEN + RAW,
    "harness/runtime/sandbox.py::_git_identity": PERSON + "; it reads the person's own settings, in no repository",
    "harness/ui/before_merge.py::_begin_push": PERSON,
    "harness/ui/run_finish.py::_fetch_base": STORE,
    "harness/ui/server.py::_origin": PERSON + "; it reads one ref",
    "harness/ui/server.py::_branch_of": PERSON + "; it reads one ref",
    "adapters/bernstein_adapter/pull_request.py::_git": "a store made in that call; the confined fetch of the run's commits into it "
                                                        "writes objects and refs only",
    "adapters/bernstein_adapter/pull_request.py::_store": NEW,
    "adapters/bernstein_adapter/pull_request.py::_changed": "that store",
    "adapters/bernstein_adapter/pull_request.py::_again": "that store",
    "adapters/bernstein_adapter/pull_request.py::_sent": "that store",
    "adapters/bernstein_adapter/pull_request.py::_without_its_own": "that store",
    "adapters/bernstein_adapter/pull_request.py::read": "that store" + RAW,
    "adapters/bernstein_adapter/shim/haskap_bernstein_own.py::_git": "in the entry's jail",
    "adapters/bernstein_adapter/shim/haskap_bernstein_own.py::look_at_both": "in the entry's jail",
    "adapters/bernstein_adapter/shim/haskap_bernstein_unmerged.py::_is_in": "in the entry's jail",
    "adapters/copilot_cli_adapter/plugins.py::_git": "a plugin fetched into a new folder, or no repository",
    "adapters/gascity_adapter/runner.py::rig_files": "a repository made in that call, outside the working copy; it lists files, for "
                                                     "which git starts nothing",
    "adapters/gascity_adapter/shim/haskap_gascity_hidden.py::hidden": "in the entry's jail",
    "adapters/godot_ai_adapter/upgrade.py::latest": "for Haskap's makers: lists a project's releases, in no repository",
    "adapters/gstack_adapter/upgrade.py::latest": "for Haskap's makers: lists a project's releases, in no repository",
    "adapters/hermes_agent_adapter/extras.py::fetch_git": "in the jail of a build",
    "adapters/lighthouse_ci_adapter/shim/haskap_lhci.py::git": "in the entry's jail",
    "adapters/openhands_adapter/shim/haskap_oh_server.py::git": "in the entry's jail",
    "adapters/ralph_orchestrator_adapter/shim/haskap_ralph_review.py::_git": "in the entry's jail",
}


# Returns: Every place in source ``text`` that runs git unconfined, as the name of the function it is in: host_git.run, out or
#   reading (called, or handed on), the same imported by name, or a program started whose first word is git.
def unconfined(text: str) -> set[str]:
    tree, found = ast.parse(text), set()
    named = {(a.asname or a.name) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
             and (n.module or "").endswith("host_git") for a in n.names if a.name in ("run", "out", "reading")}
    modules = {(a.asname or a.name).rpartition(".")[2] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in n.names if a.name.rpartition(".")[2] == "host_git"}

    def is_git(word) -> bool:
        return (isinstance(word, ast.Constant) and word.value == "git") or (
            isinstance(word, ast.Call) and ast.unparse(word.func).endswith("git_binary"))

    def starts(node) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in ("run", "out", "reading") and ast.unparse(node.value).rpartition(".")[2] in modules
        if isinstance(node, ast.Name):
            return node.id in named and isinstance(node.ctx, ast.Load)
        return (isinstance(node, ast.Call) and "subprocess" in ast.unparse(node.func) and bool(node.args)
                and isinstance(node.args[0], ast.List) and bool(node.args[0].elts) and is_git(node.args[0].elts[0]))

    def walk(node, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            if starts(child):
                found.add(where)
            walk(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else where)

    walk(tree, "")
    return found


def test_every_git_with_haskaps_own_rights_is_in_a_repository_no_agent_decides_on():
    found = {}
    for top in ("harness", "adapters"):
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if rel == "harness/runtime/host_git.py" or "/injail/" in rel or "node_modules" in rel:
                continue
            text = p.read_text(encoding="utf-8")
            if "git" in text:
                found.update((f"{rel}::{name}", rel) for name in unconfined(text))
    new = sorted(set(found) - set(ALLOWED))
    assert not new, ("git runs here with Haskap's own rights. Use host_git.run_confined; or, where no jail and no confined git "
                     f"can write the repository's settings, say so in ALLOWED: {new}")
    assert not sorted(set(ALLOWED) - set(found)), "no longer there: take it out of ALLOWED"


def test_it_finds_each_way_of_running_git():
    text = ("from harness.runtime import host_git\nfrom harness.runtime.host_git import out as told\nimport subprocess\n"
            "def a():\n    host_git.run('.', 'x')\n"
            "def b():\n    use(git=host_git.out)\n"
            "def c():\n    told('.', 'x')\n"
            "def d():\n    subprocess.run(['git', 'x'])\n"
            "def e():\n    subprocess.Popen([host_git.git_binary(), 'x'])\n"
            "def f():\n    host_git.run_confined('.', 'x')\n")
    assert unconfined(text) == {"a", "b", "c", "d", "e"}
