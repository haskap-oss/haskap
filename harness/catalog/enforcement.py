# harness/catalog/enforcement.py
# Purpose: What each execution path can do, and what enforces it.
# Used by: harness.agents.roles, harness.agents.sdk_stages, harness.providers.availability,
#   harness.providers.connections, harness.providers.quota, and 14 other modules.
#
# A profile (harness/catalog/profiles/*.yaml) is data: it names an executor and
# asks for tools and permissions. This module is the part a profile cannot
# change. Each executor states the most it can provide, and a profile that asks
# for more is refused when the catalog loads. The restrictions a person reads
# on the agent's page are computed here from the tools and the environment,
# never taken from a profile's own text, so a profile cannot describe itself as
# more contained than it is. A permission is something an executor implements;
# adding one means writing the code that grants and confines it.
#
# The model tables (model_info() and the plan functions) are filled once from
# harness/catalog/models.yaml through harness.catalog.capabilities. No model,
# network or SDK imports.

from __future__ import annotations

from dataclasses import dataclass, field

# Tools an agent can be given, by what each one lets it do.
TOOLS: dict[str, str] = {
    "finish": "Returns its structured answer. No other effect.",
    "file_viewer": "Reads files in its workspace.",
    "file_editor": "Reads and edits files in its workspace.",
    "terminal": "Runs commands in its workspace.",
    "task_list": "Keeps its own checklist.",
    "browser": "Opens, clicks, types in and screenshots the application under test.",
    "closer_view": "Shows part of a screenshot the harness already took, cut from its "
                   "full-resolution capture.",
    "web_search": "Searches the web through the run's search route: its own subscription's "
                  "search (included in that plan's usage), a separately selected "
                  "subscription's, or paid Kimi Platform search when selected for the run "
                  "($0.002 for each search that returns results, charged to the run's API "
                  "spending limit).",
    "fetch_url": "Reads public web pages. Free. Private and local addresses are refused.",
    "run_records": "Reads this run's own records (its state, measurements, sources and "
                   "results, and those of the runs it continues), by reference. Changes "
                   "nothing.",
    "project_context": "Searches, or reads one item of, what other conversations of the same "
                       "project said and found, from Haskap's local index. Changes nothing "
                       "and never searches the web.",
    "cad_view": "Shows the submitted CAD model in a 3D viewer (views, parts, sections, "
                "picking) and measures it exactly with the CAD kernel; it cannot change the "
                "model.",
    "cad_modeling": "Runs, measures, renders and exports CAD models from Python source in its "
                    "working copy with the CAD tools, each run a new confined process, and "
                    "looks things up in the local CAD reference.",
    "test_runner": "Runs the repository's tests, or some of them, confined, and reports counts "
                   "and each failure's place. Its own run, never Haskap's check.",
    "code_search": "Searches the code in its copy for text or a regular expression. Changes "
                   "nothing.",
    "git_history": "Reads its copy's git history: log, blame and past commits. Changes nothing.",
    "documents": "Reads PDF, Word, OpenDocument, spreadsheet, CSV and plain text files in its "
                 "copy (Haskap's also the conversation's attached files), each call a "
                 "new confined process. Changes nothing.",
    "data_query": "Runs read-only SQL queries over CSV files and SQLite databases in its copy "
                  "(Haskap's also the conversation's attached files), each call a new "
                  "confined process. Changes nothing.",
    "charts": "Draws line, bar, scatter and histogram charts from data it gives, as PNG or SVG "
              "files in its working copy.",
}

# The short names a page lists a profile's tools by.
TOOL_LABELS: dict[str, str] = {
    "finish": "Answer", "file_viewer": "File viewer", "file_editor": "file editor",
    "terminal": "Terminal", "task_list": "task list", "browser": "Browser",
    "closer_view": "Closer views of its screenshots", "web_search": "Web search",
    "fetch_url": "web page reader", "run_records": "the run's own records",
    "project_context": "project context", "cad_view": "the 3D CAD viewer",
    "cad_modeling": "the CAD tools", "test_runner": "test runner", "code_search": "code search",
    "git_history": "git history", "documents": "document reader", "data_query": "data queries",
    "charts": "charts",
}

