# harness/research/search_policy.py
# Purpose: Who may search the web in a run: one deterministic permission policy, kept with the run.
# Used by: harness.agents.sdk_stages, harness.cli, harness.research.routes, harness.research.run,
#   harness.research.tools and 9 other modules.

# Decides deterministically which agents of a run may search the web and read pages.
# Inputs: Settings > Web search (harness.runtime.search_settings), the run level
# (parameters.search_mode: profile, enable or disable), each agent profile's Web search
# setting (Auto, On, Off), the per-run overrides the person approved for agents whose
# profile is Off (parameters.search_overrides), and the task's decision
# (parameters.search_task: the Task Planner's answer, else the rules in classify).
# Precedence for each agent (decide): Settings off (global_off); run Disable (run_off);
# profile Off (profile_off) unless overridden for the run (override); run Enable
# (run_enabled); profile On (profile_on); Auto, decided by the task (auto_task or
# auto_not_needed). A helper never gets search when its lead has none (parent_denied). A
# custom agent searches and reads pages only with its Web access capability
# (harness.catalog.custom); without it it is no_web_tools whatever the run, Settings and its
# Web search setting allow. Nothing here decides an agent's terminal network
# (harness.runtime.terminal_net: Network in commands).
# search permits the agent's web search by any route; fetch permits fetch_url. Only the
# prohibitions in PROHIBITED also deny fetch_url; auto_not_needed still allows it.
# Paid search needs its own authorization (paid_refusal); no permission here grants it.
# The permissions are computed when the person reviews the team (attach) or when a run
# starts without them (for_new_run), and kept in parameters.search_policy. A running or
# resumed run reads the kept record (for_run); the only later narrowing applied there
# is Settings' web search switch turned off. Nothing here sends a request.

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from harness.catalog.enforcement import INDEPENDENT_ROLES
from harness.runtime.search_settings import AUTO, OFF, ON

VERSION = 1
# The run level (``parameters.search_mode``).
PROFILE, ENABLE, DISABLE = "profile", "enable", "disable"
RUN_MODES = (PROFILE, ENABLE, DISABLE)

# Why an agent may search ...
RUN_ENABLED, PROFILE_ON, OVERRIDE, AUTO_TASK = "run_enabled", "profile_on", "override", "auto_task"
# ... or may not.
GLOBAL_OFF, RUN_OFF, PROFILE_OFF, AUTO_NOT_NEEDED, PARENT_DENIED = (
    "global_off", "run_off", "profile_off", "auto_not_needed", "parent_denied")
NO_WEB_TOOLS = "no_web_tools"
DEPENDENCY_ROLE = "dependency_check"
ALLOWED = frozenset({RUN_ENABLED, PROFILE_ON, OVERRIDE, AUTO_TASK})
# Denials that prohibit external research: fetch_url is refused as well.
PROHIBITED = frozenset({GLOBAL_OFF, RUN_OFF, PROFILE_OFF, PARENT_DENIED, NO_WEB_TOOLS})

WORDS = {
    RUN_ENABLED: "Enabled for this run.",
    PROFILE_ON: "Its profile allows web search.",
    OVERRIDE: "Its profile has web search Off; you allowed it for this run.",
    AUTO_TASK: "Auto: this task can use current information from the web.",
    GLOBAL_OFF: "Web search is turned off in Settings.",
    RUN_OFF: "Disabled for this run.",
    PROFILE_OFF: "Its profile has web search Off.",
    AUTO_NOT_NEEDED: "Auto: this task does not need web search.",
    PARENT_DENIED: "The agent it helps may not search.",
    NO_WEB_TOOLS: "The agent does not have Web access.",
}

# Why a search that is required cannot run: one code each, with a
# short message that says what to do.
USER_DISABLED, PROFILE_RESTRICTED, NO_CONNECTION, PROVIDER_REFUSED = (
    "user_disabled", "profile_restricted", "no_connection", "provider_refused")
ALLOWANCE_EXHAUSTED, LIMIT_EXCEEDED, UNSUPPORTED, PAID_NOT_AUTHORIZED = (
    "allowance_exhausted", "limit_exceeded", "unsupported", "paid_not_authorized")
UNAVAILABLE = {
    USER_DISABLED: "Web search is turned off. Turn it on in Settings → Web search, or for "
                   "this run.",
    PROFILE_RESTRICTED: "The agent that would search has web search Off in its profile. "
                        "Allow it for this run, or change its profile.",
    NO_CONNECTION: "No search connection is connected. Connect a subscription that can "
                   "search in Model providers.",
    PROVIDER_REFUSED: "The provider refused web search for this sign-in. Use Check again "
                      "on its Model providers card, or choose another search connection.",
    ALLOWANCE_EXHAUSTED: "The search connection is at its usage limit. Wait for it to "
                         "reset, or choose another search connection.",
    LIMIT_EXCEEDED: "This run has used all the searches its limit allows. Raise the "
                    "limit in Settings → Web search for the next run.",
    UNSUPPORTED: "The agent's connection cannot search here. Choose a search connection "
                 "that can, or give the agent a model on one.",
    PAID_NOT_AUTHORIZED: "Paid search needs paid search turned on in Settings → Web "
                         "search, and this run's API spending approval with a cap above "
                         "zero.",
}
# A runtime failure kind (``research.jsonl`` ``failure``) as one of the codes.
FAILURE_CODES = {"refused": PROVIDER_REFUSED, "quota": ALLOWANCE_EXHAUSTED,
                 "limit": LIMIT_EXCEEDED, "unavailable": NO_CONNECTION}


# ------------------------------------------------------------------ the task's decision

