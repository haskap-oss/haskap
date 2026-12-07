# harness/catalog/enforcement.py
# Purpose: The tools a built-in agent profile may list, the capabilities a person may give their
#   own agent, and the model tables read from models.yaml.
# Used by: harness.catalog, harness.catalog.custom, harness.catalog.protocols,
#   harness.haskap_agents.catalog_view, harness.haskap_agents.planner, and 13 other modules; tests.
#
# A profile (harness/catalog/profiles/*.yaml) is data: Haskap's own agent (spec), the Safety
# checker's model chain (risk-checker), and the built-in profiles a person's saved agent may start
# from (harness.catalog.custom.TEMPLATES) and is ranked by. Nothing runs a profile's tool list
# any more: a saved agent runs as a host agent's turn, whose runner narrows its own tools to the
# agent's capabilities (adapters/claude_code_adapter/runner.py BY_CAPABILITY,
# harness.entries.run). Each base (BASES) states the most a profile on it may list, so a
# profile file cannot give a copy of itself more than its base allows.
#
# The model tables (model_info() and the plan functions) are filled once from
# harness/catalog/models.yaml through harness.catalog.capabilities. No model,
# network or SDK imports.

from __future__ import annotations

from dataclasses import dataclass

# Tools a built-in profile may list, by what each one stands for.
TOOLS: dict[str, str] = {
    "finish": "Returns its structured answer. No other effect.",
    "file_viewer": "Reads files in its workspace.",
    "file_editor": "Reads and edits files in its workspace.",
    "terminal": "Runs commands in its workspace.",
    "task_list": "Keeps its own checklist.",
    "browser": "Opens, clicks, types in and screenshots the application under test.",
    "closer_view": "Shows part of a screenshot the harness already took, cut from its "
                   "full-resolution capture.",
    "web_search": "Searches the web through Haskap's search.",
    "fetch_url": "Reads public web pages. Private and local addresses are refused.",
    "run_records": "Reads this run's own records. Changes nothing.",
    "project_context": "Searches, or reads one item of, what other conversations of the same "
                       "project said and found, from Haskap's local index. Changes nothing "
                       "and never searches the web.",
    "test_runner": "Runs the repository's tests, or some of them, and reports counts and each "
                   "failure's place.",
    "code_search": "Searches the code in its copy for text or a regular expression. Changes "
                   "nothing.",
    "git_history": "Reads its copy's git history: log, blame and past commits. Changes nothing.",
    "documents": "Reads PDF, Word, OpenDocument, spreadsheet, CSV and plain text files in its "
                 "copy. Changes nothing.",
    "data_query": "Runs read-only SQL queries over CSV files and SQLite databases in its copy. "
                  "Changes nothing.",
    "charts": "Draws line, bar, scatter and histogram charts from data it gives, as PNG or SVG "
              "files in its working copy.",
}

# Model capabilities a profile can require. A model's are its ``caps`` in
# harness/catalog/models.yaml (``model_info``), checked by
# harness.providers.availability.
CAPABILITIES: dict[str, str] = {
    "tool_calls": "Calls tools and returns structured output.",
    "vision": "Accepts images in a request.",
}


# The base of a built-in profile: its role (a harness.models.Role value), the most tools a
# profile on it may list, the host programs a copy of it needs (checked before a run starts),
# where it takes part ("team": a profile a saved agent may start from; "before": Haskap's
# conversation; "unused": no saved agent starts from it), and whether a copy of it may be given
# Web access (``web_when_allowed``). Frozen.
@dataclass(frozen=True)
class Executor:
    role: str
    tools: frozenset[str]
    host_needs: frozenset[str] = frozenset()
    availability: str = "team"
    web_when_allowed: bool = False


# The tools Web access stands for: web search, and the page reader with it.
WEB_WHEN_ALLOWED = frozenset({"web_search", "fetch_url"})