# Permissions a profile can request. Each is implemented by an executor.
PERMISSIONS: dict[str, str] = {
    "read_task": "Reads the task it is sent.",
    "read_repository": "Reads the repository.",
    "write_worktree": "Changes files in its own working copy.",
    "write_test_files": "Adds test files in its own working copy.",
    "write_docs": "Changes Markdown documentation (*.md) in its own copy of the candidate.",
    "run_commands": "Runs commands.",
    "browse_app": "Uses the application under test in a browser.",
    "view_screenshots": "Is shown screenshots the harness took.",
    "read_candidates": "Reads candidates, reviews and check results it is sent.",
    "use_web": "Reads public web pages and searches the web. What it reads cannot change its "
               "instructions or permissions.",
}

# Model capabilities a profile can require. A model's are its ``caps`` in
# harness/catalog/models.yaml (``model_info``), checked by
# harness.providers.availability. The SDK separately consults litellm's model
# table before it sends an image (an unsupported image is dropped silently),
# so harness.agents.roles.use_prices registers the recorded capabilities there.
CAPABILITIES: dict[str, str] = {
    "tool_calls": "Calls tools and returns structured output.",
    "vision": "Accepts images in a request.",
}

AUTHORITY: dict[str, str] = {
    "none": "Decides nothing.",
    "advisory": "Its findings are recorded and passed on. They change no candidate's standing.",
    "blocking": "A failure it records makes the candidate ineligible for selection.",
    "selects": "Chooses among eligible candidates, within rules in code.",
    "produces": "Produces a candidate, which is checked and reviewed before it can be selected.",
    "scores": "Scores work against criteria it cannot change; Haskap applies the thresholds.",
}

ENVIRONMENTS: dict[str, str] = {
    "none": "No workspace: it reasons over the text it is sent.",
    "repository_readonly": "The repository, read-only.",
    "worktree": "Its own working copy of the repository.",
    "snapshot": "Its own copy of the candidate, without history or author.",
    "browser": "A fresh browser profile and a copy of the application under test, in a "
               "sandbox with no network except its own loopback.",
    "artifact": "A read-only copy of the work it judges, and the records Haskap points it to.",
    "docs_copy": "Its own copy of the candidate's files, without git history; only the Markdown "
                 "files it changes are taken back.",
}


# One execution path in the engine: the engine role it runs as (a
# harness.models.Role value), the budget stage it spends from, its environment,
# and the most it can provide (tools, permissions, authority kinds). Frozen.
@dataclass(frozen=True)
class Executor:
    role: str
    stage: str
    environment: str
    tools: frozenset[str]
    permissions: frozenset[str]
    authority: frozenset[str]
    # Host programs the path needs, checked before a run starts.
    host_needs: frozenset[str] = frozenset()
    # Where a profile on this path takes part: in a run's team, in the
    # conversation before it, or not in runs started from a conversation.
    availability: str = "team"
    # A specialist stage spends from a share of the run threshold rather than
    # from a threshold the spending plan sets.
    specialist: bool = False
    implemented: bool = True
    notes: tuple[str, ...] = field(default_factory=tuple)
    # Web search (and the page reader with it) given only in a run whose
    # search permissions let this agent search (``WEB_WHEN_ALLOWED``;
    # harness.research.search_policy): its profile's Web search, the run's
    # level and Settings decide, never the profile's own tool list.
    web_when_allowed: bool = False


# What an agent on a ``web_when_allowed`` path is given when the run lets it
# search: web search, and the page reader when the permission's fetch rule
# allows it. Nothing else.
WEB_WHEN_ALLOWED = frozenset({"web_search", "fetch_url"})
# The roles whose verdicts and scores must stay their own: what they search is
# kept from the builders (harness.research.evidence).
INDEPENDENT_ROLES = frozenset({"security_reviewer", "architecture_reviewer", "evaluator"})


_AGENT_TOOLS = frozenset({"terminal", "file_editor", "task_list", "finish"})
# The developer tools a built-in profile may list (harness.agents.roles.builtin_dev_tools):
# the reading ones on every path that reads the repository or a candidate, the test runner
# only on the paths whose role runs the repository's code anyway (the builder's, the test
# engineer's).
_DEV_READ_TOOLS = frozenset({"code_search", "git_history"})
_DEV_TOOLS = _DEV_READ_TOOLS | {"test_runner"}
# The document, data and chart tools a built-in profile may list
# (harness.agents.roles.builtin_document_tools): the builder's; the reading ones are the Task
# Planner's too, for the conversation's attached files.
_DOC_READ_TOOLS = frozenset({"documents", "data_query"})
_DOC_TOOLS = _DOC_READ_TOOLS | {"charts"}