# The task's Auto decision: whether it gains from web search, why, who decided
# ("planner", "rules", or "role" when there was no task to read) and the team members it
# applies to (empty: the research agents).
@dataclass(frozen=True)
class TaskDecision:
    search: bool
    why: str = ""
    by: str = "rules"
    members: tuple[str, ...] = ()

    # Returns the decision as the record keeps it (a dict).
    def view(self) -> dict:
        return {"search": self.search, "why": self.why, "by": self.by,
                "members": list(self.members)}


# Returns a case-insensitive regex matching any of the patterns at a word start.
def _rx(*words: str) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(words) + r")", re.IGNORECASE)


# Current or recent information.
_CURRENT = _rx(r"latest\b", r"current(?:ly)?\b", r"recent(?:ly)?\b", r"newest\b",
               r"up[- ]to[- ]date\b", r"news\b", r"this (?:week|month|year)\b",
               r"release notes\b", r"changelog of\b", r"deprecat", r"end[- ]of[- ]life\b",
               r"developments?\b", r"state of the art\b", r"20[2-9]\d\b")
# Which release of something is the newest: only the web knows.
_NEWEST_RELEASE = _rx(r"(?:latest|newest|most recent)(?: [\w.-]+){0,2} (?:versions?|releases?)\b")
# Looking something up outside the repository.
_LOOKUP = _rx(r"look(?:ing)? up\b", r"lookup\b", r"according to\b", r"official\b",
              r"upstream\b", r"vendor'?s?\b", r"published\b", r"on the web\b", r"online\b",
              r"search (?:the web|for)\b")
_EXTERNAL_DOCS = _rx(r"documentation\b", r"docs\b", r"api reference\b", r"specification\b",
                     r"rfc ?\d", r"standard\b")
# Which versions work together now.
_COMPAT = _rx(r"compatib", r"breaking changes?\b", r"supported versions?\b",
              r"works? with\b.*\b\d+\.\d+", r"upgrade to\b", r"migrat\w* to\b")
# What exists outside: libraries, tools, prior work.
_DISCOVERY = _rx(r"which (?:librar|framework|tool|package)", r"alternatives? to\b",
                 r"(?:compare|pick|choose|evaluate)\b.{0,30}\b(?:librar|framework|tool|"
                 r"package|vendor)", r"best practices?\b",
                 r"what (?:others|people) (?:use|do)\b", r"existing (?:librar|tool|solution)",
                 r"cit(?:e|es|ing)\b.{0,20}\bsources?\b")
# Writing documentation, and checking it against outside sources.
_DOC_WRITE = _rx(r"(?:write|generate|update|add|document)\b.{0,30}\b(?:docs|documentation|"
                 r"readme|docstrings?|guide)\b")
_VERIFY_OUTSIDE = _rx(r"(?:verify|check|confirm)\b.{0,60}\b(?:links?|urls?|upstream|external|"
                      r"official|vendor|still (?:correct|valid|current))")
# Work on what is already here.
_LOCAL_ONLY = _rx(r"offline\b", r"without (?:the )?(?:internet|web|network)\b",
                  r"no (?:internet|web|network)\b", r"do not search\b", r"don't search\b")


OFFLINE_WHY = "The task says to work without the web."


# Makes the rule-based Auto decision for a task's text (used when the Task Planner gave
# none). Conservative: it decides to search only on a sign of current or outside
# information (newest releases, current documentation or developments, compatibility of
# versions, which libraries or tools exist, documentation checked against outside
# sources). Text that says to work offline never searches; empty text gives a "role"
# decision of no search.
# Returns: a TaskDecision; some decisions name the members they apply to.
def classify(text: str) -> TaskDecision:
    t = " ".join(str(text or "").split())
    if not t:
        return TaskDecision(False, "No task text to judge.", by="role")
    if _LOCAL_ONLY.search(t):
        return TaskDecision(False, OFFLINE_WHY)
    doc_write = bool(_DOC_WRITE.search(t))
    if doc_write:
        if _VERIFY_OUTSIDE.search(t):
            return TaskDecision(True, "The documentation is to be checked against outside "
                                      "sources.", members=("research", "documentation"))
        if not (_CURRENT.search(t) or _COMPAT.search(t)):
            return TaskDecision(False, "Documentation written from the repository's own code.")
    if _NEWEST_RELEASE.search(t):
        return TaskDecision(True, "It asks for the newest release of something, which only "
                                  "current outside information gives.")
    if _COMPAT.search(t) and (_CURRENT.search(t) or re.search(r"\d+\.\d+", t)
                              or re.search(r"\b(?:now|today|still)\b", t, re.IGNORECASE)):
        return TaskDecision(True, "A compatibility question that needs current version "
                                  "information.", members=("research", "builder"))
    if _CURRENT.search(t) and (_LOOKUP.search(t) or _EXTERNAL_DOCS.search(t)
                               or re.search(r"\bresearch\b", t, re.IGNORECASE)):
        return TaskDecision(True, "It asks for current information from outside the "
                                  "repository.")
    if _DISCOVERY.search(t) or (_LOOKUP.search(t) and _EXTERNAL_DOCS.search(t)):
        return TaskDecision(True, "It asks what exists or is documented outside the "
                                  "repository.")
    return TaskDecision(False, "Work on the repository and the information supplied.")


# Returns the decision kept in a team's parameters (search_task), with why cut to 300
# characters and at most 12 members, or None when there is no valid one.
def task_of(params: Mapping | None) -> TaskDecision | None:
    raw = (params or {}).get("search_task")
    if not isinstance(raw, Mapping) or not isinstance(raw.get("search"), bool):
        return None
    members = raw.get("members") if isinstance(raw.get("members"), list) else []
    by = raw.get("by") if raw.get("by") in ("planner", "rules", "role") else "rules"
    return TaskDecision(bool(raw["search"]), str(raw.get("why") or "")[:300], by=by,
                        members=tuple(str(m) for m in members if isinstance(m, str))[:12])


