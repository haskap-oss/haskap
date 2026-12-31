# tests/entries/test_every_read_of_a_project.py
# Purpose: Every place where an adapter, on Haskap's side of the jail, reads, lists or copies something in a folder an
#   agent can write (the run's project; the home Haskap keeps for the tool between runs) goes through what follows no
#   link out of it and waits for no pipe (adapters/_shared/injail/plain_file.py with ``within``, project_copy.py,
#   harness/runtime/anchored.py, plain_copy.py), or is in the list below with the reason it may go by the path. A new
#   one that is neither fails here. (tests/support/project_reads.py finds them from the source; to see all, with what
#   each reads: python -m tests.support.project_reads [home].)
# Runs with: pytest.

import re

import pytest

from tests.support.project_reads import Finder

NAMES = """It lists names. A listing opens no file, so it waits for no pipe, and goes through no linked folder below the one
it is given; what it finds is read in the tool's jail, or on Haskap's side by a call that is itself checked here."""
OF_HOME = """It lists names, and a run that goes on may at that moment put a link in the place of a folder it is in: a
name that is not the entry's may come out. What is read, copied, written or deleted by one goes through
harness/runtime/anchored.py, which reaches every folder in a home from the home itself, no link followed; or the
folder is one a run is given itself, which it can put nothing in the place of, or one that no run is given."""
OF_PLAN = """It lists names in the configuration folder of a plan's sign-in, in no home, where Claude Code of an
earlier Haskap kept every project's sessions; no run of this one is given it. What is copied by one goes through
harness/runtime/anchored.py from that folder itself, no link followed. (In _from_plan also: its lock file, in a part of
the home that no jail is given to write, no link followed. own_sessions.brought does so in a home too.)"""
MADE = "It is in a folder Haskap is making, or keeps, that no jail is given."
SHARED = "It is the one shared way to read: it asks the open file whether it is a plain one, and in the folder."
GIT = "Haskap's own git folder, which git reads the names of files by; it has so long, and no longer."
COPY = "It reads Haskap's own copy, which no run can write."
RUNS = "It reads what Haskap itself wrote for this run just before, in the run's own folder (not the project)."
JAIL = "It runs in the jail."
PINNED = "It copies pinned files of Haskap's or an installation's."
TOP = "It is in a part of the home that no jail is given to write."
NEW = "It makes a new file only (O_EXCL)."
CHECKED = "It follows no link, waits for no pipe, and asks the open file whether it is a plain one."

