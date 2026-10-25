# harness/catalog/protocols.py
# Purpose: What a team slot or workflow step demands of the agent that fills it, and the one check of whether an agent may fill it.
# Used by: harness.catalog.custom, harness.workflow.agents, harness.delegation.agents,
#   harness.workflow.custom_workflows, harness.ui.custom_routes.
#
# A protocol is the part of a role that the engine enforces: the built-in profile whose
# executor, permissions, authority and output it runs on, the capabilities it requires,
# the most it offers, the model capabilities it needs, and whether it leads helpers.
# Eligibility (eligible()) is computed from the protocol and the agent's capabilities
# (harness.catalog.enforcement.CAPABILITIES_SELECTABLE), never from the agent's name or
# from what it was copied from: a custom agent may lead, help, review or coordinate when
# its capabilities fit. A lead protocol adds the delegate interface and keeps the
# workflow's delegation requirement (harness.workflow.blueprints.problems). Haskap's own
# functions (the Task Planner, the dependency check, the escalation summary, Designer) are
# system-owned: no agent can fill them, and approval,
# the final checks and publishing are not steps at all. No model, network or SDK imports.

from __future__ import annotations

from dataclasses import dataclass

from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as CAPS
from harness.catalog.enforcement import EXECUTORS, capabilities_of_tools

# The web capability: given only when the run lets the agent search, so it never makes an
# agent ineligible (the step decides whether it applies).
WEB = frozenset({"web_access"})
_READ, _EDIT, _RUN, _CAD = "read_files", "edit_files", "run_commands", "cad_modeling"
# Probe the started app: offered with Run commands, it narrows the agent's terminal to the copy
# of the application Haskap started (harness.runtime.terminal_net app mode), reached through the
# run's broker as a confined shell joined to the started application's sealed network namespace;
# like Network in commands it never makes an agent ineligible, a step that does not offer it only
# leaves it out. No agent is offered it outside the security-testing workflow.
_APP = "attack_app"
# Network in commands: offered with Run commands by every protocol except Documentation
# (whose terminal has no network); like Web access it never makes an agent ineligible, a
# step that does not offer it only leaves it out (harness.runtime.terminal_net).
_NET = "network_commands"
# The developer tools: Search code and Read git history only read, so they come with Read
# files; Run tests runs the repository's code, so it comes with Run commands.
_DEV_READ, _TESTS = frozenset({"code_search", "git_history"}), "run_tests"
# The Documents tools: Read documents and Query data only read, so they come with Read files;
# Make charts writes files, so only a protocol that makes something offers it.
_DOCS_READ, _CHARTS = frozenset({"read_documents", "query_data"}), "make_charts"
_COMMON = frozenset({"project_context", "run_records", "see_images", *_DEV_READ, *_DOCS_READ})


# One protocol. profile is the built-in profile whose executor it runs on ("" for a step
# of a composed workflow, whose executor follows the agent's capabilities). does says what
# the role needs its required capabilities for; bounds what it works from (for an agent
# that has more).
@dataclass(frozen=True)
class Protocol:
    id: str
    label: str
    summary: str
    profile: str
    requires: frozenset[str]
    offers: frozenset[str]
    model_needs: frozenset[str] = frozenset({"tool_calls"})
    lead: bool = False
    system_owned: bool = False
    does: str = ""
    bounds: str = ""

    # Returns: The protocol for a page: {"id", "label", "summary", "lead", "system_owned"}.
    def view(self) -> dict:
        return {"id": self.id, "label": self.label, "summary": self.summary,
                "lead": self.lead, "system_owned": self.system_owned}


# Returns: A Protocol, its lead variant (lead True, label "Lead <label>") when lead_of.
def _p(pid: str, label: str, summary: str, profile: str, requires, offers, *,
       needs=("tool_calls",), does: str = "", bounds: str = "") -> Protocol:
    return Protocol(pid, label, summary, profile, frozenset(requires), frozenset(offers),
                    frozenset(needs), does=does, bounds=bounds)


# Returns: The lead protocol of p: the same, leading helpers through the delegate interface.
def _lead(p: Protocol, profile: str) -> Protocol:
    return Protocol(f"lead_{p.id}", f"Lead {p.label.lower()}",
                    p.summary + " Leads helpers and integrates their work.", profile,
                    p.requires, p.offers, p.model_needs, lead=True, does=p.does,
                    bounds=p.bounds)