# Returns the Task Planner's decision from its recommendation (its "search" mapping, set
# by harness.agents.spec.recommendation_from), or None when it gave none. A
# recommendation with search_required always decides to search.
def from_planner(rec: Mapping | None) -> TaskDecision | None:
    rec = rec or {}
    raw = rec.get("search")
    if isinstance(raw, Mapping) and isinstance(raw.get("use"), bool):
        members = tuple(str(m) for m in raw.get("members") or () if isinstance(m, str))[:12]
        use = bool(raw["use"]) or bool(rec.get("search_required"))
        return TaskDecision(use, str(raw.get("why") or "")[:300], by="planner", members=members)
    if rec.get("search_required"):
        return TaskDecision(True, "The Task Planner found the task needs web search.",
                            by="planner")
    return None


# ------------------------------------------------------------------ the decision

# One agent's effective search permission (search, fetch), the reason code, its profile
# and Web search setting when decided, and whether its role has web tools at all.
@dataclass(frozen=True)
class Entry:
    agent: str
    profile: str
    setting: str             # its profile's Web search when decided: auto, on, off
    search: bool
    fetch: bool
    reason: str
    capable: bool = True     # its role has the web tools at all

    # Returns the entry as the record keeps it (without the agent id).
    def view(self) -> dict:
        return {"profile": self.profile, "setting": self.setting, "search": self.search,
                "fetch": self.fetch, "reason": self.reason, "capable": self.capable}


# Returns the names a planner's members list may use for an agent: its id, its profile,
# the profile it is a variant of, and "builder" for builder agents.
def _members_of(aid: str, profile: str, agents: Mapping) -> set[str]:
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID.get(profile)
    out = {aid, profile}
    if d is not None and d.variant_of:
        out.add(d.variant_of)
    if aid.startswith("builder"):
        out.add("builder")
    return out


# Returns the team's engine roles that can be given web tools
# (harness.research.run.web_capable_roles), or an empty set for a malformed team.
def _web_roles(params: Mapping) -> frozenset[str]:
    from harness.research import run as research_run
    from harness.workflow import definition as wd

    try:
        return research_run.web_capable_roles({"version": wd.CURRENT,
                                                "parameters": dict(params)})
    except Exception:  # noqa: BLE001 - a malformed team is said by its own check
        return frozenset()


# Returns {agent id: {"profile", "parent", "role"}} for a team's parameters; parameters
# without an agents mapping give the single Research agent.
def team_agents(params: Mapping | None) -> dict[str, dict]:
    from harness.agents import chain as chain_mod

    agents = (params or {}).get("agents")
    if not isinstance(agents, Mapping):
        return {"research": {"profile": "research", "parent": None, "role": "rnd_compare"}}
    out = {}
    for aid, raw in agents.items():
        if not isinstance(raw, Mapping):
            continue
        profile = str(raw.get("profile") or "")
        parent = raw.get("parent") or None
        out[str(aid)] = {"profile": profile, "parent": parent,
                         "role": chain_mod.role_of(str(aid), profile, parent)}
    return out


# Returns: {agent id: (may search, may fetch)} for the agents of a team (team_agents) whose
#   profile is a custom agent: both its Web access capability, read from
#   params' own snapshot (parameters.custom_agents) when it has one, else the store. Other
#   agents are left out (their role decides).
def web_capabilities(params: Mapping | None, agents: Mapping[str, Mapping]) -> dict:
    from harness.catalog import custom

    out = {}
    with custom.using(dict(params or {})) if "custom_agents" in (params or {}) \
            else contextlib.nullcontext():
        for aid, a in agents.items():
            caps = custom.capabilities_of(str(a.get("profile") or ""))
            if caps is not None:
                out[aid] = ("web_access" in caps,) * 2
    return out


# Computes each agent's effective permission by the precedence in the module comment.
# Inputs: agents is team_agents' output; enabled is Settings' switch; mode the run level
#   (an unknown one counts as profile); settings maps profile id to its Web search
#   setting (missing: Auto); overrides are agent ids allowed despite profile Off; task is
#   the Auto decision; capable says whether each agent's role has web tools (missing:
#   its lead's value, else True); web_caps (web_capabilities) holds a custom agent's own
#   (may search, may fetch), which only narrows.
# Returns: {agent id: Entry}, in the order of agents. An Auto agent under a lead follows
#   the lead; an Auto top-level agent searches when the task searches and it is named in
#   task.members, or, with no members named, when it is a Research agent (or, in a team
#   without one, any agent outside INDEPENDENT_ROLES unless the decision is "role").
def decide(agents: Mapping[str, Mapping], *, enabled: bool, mode: str,
           settings: Mapping[str, str], overrides: Collection[str], task: TaskDecision,
           capable: Mapping[str, bool] | None = None,
           web_caps: Mapping[str, tuple[bool, bool]] | None = None) -> dict[str, Entry]:
    capable = capable or {}
    web_caps = web_caps or {}
    mode = mode if mode in RUN_MODES else PROFILE
    out: dict[str, Entry] = {}
    has_research = any(a.get("role") == "rnd_compare" and not a.get("parent")
                       for a in agents.values())

    # Returns one agent's Entry, deciding its lead first; memoised in out.
    def one(aid: str) -> Entry:
        if aid in out:
            return out[aid]
        a = agents[aid]
        profile = str(a.get("profile") or "")
        setting = settings.get(profile, AUTO)
        parent = a.get("parent")
        lead = one(parent) if parent in agents and parent != aid else None
        if not enabled:
            reason = GLOBAL_OFF
        elif mode == DISABLE:
            reason = RUN_OFF
        elif setting == OFF:
            reason = OVERRIDE if aid in overrides else PROFILE_OFF
        elif mode == ENABLE:
            reason = RUN_ENABLED
        elif setting == ON:
            reason = PROFILE_ON
        elif lead is not None:
            # Auto under a lead: the lead decides when to hand it a question.
            reason = AUTO_TASK if lead.search else AUTO_NOT_NEEDED
        else:
            names = _members_of(aid, profile, agents)
            research = a.get("role") == "rnd_compare"
            # Naming no one, the decision is the research agents'; a team
            # without one has the task's for its own agents, never a
            # reviewer's (with no task to read, only research searches).
            wanted = (bool(names & set(task.members)) if task.members
                      else research or (not has_research and task.by != "role"
                                        and a.get("role") not in INDEPENDENT_ROLES))
            reason = AUTO_TASK if task.search and wanted else AUTO_NOT_NEEDED
        if lead is not None and reason in ALLOWED and not lead.search:
            reason = PARENT_DENIED
        may_search, may_fetch = web_caps.get(aid, (True, True))
        if not (may_search or may_fetch) and reason not in (GLOBAL_OFF, RUN_OFF):
            reason = NO_WEB_TOOLS
        fetch = reason not in PROHIBITED and (lead is None or lead.fetch) and may_fetch
        e = Entry(agent=aid, profile=profile, setting=setting,
                  search=reason in ALLOWED and may_search, fetch=fetch, reason=reason,
                  capable=capable.get(aid, lead.capable if lead is not None else True))
        out[aid] = e
        return e

    for aid in agents:
        one(aid)
    return {aid: out[aid] for aid in agents}