_AGENT_TOOLS = frozenset({"terminal", "file_editor", "task_list", "finish"})
# The developer tools: the reading ones, and the test runner.
_DEV_READ_TOOLS = frozenset({"code_search", "git_history"})
_DEV_TOOLS = _DEV_READ_TOOLS | {"test_runner"}
# The document, data and chart tools: the reading ones, and charts.
_DOC_READ_TOOLS = frozenset({"documents", "data_query"})
_DOC_TOOLS = _DOC_READ_TOOLS | {"charts"}

BASES: dict[str, Executor] = {
    "spec": Executor(
        role="spec",
        tools=(frozenset({"file_viewer", "project_context", "finish"}) | _DEV_READ_TOOLS
               | _DOC_READ_TOOLS),
        availability="before", web_when_allowed=True),
    "research": Executor(
        role="rnd_compare", tools=frozenset({"file_viewer", "web_search", "fetch_url", "finish"})),
    "build": Executor(
        role="builder", tools=_AGENT_TOOLS | _DEV_TOOLS | _DOC_TOOLS,
        host_needs=frozenset({"bubblewrap", "git"}), web_when_allowed=True),
    "review_security": Executor(
        role="security_reviewer", tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        host_needs=frozenset({"bubblewrap"}), web_when_allowed=True),
    "review_design": Executor(
        role="architecture_reviewer", tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        host_needs=frozenset({"bubblewrap"}), web_when_allowed=True),
    "coordinate": Executor(
        role="synthesizer", tools=frozenset({"finish"}), web_when_allowed=True),
    # The Safety checker (harness.runtime.risk_checker): a bounded, no-tools call; only its
    # model chain is read from its profile.
    "risk_check": Executor(
        role="risk_checker", tools=frozenset({"finish"}), availability="unused"),
    "evaluate": Executor(
        role="evaluator", tools=frozenset({"file_viewer", "run_records", "finish"}) | _DEV_READ_TOOLS,
        web_when_allowed=True),
    "test_engineer": Executor(
        role="test_engineer", tools=_AGENT_TOOLS | {"test_runner"},
        host_needs=frozenset({"bubblewrap", "git"}), web_when_allowed=True),
    "documentation": Executor(
        role="documentation", tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        host_needs=frozenset({"bubblewrap"}), web_when_allowed=True),
    "browser_acceptance": Executor(
        role="browser_acceptance", tools=frozenset({"browser", "finish"}),
        host_needs=frozenset({"bubblewrap", "chrome", "playwright"}), web_when_allowed=True),
    "visual_inspector": Executor(
        role="visual_inspector", tools=frozenset({"closer_view", "finish"}),
        host_needs=frozenset({"bubblewrap", "chrome", "playwright"}), web_when_allowed=True),
}


# ------------------------------------------------------------------ selectable capabilities

# One thing a person may let a custom agent do. tools are TOOLS ids; a capability with none
# changes what Haskap gives the agent (brief items, images) instead. requires are capabilities
# it needs; host_needs are host programs
# (checked before a run starts); needs_model are model capabilities (CAPABILITIES) it adds.
# in_editor is false for a capability that belongs to a security context only (the built-in
# Attacker), so it is not offered as a general selectable tool in the ordinary agent editor
# (capability_catalogue); it stays valid for the agents that carry it.
@dataclass(frozen=True)
class Capability:
    group: str
    label: str
    summary: str
    tools: tuple[str, ...]
    default: bool = False
    requires: tuple[str, ...] = ()
    host_needs: tuple[str, ...] = ()
    needs_model: tuple[str, ...] = ()
    in_editor: bool = True


# The groups a page lists capabilities under, in order.
CAPABILITY_GROUPS = ("Read", "Change", "Run", "Web", "Project", "See", "Documents")

