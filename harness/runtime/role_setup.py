# harness/runtime/role_setup.py
# Purpose: Each agent profile's model demand (light, standard, deep) and the reasoning setting sent for its role, with sources.
# Used by: harness.runtime.profile_defaults, harness.subscription.plan_role, harness.agents.roles.
# The recommended setup (harness.runtime.profile_defaults) gives each agent profile a model by
# its demand: light (scoped work: a helper's one assignment, a dependency check, a summary;
# the most quota-efficient eligible model), standard (ordinary
# implementation, tests, substantial documentation, browser checks; a capable balanced
# model) or deep (difficult planning, architecture, diagnosis and demanding evaluation; the
# strongest eligible model). Each role also gets a reasoning setting proportionate to that
# work, sent only on routes whose pinned runtime takes one (ROUTE_EFFORT, from the capability
# registry: the ChatGPT plan through Codex turn/start effort, the Claude subscription through
# Claude Code --effort). Kimi Code and the GLM Coding Plan get none (NO_EFFORT). The setting
# depends on the profile, the route and the model's family, not on which model was saved for
# the profile. Nothing here changes which work a run asks for, its checks or its review, and
# availability fallback is not decided here. Every entry names its sources (SOURCES).

from __future__ import annotations

from dataclasses import dataclass

from harness.catalog import capabilities

SOURCES: dict[str, str] = {
    "claude-usage": "https://support.claude.com/en/articles/14552983-models-usage-and-limits-in-claude-code"
                    " (read 2026-10-14): 'Sonnet for most coding (features, tests, known bugs, "
                    "refactors); Opus when you're genuinely stuck or the change is wide (hard "
                    "debugging, cross-cutting refactors, architecture calls); Haiku for quick "
                    "mechanical work'; 'Opus costs several times more per turn than Sonnet, and "
                    "Sonnet more than Haiku'; 'plan with Opus, execute with Sonnet'",
    "claude-effort": "https://code.claude.com/docs/en/model-config (read 2026-10-14): Opus 5.5, "
                     "Sonnet 5.5, Haiku 5.5: low, medium, high, xhigh, max; 'Opus 5.5, Sonnet "
                     "5.5, and Haiku 5.5 default to medium'; 'Models not listed here do not "
                     "support effort'; pinned Claude Code 2.1.296 `claude --help`: '--effort "
                     "<level> ... (low, medium, high, xhigh, max)'",
    "claude-effort-api": "https://platform.claude.com/docs/en/build-with-claude/effort (read "
                         "2026-10-14): high 'Complex reasoning, difficult coding problems, agentic "
                         "tasks'; medium 'Agentic tasks that require a balance of speed, cost, and "
                         "performance'; low 'Simpler tasks that need the best speed and lowest "
                         "costs, such as subagents'; Sonnet 5.5 'For agentic coding and multistep "
                         "tool use, start with medium for well-specified tasks'; Haiku 5.5 'Start "
                         "with medium for most work, including agentic coding' and 'In long agent "
                         "prompts, the model is more likely to skip a search, stop early, or skip a "
                         "check at low'",
    "live-evidence": "accepted live runs: the "
                     "Task Planner, reviewers, research and the Evaluator on GPT-6.1 Sol at Codex's "
                     "default (low) and builders on Sonnet 5.5 at Claude Code's default (medium) "
                     "produced accepted work; K3 256K research took Kimi Plus's 5-hour window "
                     "from 0 to 40.8% in 17 requests",
    "chatgpt-selection": "https://learn.chatgpt.com/docs/model-selection (read 2026-10-14): "
                         "Luna 'Scoped tasks, triage, and frequent automations'; 'Luna · Low: "
                         "Fine-grained edits, well-scoped problem-solving, and simple data "
                         "extraction'; GPT-6.1 Sol 'Complex tasks where you also need to manage "
                         "time and cost'; 'GPT-6.1 Sol · Medium: Complex technical work and "
                         "coordinated deliverables you expect to revise'; its recommender, "
                         "Software engineering, balanced: 'Fix a well-scoped bug' Luna medium, "
                         "'Build application features' GPT-6.1 Sol medium, 'Migrate an app or "
                         "service' GPT-6.1 Sol high; Research: 'Analyze data and solve problems' "
                         "GPT-6.1 Sol high, 'Organize information and prioritize work' Luna "
                         "medium (low for usage); 'keep the lightest setting that meets your "
                         "quality bar'",
    "codex-levels": "pinned Codex 0.160.0 `codex debug models --bundled` (offline, 2026-10-14): "
                    "every listed model supports low, medium, high, xhigh, max; defaults "
                    "gpt-6.1-sol low, gpt-6-astra low, gpt-6-sol medium, gpt-6-luna medium",
    "kimi-cli": "pinned Kimi Code CLI 2.1.1 `kimi --help` (2026-10-14): no reasoning or effort "
                "option; kimi.com/code/docs/en/kimi-code/models.html: kimi-for-coding "
                "'Performance close to K3 with more efficient thinking'",
    "glm-plan": "docs.z.ai/devpack/overview: 'All plans support GLM-5.3, GLM-5.3-Flash'; credits "
                "per output token 24 (GLM-5.3) and 8 (Flash); the plan runs through Claude Code, "
                "whose effort table does not list GLM models",
    "documentation-rule": "harness/specialists/documentation.py RULE: the role runs only when a "
                          "change alters a public interface, adds a module, changes setup, "
                          "configuration or a command line, or the task asks for documentation",
    "live-quota-readings": "live runs (harness usage readings before and after each run, "
                      "requests from each run's plan_call records): Documentation ran on every "
                      "milestone build and repair (run-5caef05c4bcf, long-horizon: 24 requests "
                      "on Kimi for Coding before it was stopped; run-8b2aa7c784a7, diagnose and "
                      "repair: 13). Kimi Plus's 5-hour window moved 1.15-1.5% per request (9.2% "
                      "-> 44.6% for 24 Documentation requests; 0 -> 50.8% for 44 builder and "
                      "Documentation requests; 0 -> 9.2% for 6). Claude Pro's moved about 0.3% "
                      "per request (Sonnet 5.5: 11% -> 17% for 21 requests; 6% -> 11% for 16; 17% -> 33% "
                      "for 55, 14 of them Sonnet 5.5 as Documentation in run-57d844d91bb7 and its "
                      "resumption run-58238eae4340, which ended awaiting approval)",
}


