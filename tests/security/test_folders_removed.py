# tests/security/test_folders_removed.py
# Purpose: Finds by itself every place where Haskap removes a whole folder with Python's own shutil.rmtree or
#   tempfile.TemporaryDirectory, and fails for one that is not listed here with the reason why no program Haskap does not
#   trust can have written in that folder.
# Used by: pytest (scripts/run_tests.py collects it).
#
# shutil.rmtree keeps the whole path of every folder on the way: one that an agent filled with folders in one another for ever
# takes gigabytes to remove. harness/runtime/file_lock.py's rmtree and temporary_folder do the same in little memory (they are
# tried in tests/host/test_deep_folders.py).

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASIDE = {"shutil": "rmtree", "tempfile": "TemporaryDirectory"}
# Why each may stay: the functions it holds for, by file ("*": all of them).
WHY = {
    "it is Haskap's own way, for Windows alone here, where no path is that long": {
        "harness/runtime/file_lock.py": "rmtree _temporary_kind", "harness/entries/entry_cache.py": "_remove",
        "harness/entries/install.py": "_remove_tree", "harness/platform/windows/windows_sandbox.py": "*"},
    "it runs in a sandbox itself, or on another computer, without Haskap's modules": {
        "harness/documents/attach_worker.py": "*", "harness/haskap_agents/workspace_driver.py": "*",
        "adapters/hermes_agent_adapter/surfaces.py": "*", "adapters/hermes_agent_adapter/extras.py": "*",
        "adapters/hermes_agent_adapter/startup/haskap_away.py": "*"},
    "the folder holds a pinned program or model that Haskap fetched, checked and unpacked": {
        "harness/documents/install.py": "*", "harness/entries/cuda_toolchain.py": "*", "harness/machines/install.py": "*",
        "harness/machines/machine_guest.py": "*", "harness/machines/map_app.py": "*", "harness/machines/windows_vm.py": "*",
        "harness/platform/native_build.py": "*", "harness/runtime/own_git.py": "*",
        "harness/runtime/toolchain_install.py": "*", "harness/subscription/native_claude.py": "*",
        "harness/subscription/native_codex.py": "*", "harness/tool_search/install.py": "*",
        "harness/voice/choices.py": "*", "harness/voice/denoise.py": "*", "harness/voice/hebrew.py": "*",
        "harness/voice/install.py": "*", "harness/voice/speech.py": "*", "harness/voice/stage.py": "*",
        "harness/voice/supertonic.py": "*"},
    "Haskap alone writes in it: a few files with names of its own, or one check of this computer's sandbox": {
        "harness/host/route_copies.py": "_settings", "harness/machines/setup.py": "run_with",
        "harness/platform/macos/macos_seatbelt.py": "*", "harness/platform/shared/sandbox-helpers/bench.py": "*",
        "harness/runtime/changed.py": "_hunks", "harness/runtime/confine_check.py": "*",
        "harness/runtime/container.py": "problem", "harness/runtime/execve_guard.py": "close"},
}


# Returns: The functions in ``source`` that name shutil.rmtree or tempfile.TemporaryDirectory, by whatever name it imports
#   them ("-": outside any).
def places(source: str) -> set[str]:
    tree, modules, names, out = ast.parse(source), {}, set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            modules.update({a.asname or a.name: ASIDE[a.name] for a in n.names if a.name in ASIDE})
        elif isinstance(n, ast.ImportFrom) and n.module in ASIDE:
            names.update(a.asname or a.name for a in n.names if a.name == ASIDE[n.module])

    def named(n: ast.AST) -> bool:
        return (isinstance(n, ast.Name) and n.id in names
                or isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and modules.get(n.value.id) == n.attr)

    def look(n: ast.AST, inside: str) -> None:
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
            inside = inside or n.name
        # (As a type it removes nothing.)
        notes = {id(a) for a in (getattr(n, "annotation", None), getattr(n, "returns", None)) if a is not None}
        if named(n):
            out.add(inside or "-")
        for below in ast.iter_child_nodes(n):
            if id(below) not in notes:
                look(below, inside)

    look(tree, "")
    return out


def test_what_a_program_may_have_filled_is_never_removed_by_way_of_its_whole_paths():
    listed = {file: set(where.split()) for of in WHY.values() for file, where in of.items()}
    assert len(listed) == sum(len(of) for of in WHY.values()), "a file is listed twice"
    found = {}
    for top in ("harness", "adapters"):
        for file in sorted((ROOT / top).rglob("*.py")):
            rel = file.relative_to(ROOT)
            # (What is in these runs in the sandbox; the example is what a person's own entry may look like.)
            if {"shim", "injail", "example"} & set(rel.parts):
                continue
            source = file.read_text(encoding="utf-8")
            if any(name in source for name in ASIDE.values()) and (at := places(source)):
                found[rel.as_posix()] = at
    new = {f: sorted(more) for f, at in found.items() if listed.get(f) != {"*"} and (more := at - listed.get(f, set()))}
    assert not new, (f"{new}: use file_lock.rmtree or file_lock.temporary_folder (harness/runtime/file_lock.py); only where no "
                     "agent, entry or project can have written in the folder, list it in this file with the reason")
    gone = {f: sorted(at - found.get(f, set()) - {"*"}) or "all" for f, at in listed.items()
            if f not in found or at != {"*"} and at - found[f]}
    assert not gone, f"{gone}: no longer there, so take it off the list"


def test_each_way_to_say_it_is_found():
    assert places("import shutil\ndef a():\n    shutil.rmtree(x)\n") == {"a"}
    assert places("import shutil as s\nclass C:\n    def b(self):\n        later(s.rmtree, x)\n") == {"b"}
    assert places("def c():\n    from shutil import rmtree as gone\n    gone(x)\n") == {"c"}
    assert places("import tempfile\nwith tempfile.TemporaryDirectory() as t:\n    pass\n") == {"-"}
    assert places("import tempfile\nold: tempfile.TemporaryDirectory | None = None\n") == set()
    assert places("from harness.runtime import file_lock\nfile_lock.rmtree(x)\nfile_lock.temporary_folder()\n") == set()
