# tests/infra/test_new_system_boundary.py
# Purpose: Holds the catalog's new system (the LangGraph host, the catalog entries, Haskap's two
#   agents, the result checks, memory, extraction, the adapters, and the shared providers,
#   documents, runtime, records, plans and GitHub code) to needing nothing of the old system
#   that is to be deleted: the loop engine (harness.loop), harness.pipeline, harness.workflow,
#   harness.specialists, harness.delegation, harness.writing, harness.cad and harness.agents.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every import of every module in those packages is read from its source: `import x`,
# `from x import y` (at the top of a module or inside a function), and
# importlib.import_module("x") or __import__("x") with a constant name. The only imports of
# the old system allowed are the ones in KNOWN, each with why; the list is exact, so an entry no
# longer needed fails too and the list only shrinks. The new system's own packages (STRICT) are
# also held to importing nothing of harness.decide and harness.research, whose parts they use
# moved to harness.checks, harness.documents.attachments and harness.providers.search. What the
# old system keeps of a moved module is a thin re-export in its old place, until it is deleted;
# no checked file reads a moved module by that earlier name (MOVED), whatever its package.
# Folded in from tests/host/test_publish_imports.py: the host's publishing path is on no list,
# and importing it loads none of the old system.

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GONE = ("harness.loop", "harness.pipeline", "harness.workflow", "harness.specialists",
        "harness.delegation", "harness.writing", "harness.cad", "harness.agents")
# Also gone from the new system's own packages: what they used of these moved out.
STRICT_GONE = (*GONE, "harness.decide", "harness.research")
# The new system's own packages: aimed at no exception at all.
STRICT = ("harness/host", "harness/entries", "harness/haskap_agents", "harness/checks",
          "harness/memory", "harness/extract", "adapters")
# The shared packages both systems use: the old system's own modules in them are listed.
SHARED = ("harness/providers", "harness/documents", "harness/runtime", "harness/record",
          "harness/subscription", "harness/github")
# The earlier names of the modules the new system uses that moved out of the old packages (each
# a re-export kept for the old system): read nowhere in the checked files, by any package.
MOVED = ("harness.loop.journal", "harness.agents.output_allowance", "harness.cad.licences",
         "harness.decide.attachments", "harness.decide.checks.deps",
         "harness.decide.checks.secrets", "harness.decide.checks.dependency_status",
         *(f"harness.decide.{m}" for m in ("gate", "efficacy", "exit_codes", "runner_end",
                                           "protected", "requirement_changes",
                                           "review_quality", "test_changes")),
         *(f"harness.research.{m}" for m in ("routes", "search_policy", "native", "refusals",
                                             "fetch", "helper_search", "search",
                                             "search_usage")))
# The new pages of the UI (the catalog, a host run, the new Task Planner and Designer).
UI_NEW = ("harness/ui/entries_routes.py", "harness/ui/host_runs.py",
          "harness/ui/result_view.py", "harness/ui/agents_routes.py",
          "harness/ui/plan_runs.py", "harness/ui/memory_routes.py", "harness/ui/run_help.py")

# Why each listed import is still there. Every one is the old system's own code, kept until it
# is deleted with it: nothing in the new system runs it.
_LOOP_STEP = ("the loop engine's adapter step (run_state, inputs_for, _route_and_model), run "
              "only by harness.loop.engine; goes with it")
_BUILDER = ("a catalog entry as a loop run's builder (build_turn), called only by "
            "harness.loop.calls and harness.agents.sdk_stages; goes with them")
_CONVERT = ("converting a workflow saved in the earlier formats (from_custom, from_definition); "
            "goes after one migration step")
_EARLIER_DESIGNER = ("a planner conversation given a workflow the earlier Designer saved "
                     "(start_from); goes after one migration step")
_LOOP_PUBLISH = ("a loop run's own publishing (the host's is harness.github.publishing), deleted "
                 "with the loop engine")