# {what is read of: {the reason: the functions, each with how many such calls it has when more than one}}
KNOWN = {
    "project": {
        NAMES: '''
            _shared/claude_project.py _read_agents
            _shared/claude_project.py _read_skills 2
            _shared/injail/project_config.py copilot_hooks
            _shared/injail/project_config.py opencode_parts
            _shared/injail/project_config.py opencode_parts.markdown
            _shared/injail/project_config.py pi_extensions
            _shared/injail/project_config.py pi_resources
            _shared/project_copy.py copy_files
            aide_adapter/runner.py data_dir
            auto_editor_adapter/runner.py media
            auto_editor_adapter/runner.py video
            axe_core_adapter/runner.py pages_in
            bambooai_adapter/runner.py data_files
            bandit_adapter/runner.py _Runner.prepare
            bandit_adapter/runner.py project_baseline
            bandit_adapter/runner.py project_scope
            codex_adapter/own_runs.py project_roles
            crewai_adapter/runner.py _Runner.prepare
            crewai_adapter/runner.py documents_in
            d2_adapter/runner.py sources_in
            docling_adapter/runner.py documents_in
            gpt_researcher_adapter/runner.py documents_in
            graphviz_adapter/runner.py sources_in
            guarddog_adapter/runner.py dependency_files
            guarddog_adapter/runner.py targets
            hyperframes_adapter/runner.py project
            lighthouse_ci_adapter/runner.py _Runner.prepare
            markdownlint_cli2_adapter/runner.py code_files
            markdownlint_cli2_adapter/runner.py option_files
            mermaid_cli_adapter/runner.py markdown_sources
            mermaid_cli_adapter/runner.py sources_in
            motion_canvas_adapter/runner.py project 2
            mutmut_adapter/runner.py _Runner.prepare
            ocrmypdf_adapter/runner.py pdf
            ocrmypdf_adapter/runner.py pdfs
            osv_scanner_adapter/registries.py _go_private
            osv_scanner_adapter/registries.py cargo_registries
            osv_scanner_adapter/registries.py pom_repositories
            osv_scanner_adapter/runner.py _holds
            pandoc_adapter/runner.py sources
            paper_qa_adapter/runner.py papers_in
            paper_qa_adapter/runner.py web_papers_dir
            pdf_math_translate_adapter/runner.py pdfs_in
            roo_cli_adapter/runner.py copy_tools
            roo_cli_adapter/runner.py project_tool_files
            ruff_adapter/runner.py has_config
            ruff_adapter/runner.py has_requires_python
            shellcheck_adapter/runner.py find_scripts
            slidev_adapter/runner.py deck
            spec_kit_adapter/runner.py _Runner.interpret
            strudel_adapter/runner.py pattern
            vale_adapter/runner.py has_dita
            vale_adapter/runner.py prose_files
            vale_adapter/runner.py unread_words
            videolingo_adapter/runner.py media_of
            ''',
        SHARED: '''
            _shared/injail/plain_file.py read_bytes
            ''',
        GIT: '''
            gascity_adapter/runner.py rig_files 2
            ''',
        COPY: '''
            gascity_adapter/own_pack.py _check_scripts 2
            gascity_adapter/own_pack.py _overlay_settings 4
            gascity_adapter/own_pack.py _programs
            gascity_adapter/own_pack.py _take_held 2
            gascity_adapter/own_pack.py _toml
            ''',
        RUNS: '''
            _shared/host_agents.py _json_object
            _shared/host_agents.py copilot_with_hooks
            _shared/host_agents.py gemini_with_hooks
            _shared/host_agents.py kimi_with_hooks
            _shared/host_agents.py kimi_with_skill_dirs
            _shared/host_agents.py prepare
            _shared/host_agents.py safe_write_program
            _shared/host_agents.py without_subagents 4
            claude_code_adapter/runner.py _own
            copilot_cli_adapter/runner.py _Runner._project 2
            ''',
        JAIL: '''
            _shared/injail/claude_project_mcp.py local_md_stub 2
            _shared/injail/claude_project_mcp.py main
            hermes_agent_adapter/surfaces.py acp_connection
            ''',
        PINNED: '''
            _shared/host_agents.py session_spec
            _shared/skills.py link_to
            jcode_adapter/selfdev.py lay_out 2
            ''',
    },
    "home": {
        SHARED: '''
            _shared/injail/plain_file.py read_bytes
            ''',
        TOP: '''
            hermes_agent_adapter/sessions.py _locked
            hermes_agent_adapter/sessions.py copy_db
            hermes_agent_adapter/sessions.py forgotten
            hermes_agent_adapter/sessions.py merge_back
            jcode_adapter/selfdev.py chosen 2
            jcode_adapter/selfdev.py use_build
            ''',
        OF_PLAN: '''
            _shared/own_sessions.py brought
            claude_code_adapter/own_runs.py _bring
            claude_code_adapter/own_runs.py _from_plan
            claude_code_adapter/own_runs.py _only
            claude_code_adapter/own_runs.py _others
            ''',
        MADE: '''
            _shared/own_sessions.py only_of
            _shared/own_sessions.py only_of.copied
            _shared/own_sessions.py others 2
            ''',
        OF_HOME: '''
            _shared/own_sessions.py _files
            _shared/own_sessions.py elsewhere
            claude_code_adapter/own_runs.py plugin_data
            claude_code_adapter/own_runs.py resumed
            claude_code_adapter/own_runs.py session_said
            codex_adapter/own_runs.py _bring 3
            codex_adapter/own_runs.py rollouts
            copilot_cli_adapter/own_runs.py _bring
            jcode_adapter/own_runs.py _bring
            jcode_adapter/own_runs.py settle 2
            kimi_cli_adapter/own_runs.py _bring
            mini_swe_agent_adapter/runner.py _bring 2
            openhands_adapter/own_runs.py _bring
            opencode_adapter/own_runs.py _take
            pi_adapter/own_runs.py _bring
            qwen_code_adapter/own_runs.py _bring 2
            roo_cli_adapter/own_runs.py _bring
            _shared/project_copy.py copy_plugin
            _shared/project_deps.py _prune
            _shared/skills.py link
            copilot_cli_adapter/own_runs.py ended
            copilot_cli_adapter/own_runs.py resumed
            gemini_cli_adapter/own_runs.py _sessions
            gemini_cli_adapter/own_runs.py resumed
            jcode_adapter/ambient.py begin
            jcode_adapter/ambient.py end
            jcode_adapter/replies.py for_cycle
            jcode_adapter/runner.py last_here
            jcode_adapter/runner.py resumed
            jcode_adapter/wakes.py _gather
            jcode_adapter/wakes.py jobs
            kimi_cli_adapter/own_runs.py all_moved
            kimi_cli_adapter/own_runs.py ended
            kimi_cli_adapter/own_runs.py moved
            kimi_cli_adapter/own_runs.py session_of
            paper_qa_adapter/runner.py zotero_cache
            pi_adapter/own_runs.py _file_of 4
            pi_adapter/own_runs.py session_of
            qwen_code_adapter/own_runs.py all_moved
            qwen_code_adapter/own_runs.py ended
            qwen_code_adapter/own_runs.py resumed
            qwen_code_adapter/person.py given
            roo_cli_adapter/own_runs.py newest_task
            shinka_evolve_adapter/runner.py _Runner.prepare
            strix_adapter/runner.py _Runner._view
            strix_adapter/runner.py this_run
            ''',
        RUNS: '''
            _shared/host_agents.py _json_object
            _shared/host_agents.py copilot_with_hooks
            _shared/host_agents.py gemini_with_hooks
            _shared/host_agents.py kimi_with_hooks
            _shared/host_agents.py kimi_with_skill_dirs
            _shared/host_agents.py prepare
            _shared/host_agents.py safe_write_program
            _shared/host_agents.py without_subagents 4
            claude_code_adapter/runner.py _own
            copilot_cli_adapter/runner.py _Runner._project 2
            ''',
        JAIL: '''
            _shared/injail/claude_project_mcp.py local_md_stub 2
            _shared/injail/claude_project_mcp.py main
            ''',
        NEW: '''
            aider_adapter/runner.py _prices
            ''',
        CHECKED: '''
            jcode_adapter/runner.py _read
            ''',
        PINNED: '''
            _shared/host_agents.py session_spec
            _shared/skills.py link_to
            ''',
        COPY: '''
            _shared/gemini_family.py extension
            ''',
    },
}