# Returns the run level in a team's parameters: search_mode when valid, else PROFILE.
def run_mode(params: Mapping | None) -> str:
    m = (params or {}).get("search_mode")
    return m if m in RUN_MODES else PROFILE


# Returns the agent ids in search_overrides (the agents allowed to search for this run
# although their profile is Off); [] when the field is not a list.
def overrides_of(params: Mapping | None) -> list[str]:
    raw = (params or {}).get("search_overrides")
    return [str(x) for x in raw if isinstance(x, str)] if isinstance(raw, list) else []


# Computes a team's effective permissions now: the record attach keeps.
# Inputs: settings defaults to search_settings.current(); task defaults to the kept
#   search_task. With no task to read, Research agents search; search_required forces
#   the decision to search.
# Returns: {version, global, mode, required, paid_enabled, limit, fallback, strict,
#   task, agents: {aid: Entry.view()}, network: network_profiles()}.
# Errors: through search_settings.current.
def compute(params: Mapping | None, *, settings=None, task: TaskDecision | None = None) -> dict:
    from harness.runtime import search_settings

    params = dict(params or {})
    s = settings if settings is not None else search_settings.current()
    agents = team_agents(params)
    task = task or task_of(params) or TaskDecision(False, "No task decision was given.",
                                                   by="role", members=())
    if task.by == "role" and not task.search:
        # No task to read: Research agents, whose work is to look things up,
        # search; no one else does.
        task = TaskDecision(True, "Research agents search when the task says nothing "
                                  "either way.", by="role")
    if params.get("search_required"):
        task = TaskDecision(True, task.why or "The task needs web search.", by=task.by,
                            members=task.members)
    roles = _web_roles(params)
    capable = {aid: a["role"] in roles for aid, a in agents.items() if not a["parent"]}
    entries = decide(agents, enabled=s.enabled, mode=run_mode(params),
                     settings={a["profile"]: s.mode_of(a["profile"]) for a in agents.values()},
                     overrides=set(overrides_of(params)), task=task, capable=capable,
                     web_caps=web_capabilities(params, agents))
    return {"version": VERSION, "global": s.enabled, "mode": run_mode(params),
            "required": bool(params.get("search_required")), "paid_enabled": s.paid_enabled,
            "limit": s.limit_per_run, "fallback": s.fallback, "strict": s.strict,
            "task": task.view(),
            "agents": {aid: e.view() for aid, e in entries.items()},
            "network": network_profiles(agents, s)}


# Returns: The built-in profiles of a team's agents (team_agents) whose own Network in
#   commands is on in settings (search_settings.Settings.network), sorted: what the run keeps
#   at Start for their terminals (harness.runtime.terminal_net.network_of). A profile that
#   cannot have one (terminal_net.network_refusal: Documentation, a custom agent, one that runs
#   no commands) is left out.
def network_profiles(agents: Mapping[str, Mapping], settings) -> list[str]:
    from harness.runtime import terminal_net

    on = getattr(settings, "network", None) or {}
    return sorted({str(a.get("profile") or "") for a in agents.values()
                   if on.get(a.get("profile")) is True
                   and not terminal_net.network_refusal(str(a.get("profile") or ""))})


# Validates a team's search permission fields.
# Returns: (parameter, problem) pairs for an invalid search_mode, malformed
#   search_overrides, search_task or
#   search_policy, and Kimi Platform selected as search connection while the kept
#   record has paid search off.
def check_params(params: Mapping) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if "search_mode" in params and params["search_mode"] not in RUN_MODES:
        out.append(("search_mode", "must be profile, enable or disable"))
    ov = params.get("search_overrides")
    if ov is not None and not (isinstance(ov, list) and all(isinstance(x, str) for x in ov)):
        out.append(("search_overrides", "must be a list of agent ids"))
    if "search_task" in params and task_of(params) is None:
        out.append(("search_task", "must say whether the task searches (search: true or false)"))
    pol = params.get("search_policy")
    if pol is not None:
        ok = isinstance(pol, Mapping) and isinstance(pol.get("agents"), Mapping) and all(
            isinstance(e, Mapping) and isinstance(e.get("search"), bool)
            and isinstance(e.get("fetch"), bool) and e.get("reason") in WORDS
            for e in pol["agents"].values())
        if not ok:
            out.append(("search_policy", "is not a record of search permissions"))
        elif params.get("search_connection") == _paid_connection() \
                and not pol.get("paid_enabled"):
            out.append(("search_connection", ("Paid search is off in Settings → Web search: "
                                              "turn it on there to choose Kimi Platform "
                                              "search for a run.")))
    return out