# One profile's demand, reasoning level (a REASONING row), one-line reason and SOURCES keys.
@dataclass(frozen=True)
class Tier:
    demand: str          # light | standard | deep
    level: str           # "deep" | "standard" | "light" | "helper": the row of REASONING
    why: str             # one line: why this demand and setting
    sources: tuple[str, ...]


# One entry per agent profile (harness.runtime.agent_profiles.PROFILES).
TIERS: dict[str, Tier] = {
    "spec": Tier("deep", "deep", "Plans the whole task and proposes the team: difficult planning.",
                 ("claude-usage", "chatgpt-selection")),
    "research": Tier("deep", "deep", "Compares approaches before anything is built: planning and "
                     "diagnosis.", ("claude-usage", "chatgpt-selection")),
    "lead-researcher": Tier("deep", "deep", "Splits a research question and combines the answers.",
                            ("claude-usage", "chatgpt-selection")),
    "lead-builder": Tier("deep", "deep", "Architecture and integration of several helpers' work.",
                         ("claude-usage",)),
    "reviewer-security": Tier("deep", "deep", "Demanding evaluation: its findings can block a "
                              "candidate.", ("claude-usage", "chatgpt-selection")),
    "reviewer-architecture": Tier("deep", "deep", "Demanding evaluation of design decisions.",
                                  ("claude-usage", "chatgpt-selection")),
    "lead-reviewer": Tier("deep", "deep", "Its verdict is the only one its helpers' findings reach.",
                          ("claude-usage", "chatgpt-selection")),
    "evaluator": Tier("deep", "deep", "Scores the work against protected criteria: demanding "
                      "evaluation.", ("claude-usage", "chatgpt-selection")),
    "builder": Tier("standard", "standard", "Ordinary implementation with its tests.",
                    ("claude-usage", "chatgpt-selection")),
    "test-engineer": Tier("standard", "standard", "Test development from the definition of done.",
                          ("claude-usage",)),
    "documentation": Tier("standard", "standard", "Substantial documentation: it runs only when the "
                          "change alters interfaces, setup, configuration or commands, derives "
                          "every statement from the code and checks commands and links.",
                          ("documentation-rule", "live-quota-readings", "claude-usage",
                           "claude-effort-api", "chatgpt-selection")),
    "author": Tier("standard", "standard", "Standalone writing from recorded results and figures.",
                   ("claude-usage", "chatgpt-selection")),
    "illustrator": Tier("standard", "standard", "Diagram and figure construction from recorded data.",
                        ("claude-usage", "chatgpt-selection")),
    "planner": Tier("standard", "standard", "Splits an objective into tasks.",
                    ("chatgpt-selection",)),
    "browser-acceptance": Tier("standard", "standard", "Tries the application against the "
                               "definition of done; needs image input.", ("chatgpt-selection",)),
    "visual-inspector": Tier("standard", "standard", "Inspects screenshots; needs image input.",
                             ("chatgpt-selection",)),
    "builder-helper": Tier("light", "helper", "One scoped part for a lead, who integrates and "
                           "tests it: a well-scoped change.", ("claude-usage", "chatgpt-selection")),
    "research-helper": Tier("light", "light", "Answers one assigned question by reading: a quick "
                            "lookup.", ("claude-usage", "chatgpt-selection")),
    "reviewer-helper": Tier("light", "light", "Inspects one part for a lead reviewer; its findings "
                            "carry no veto.", ("chatgpt-selection",)),
    "coordinator": Tier("light", "light", "Combines reviews and research into a summary.",
                        ("chatgpt-selection",)),
    "dependency-check": Tier("light", "light", "Checks changed dependencies: mechanical work.",
                             ("claude-usage", "chatgpt-selection")),
    "risk-checker": Tier("light", "light", "Classifies one bounded action-metadata packet: a quick "
                         "structured check.", ("claude-usage", "chatgpt-selection")),
    "escalation": Tier("light", "light", "Explains in a few lines why a run needs a decision.",
                       ("claude-usage", "chatgpt-selection")),
    "designer": Tier("light", "light", "Designs workflows in a conversation and drafts agent text; "
                     "Haskap's validator decides what is kept.",
                             ("claude-usage", "chatgpt-selection")),
    "cad-builder": Tier("standard", "standard", "Builds a CAD model as parametric source and tests "
                        "it with the CAD tools: ordinary implementation.",
                        ("claude-usage", "chatgpt-selection")),
    "cad-reviewer": Tier("deep", "deep", "Reviews a CAD model in 3D against every requirement; "
                         "its findings can send the work back; needs image input.",
                         ("claude-usage", "chatgpt-selection")),
    "attacker": Tier("deep", "deep", "Finds and proves one class of weakness in the started "
                     "application: careful reasoning over the code and the running copy.",
                     ("claude-usage", "chatgpt-selection")),
}
DEFAULT = Tier("standard", "standard", "A role with no entry: ordinary work.", ())