# What a custom agent may be given, by id (closed vocabulary). When a saved agent runs (a host
# agent's turn, harness.host.graph), its capabilities narrow the host agent's own built-in tools
# (adapters/claude_code_adapter/runner.py BY_CAPABILITY: Read files, Search code, Edit files, Run
# commands and Run tests, every other built-in tool refused by name), and a runner that cannot
# narrow its tools never runs one (harness.entries.run); Edit files decides whether it works in
# the run's working copy or a copy of its own, and Read files whether that copy holds the work
# (harness.host.saved_agents); Web access whether the run gives it Haskap's search and page
# reader (harness.entries.run); See images that only models which read images are used
# (harness.providers.availability). Every turn stays under the run's sandbox, command check and
# approvals. Downloads is a separate agent setting, not a capability. Each summary is one plain
# line for the agent editor.
CAPABILITIES_SELECTABLE: dict[str, Capability] = {
    "read_files": Capability(
        "Read", "Read files", "Opens and reads files and archives in its own copy of the work.",
        ("file_viewer",), default=True),
    "code_search": Capability(
        "Read", "Search code", "Searches its copy's code for text or a pattern.",
        ("code_search",), requires=("read_files",)),
    "git_history": Capability(
        "Read", "Read git history", "Reads its copy's git log, blame and past commits.",
        ("git_history",), requires=("read_files",)),
    "edit_files": Capability(
        "Change", "Edit files", "Changes files in its own working copy.", ("file_editor",),
        requires=("read_files",)),
    "run_commands": Capability(
        "Run", "Run commands", "Runs commands in its own copy; package installs work, other "
        "network does not.", ("terminal", "task_list"),
        requires=("read_files",), host_needs=("bubblewrap",)),
    "run_tests": Capability(
        "Run", "Run tests", "Runs the repository's tests and reports which failed and where. "
        "Haskap still runs its own checks.", ("test_runner",), requires=("read_files",)),
    "web_access": Capability(
        "Web", "Web access", "Searches the web and reads public web pages, when Settings and "
        "the run allow it.", ("web_search", "fetch_url")),
    "project_context": Capability(
        "Project", "Project context", "Gets what the project's other conversations found, "
        "when the project shares context.", (), default=True),
    "run_records": Capability(
        "Project", "Run records", "Reads this run's own records.", ("run_records",)),
    "see_images": Capability(
        "See", "See images", "Is shown images: screenshots, renders and closer views.",
        ("closer_view",), needs_model=("vision",)),
    "browser": Capability(
        "See", "Use the app in a browser", "Opens and uses the application under test in a "
        "fresh browser.", ("browser",),
        requires=("see_images",), host_needs=("chrome", "playwright")),
    "read_documents": Capability(
        "Documents", "Read documents", "Reads PDF, Word and spreadsheet files in its copy.",
        ("documents",), requires=("read_files",), host_needs=("documents",)),
    "query_data": Capability(
        "Documents", "Query data", "Runs read-only SQL on CSV files and SQLite databases in its "
        "copy.", ("data_query",), requires=("read_files",)),
    "make_charts": Capability(
        "Documents", "Make charts", "Draws charts from data as PNG or SVG files in its working "
        "copy.", ("charts",), requires=("edit_files",)),
    "attack_app": Capability(
        "Run", "Probe the started app", "Lets its commands reach only the copy of the "
        "application Haskap started on this computer, to test it for weaknesses.", (),
        requires=("run_commands",), in_editor=False),
}

# Returns: The capability catalogue the agent editor offers, in CAPABILITY_GROUPS order:
#   [{"id", "group", "label", "summary", "default", "requires", "host_needs", "needs_model"}].
#   A security-only capability (Capability.in_editor false, the Attacker's attack_app) is left
#   out: it is not a general selectable tool, only carried by the agents of the Test security
#   workflow.
def capability_catalogue() -> list[dict]:
    rank = {g: i for i, g in enumerate(CAPABILITY_GROUPS)}
    out = []
    for cid, c in sorted(((cid, c) for cid, c in CAPABILITIES_SELECTABLE.items() if c.in_editor),
                         key=lambda kv: rank.get(kv[1].group, len(rank))):
        out.append({"id": cid, "group": c.group, "label": c.label, "summary": c.summary,
                    "default": c.default, "requires": list(c.requires),
                    "host_needs": list(c.host_needs), "needs_model": list(c.needs_model)})
    return out