_WRITER = _p("writer", "Writer", "Makes a candidate in its own working copy.", "builder",
             {_EDIT}, {_READ, _EDIT, _RUN, _TESTS, _NET, _APP, _CAD, _CHARTS, *_COMMON},
             does="a writer changes files to make its candidate")
_REVIEWER = _p("reviewer", "Reviewer", "Judges a candidate from its own copy of it.",
               "reviewer-security", {_READ}, {_READ, _EDIT, _RUN, _TESTS, _NET, _APP, _CAD, *_COMMON},
               does="a reviewer reads the work it judges")
_RESEARCHER = _p("researcher", "Researcher", "Reads the repository and the task and reports.",
                 "research", {_READ}, {_READ, *_COMMON},
                 does="a researcher reads the repository",
                 bounds="a Researcher only reads")
PROTOCOLS: dict[str, Protocol] = {p.id: p for p in (
    _WRITER, _lead(_WRITER, "lead-builder"),
    _REVIEWER, _lead(_REVIEWER, "lead-reviewer"),
    _RESEARCHER, _lead(_RESEARCHER, "lead-researcher"),
    _p("helper", "Helper", "Does one assigned part for the agent that leads it, with that "
       "agent's permissions or fewer.", "", {_READ},
       {_READ, _EDIT, _RUN, _TESTS, _NET, _APP, _CAD, _CHARTS, *_COMMON},
       does="a helper reads the part it is given"),
    _p("coordinator", "Coordinator", "Chooses among candidates from what it is sent.",
       "coordinator", (), {"project_context"},
       bounds="a Coordinator works only from what it is sent"),
    _p("evaluator", "Evaluator", "Scores work against criteria it cannot change.",
       "evaluator", {_READ}, {_READ, *_COMMON}, does="an evaluator reads the work it scores",
       bounds="an Evaluator only reads the work it scores"),
    _p("documentation", "Documentation", "Updates Markdown documentation in its own copy.",
       "documentation", {_EDIT}, {_READ, _EDIT, _RUN, _TESTS, *_DEV_READ, "project_context"},
       does="documentation changes Markdown files",
       bounds="Documentation changes Markdown files only"),
    _p("test_engineer", "Test engineer", "Adds tests in its own working copy.",
       "test-engineer", {_EDIT}, {_READ, _EDIT, _RUN, _TESTS, _NET, *_DEV_READ, "project_context"},
       does="a test engineer adds test files",
       bounds="a Test engineer adds tests only"),
    _p("browser", "Browser check", "Uses the application under test in a fresh browser.",
       "browser-acceptance", {"browser", "see_images"}, {"browser", "see_images"},
       needs=("tool_calls", "vision"), does="a browser check uses the app and sees it",
       bounds="a browser check has only its browser"),
    _p("visual_inspector", "Visual inspection", "Examines screenshots Haskap took.",
       "visual-inspector", {"see_images"}, {"see_images"}, needs=("tool_calls", "vision"),
       does="a visual inspection looks at screenshots",
       bounds="a Visual inspection sees only the screenshots it is given"),
    _p("step_work", "Work step", "Does one assignment of a workflow and hands on what it "
       "makes.", "", (), {_READ, _EDIT, _RUN, _TESTS, _NET, _APP, _CAD, _CHARTS, *_COMMON}),
    _p("step_review", "Review step", "Reviews what an earlier step made, without changing it.",
       "", {_READ}, {_READ, _EDIT, _RUN, _TESTS, _NET, _APP, "cad_view", *_COMMON},
       does="a review step reads the work it reviews"),
    *(Protocol(pid, label, "Haskap's own function.", "", frozenset(), frozenset(),
               system_owned=True) for pid, label in (
        ("spec", "the Task Planner"), ("planner", "planning"),
        ("dependency_check", "the dependency check"),
        ("escalation", "the escalation summary"), ("designer", "Designer"))),
)}

# The protocol of each built-in team profile's slot.
SLOT_PROTOCOLS = {
    "builder": "writer", "research": "researcher", "reviewer-security": "reviewer",
    "reviewer-architecture": "reviewer", "coordinator": "coordinator",
    "evaluator": "evaluator", "documentation": "documentation",
    "test-engineer": "test_engineer", "browser-acceptance": "browser",
    "visual-inspector": "visual_inspector",
    "spec": "spec", "planner": "planner", "dependency-check": "dependency_check",
    "escalation": "escalation", "designer": "designer",
}
# The kinds of helper (harness.delegation.PERMISSIONS kinds) each built-in helper and lead
# profile has: the permissions it gives its helpers.
_HELPER_KINDS = {"builder-helper": "builder", "research-helper": "reader",
                 "reviewer-helper": "reviewer"}