# The setting each kind of work gets on each route that takes one. The scales
# are each provider's own ("The effort scale is calibrated per model",
# claude-effort), so a row need not be the same word on both:
# * deep: Claude ``high`` ("Complex reasoning, difficult coding problems",
#   claude-effort-api; Opus 5.5 would otherwise run at ``medium``); ChatGPT
#   ``medium`` ("GPT-6.1 Sol · Medium: Complex technical work", one step above
#   Codex's default ``low`` for GPT-6.1 Sol, which already produced accepted
#   plans and reviews, live-evidence; the ChatGPT plan also reached its limit
#   once, so not higher).
# * standard: ``medium`` on both, which is what these models already run at
#   (Sonnet 5.5 and GPT-6 Sol defaults): "start with medium for well-specified
#   tasks"; "Build application features" GPT-6.1 Sol medium.
# * light: ChatGPT ``low`` ("Luna · Low: ... well-scoped problem-solving, and
#   simple data extraction"); Claude ``medium``, Haiku 5.5's own default:
#   Haskap's prompts are long agent prompts, where Haiku at ``low`` "is more
#   likely to skip a search, stop early, or skip a check".
# * helper (a builder's helper writes code): ``medium`` on both ("Fix a
#   well-scoped bug" Luna medium).
REASONING: dict[str, dict[str, str]] = {
    "deep": {"claude-code": "high", "chatgpt": "medium"},
    "standard": {"claude-code": "medium", "chatgpt": "medium"},
    "light": {"claude-code": "medium", "chatgpt": "low"},
    "helper": {"claude-code": "medium", "chatgpt": "medium"},
}
# The levels Haskap sends, where the route's pinned runtime takes them.
SENT_EFFORTS = frozenset({"low", "medium", "high"})
# The routes whose pinned runtime takes a reasoning setting, how, and the
# levels Haskap sends there: the capability registry's (``effort``), every
# model Haskap offers on them taking these.
ROUTE_EFFORT: dict[str, tuple[str, frozenset]] = {
    r: (f.effort, SENT_EFFORTS & f.effort_levels)
    for r in capabilities.route_ids() if (f := capabilities.route(r)).effort}