# Returns: The capabilities that give what a built-in profile's tools are (the profile as a
#   template): its tools' capabilities, Web access when it may search
#   (Executor.web_when_allowed), with Downloads inherited separately from the profile,
#   project context when context (its role is given the task's project context), and See
#   images when needs holds vision.
def capabilities_of_tools(tools, *, web: bool = False, needs=(),
                          context: bool = True) -> frozenset[str]:
    have = set(tools)
    out = {cid for cid, c in CAPABILITIES_SELECTABLE.items()
           if c.tools and set(c.tools) & have and cid != "read_files"}
    if have & {"file_viewer", "file_editor"}:
        out.add("read_files")
    if web or have & WEB_WHEN_ALLOWED:
        out.add("web_access")
    if "vision" in needs:
        out.add("see_images")
    if context:
        out.add("project_context")
    return frozenset(out)


# Returns: Everything models.yaml records for a model itself (caps, source and,
#   where documented, context and underlying); {} when unknown. What it can do
#   on a particular connection is harness.catalog.capabilities.capability().
def model_info(model: str) -> dict:
    _capability_table()
    return dict(_INFO.get(model, {}))


# Returns: A model's recorded name (model_info), else its reference without its connection.
def model_name(ref: str) -> str:
    return str(model_info(ref).get("name") or ref.split("/", 1)[-1])


# Returns: Every model models.yaml records, sorted.
def known_models() -> list[str]:
    return sorted(_capability_table())


# Returns: The membership tiers models.yaml records for a connection (plans),
#   by ladder, lowest first; {} when none.
def plan_ladders(route_id: str) -> dict[str, list[str]]:
    _capability_table()
    return {k: list(v) for k, v in (PLANS.get(route_id) or {}).items()}


# Returns: The lowest tier on each ladder that has the connection at all
#   (models.yaml plan_entry), by ladder; {} when not recorded.
def plan_entry(route_id: str) -> dict[str, str]:
    _capability_table()
    return dict(PLAN_ENTRY.get(route_id) or {})


_TABLE: dict[str, tuple[str, ...]] = {}
_INFO: dict[str, dict] = {}
SOURCES: dict[str, str] = {}
PLANS: dict[str, dict[str, tuple[str, ...]]] = {}
PLAN_ENTRY: dict[str, dict[str, str]] = {}
# The client listing the tables were filled with (client_models.token).
_LISTED: dict = {}


# Fills the module's model tables from models.yaml once (capabilities.raw()):
# _TABLE, _INFO, SOURCES, PLANS and PLAN_ENTRY.
# Returns: {model: caps}.
def _capability_table() -> dict[str, tuple[str, ...]]:
    from harness.providers import client_models

    if _TABLE and _LISTED.get("token") != client_models.token():
        # The models a connection's client lists changed (client_models.additions):
        # read again, so a listed model is a known one.
        _TABLE.clear()
        _INFO.clear()
    if not _TABLE:
        # The provider capability registry's one reading of models.yaml, with the
        # models the connections' clients list.
        from harness.catalog import capabilities

        _LISTED["token"] = client_models.token()
        raw = capabilities.raw()
        added = client_models.additions()
        if added:
            merged = dict(raw.get("models") or {})
            for k, v in added.items():
                had = merged.get(k)
                merged[k] = ({**had, "served_on": {**(had.get("served_on") or {}),
                                                   **v["served_on"]}}
                             if isinstance(had, dict) else v)
            raw = {**raw, "models": merged}
        SOURCES.update({str(k): str(v) for k, v in (raw.get("sources") or {}).items()})
        for route, ladders in (raw.get("plans") or {}).items():
            if isinstance(ladders, dict):
                PLANS[str(route)] = {str(n): tuple(str(t) for t in (ts or ()))
                                     for n, ts in ladders.items() if isinstance(ts, list)}
        for route, entry_ in (raw.get("plan_entry") or {}).items():
            if isinstance(entry_, dict):
                PLAN_ENTRY[str(route)] = {str(k): str(v) for k, v in entry_.items() if v}
        for k, v in (raw.get("models") or {}).items():
            entry = dict(v) if isinstance(v, dict) else {"caps": list(v or ())}
            entry["caps"] = tuple(entry.get("caps") or ())
            _INFO[str(k)] = entry
            _TABLE[str(k)] = entry["caps"]
    return _TABLE