_TEAM = ("a loop team's per-agent chains and roles (chains_of, role_of, ROLE_AGENTS): what its "
         "agents search on and may search with; deleted with the loop engine")
_INSTRUCTIONS = ("the instructions check of a loop engine role's request (instructions_in), "
                 "imported only for such a role: no catalog entry's or host agent's request")
_RISK_LOOP = ("RiskModelCaller, the loop engine's safety model on the saved risk-checker "
              "profile (a host run's is RunConnectionCaller); goes with the loop engine")
_SUPERVISE = ("a loop run's supervisor (supervise, _supervise_chains): its team's frozen "
              "chains; goes with the loop engine")
_CHAINS = ("a loop run's frozen per-agent chains (chains_of, dispatch_entry, calling_profile): "
           "none outside a loop run; goes with it")
_PLAN_ROLE = ("a loop role's call on a plan and its pauses (plan_role, continuation: replay, "
              "recovery, the earlier agents' tools), deleted with the loop engine")
_RESUME = ("a loop run's resume (preview, identity of its calls, the connections it needs, its "
           "work plan, a revision's requests), deleted with the loop engine")
_LOOP_RECORDS = ("a loop run's records read again (its reassessed checks, check records, its "
                 "outcome's storage), deleted with the loop engine")
_RUN_BUILD = ("whether a loop run was made by this build (its definition, blueprints and loop "
              "spec), deleted with the loop engine")
_LOOP_DEF = ("a loop run's definition (its approvals, download rows, a newer base, "
             "its request budget), deleted with the loop engine")
_TOOLCHAINS = ("the CAD and writing tools' runtimes and installers, deleted with harness.cad and "
               "harness.writing")
_ISOLATION = "the specialists' npm registry for an isolated process; goes with harness.specialists"
_TAKE_UP = ("taking up a loop role's answer a plan runtime recorded (resume lineage, its "
            "schemas), deleted with the loop engine")