# Returns a copy of params with search_task set when missing (the planner's decision,
# else classify(task_text)), and search_policy computed
# from the settings now. Called when a person reviews the team (harness.ui.server) and
# by for_new_run.
def attach(params: dict, *, settings=None, task_text: str | None = None,
           planner: Mapping | None = None) -> dict:
    params = dict(params)
    if task_of(params) is None:
        t = from_planner(planner) if planner else None
        if t is None and task_text is not None:
            t = classify(task_text)
        if t is not None:
            params["search_task"] = t.view()
    params["search_policy"] = compute(params, settings=settings)
    return params


# Returns the agents with web tools whose profile has web search Off, each with whether
# the person allowed it for this run, for the run setup page. Reviewers and the
# Evaluator (INDEPENDENT_ROLES) are listed only under run Enable or when already
# allowed. [] when the kept record is missing, Settings had search off, or the run
# level is Disable.
def affected(params: Mapping | None) -> list[dict]:
    pol = (params or {}).get("search_policy")
    if not isinstance(pol, Mapping) or not pol.get("global") or pol.get("mode") == DISABLE:
        return []
    agents = team_agents(params)
    out = []
    for aid, e in (pol.get("agents") or {}).items():
        if isinstance(e, Mapping) and e.get("setting") == OFF and e.get("capable", True):
            # A reviewer or the Evaluator is asked about under Enable only: a
            # search the task needs is the team's own agents'.
            if (agents.get(aid) or {}).get("role") in INDEPENDENT_ROLES \
                    and pol.get("mode") != ENABLE and e.get("reason") != OVERRIDE:
                continue
            out.append({"agent": aid, "profile": e.get("profile", ""),
                        "allowed": e.get("reason") == OVERRIDE})
    return out


# ------------------------------------------------------------------ in a run

# A run's effective permissions as its definition keeps them, plus narrowed when
# Settings' web search was turned off after the run started. Immutable.
@dataclass(frozen=True)
class Persisted:
    agents: Mapping[str, Mapping] = field(default_factory=dict)
    global_on: bool = True
    mode: str = PROFILE
    required: bool = False
    narrowed: bool = False   # turned off in Settings since the run started
    # Why nothing is allowed (``unreadable``): the run's permissions could
    # not be read, so no agent gets a web tool; "" for a readable record.
    refusal: str = ""
    # The built-in profiles whose terminals have Network in commands in this run
    # (network_profiles at Start); web search settings never narrow it.
    network: frozenset = frozenset()

    # Returns the kept entry of an agent; when the agent is not named or not kept, the entry
    # of the role's one top-level agent (chain.ROLE_AGENTS); None when neither is kept.
    def entry(self, agent: str | None = None, role: str | None = None) -> Mapping | None:
        if agent and agent in self.agents:
            return self.agents[agent]
        if role:
            from harness.agents import chain as chain_mod

            aid = chain_mod.ROLE_AGENTS.get(role)
            if aid and aid in self.agents:
                return self.agents[aid]
        return None

    # Whether the kept permissions let the agent (or the role's top-level agent) use tool.
    # Returns: False when Settings' switch is off, when the record could not be read
    #   (refusal) and for an agent the record does not hold (fetch_url included);
    #   otherwise the entry's search flag for web_search and its fetch flag for any other tool.
    def allows(self, tool: str, agent: str | None = None, role: str | None = None) -> bool:
        if not self.global_on or self.refusal:
            return False
        e = self.entry(agent, role)
        if e is None:
            # An agent the reviewed team did not have: no permission was
            # worked out for it, so none is granted.
            return False
        return bool(e.get("search")) if tool == "web_search" else bool(e.get("fetch"))

    # Returns the web tools of a call held to the permission: web_search and fetch_url from
    # web only where allows() says so, other tools unchanged; never more than web.
    def web_for(self, web: Collection[str], agent: str | None = None,
                role: str | None = None) -> frozenset[str]:
        return frozenset(t for t in web if t not in ("web_search", "fetch_url")
                         or self.allows(t, agent, role))


# Returns a helper's web tools: its lead's (inherited), without web_search and fetch_url
# when Settings' switch is off or the record could not be read, and held to the helper's
# own entry (allows: none for a helper the record does not hold). With no kept record,
# none; with no agent named, its lead's.
def helper_web(kept: Persisted | None, inherited: Collection[str],
               agent: str | None) -> frozenset[str]:
    web = frozenset(inherited or ())
    if kept is None:
        return frozenset()
    if not kept.global_on or kept.refusal:
        return frozenset(t for t in web if t not in ("web_search", "fetch_url"))
    return kept.web_for(web, agent=agent) if agent else web


# Returns permissions that allow nothing, for a run whose permissions could not be read:
# Settings' switch counts as off and reason is kept as refusal (cut to 300 characters).
def unreadable(reason: str) -> Persisted:
    return Persisted(agents={}, global_on=False,
                     refusal=" ".join(str(reason or "").split())[:300]
                     or "the run's search permissions could not be read")