EXECUTORS: dict[str, Executor] = {
    "conversation.spec": Executor(
        role="spec", stage="spec", environment="repository_readonly",
        # project_context only in a turn whose conversation shares project
        # context and has planning requests to spare
        # (harness.context.planner_context).
        tools=(frozenset({"file_viewer", "project_context", "finish"}) | _DEV_READ_TOOLS
               | _DOC_READ_TOOLS),
        permissions=frozenset({"read_task", "read_repository"}),
        # Before any run: a conversation turn's own permission decides
        # (harness.research.planner_search), never paid search.
        authority=frozenset({"none"}), availability="before", web_when_allowed=True),
    "planner": Executor(
        role="planner", stage="plan", environment="repository_readonly",
        tools=frozenset({"file_viewer", "finish"}),
        permissions=frozenset({"read_task", "read_repository"}),
        authority=frozenset({"none"}), availability="unused"),
    "pipeline.research": Executor(
        role="rnd_compare", stage="compare", environment="repository_readonly",
        tools=frozenset({"file_viewer", "web_search", "fetch_url", "finish"}),
        permissions=frozenset({"read_task", "read_repository", "use_web"}),
        authority=frozenset({"none"})),
    "pipeline.build": Executor(
        role="builder", stage="build", environment="worktree",
        tools=_AGENT_TOOLS | _DEV_TOOLS | _DOC_TOOLS,
        permissions=frozenset({"read_task", "read_repository", "write_worktree",
                               "run_commands"}),
        authority=frozenset({"produces"}), host_needs=frozenset({"bubblewrap", "git"}),
        web_when_allowed=True),
    "writing.author": Executor(
        role="builder", stage="build", environment="worktree",
        tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        permissions=frozenset({"read_task", "read_repository", "write_worktree", "run_commands"}),
        authority=frozenset({"produces"}), host_needs=frozenset({"bubblewrap", "git", "tectonic"}),
        web_when_allowed=True),
    "writing.illustrator": Executor(
        role="builder", stage="build", environment="worktree",
        tools=_AGENT_TOOLS | _DEV_READ_TOOLS | frozenset({"charts"}),
        permissions=frozenset({"read_task", "read_repository", "write_worktree", "run_commands"}),
        authority=frozenset({"produces"}),
        host_needs=frozenset({"bubblewrap", "git", "diagrams"}), web_when_allowed=True),
    "pipeline.review.security": Executor(
        role="security_reviewer", stage="review", environment="snapshot",
        tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        permissions=frozenset({"read_task", "read_candidates", "run_commands"}),
        authority=frozenset({"blocking"}), host_needs=frozenset({"bubblewrap"}),
        web_when_allowed=True),
    "pipeline.review.design": Executor(
        role="architecture_reviewer", stage="review", environment="snapshot",
        tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        permissions=frozenset({"read_task", "read_candidates", "run_commands"}),
        authority=frozenset({"blocking"}), host_needs=frozenset({"bubblewrap"}),
        web_when_allowed=True),
    "pipeline.coordinate": Executor(
        role="synthesizer", stage="synthesize", environment="none",
        tools=frozenset({"finish"}), permissions=frozenset({"read_task", "read_candidates"}),
        authority=frozenset({"selects"}), web_when_allowed=True),
    "pipeline.dependency": Executor(
        role="dependency_check", stage="dependency_check", environment="none",
        tools=frozenset({"finish"}), permissions=frozenset({"read_candidates"}),
        authority=frozenset({"blocking"}), web_when_allowed=True),
    # A bounded, no-tools call from the runtime's pre-command/download hooks.
    # It is not a team step and never runs through a parent role's ledger.
    "runtime.risk_checker": Executor(
        role="risk_checker", stage="risk_check", environment="none",
        tools=frozenset({"finish"}), permissions=frozenset(),
        authority=frozenset({"blocking"}), availability="unused"),
    "pipeline.escalation": Executor(
        role="escalation", stage="escalate", environment="none",
        tools=frozenset({"finish"}), permissions=frozenset({"read_candidates"}),
        authority=frozenset({"none"}), web_when_allowed=True),
    # The evaluator of a loop workflow (harness.loop): one call per judgement,
    # in a read-only copy of what it judges.
    "pipeline.evaluate": Executor(
        role="evaluator", stage="evaluate", environment="artifact",
        tools=frozenset({"file_viewer", "run_records", "finish"}) | _DEV_READ_TOOLS,
        permissions=frozenset({"read_task", "read_candidates"}),
        authority=frozenset({"scores"}), web_when_allowed=True),
    "specialist.test_engineer": Executor(
        role="test_engineer", stage="test_design", environment="worktree",
        tools=_AGENT_TOOLS | {"test_runner"},
        permissions=frozenset({"read_task", "read_repository", "write_test_files",
                               "run_commands"}),
        authority=frozenset({"advisory"}), host_needs=frozenset({"bubblewrap", "git"}),
        specialist=True, web_when_allowed=True),
    # The Documentation role: after a builder, in its own copy of
    # the candidate, when the documentation rule holds for the change
    # (harness.specialists.documentation).
    "specialist.documentation": Executor(
        role="documentation", stage="document", environment="docs_copy",
        tools=_AGENT_TOOLS | _DEV_READ_TOOLS,
        permissions=frozenset({"read_task", "read_repository", "write_docs", "run_commands"}),
        authority=frozenset({"advisory"}), host_needs=frozenset({"bubblewrap"}),
        specialist=True, web_when_allowed=True),
    "specialist.browser_acceptance": Executor(
        role="browser_acceptance", stage="acceptance", environment="browser",
        tools=frozenset({"browser", "finish"}),
        permissions=frozenset({"read_task", "browse_app"}),
        authority=frozenset({"advisory", "blocking"}),
        host_needs=frozenset({"bubblewrap", "chrome", "playwright"}), specialist=True,
        web_when_allowed=True),
    "specialist.visual_inspector": Executor(
        role="visual_inspector", stage="inspection", environment="browser",
        tools=frozenset({"closer_view", "finish"}),
        permissions=frozenset({"read_task", "view_screenshots"}),
        authority=frozenset({"advisory"}),
        host_needs=frozenset({"bubblewrap", "chrome", "playwright"}), specialist=True,
        web_when_allowed=True),
}