# Why a route gets none (the registry's).
NO_EFFORT: dict[str, str] = {r: f.no_effort for r in capabilities.route_ids()
                             if (f := capabilities.route(r)).no_effort}


# Returns the profile's Tier, or DEFAULT (standard) for a profile with no entry.
def tier(profile: str) -> Tier:
    return TIERS.get(profile, DEFAULT)


# Returns the profile's demand: "light", "standard" or "deep".
def demand(profile: str) -> str:
    return tier(profile).demand


# Returns the reasoning effort to send for one call of a profile on a route.
# Inputs: route is a subscription route id; model is the model id of the call ("" skips the
#   model check).
# Returns: The REASONING level of the profile's tier for that route (an unknown level reads as
#   the standard row), or None when the route is not in ROUTE_EFFORT, when route is
#   "claude-code" and a model is given that starts with neither "anthropic/" nor "claude-",
#   or when the level is not one the route accepts. None means the runtime's own default.
def effort_for(profile: str, route: str, model: str = "") -> str | None:
    if route not in ROUTE_EFFORT:
        return None
    if route == "claude-code" and model and not model.startswith(("anthropic/", "claude-")):
        return None
    level = REASONING.get(tier(profile).level, REASONING["standard"]).get(route)
    return level if level in ROUTE_EFFORT[route][1] else None


# Returns the setting as the proposal shows it: the effort_for level, or "runtime default
# (<reason>)" with the route's NO_EFFORT reason (or a generic one).
def effort_words(profile: str, route: str, model: str = "") -> str:
    level = effort_for(profile, route, model)
    if level:
        return level
    return "runtime default (" + NO_EFFORT.get(route, "this route takes no reasoning setting") + ")"


# The engine role of a call (harness.models.Role value) to its agent profile:
# a lead is the call with a place in the delegation tree; a helper's profile
# follows its permissions (harness.delegation.PERMISSIONS).
_ROLE_PROFILE = {"spec": "spec", "planner": "planner", "rnd_compare": "research",
                 "builder": "builder", "documentation": "documentation",
                 "security_reviewer": "reviewer-security",
                 "architecture_reviewer": "reviewer-architecture", "evaluator": "evaluator",
                 "synthesizer": "coordinator", "dependency_check": "dependency-check",
                 "escalation": "escalation", "test_engineer": "test-engineer",
                 "browser_acceptance": "browser-acceptance", "visual_inspector": "visual-inspector"}
_LEAD = {"builder": "lead-builder", "rnd_compare": "lead-researcher",
         "security_reviewer": "lead-reviewer"}
_HELPER = {"builder": "builder-helper", "reader": "research-helper", "reviewer": "reviewer-helper"}


# Returns the agent profile id one model call speaks for.
# Inputs: role is a harness.models.Role or its string value; delegation is set for a lead
#   (a call with a place in the delegation tree); permissions is a helper's permission set.
# Returns: For "helper", the profile of its permissions (builder-helper when unknown); for a
#   delegating builder, rnd_compare or security_reviewer, its lead profile; else the mapped
#   profile, or the role value itself when it has no mapping.
def profile_for_call(role, *, delegation: str | None = None, permissions: str | None = None) -> str:
    r = str(getattr(role, "value", role) or "")
    if r == "helper":
        return _HELPER.get(str(permissions or ""), "builder-helper")
    if delegation and r in _LEAD:
        return _LEAD[r]
    return _ROLE_PROFILE.get(r, r)