# Returns the permissions a definition (or its parameters) keeps as a Persisted, or None
# when it keeps no search_policy record with an agents mapping.
def persisted(definition: Mapping | None) -> Persisted | None:
    if not isinstance(definition, Mapping):
        return None
    params = definition.get("parameters") if isinstance(definition.get("parameters"),
                                                        Mapping) else definition
    pol = params.get("search_policy") if isinstance(params, Mapping) else None
    if not isinstance(pol, Mapping) or not isinstance(pol.get("agents"), Mapping):
        return None
    net = pol.get("network")
    return Persisted(agents={str(k): v for k, v in pol["agents"].items() if isinstance(v, Mapping)},
                     global_on=pol.get("global") is not False,
                     mode=pol.get("mode") if pol.get("mode") in RUN_MODES else PROFILE,
                     required=bool(pol.get("required")),
                     network=frozenset(x for x in net if isinstance(x, str))
                     if isinstance(net, list) else frozenset())


# Returns a fresh run's definition with its permissions kept.
# Inputs: objective or the ticket file's text (first 20000 characters; an unreadable
#   ticket falls back to objective) feeds classify when no task decision is kept.
# Returns: the definition unchanged when it already keeps permissions or has no agents
#   mapping; else a copy whose parameters went through attach.
# Side effects: reads the ticket file.
def for_new_run(definition: dict, *, objective: str = "", ticket: str = "",
                settings=None) -> dict:
    params = definition.get("parameters")
    if persisted(definition) is not None or not isinstance(params, Mapping) \
            or not isinstance(params.get("agents"), Mapping):
        # Only a team of agents keeps the record (its parameters accept it,
        # ``v4.SEARCH_PARAMS``); a definition without agents is refused when
        # it is validated.
        return definition
    text = objective
    if ticket:
        from pathlib import Path

        try:
            text = Path(ticket).read_text(encoding="utf-8")[:20000]
        except (OSError, UnicodeDecodeError):
            pass
    return {**definition, "parameters": attach(dict(definition["parameters"]),
                                               settings=settings, task_text=text or None)}


# Returns what a running or resumed run may do: its kept permissions, or, for a
# definition without them, permissions computed now from its parameters and the current
# settings. When Settings' web search is off now, the result has global_on False and
# narrowed True, so no tool is allowed; no later setting change grants more than the
# kept record. None for a definition that is not a mapping.
# Errors: through search_settings.current when settings is None.
def for_run(definition: Mapping | None, *, settings=None) -> Persisted | None:
    from harness.runtime import search_settings

    s = settings if settings is not None else search_settings.current()
    p = persisted(definition)
    if p is None:
        if not isinstance(definition, Mapping):
            return None
        params = definition.get("parameters") if isinstance(definition.get("parameters"),
                                                            Mapping) else definition
        p = persisted({"parameters": {"search_policy": compute(params, settings=s)}})
        if p is None:
            return None
    if not s.enabled and p.global_on:
        return Persisted(agents=p.agents, global_on=False, mode=p.mode, required=p.required,
                         narrowed=True, network=p.network)
    return p


# Decides whether a Dependency check call that judges an added or upgraded dependency
# may search (Auto's decision at the call; the kept record is not changed).
# Returns: True only for the dependency_check role whose kept entry is Auto with reason
#   auto_not_needed, with Settings' switch on and a task that did not say to work
#   offline; False otherwise. The caller checks dependency_search.NEEDED.
def dependency_auto(kept: Persisted | None, params: Mapping | None, agent: str | None,
                    role: str | None) -> bool:
    if kept is None or not kept.global_on or role != DEPENDENCY_ROLE:
        return False
    e = kept.entry(agent, role)
    if not isinstance(e, Mapping) or e.get("reason") != AUTO_NOT_NEEDED \
            or e.get("setting", AUTO) != AUTO:
        return False
    pol = (params or {}).get("search_policy")
    task = pol.get("task") if isinstance(pol, Mapping) else None
    return not (isinstance(task, Mapping) and task.get("why") == OFFLINE_WHY)


# Decides whether a Dependency check's Auto permission to search (kept reason auto_task)
# is held to calls that judge an added or upgraded dependency, as Auto's rule for the role
# says. A task decision whose members name the agent (its id, profile or base profile:
# only the Task Planner's answer or a person's edit names it; the rules never do) is a
# deliberate grant and is not held.
# Returns: True for the dependency_check role whose kept entry is Auto with reason
#   auto_task and is not named in the kept task's members; False otherwise. The caller
#   checks dependency_search.NEEDED.
def dependency_held(kept: Persisted | None, params: Mapping | None, agent: str | None,
                    role: str | None) -> bool:
    if kept is None or role != DEPENDENCY_ROLE:
        return False
    e = kept.entry(agent, role)
    if not isinstance(e, Mapping) or e.get("reason") != AUTO_TASK \
            or e.get("setting", AUTO) != AUTO:
        return False
    pol = (params or {}).get("search_policy")
    task = pol.get("task") if isinstance(pol, Mapping) else None
    members = {str(m) for m in (task.get("members") or ()) if isinstance(m, str)} \
        if isinstance(task, Mapping) and isinstance(task.get("members"), list) else set()
    agents = team_agents(params)
    aid = agent if agent in agents else None
    if aid is None and role:
        from harness.agents import chain as chain_mod

        aid = chain_mod.ROLE_AGENTS.get(role)
    a = agents.get(aid or "")
    return not (a is not None and members and _members_of(aid, a["profile"], agents) & members)


# Returns the agents the team's permissions (for_run) let search; an empty set when
# Settings' switch is off; None only when params is not a mapping.
def searching_agents(params: Mapping | None) -> set[str] | None:
    p = for_run({"parameters": params} if isinstance(params, Mapping) else None)
    if p is None:
        return None
    if not p.global_on:
        return set()
    return {aid for aid, e in p.agents.items() if e.get("search")}


# Returns the research agents a task requires to search (search_required set): those
# the permissions let search. Each entry of their chains must then be able to search
# (availability.entry_check). Empty when not required or when the permissions cannot be
# read.
def required_searchers(params: Mapping | None) -> frozenset[str]:
    if not isinstance(params, Mapping) or not params.get("search_required"):
        return frozenset()
    from harness.research import run as research_run

    try:
        allowed = searching_agents(params) or set()
        return frozenset(a for a in research_run.research_agents(params) if a in allowed)
    except Exception:  # noqa: BLE001 - unreadable here: Start's own check says why
        return frozenset()