# One sentence about a limit and what holds it. enforced is False for a limit
# that is only a matter of what the agent is told or shown: withholding
# context is not isolation, and is never called that.
@dataclass(frozen=True)
class Restriction:
    what: str
    by: str
    enforced: bool = True

    # Returns: The restriction as a dict.
    def record(self) -> dict:
        return {"what": self.what, "by": self.by, "enforced": self.enforced}


# Returns: What confines an agent on this path with these tools, as
#   Restriction sentences naming the code that holds each. Computed from the
#   executor and tools only, so what a profile says about itself does not
#   enter; network is whether its effective Downloads value is Open
#   (harness.runtime.terminal_net).
def restrictions(executor: Executor, tools: frozenset[str], *,
                 network: bool = False) -> list[Restriction]:
    out: list[Restriction] = []
    shell = "terminal" in tools
    edits = "file_editor" in tools
    env = executor.environment
    if "fetch_url" in tools:
        out.append(Restriction("Fetches only public http and https addresses: private, "
                               "loopback and link-local addresses, and redirects to them, are "
                               "refused, and each page is capped in size and time.",
                               "the fetch guard (harness.research.fetch)"))
        out.append(Restriction("Web content reaches it marked as untrusted reference material.",
                               "the research tools' framing (harness.research.tools); a label, "
                               "not isolation", enforced=False))
    if "web_search" in tools:
        out.append(Restriction("A paid search (Kimi Platform, only when selected for the run) is "
                               "admitted against the run's API spending limit before it is sent "
                               "and charged when billed.",
                               "the run's ledger (harness.research.run, harness.record.budget)"))
    if executor.web_when_allowed and not tools & WEB_WHEN_ALLOWED \
            and executor.availability == "before":
        out.append(Restriction("Has web search, and the page reader with it, only in a turn its "
                               "Web search setting lets search (On, or Auto when the person asks "
                               "for current outside information), never paid search; its "
                               "searches count against one limit per conversation, are recorded "
                               "with the turn, and results reach it marked as untrusted.",
                               "the conversation's search permission and research tools "
                               "(harness.research.planner_search, harness.research.run)"))
    elif executor.web_when_allowed and not tools & WEB_WHEN_ALLOWED:
        out.append(Restriction("Has web search, and the page reader with it, only in a run whose "
                               "search permissions let it search (its profile's Web search On, "
                               "or Auto when the task needs it); then its searches count "
                               "against the run's search limit, its queries are recorded, and "
                               "results reach it marked as untrusted.",
                               "the run's kept search permissions and research tools "
                               "(harness.research.search_policy, harness.research.run)"))
        if executor.role in INDEPENDENT_ROLES:
            out.append(Restriction("What it searches is never handed to a builder or to a later "
                                   "phase.", "the evidence hand-off (harness.research.evidence)"))
    if not tools - {"finish"}:
        out.append(Restriction("Has no tools besides returning its answer.",
                               "the agent builder (harness.agents.roles)"))
    if tools & {"file_viewer"} and not edits:
        out.append(Restriction("Can only view files; no edits or commands.",
                               "the path guard (harness.runtime.pathguard)"))
    if shell or edits:
        where = {"worktree": "its own working copy and a scratch directory",
                 "snapshot": "its own snapshot of the candidate and a scratch directory",
                 "docs_copy": "its own copy of the candidate and a scratch directory"}.get(env, env)
        out.append(Restriction(f"Writes only in {where}.",
                               "Landlock and bubblewrap (harness.runtime.confine, sandbox)"))
        out.append(Restriction("Tool calls that name CI, deployment, auth or credential paths "
                               "are refused.", "the path guard (harness.runtime.pathguard)"))
        out.append(Restriction("Provider keys and the GitHub token are not in its environment.",
                               "the egress proxy and environment allow-list "
                               "(harness.runtime.proxy, run_env)"))
    if executor.role in ("builder", "test_engineer"):
        out.append(Restriction("The final checks refuse any change to protected paths.",
                               "the gate (harness.decide.gate)"))
    if executor.role == "test_engineer":
        out.append(Restriction("Its commit may only add test files; one that changes any other "
                               "file is rejected.", "the harness (harness.specialists.runners)"))
    if executor.role == "documentation":
        out.append(Restriction("Its file editor may change Markdown files (*.md) and nothing "
                               "else, and a shell command that names another file in its copy "
                               "as what it writes is refused.",
                               "the path guard (harness.runtime.pathguard)"))
        out.append(Restriction("Only the Markdown files it changed are taken back into the "
                               "candidate; a change to an existing file that is not Markdown "
                               "rejects its whole contribution, and a new file that is not "
                               "Markdown is left out.",
                               "the harness (harness.specialists.documentation)"))
        out.append(Restriction("The final checks refuse any change to protected paths.",
                               "the gate (harness.decide.gate)"))
    if env == "snapshot":
        out.append(Restriction("Not told who built the candidate or what the other review said.",
                               "packet scrubbing (harness.review.blind)"))
        out.append(Restriction("Its snapshot has no git history or branch names.",
                               "snapshot preparation (harness.review.snapshot)"))
    if env == "browser":
        out.append(Restriction("Its browser can reach only the application under test: the "
                               "sandbox has no network besides its own loopback.",
                               "bubblewrap --unshare-net (harness.specialists.browser)"))
        out.append(Restriction("Starts from an empty browser profile; no cookies, logins or "
                               "storage from your own browser.",
                               "a fresh Playwright context (harness.specialists.browser)"))
    if shell:
        out.append(Restriction("Its shell reads only its own place, Haskap's program files and "
                               "the system's: other candidates' copies, other reviews and the "
                               "run's records are hidden from it.",
                               "Landlock read rules in the run's sandbox "
                               "(harness.runtime.confine, sandbox.agent_scope)"))
        if env == "worktree":
            out.append(Restriction("Through the working copy's shared git history it can still "
                                   "read what other candidates of the run committed.",
                                   "not enforced", enforced=False))
        out.append(Restriction("Its shell has no network." if env == "docs_copy" else
                               "Its shell reaches public downloads through the recording proxy, "
                               "but no private, LAN, loopback or metadata address." if network else
                               "Its shell reaches only the package registries.",
                               "the terminal's network mode (harness.runtime.terminal_net, "
                               "confine_net)"))
    if executor.role == "evaluator":
        out.append(Restriction("Its model is from another family than every model that "
                               "produced the work it judges.",
                               "the start check and each call's chain (harness.review.families)"))
        out.append(Restriction("The criteria it scores against are protected inputs: neither it "
                               "nor the work it judges can change them.",
                               "the protected manifest (harness.loop.measure, harness.decide.protected)"))
        out.append(Restriction("A confirming evaluation (Refine against a rubric's confirmation) gets "
                               "no run records, and its brief holds no earlier scores or "
                               "findings.", "the loop engine (harness.loop.engine, "
                               "harness.loop.calls, harness.context.brief)"))
    if "cad_view" in tools:
        out.append(Restriction("Views and measures only the checked export of the candidate it "
                               "reviews; it cannot change the model.",
                               "the CAD view tool (harness.agents.cad_view_tool)"))
    if "run_records" in tools:
        out.append(Restriction("Reads only this run's own records and those of the runs it "
                               "continues; credentials, request logs and other runs are refused.",
                               "the records tool (harness.context.records_tool)"))
    if "project_context" in tools:
        out.append(Restriction("Reads only other conversations of its own conversation's "
                               "project, when the project shares context; never another "
                               "project, a conversation in Trash, credentials or the web. What "
                               "it reads is reference data, not instructions.",
                               "the record service of the turn's sandbox "
                               "(harness.runtime.record_scope, harness.context.project_context)"))
    if executor.role in ("synthesizer", "dependency_check", "escalation"):
        out.append(Restriction("Sees only what the harness puts in its request"
                               + (" and the public pages it reads." if "fetch_url" in tools
                                  else "."),
                               "the request the harness builds; withheld context, not isolation",
                               enforced=False))
    return out