_KIND_CAPS = {"builder": {_READ, _EDIT, _RUN}, "reviewer": {_READ, _EDIT, _RUN},
              "reader": {_READ}}


# Returns: The protocol id a team slot of slot_profile demands; its lead protocol when the
#   workflow has that slot lead helpers. "" for a profile with none.
def for_slot(slot_profile: str, lead: bool = False) -> str:
    pid = SLOT_PROTOCOLS.get(slot_profile, "")
    if lead and f"lead_{pid}" in PROTOCOLS:
        return f"lead_{pid}"
    return pid


# Returns: The custom agent record (harness.catalog.custom.CustomAgent) agent names, from the
#   catalogue now (a run's snapshot first), or Haskap's own agent in that format
#   (custom.builtin_agent); agent itself when it is one; None otherwise.
def _custom(agent):
    from harness.catalog import custom

    if isinstance(agent, custom.CustomAgent):
        return agent
    if isinstance(agent, str) and agent in custom.BUILTIN_IDS:
        return custom.builtin_agent(agent)
    if isinstance(agent, str) and custom.ID_RE.match(agent):
        from harness import catalog as cat_mod

        return cat_mod.catalog().custom.get(agent)
    return None


# Returns: The capabilities of agent: a custom agent's own (an id, its record or record
#   dict), a built-in profile's derived from its tools, its executor and whether its role is
#   given project context (harness.workflow.v4.CONTEXT_WORDS) (a lead variant's from its
#   base, a built-in helper's from its kind); None for an unknown agent.
def capabilities_of(agent) -> frozenset[str] | None:
    if isinstance(agent, dict):
        caps = agent.get("capabilities")
        return frozenset(c for c in caps if isinstance(c, str)) \
            if isinstance(caps, list | tuple) else None
    a = _custom(agent)
    if a is not None:
        return frozenset(a.capabilities)
    if not isinstance(agent, str):
        return None
    if agent in _HELPER_KINDS:
        return frozenset(_KIND_CAPS[_HELPER_KINDS[agent]] | {"project_context"})
    from harness import catalog as cat_mod

    cat = cat_mod.catalog()
    p = cat.profiles.get(agent)
    if p is None and agent in cat.variants:
        p = cat.profiles.get(cat.variants[agent].variant_of[0])
    if p is None:
        return None
    from harness.workflow.v4 import CONTEXT_WORDS

    ex = EXECUTORS.get(p.executor)
    return capabilities_of_tools(p.tools, web=bool(ex and ex.web_when_allowed),
                                 needs=p.model.needs, context=bool(CONTEXT_WORDS.get(p.role)))


# Returns: The name of agent for a sentence.
def _name(agent) -> str:
    if isinstance(agent, dict):
        return str(agent.get("name") or "This agent")
    a = _custom(agent)
    if a is not None:
        return a.name
    from harness.runtime import agent_profiles as ap

    d = ap.BY_ID.get(agent) if isinstance(agent, str) else None
    return d.name if d is not None else "This agent"


# Returns: The labels of capability ids, joined with "and".
def labels(caps) -> str:
    names = [CAPS[c].label if c in CAPS else c for c in sorted(caps, key=_rank)]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Returns: The sort key of a capability id: its place in the catalogue.
def _rank(cid: str) -> int:
    order = list(CAPS)
    return order.index(cid) if cid in order else len(order)


# Returns: "writer" when agent may change files (Edit files), else "reader": how a work step
#   of a composed workflow runs it.
def work_mode(agent) -> str:
    return "writer" if _EDIT in (capabilities_of(agent) or ()) else "reader"


# Returns: The permissions an agent with caps has as a helper of a lead whose own are
#   lead_kind (harness.delegation.PERMISSIONS kinds): "reader" without Edit files and Run
#   commands; with either, the lead's kind when that is "builder" or "reviewer", else
#   "builder" (more than a reader lead has: harness.delegation.agents.may_serve refuses it).
def helper_kind(caps, lead_kind: str = "builder") -> str:
    if not set(caps or ()) & {_EDIT, _RUN}:
        return "reader"
    return lead_kind if lead_kind in ("builder", "reviewer") else "builder"