# Returns the Dependency check agents whose Auto would search when they judge a
# dependency (dependency_auto), so their runtimes can be granted search
# (routes.broker_grants).
def dependency_searchers(params: Mapping | None) -> set[str]:
    p = for_run({"parameters": params} if isinstance(params, Mapping) else None)
    if p is None or not p.global_on:
        return set()
    return {aid for aid, a in team_agents(params).items()
            if a["role"] == DEPENDENCY_ROLE and dependency_auto(p, params, aid, DEPENDENCY_ROLE)}


# Returns the connection id of paid search (routes.KIMI_PLATFORM).
def _paid_connection() -> str:
    from harness.research import routes

    return routes.KIMI_PLATFORM


# Says why a run may not use paid Kimi Platform search.
# Inputs: a definition or its parameters; settings is Settings > Web search now (None:
#   not consulted), which can only narrow the answer.
# Returns: "" when it may; otherwise the first failed rule: the parameters are a
#   mapping, the run level is not Disable, Kimi Platform is the selected search
#   connection, the kept record (computed now when there is none) has paid search on,
#   settings (when given) has search and paid search on, some agent may search, and
#   chain.approved_allowance is above zero.
# Read by harness.research.run (whether paid search is approved for the run), the CLI,
# search_switch and harness.ui.search_view. It does not check the spending cap amount;
# routes.resolve does.
def paid_refusal(definition: Mapping | None, *, settings=None) -> str:
    from harness.agents import chain
    from harness.research import routes

    params = definition.get("parameters") if isinstance(definition, Mapping) and isinstance(
        definition.get("parameters"), Mapping) else definition
    if not isinstance(params, Mapping):
        return "paid search needs a run whose team selected it"
    if run_mode(params) == DISABLE:
        return "web search is off for this run"
    if routes.selection(params).connection != routes.KIMI_PLATFORM:
        return ("paid Kimi Platform search is used only when it is selected as the run's "
                "search connection")
    pol = params.get("search_policy")
    kept = isinstance(pol, Mapping)
    if not kept:
        # A team that kept no record yet (one about to start): worked out now,
        # as the run will keep it (``for_new_run``), never assumed.
        pol = compute(params, settings=settings)
        params = {**params, "search_policy": pol}
    if pol.get("paid_enabled") is not True:
        return ("paid search was not enabled when this run started" if kept else
                "paid search is turned off in Settings")
    if settings is not None and not settings.enabled:
        return UNAVAILABLE[USER_DISABLED]
    if settings is not None and not settings.paid_enabled:
        return "paid search is turned off in Settings"
    if not searching_agents(params):
        return "no agent of this run may search"
    if chain.approved_allowance(dict(params)) <= 0:
        return ("this run was approved with no API spending, so it cannot pay for searches; "
                "start a new run with paid search approved")
    return ""


# ------------------------------------------------------------------ required search

# Where each cause is fixed: Settings → Web search, the run's own Web search
# section, an agent's profile, or Model providers.
SETTINGS_AT, RUN_AT, PROVIDERS_AT = "#settings/search", "#search", "#settings/providers"


# Why a required search cannot run: a code from UNAVAILABLE, a message, the agent, the
# page anchor where it is fixed, and whether the cause is a connection (route) rather
# than a permission.
@dataclass(frozen=True)
class Unavailable:
    code: str
    message: str
    agent: str = ""
    fix: str = ""            # the page anchor where it is fixed
    # A connection cause (no route can serve), which the route record's own
    # words say with the connections that could (``routes.start_refusal``);
    # False for a permission cause, said here.
    route: bool = False

    # Returns the cause as a dict for the pages.
    def view(self) -> dict:
        return {"code": self.code, "message": self.message, "agent": self.agent,
                "fix": self.fix, "route": self.route}


# Returns the profile's display name, or the agent id for an unknown profile.
def _label(aid: str, profile: str) -> str:
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID.get(profile)
    return d.name if d is not None else aid


# Returns the required-search code for a route that cannot serve: from its status, or,
# with no route, PAID_NOT_AUTHORIZED when the refusal mentions paid search, else
# UNSUPPORTED.
def code_for_route(route, refusal: str = "") -> str:
    from harness.research import routes

    if route is None:
        return PAID_NOT_AUTHORIZED if "paid" in refusal.lower() else UNSUPPORTED
    return {routes.DISCONNECTED: NO_CONNECTION, routes.DISABLED: NO_CONNECTION,
            routes.UNSUPPORTED: UNSUPPORTED, routes.LIMITED: ALLOWANCE_EXHAUSTED,
            routes.REFUSED: PROVIDER_REFUSED}.get(route.status, UNSUPPORTED)