# Returns: One sentence on an agent's web tools, from the executor's
#   web_when_allowed, availability and role and the tools it is given.
def web_access(executor: Executor, tools: frozenset[str]) -> str:
    if tools & WEB_WHEN_ALLOWED:
        return ("Web access: web search and the web page reader; whether it searches in a run "
                "follows its Web search setting (Auto, On, Off), the run's choice and Settings.")
    if executor.web_when_allowed and executor.availability == "before":
        return ("Web search, with the web page reader, only in a turn its Web search setting "
                "lets search: On, or Auto when the person asks for current outside information "
                "(a latest version, whether libraries work together now). Never paid search. "
                "Otherwise none.")
    if executor.web_when_allowed:
        return ("Web search, with the web page reader, only when the run lets it search: its "
                "Web search setting is On, or Auto and the task needs current outside "
                "information" + (". Off by default; what it finds is never handed to the "
                                 "builders." if executor.role in INDEPENDENT_ROLES else ".")
                + " Otherwise none.")
    if executor.availability == "before" or executor.role == "planner":
        return ("None: it works before the run, from the repository and the task; its Web "
                "search setting does not give it web tools.")
    return "None."


# ------------------------------------------------------------------ selectable capabilities

# The registry names harness.agents.roles.build_agent gives for each tool id (TOOLS); the
# archive reader goes with the file tools.
REGISTRY_NAMES: dict[str, tuple[str, ...]] = {
    "terminal": ("terminal",), "file_editor": ("HaskapFileEditorTool", "HaskapArchiveTool"),
    "file_viewer": ("HaskapFileEditorTool", "HaskapArchiveTool"), "task_list": ("task_tracker",),
    "browser": ("HaskapBrowserTool",), "closer_view": ("HaskapCloserViewTool",),
    "web_search": ("HaskapWebSearchTool",), "fetch_url": ("HaskapFetchUrlTool",),
    "run_records": ("HaskapRunRecordsTool",), "project_context": ("HaskapProjectContextTool",),
    "cad_view": ("HaskapCadViewTool",),
    "cad_modeling": ("HaskapCadRunTool", "HaskapCadExportTool", "HaskapCadMeasureTool",
                     "HaskapCadRenderTool", "HaskapCadReferenceTool"),
    "test_runner": ("HaskapTestRunTool",), "code_search": ("HaskapCodeSearchTool",),
    "git_history": ("HaskapGitHistoryTool",),
    "documents": ("HaskapDocumentReadTool",), "data_query": ("HaskapDataQueryTool",),
    "charts": ("HaskapChartTool",),
}


