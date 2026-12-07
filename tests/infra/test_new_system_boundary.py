# tests/infra/test_new_system_boundary.py
# Purpose: Holds the old system gone: the loop engine (harness.loop), harness.pipeline,
#   harness.workflow, harness.specialists, harness.delegation, harness.agents, harness.decide,
#   harness.research, harness.writing, harness.cad and the loop's GitHub publishing are not in the
#   checkout, and nothing imports them; the old run page and the old commands are gone too.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every import of every module is read from its source: `import x`, `from x import y` (at the top
# of a module or inside a function), and importlib.import_module("x") or __import__("x") with a
# constant name.

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GONE = ("harness.loop", "harness.pipeline", "harness.workflow", "harness.specialists",
        "harness.delegation", "harness.writing", "harness.cad", "harness.agents",
        "harness.decide", "harness.research", "harness.github.stages", "harness.github.drafts",
        "harness.github.publish", "harness.github.cleanroom")
# The source folders read for imports.
SOURCES = ("harness", "scripts", "dev", "adapters", "tests")


# Returns: The dotted name of the module at rel (a package's __init__ is the package).
def _module_of(rel: str) -> str:
    parts = list(Path(rel).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


# Returns: Whether the dotted name is a module or package in the checkout.
def _is_module(name: str) -> bool:
    p = ROOT.joinpath(*name.split("."))
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


# Returns: Every module the source at rel imports, by dotted name: `import x.y` gives x.y;
#   `from x import y` gives x.y when that is a module (a submodule imported by name), else x;
#   a relative import is resolved against rel's package; import_module("x") and
#   __import__("x") with a constant name give x.
def imports_of(rel: str) -> set[str]:
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    here = _module_of(rel).split(".")
    package = here if rel.endswith("__init__.py") else here[:-1]
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                up = package[:len(package) - (n.level - 1)]
                base = ".".join([*up, *([base] if base else [])])
            for a in n.names:
                full = f"{base}.{a.name}"
                out.add(full if _is_module(full) else base)
        elif isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in ("import_module", "__import__"):
                out.add(n.args[0].value)
    return out


# Returns: Whether module is one of roots or inside one.
def _under(module: str, roots: tuple[str, ...]) -> bool:
    return any(module == g or module.startswith(g + ".") for g in roots)


# Returns: Every source file read, relative to ROOT, sorted (this file left out: it names them).
def files() -> list[str]:
    me = Path(__file__).resolve()
    return sorted(str(p.relative_to(ROOT)) for d in SOURCES for p in (ROOT / d).rglob("*.py")
                  if "__pycache__" not in p.parts and p.resolve() != me)


def test_the_old_system_is_not_in_the_checkout():
    assert not [m for m in GONE if _is_module(m)]


def test_nothing_imports_the_old_system():
    got = sorted((rel, m) for rel in files() for m in imports_of(rel) if _under(m, GONE))
    assert not got, got


# ------------------------------------------------------------ the old run page (M13, S4)

# The old loop run page's modules: its view model (reader), story, graphs, Approve and publish
# views, the run's report and the loop records only the page read (truthful pages, claims).
# Deleted with the run page (M13, S4); what the code that stays read of them moved out first
# (harness.record.run_dirs, harness.ui.troubleshooting, harness.workflow.loop_words).
RUN_PAGE = (*(f"harness.ui.{m}" for m in (
    "reader", "story", "run_graph", "execution", "context_view", "process_graph", "loop_graph",
    "blueprint_graph", "workflow_view", "composition", "standing", "reassessed_view",
    "correction_view", "evidence_text", "evidence_view", "check_words", "due_view",
    "completeness_view", "dependency_view", "fault_view", "interruption_view", "preview",
    "pause_words", "plain", "protected_activity", "scope_view", "search_activity",
    "specialist_scope", "taken_up_said", "token_pause", "working_copy", "action_progress",
    "resume_words", "cad_model", "connections", "run_troubleshooting", "approval_mode")),
    "harness.record.truthful", "harness.record.claims")
# The run page's own scripts (harness/ui/page/), deleted with it.
RUN_PAGE_SCRIPTS = ("changes", "trust", "review", "preview", "board", "interruptions",
                    "completeness", "model", "clarify")


# Returns: Every (file, run-page module) import in harness/, scripts/ and adapters/, by name
#   (`from harness.ui import reader` names harness.ui.reader though the module is gone).
def run_page_imports() -> set[tuple[str, str]]:
    out = set()
    for d in ("harness", "scripts", "adapters"):
        for p in (ROOT / d).rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(ROOT))
            named = imports_of(rel) | _from_names(rel)
            out |= {(rel, m) for m in named if _under(m, RUN_PAGE)}
    return out