# Says why a run whose task needs web search (search_required) cannot search.
# Inputs: rts defaults to accounts.routes(); settings to the current settings when the
#   permissions are computed now.
# Returns: None when search is not required or some allowed agent's chain entry resolves
#   to a route. Otherwise an Unavailable, checked in order: search off in Settings or
#   for the run; every capable top-level agent denied with at least one profile Off;
#   Kimi Platform selected while paid search is off; else the first allowed agent's
#   first failing entry, with a connection code.
# Side effects: reads the connection records through routes.
def required_unavailable(params: Mapping | None, *, rts=None,
                         settings=None) -> Unavailable | None:
    from harness.research import routes

    params = dict(params or {})
    if not params.get("search_required"):
        return None
    pol = params.get("search_policy")
    pol = pol if isinstance(pol, Mapping) else compute(params, settings=settings)
    p = for_run({"parameters": {**params, "search_policy": pol}}, settings=settings)
    if p is None or not p.global_on:
        return Unavailable(USER_DISABLED, "This task needs web search, and web search is "
                                          "turned off in Settings → Web search. Turn it on "
                                          "to start.", fix=SETTINGS_AT)
    if p.mode == DISABLE:
        return Unavailable(USER_DISABLED, "This task needs web search, and it is disabled "
                                          "for this run. Choose Use profile settings or "
                                          "Enable for this run.", fix=RUN_AT)
    agents = team_agents(params)
    tops = {aid: e for aid, e in p.agents.items() if e.get("capable", True)
            and not (agents.get(aid) or {}).get("parent")}
    # A reviewer's or the Evaluator's Off is its default: named last.
    off = sorted((aid for aid, e in tops.items() if e.get("reason") == PROFILE_OFF),
                 key=lambda aid: ((agents.get(aid) or {}).get("role") in INDEPENDENT_ROLES, aid))
    if tops and off and not any(e.get("search") for e in tops.values()):
        return Unavailable(PROFILE_RESTRICTED,
                           f"This task needs web search, and "
                           f"{_label(off[0], tops[off[0]].get('profile', ''))} has web search "
                           "Off in its profile. Allow it for this run, or change its profile.",
                           agent=off[0], fix=RUN_AT)
    sel = routes.selection(params)
    paid_on = settings.paid_enabled if settings is not None else bool(pol.get("paid_enabled"))
    if sel.connection == routes.KIMI_PLATFORM and not paid_on:
        return Unavailable(PAID_NOT_AUTHORIZED, "This task needs web search through paid Kimi "
                                                "Platform search, and paid search is off in "
                                                "Settings → Web search.", fix=SETTINGS_AT)
    # The connections: the first agent allowed to search with no route that works.
    from harness.agents import chain as chain_mod

    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    cap = chain_mod.approved_allowance(params)
    first: Unavailable | None = None
    for aid, conns in routes.agent_connections(params).items():
        if aid in tops and not tops[aid].get("search"):
            continue
        for c in conns:
            r = routes.resolve(c, selected=sel.connection or None, paid_approved=cap > 0,
                               cap_usd=cap, rts=rts, default=sel.default or None)
            if r.ok:
                return None
            if first is None:
                target = sel.connection or (sel.default if c not in routes.SUBSCRIPTION_ROUTES
                                            and sel.default else c)
                route = routes.route_for(target, rts) if target else None
                code = (PAID_NOT_AUTHORIZED if sel.connection == routes.KIMI_PLATFORM
                        and route is not None and route.available
                        else code_for_route(route, r.refusal))
                first = Unavailable(code, f"This task needs web search, and "
                                          f"{_label(aid, tops.get(aid, {}).get('profile', ''))} "
                                          f"cannot search: {r.refusal.rstrip('.')}. "
                                          + UNAVAILABLE[code].split('. ', 1)[-1], agent=aid,
                                  fix=RUN_AT if code == PAID_NOT_AUTHORIZED else PROVIDERS_AT,
                                  route=True)
    return first


# ------------------------------------------------------------------ for the page

# Returns a team's search permissions as its review page shows them: global, mode,
# required, paid_enabled, task, one row per agent with web tools (search, fetch, reason
# and its words), affected, and unavailable for a task that needs search. None when the
# team keeps no record.
def view(params: Mapping | None, *, rts=None) -> dict | None:
    from harness.runtime.agent_profiles import BY_ID

    params = dict(params or {})
    pol = params.get("search_policy")
    if not isinstance(pol, Mapping) or not isinstance(pol.get("agents"), Mapping):
        return None
    agents = team_agents(params)
    rows = []
    for aid, e in pol["agents"].items():
        if not isinstance(e, Mapping) or not e.get("capable", True):
            continue
        d = BY_ID.get(str(e.get("profile") or ""))
        rows.append({"agent": aid, "name": d.name if d is not None else aid,
                     "helper": bool((agents.get(aid) or {}).get("parent")),
                     "setting": e.get("setting"), "search": bool(e.get("search")),
                     "fetch": bool(e.get("fetch")), "reason": e.get("reason"),
                     "line": WORDS.get(str(e.get("reason")), "")})
    un = required_unavailable(params, rts=rts) if params.get("search_required") else None
    task = pol.get("task") if isinstance(pol.get("task"), Mapping) else {}
    return {"global": pol.get("global") is not False, "mode": pol.get("mode", PROFILE),
            "required": bool(pol.get("required")), "paid_enabled": bool(pol.get("paid_enabled")),
            "task": dict(task), "agents": rows, "affected": affected(params),
            "unavailable": un.view() if un is not None else None}


# ------------------------------------------------------------------ fetch is not search

# Search engines' result pages: fetching one is a web search by another name.
_SEARCH_PAGES = re.compile(
    r"^https?://(?:[a-z0-9-]+\.)*(?:google\.[a-z.]+/search|bing\.com/search|duckduckgo\.com/|"
    r"html\.duckduckgo\.com/|search\.yahoo\.com/|search\.brave\.com/|yandex\.[a-z.]+/search|"
    r"baidu\.com/s\b|ecosia\.org/search|startpage\.com/|kagi\.com/search|"
    r"search\.marginalia\.nu/|searx[a-z0-9.-]*/search|[a-z0-9.-]+/search\?(?:.*&)?q=)",
    re.IGNORECASE)


# Whether url is a search engine's result page (_SEARCH_PAGES). The fetch_url tool
# refuses such a URL for an agent without web_search (harness.research.tools), so
# reading a page cannot stand in for a search.
def is_search_url(url: str) -> bool:
    return bool(_SEARCH_PAGES.match(str(url or "").strip()))