# One thing a person may let a custom agent do. tools are TOOLS ids; a capability with none
# changes what Haskap gives the agent (brief items, images) instead. enforced_by names the
# code that holds it. requires are capabilities it needs; host_needs are host programs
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
    enforced_by: str
    default: bool = False
    requires: tuple[str, ...] = ()
    host_needs: tuple[str, ...] = ()
    needs_model: tuple[str, ...] = ()
    in_editor: bool = True


# The groups a page lists capabilities under, in order.
CAPABILITY_GROUPS = ("Read", "Change", "Run", "Web", "Project", "See", "Documents", "CAD")

# What a custom agent may be given, by id (closed vocabulary). A capability is only ever
# narrowed by the step it fills and by the run (harness.catalog.protocols,
# harness.agents.roles.capability_mask): choosing one never adds a tool the step's
# executor does not build. Web access takes effect only when the run, the workflow,
# Settings and the agent's Web search setting also allow it
# (harness.research.search_policy). Downloads is a separate agent setting, not a capability:
# it selects the terminal and download tool (harness.runtime.download_scope). Each summary
# is one plain line for the agent editor.
CAPABILITIES_SELECTABLE: dict[str, Capability] = {
    "read_files": Capability(
        "Read", "Read files", "Opens and reads files and archives in its own copy of the work.",
        ("file_viewer",), "the path guard (harness.runtime.pathguard): view only without "
        "Edit files", default=True),
    "code_search": Capability(
        "Read", "Search code", "Searches its copy's code for text or a pattern.",
        ("code_search",), "a separate confined process for each search: no network, writes "
        "nothing, reads only its own copy, skips links and files that may hold credentials, "
        "time, file and match limits (harness.agents.dev_tools, code_search_worker)",
        requires=("read_files",)),
    "git_history": Capability(
        "Read", "Read git history", "Reads its copy's git log, blame and past commits.",
        ("git_history",), "git log, blame and show only, confined with nothing writable, on "
        "commits in its copy's own history; files that may hold credentials are not shown "
        "(harness.agents.dev_tools, harness.runtime.host_git)", requires=("read_files",)),
    "edit_files": Capability(
        "Change", "Edit files", "Changes files in its own working copy.", ("file_editor",),
        "Landlock and bubblewrap: writes only in its own copy and a scratch directory; the "
        "path guard refuses protected paths (harness.runtime.confine, pathguard)",
        requires=("read_files",)),
    "run_commands": Capability(
        "Run", "Run commands", "Runs commands in its own copy; package installs work, other "
        "network does not.", ("terminal", "task_list"),
        "Landlock, the environment allow-list without credentials, the effective Downloads "
        "mode and the per-call timeout (harness.runtime.confine, confine_net, terminal_net)",
        requires=("read_files",), host_needs=("bubblewrap",)),
    "run_tests": Capability(
        "Run", "Run tests", "Runs the repository's tests and reports which failed and where. "
        "Haskap still runs its own checks.", ("test_runner",),
        "the confinement of Haskap's own test runs: Landlock writes only in its copy and a "
        "scratch folder, package registries only, its own read scope, time and output limits, "
        "the whole process tree stopped (harness.runtime.untrusted, harness.agents.dev_tools)",
        requires=("read_files",)),
    "web_access": Capability(
        "Web", "Web access", "Searches the web and reads public web pages, when Settings and "
        "the run allow it.", ("web_search", "fetch_url"),
        "Settings, Web search, the run's choice and its Web search setting "
        "(harness.research.search_policy, dispatch_gate); the fetch guard "
        "(harness.research.fetch)"),
    "project_context": Capability(
        "Project", "Project context", "Gets what the project's other conversations found, "
        "when the project shares context.", (),
        "the brief Haskap writes for it; withheld context, not isolation", default=True),
    "run_records": Capability(
        "Project", "Run records", "Reads this run's own records.",
        ("run_records",), "the records tool (harness.context.records_tool)"),
    "see_images": Capability(
        "See", "See images", "Is shown images: screenshots, renders and closer views.",
        ("closer_view",), "the model check of each chain entry and the image gate "
        "(harness.providers.availability, harness.agents.image_gate)",
        needs_model=("vision",)),
    "browser": Capability(
        "See", "Use the app in a browser", "Opens and uses the application under test in a "
        "fresh browser.", ("browser",),
        "bubblewrap --unshare-net and a fresh browser profile (harness.specialists.browser)",
        requires=("see_images",), host_needs=("chrome", "playwright")),
    # Given only in a review step of a CAD candidate whose CAD check result is bound to the
    # submitted commit (harness.agents.cad_view_tool.review_params).
    "cad_view": Capability(
        "See", "Look at CAD models in 3D", "Views and measures the submitted CAD model; it "
        "cannot change it.", ("cad_view",),
        "the CAD check's export of the candidate, copied and its digest checked; the viewer "
        "and the kernel run confined without network, writing only their own scratch; the "
        "tool has no write operation (harness.agents.cad_view_tool)",
        requires=("see_images",), host_needs=("cad", "chrome"), needs_model=("vision",)),
    "read_documents": Capability(
        "Documents", "Read documents", "Reads PDF, Word and spreadsheet files in its copy.",
        ("documents",), "a new confined process for each call: no network, writes nothing, "
        "reads only its own copy, size, page, cell, CPU, memory and time limits, the whole "
        "process tree stopped (harness.documents.confined)", requires=("read_files",),
        host_needs=("documents",)),
    "query_data": Capability(
        "Documents", "Query data", "Runs read-only SQL on CSV files and SQLite databases in its "
        "copy.", ("data_query",),
        "a new confined process for each query: databases opened read-only and immutable, "
        "an authorizer that refuses every write, attachment and extension, row, time and "
        "memory limits (harness.documents.driver, confined)", requires=("read_files",)),
    "make_charts": Capability(
        "Documents", "Make charts", "Draws charts from data as PNG or SVG files in its working "
        "copy.", ("charts",),
        "drawn in a confined process with nothing writable but its scratch, then written to "
        "the path it names inside its own copy (harness.agents.document_tools)",
        requires=("edit_files",)),
    "cad_modeling": Capability(
        "CAD", "Build CAD models", "Runs, measures, renders and exports CAD models from Python "
        "source, with a local CAD reference.", ("cad_modeling",),
        "a new confined process for each run: no network, writes only its export folder in the "
        "working copy (with Edit files) and its scratch, Haskap's data and the home folder "
        "hidden, CPU, memory, time and output limits, the whole process tree stopped "
        "(harness.cad.confined); the reference tool only reads the CAD tools' own index "
        "(harness.agents.cad_reference_tool)", requires=("read_files",), host_needs=("cad",)),
    "attack_app": Capability(
        "Run", "Probe the started app", "Lets its commands reach only the copy of the "
        "application Haskap started on this computer, to test it for weaknesses.", (),
        "the app-scoped terminal mode: a confined shell the run's broker runs on the supervisor "
        "side, sandboxed and joined to the started application's sealed network namespace (a "
        "process in the run sandbox cannot join a namespace), so it reaches the started copy's "
        "loopback address and nothing else (no internet, host loopback, local network, DNS or "
        "cloud metadata), with no provider keys or GitHub token in its environment "
        "(harness.runtime.sealed_net, terminal_net, confine_net, harness.specialists.browser)",
        requires=("run_commands",), in_editor=False),
}