# Returns: Every `from x import y` of the source at rel as x.y, whether or not x.y is a module in
#   the checkout (a run-page module deleted is still named as one where it is imported).
def _from_names(rel: str) -> set[str]:
    here = _module_of(rel).split(".")
    package = here if rel.endswith("__init__.py") else here[:-1]
    out = set()
    for n in ast.walk(ast.parse((ROOT / rel).read_text(encoding="utf-8"))):
        if isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                base = ".".join([*package[:len(package) - (n.level - 1)], *([base] if base else [])])
            out |= {f"{base}.{a.name}" for a in n.names}
    return out


# The run page is gone and nothing reads it: the sidebar, Settings, a conversation's
# Troubleshooting, the Library, the catalog's routes, project context and the host run page read a
# run's folders from harness.record.run_dirs, a connection's name and a conversation's report from
# harness.ui.troubleshooting.
def test_the_old_run_page_is_gone_and_nothing_imports_it():
    assert not [m for m in RUN_PAGE if _is_module(m)]
    assert not [s for s in RUN_PAGE_SCRIPTS if (ROOT / "harness/ui/page" / f"{s}.js").exists()]
    assert run_page_imports() == set()


# The page has no run page and asks for none of its routes; the server answers none of them
# (a run's Results, kept for the host run page, are harness.ui.entries_routes'). page/graph.js is
# kept as it is for now (the owner's decision, with the coming Designer redesign): its glyphs draw
# page/status.js's marks; nothing mounts its run graph any more.
def test_the_page_and_the_server_have_no_run_page_routes():
    page = "\n".join([(ROOT / "harness/ui/index.html").read_text(encoding="utf-8"),
                      *(p.read_text(encoding="utf-8")
                        for p in sorted((ROOT / "harness/ui/page").glob("*.js"))
                        if p.name != "graph.js")])
    assert "#run/" not in page and "renderRun" not in page and "'/api/runs'" not in page
    server = (ROOT / "harness/ui/server.py").read_text(encoding="utf-8")
    assert '"/api/run/"' not in server and '"/api/runs"' not in server


# The modules the new system reads run folders and a connection's name from import nothing of the
# old system or the old run page, even when imported alone.
def test_the_moved_run_folder_and_connection_code_loads_none_of_the_run_page():
    code = ("import json, sys\n"
            "import harness.record.run_dirs, harness.ui.troubleshooting, harness.record.library\n"
            f"gone = {[*GONE, *RUN_PAGE]!r}\n"
            "print(json.dumps(sorted(m for m in sys.modules if any(m == g or "
            "m.startswith(g + '.') for g in gone))))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, check=True, timeout=120)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []



# The old system's commands are gone (M13, S5): the CLI offers none of them, the Makefile has
# none of their targets, and the server starts no Haskap turn of an earlier conversation.
def test_the_old_system_s_commands_are_gone():
    import re

    from harness import cli

    commands = set()
    for action in cli.build_parser()._subparsers._group_actions:
        commands |= set(action.choices)
    gone = {"run", "resume", "resume-preview", "spec", "spec-turn", "criterion-check",
            "git-draft", "check-target", "publish", "diff", "metrics", "weekly", "prune",
            "preflight", "audit", "designer-draft"}
    assert not commands & gone, commands & gone
    assert {"profiles", "ui", "sandbox-check", "entries", "host"} <= commands
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    targets = set(re.findall(r"(?m)^([a-z][a-z0-9-]*):", make))
    assert not targets & {"run", "spec", "preflight", "metrics", "weekly", "demo", "audit",
                          "prune"}, targets
    server = (ROOT / "harness/ui/server.py").read_text(encoding="utf-8")
    assert '"spec-turn"' not in server and "def run_spec_turn" not in server