# Returns: The model capabilities the models of agent's saved chain have, one set per entry
#   (harness.catalog.enforcement.model_info); [] when it has no saved chain or is not a
#   stored agent.
def _chain_caps(agent) -> list[set[str]]:
    from harness.catalog.enforcement import model_info
    from harness.runtime import agent_profiles as ap

    pid = agent if isinstance(agent, str) else getattr(agent, "id", None)
    cfg = ap.get(pid) if isinstance(pid, str) else None
    if cfg is None:
        return []
    return [set(model_info(e.get("model", "")).get("caps") or ()) for e in cfg.chain()]


# Checks whether agent may fill a slot or step of protocol_id (deterministic; nothing
# is read from names or instructions).
# Inputs: agent is a custom id, a built-in profile id, a CustomAgent or a record dict;
#   step_needs are model capabilities the step adds ("vision" for a visual review).
# Returns: [{"field", "message", "blocks"}], [] when it may. blocks is "save" (the agent's
#   capabilities do not fit: a workflow with it cannot be saved) or "run" (none of the
#   models of its saved chain can do what the step needs: it cannot start; a chain with one
#   that can is accepted, the others are skipped when it runs).
def eligible(agent, protocol_id: str, step_needs=()) -> list[dict]:
    p = PROTOCOLS.get(protocol_id)
    if p is None:
        return [{"field": "protocol", "blocks": "save",
                 "message": "Haskap does not know this kind of step."}]
    name = _name(agent)
    if p.system_owned:
        return [{"field": "protocol", "blocks": "save",
                 "message": f"Haskap runs {p.label} itself; no agent can take it."}]
    caps = capabilities_of(agent)
    if caps is None:
        return [{"field": "agent", "blocks": "save",
                 "message": f"{name} is not available. Choose another agent."}]
    out: list[dict] = []
    lacking = p.requires - caps
    lacking |= {r for c in lacking if c in CAPS for r in CAPS[c].requires} - caps
    if lacking:
        what = p.does[0].upper() + p.does[1:] if p.does else f"A {p.label.lower()} needs it"
        out.append({"field": "capabilities", "blocks": "save",
                    "message": f"{what}; turn on {labels(lacking)} for {name}."})
    extra = caps - p.offers - WEB - {_NET}
    if extra:
        bound = p.bounds or f"a {p.label} cannot have them"
        out.append({"field": "capabilities", "blocks": "save", "message": (
            f"{name} has {labels(extra)}; {bound}. Choose an agent without "
            f"{'it' if len(extra) == 1 else 'them'}, or another step.")})
    needs = set(p.model_needs) | set(step_needs or ())
    if "vision" in needs and "see_images" not in caps:
        out.append({"field": "capabilities", "blocks": "save", "message": (
            f"This step needs an agent that sees images; turn on See images for {name}.")})
    elif not out:
        chain = _chain_caps(agent)
        if chain and not any(needs - {"text"} <= c for c in chain):
            from harness.workflow.agents import no_model_sentence

            missed = {n for n in needs - {"text"} if any(n not in c for c in chain)}
            out.append({"field": "models", "blocks": "run",
                        "message": no_model_sentence(name, missed)})
    return out


# Returns: The ids of the enabled custom agents in the catalogue now whose capabilities fit
#   protocol_id (eligible() gives nothing that blocks saving), in creation order.
def options(protocol_id: str, step_needs=()) -> list[str]:
    from harness import catalog as cat_mod

    return [cid for cid, a in cat_mod.catalog().custom.items()
            if a.enabled and not [x for x in eligible(a, protocol_id, step_needs)
                                  if x["blocks"] == "save"]]


# Returns: For a page, every fillable protocol with whether agent may fill it:
#   [{"protocol", "label", "ok", "why"}] (why: the first reason it may not, "" when ok);
#   step protocols last.
def eligible_for(agent) -> list[dict]:
    out = []
    for p in PROTOCOLS.values():
        if p.system_owned:
            continue
        bad = [x for x in eligible(agent, p.id) if x["blocks"] == "save"]
        out.append({"protocol": p.id, "label": p.label, "ok": not bad,
                    "why": bad[0]["message"] if bad else ""})
    return out


# Returns: Every protocol an agent may fill, for a page: [Protocol.view()].
def fillable() -> list[dict]:
    return [p.view() for p in PROTOCOLS.values() if not p.system_owned]