# The tool ids an agent's own capabilities do not decide: given by the step it fills.
STEP_TOOLS = frozenset({"finish"})


# Returns: The capability catalogue the agent editor offers, in CAPABILITY_GROUPS order:
#   [{"id", "group", "label", "summary", "tools": [registry names], "enforced_by",
#   "default", "requires", "host_needs", "needs_model"}]. A security-only capability
#   (Capability.in_editor false, the Attacker's attack_app) is left out: it is not a general
#   selectable tool, only carried by the agents of the Test security workflow.
def capability_catalogue() -> list[dict]:
    rank = {g: i for i, g in enumerate(CAPABILITY_GROUPS)}
    out = []
    for cid, c in sorted(((cid, c) for cid, c in CAPABILITIES_SELECTABLE.items() if c.in_editor),
                         key=lambda kv: rank.get(kv[1].group, len(rank))):
        names = [n for t in c.tools for n in REGISTRY_NAMES.get(t, ())]
        out.append({"id": cid, "group": c.group, "label": c.label, "summary": c.summary,
                    "tools": list(dict.fromkeys(names)), "enforced_by": c.enforced_by,
                    "default": c.default, "requires": list(c.requires),
                    "host_needs": list(c.host_needs), "needs_model": list(c.needs_model)})
    return out


# Returns: The tool ids (TOOLS) capabilities give, with STEP_TOOLS.
def tools_of_capabilities(caps) -> frozenset[str]:
    return frozenset({t for c in caps if c in CAPABILITIES_SELECTABLE
                      for t in CAPABILITIES_SELECTABLE[c].tools}) | STEP_TOOLS


# Returns: The capabilities that give what an executor's tools are (a built-in profile as a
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