# Returns: {"<file below adapters> <function>": the calls in it that go by a path}.
def _found(finder: Finder) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in finder.run():
        if not r.shared or not r.within:
            out.setdefault(f"{r.file} {r.function}", []).append(f"line {r.line}: {r.what}")
    return out


# Returns: {"<file below adapters> <function>": how many calls} of the list ``rows``.
def _listed(rows: str) -> dict[str, int]:
    found = [re.fullmatch(r"(\S+ \S+)(?: (\d+))?", row) for row in filter(None, map(str.strip, rows.splitlines()))]
    return {m[1]: int(m[2] or 1) for m in found}


@pytest.mark.parametrize("of", KNOWN)
def test_every_read_is_a_safe_one_or_known(of):
    known = {k: n for rows in KNOWN[of].values() for k, n in _listed(rows).items()}
    found = _found(Finder(of))
    new = {k: v for k, v in found.items() if len(v) > known.get(k, 0)}
    assert not new, ("these go by a path in a folder an agent can write: read through plain_file (within=...), copy "
                     f"through project_copy, or add them to KNOWN with the reason: {new}")
    gone = {k: n for k, n in known.items() if len(found.get(k, ())) < n}
    assert not gone, f"KNOWN names more than there is: {gone}"


# Harness itself gives these the entry's home (the adapter's hook of that name: harness/entries/schedules.py).
FROM_HARNESS = {"jcode_adapter/wakes.py jobs"}


# That the reasons are true: what is said to be in an entry's home gets its folder from homes.home(), and from
# nowhere else that runs share; what is in a plan's configuration folder is said to be.
def test_a_folder_is_where_the_reason_says():
    homes, plan = _found(Finder("own home")), _found(Finder("plan"))
    assert not {k for k in _listed(KNOWN["home"][OF_HOME]) if k not in homes and k not in FROM_HARNESS}
    assert set(_listed(KNOWN["home"][OF_PLAN])) == set(plan)


# That it finds one: by the project's own name, through another function, a loop, an attribute and a return.
@pytest.mark.parametrize("read, seen", [
    ("(ctx.workspace / 'a.json').read_text()", True), ("open(ctx.workspace / 'a.json')", True),
    ("helper(ctx.workspace)", True), ("[p.read_bytes() for p in ctx.workspace.glob('*')]", True),
    ("shutil.copyfile(place(ctx.workspace), ctx.scratch / 'b')", True), ("sqlite3.connect(ctx.workspace / 'a.db')", True),
    ("json.load(open(str(ctx.workspace) + '/a'))", True), ("plain_file.read_text(ctx.workspace / 'a')", True),
    ("plain_file.read_text(ctx.workspace / 'a', within=ctx.workspace)", False), ("(ctx.scratch / 'a').read_text()", False),
    ("(ctx.workspace / 'a').exists()", False)])
def test_a_new_one_is_found(read, seen):
    source = ("import json, shutil, sqlite3\nfrom pathlib import Path\nfrom adapters._shared.injail import plain_file\n"
              "def place(folder):\n    for name in ('a', 'b'):\n        at = Path(folder) / name\n        if at.exists():\n"
              "            return at\n"
              "def helper(folder):\n    return json.loads(place(folder).read_text())\n"
              f"class Runner:\n    def prepare(self, ctx):\n        got = {read}\n        return got\n")
    assert bool(_found(Finder("project", {"new_adapter/runner.py": source}))) is seen