_HELPERS = "a loop helper's share of the run's request limit, deleted with harness.delegation"
# (file, module imported): why it is still imported.
KNOWN = {
    ("harness/entries/builder.py", "harness.agents.schemas"): _BUILDER,
    ("harness/entries/step.py", "harness.decide.ticket_doc"): _LOOP_STEP,
    ("harness/entries/step.py", "harness.loop.steps"): _LOOP_STEP,
    ("harness/entries/step.py", "harness.workflow.agents"): _LOOP_STEP,
    ("harness/entries/step.py", "harness.workflow.definition"): _LOOP_STEP,
    ("harness/host/workflow.py", "harness.workflow.composed"): _CONVERT,
    ("harness/host/workflow.py", "harness.workflow.custom_workflows"): _CONVERT,
    ("harness/ui/agents_routes.py", "harness.workflow.custom_workflows"): _EARLIER_DESIGNER,
    ("harness/github/drafts.py", "harness.agents.chain"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.agents.roles"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.agents.sdk_stages"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.agents.spec"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.workflow.agents"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.workflow.definition"): _LOOP_PUBLISH,
    ("harness/github/drafts.py", "harness.workflow.v4"): _LOOP_PUBLISH,
    ("harness/github/publish.py", "harness.cad.check"): _LOOP_PUBLISH,
    ("harness/github/publish.py", "harness.workflow.definition"): _LOOP_PUBLISH,
    ("harness/providers/search/routes.py", "harness.agents.chain"): _TEAM,
    ("harness/providers/search/search_policy.py", "harness.agents.chain"): _TEAM,
    ("harness/providers/search/search_policy.py", "harness.workflow.definition"): _TEAM,
    ("harness/runtime/proxy.py", "harness.agents.prompts"): _INSTRUCTIONS,
    ("harness/runtime/risk_model.py", "harness.agents.chain"): _RISK_LOOP,
    ("harness/runtime/risk_model.py", "harness.agents.schemas"): _RISK_LOOP,
    ("harness/runtime/risk_model.py", "harness.agents.sdk_stages"): _RISK_LOOP,
    ("harness/runtime/risk_model.py", "harness.agents.spec"): _RISK_LOOP,
    ("harness/runtime/risk_model.py", "harness.workflow.v4"): _RISK_LOOP,
    ("harness/subscription/broker.py", "harness.agents.chain"): _SUPERVISE,
    ("harness/subscription/policy.py", "harness.agents.chain"): _CHAINS,
    ("harness/subscription/request_bounds.py", "harness.agents.chain"): _CHAINS,
    ("harness/subscription/request_enforcement.py", "harness.agents.chain"): _CHAINS,
    ("harness/subscription/continuation.py", "harness.agents.chain"): _PLAN_ROLE,
    ("harness/subscription/continuation.py", "harness.workflow.agents"): _PLAN_ROLE,
    ("harness/subscription/continuation.py", "harness.workflow.definition"): _PLAN_ROLE,
    ("harness/subscription/continuation.py", "harness.workflow.resolve"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.answered_only"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.chain"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.image_gate"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.resume_lineage"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.roles"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.agents.sdk_stages"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.delegation"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.delegation.gates"): _PLAN_ROLE,
    ("harness/subscription/plan_role.py", "harness.workflow.resolve"): _PLAN_ROLE,
    ("harness/subscription/tool_server.py", "harness.agents.image_gate"): _PLAN_ROLE,
    ("harness/subscription/tool_server.py", "harness.specialists.doc_tools"): _PLAN_ROLE,
    ("harness/subscription/request_limit.py", "harness.delegation"): _HELPERS,
    ("harness/subscription/request_budget.py", "harness.workflow.definition"): _LOOP_DEF,
    ("harness/subscription/request_budget.py", "harness.workflow.estimate"): _LOOP_DEF,
    ("harness/subscription/runtime_records.py", "harness.agents.resume_lineage"): _TAKE_UP,
    ("harness/subscription/runtime_records.py", "harness.agents.schemas"): _TAKE_UP,
    ("harness/subscription/runtime_records.py", "harness.specialists.selector_fix"): _TAKE_UP,
    ("harness/runtime/download_scope.py", "harness.workflow.composed"): _LOOP_DEF,
    ("harness/runtime/newer_base.py", "harness.workflow.definition"): _LOOP_DEF,
    ("harness/runtime/run_python.py", "harness.workflow.composed"): _LOOP_DEF,
    ("harness/runtime/exec_hosts.py", "harness.cad.runtime"): _TOOLCHAINS,
    ("harness/runtime/exec_hosts.py", "harness.writing.runtime"): _TOOLCHAINS,
    ("harness/runtime/toolchain_install.py", "harness.cad.install"): _TOOLCHAINS,
    ("harness/runtime/toolchain_install.py", "harness.writing.install"): _TOOLCHAINS,
    ("harness/runtime/toolchains.py", "harness.cad.runtime"): _TOOLCHAINS,
    ("harness/runtime/toolchains.py", "harness.writing.runtime"): _TOOLCHAINS,
    ("harness/runtime/isolation.py", "harness.specialists.deps"): _ISOLATION,
    ("harness/record/resume_identity.py", "harness.agents.resume_lineage"): _RESUME,
    ("harness/record/resume_identity.py", "harness.agents.resume_notes"): _RESUME,
    ("harness/record/resume_identity.py", "harness.agents.roles"): _RESUME,
    ("harness/record/resume_identity.py", "harness.agents.schemas"): _RESUME,
    ("harness/record/resume_identity.py", "harness.agents.sdk_stages"): _RESUME,
    ("harness/record/resume_identity.py", "harness.delegation"): _RESUME,
    ("harness/record/resume_identity.py", "harness.delegation.durable"): _RESUME,
    ("harness/record/resume_identity.py", "harness.specialists.selector_fix"): _RESUME,
    ("harness/record/resume_identity.py", "harness.workflow.blueprint_run"): _RESUME,
    ("harness/record/resume_needs.py", "harness.agents.chain"): _RESUME,
    ("harness/record/resume_needs.py", "harness.workflow.agents"): _RESUME,
    ("harness/record/resume_needs.py", "harness.workflow.definition"): _RESUME,
    ("harness/record/resume_needs.py", "harness.workflow.v4"): _RESUME,
    ("harness/record/resume_preview.py", "harness.agents.roles"): _RESUME,
    ("harness/record/resume_preview.py", "harness.agents.schemas"): _RESUME,
    ("harness/record/resume_preview.py", "harness.agents.sdk_stages"): _RESUME,
    ("harness/record/resume_preview.py", "harness.loop.state"): _RESUME,
    ("harness/record/resume_preview.py", "harness.workflow.blueprint_run"): _RESUME,
    ("harness/record/resume_preview.py", "harness.workflow.definition"): _RESUME,
    ("harness/record/revision.py", "harness.pipeline"): _RESUME,
    ("harness/record/revision.py", "harness.workflow.estimate"): _RESUME,
    ("harness/record/revision.py", "harness.workflow.v4"): _RESUME,
    ("harness/record/work_plan.py", "harness.workflow.definition"): _RESUME,
    ("harness/record/work_plan.py", "harness.workflow.estimate"): _RESUME,
    ("harness/record/run_build.py", "harness.loop.spec"): _RUN_BUILD,
    ("harness/record/run_build.py", "harness.workflow.blueprints"): _RUN_BUILD,
    ("harness/record/run_build.py", "harness.workflow.composed"): _RUN_BUILD,
    ("harness/record/run_build.py", "harness.workflow.custom_workflows"): _RUN_BUILD,
    ("harness/record/run_build.py", "harness.workflow.definition"): _RUN_BUILD,
    ("harness/record/run_build.py", "harness.workflow.stack"): _RUN_BUILD,
    ("harness/record/checks.py", "harness.agents.resume_notes"): _LOOP_RECORDS,
    ("harness/record/reassess.py", "harness.specialists.anchoring"): _LOOP_RECORDS,
    ("harness/record/reassess.py", "harness.specialists.replay_agreement"): _LOOP_RECORDS,
    ("harness/record/reassess.py", "harness.specialists.runners"): _LOOP_RECORDS,
    ("harness/record/storage.py", "harness.pipeline"): _LOOP_RECORDS,
}
# The new system's own packages' files on the list: the loop engine's adapter step, an entry as
# a loop run's builder, and converting the earlier formats (one migration step).
STRICT_FILES = {"harness/entries/builder.py", "harness/entries/step.py", "harness/host/workflow.py"}

# The host's publishing path: never on the list above, whatever it holds.
PUBLISHING = ("harness/host/publish.py", "harness/host/apply.py", "harness/host/runs.py",
              "harness/github/publishing.py", "harness/github/client.py",
              "harness/github/identity.py", "harness/github/remote.py",
              "harness/github/branches.py", "harness/github/auth.py")
# The loop engine's adapter step in harness.entries.step: left for the loop engine alone.
LOOP_STEP = frozenset({"run_state", "inputs_for", "_route_and_model"})


# Returns: Every source file checked, relative to ROOT, sorted.
def files() -> list[str]:
    out = set(UI_NEW)
    for pkg in (*STRICT, *SHARED):
        out |= {str(p.relative_to(ROOT)) for p in (ROOT / pkg).rglob("*.py")
                if "__pycache__" not in p.parts}
    return sorted(out)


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


# Returns: Every (file, module) import of the old system in the checked files: of GONE, and for
#   a file in STRICT also of STRICT_GONE.
def found() -> set[tuple[str, str]]:
    out = set()
    for rel in files():
        roots = STRICT_GONE if rel.startswith(tuple(p + "/" for p in STRICT)) else GONE
        out |= {(rel, m) for m in imports_of(rel) if _under(m, roots)}
    return out


def test_the_new_system_imports_nothing_to_be_deleted_but_what_is_listed():
    got = found()
    assert got - set(KNOWN) == set(), \
        f"new imports of code to be deleted: {sorted(got - set(KNOWN))}"
    assert set(KNOWN) - got == set(), \
        f"no longer imported; take them off the list: {sorted(set(KNOWN) - got)}"
    assert all(why.strip() for why in KNOWN.values())


# Every use of a moved module in the new system is by its new name (harness.checks,
# harness.host.journal, harness.documents.attachments, harness.providers.search, harness.runtime):
# a module that moved is never read under its earlier name, which goes with the old system.
def test_nothing_in_the_new_system_reads_a_moved_module_by_its_earlier_name():
    got = sorted((rel, m) for rel in files() for m in imports_of(rel) if _under(m, MOVED))
    assert not got, got


def test_the_new_system_s_own_packages_have_only_the_listed_exceptions():
    strict = {(f, m) for f, m in KNOWN if f.startswith(tuple(p + "/" for p in STRICT))}
    assert {f for f, _m in strict} == STRICT_FILES, sorted(strict)


def test_the_publishing_path_is_on_no_list_and_loads_none_of_it():
    assert not {f for f, _m in KNOWN} & set(PUBLISHING)
    code = ("import json, sys\n"
            "import harness.host.publish, harness.host.apply, harness.host.runs\n"
            "import harness.github.publishing, harness.github.identity\n"
            f"gone = {list(GONE)!r}\n"
            "print(json.dumps(sorted(m for m in sys.modules if any(m == g or "
            "m.startswith(g + '.') for g in gone))))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, check=True, timeout=120)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


# The loop engine's adapter step (harness.entries.step: run_state, inputs_for and
# _route_and_model) is called by nothing in the new system: only harness.loop.engine runs it.
def test_nothing_in_the_new_system_runs_the_loop_engine_s_adapter_step():
    calls = []
    for rel in files():
        if rel == "harness/entries/step.py":
            continue
        for n in ast.walk(ast.parse((ROOT / rel).read_text(encoding="utf-8"))):
            name = n.attr if isinstance(n, ast.Attribute) else \
                n.id if isinstance(n, ast.Name) else ""
            if name in LOOP_STEP:
                calls.append((rel, n.lineno, name))
    assert not calls, calls


# The output kinds' names of the built-in workflows' artifacts, inlined in
# harness.entries.kinds, are what harness.workflow.blueprints names them (goes with it).
def test_the_built_in_workflows_artifacts_are_named_as_they_name_them():
    from harness.entries import kinds
    from harness.workflow import blueprints

    assert kinds._NAMES == blueprints.ARTIFACTS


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
# none of their targets, and the server starts no Task Planner turn of an earlier conversation.
def test_the_old_system_s_commands_are_gone():
    import re

    from harness import cli

    commands = set()
    for action in cli.build_parser()._subparsers._group_actions:
        commands |= set(action.choices)
    gone = {"run", "resume", "resume-preview", "spec", "spec-turn", "criterion-check",
            "git-draft", "check-target", "publish", "diff", "metrics", "weekly", "prune",
            "preflight", "audit"}
    assert not commands & gone, commands & gone
    assert {"designer-draft", "profiles", "ui", "sandbox-check", "entries", "host"} <= commands
    make = (ROOT / "Makefile").read_text(encoding="utf-8")
    targets = set(re.findall(r"(?m)^([a-z][a-z0-9-]*):", make))
    assert not targets & {"run", "spec", "preflight", "metrics", "weekly", "demo", "audit",
                          "prune"}, targets
    server = (ROOT / "harness/ui/server.py").read_text(encoding="utf-8")
    assert '"spec-turn"' not in server and "def run_spec_turn" not in server
