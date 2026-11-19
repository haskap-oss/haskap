# harness/runtime/context_strategy.py
# Purpose: Each agent profile's Context management setting, and how it keeps a conversation inside a given model's window.
# Used by: harness.agents.roles, harness.subscription.broker, harness.subscription.plan_role,
#   harness.ui.server, harness.cli.
# Each agent profile has one Context management mode, kept apart from its models in
# <config dir>/context-management.json:
#     {"version": 1, "profiles": {"<profile id>": "auto" | "quality" | "conserve"},
#      "saved_at": <time>}
# An unset profile reads as Auto. There is no global context or output threshold.
# For one call, effective() turns the mode, the role and the task complexity into a
# behaviour (full, standard or lean), and concrete() turns the behaviour into runtime
# settings for the model on that connection, from the capability registry only
# (harness.catalog.capabilities): its window, maximum output, reasoning, and the compaction
# controls the provider documents and that were seen to work (on the GLM Coding Plan also
# Z.ai's documented CLAUDE_CODE_AUTO_COMPACT_WINDOW, which the registry does not record as
# effective). An undocumented control is never set; where none compacts earlier, the
# runtime's own compaction applies and the words say so. An unknown window is never
# guessed: no larger window is asked for and compaction is left to the runtime. The per-task
# token limit (harness.runtime.token_settings) is separate.
# Reading or saving sends nothing to any provider.


from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from harness.catalog import capabilities
from harness.runtime import private_json

NAME = "context-management.json"
LOCK = "context-management.lock"
AUTO, QUALITY, CONSERVE = "auto", "quality", "conserve"
MODES = (AUTO, QUALITY, CONSERVE)
LABEL = {AUTO: "Auto", QUALITY: "Favor quality", CONSERVE: "Conserve usage"}
FULL, STANDARD, LEAN = "full", "standard", "lean"
BEHAVIOURS = (FULL, STANDARD, LEAN)
SMALL, MEDIUM, LARGE = "small", "standard", "large"
COMPLEXITIES = (SMALL, MEDIUM, LARGE)
# The per-profile modes handed to a sandboxed run by its supervisor (harness.cli, through
# handoff): the sandbox hides the configuration folder. Only the profiles are handed; the task
# complexity is set in-process with set_task.
ENV = "HASKAP_CONTEXT_SETTINGS"

# What each agent's work needs of its context, by profile id.
PLANNING, RESEARCH, BUILD, REVIEW, DOCUMENTATION = (
    "planning", "research", "build", "review", "documentation")
# Other agents, by their actual work: combining whole reviews and findings
# (the Coordinator), a browser session whose screenshots and page states
# accumulate, and one bounded look (a dependency check, an escalation
# summary, a screenshot description).
SYNTHESIS, BROWSER, SHORT = "synthesis", "browser", "short"
KIND = {"spec": PLANNING, "planner": PLANNING,
        "research": RESEARCH, "lead-researcher": RESEARCH, "research-helper": RESEARCH,
        "builder": BUILD, "lead-builder": BUILD, "builder-helper": BUILD, "test-engineer": BUILD,
        "reviewer-security": REVIEW, "reviewer-architecture": REVIEW, "lead-reviewer": REVIEW,
        "reviewer-helper": REVIEW, "evaluator": REVIEW,
        "documentation": DOCUMENTATION, "author": DOCUMENTATION, "illustrator": BUILD,
        "cad-builder": BUILD, "cad-reviewer": REVIEW, "attacker": BUILD,
        "coordinator": SYNTHESIS,
        "browser-acceptance": BROWSER,
        "dependency-check": SHORT, "escalation": SHORT, "visual-inspector": SHORT,
        "risk-checker": SHORT}
# Auto: the behaviour by what the role needs and how complex the task is.
AUTO_POLICY = {
    # Goals, constraints and decisions, not the whole conversation again: the
    # state card carries them across a compaction.
    PLANNING: {SMALL: LEAN, MEDIUM: LEAN, LARGE: STANDARD},
    # Sources compared side by side: the long window helps synthesis.
    RESEARCH: {SMALL: STANDARD, MEDIUM: FULL, LARGE: FULL},
    # Targeted reading for a small change; the whole window for cross-file work.
    BUILD: {SMALL: LEAN, MEDIUM: STANDARD, LARGE: FULL},
    # The candidate, the criteria and the evidence, whole: never compacted
    # early to save usage.
    REVIEW: {SMALL: FULL, MEDIUM: FULL, LARGE: FULL},
    # The changed files and verified evidence, not the repository again.
    DOCUMENTATION: {SMALL: LEAN, MEDIUM: LEAN, LARGE: STANDARD},
    SYNTHESIS: {SMALL: STANDARD, MEDIUM: STANDARD, LARGE: FULL},
    BROWSER: {SMALL: STANDARD, MEDIUM: STANDARD, LARGE: STANDARD},
    SHORT: {SMALL: LEAN, MEDIUM: LEAN, LARGE: LEAN},
}
# Conserve usage never compacts a reviewer's candidate early.
CONSERVE_FLOOR = {REVIEW: STANDARD}

AUTO_WORDS = {
    PLANNING: "keeps goals, constraints and decisions; does not re-send the whole conversation",
    RESEARCH: "keeps sources and citations; uses the long window to compare them",
    BUILD: "reads what the change needs; keeps the whole window for cross-file work",
    REVIEW: "keeps the candidate, criteria and evidence whole; never compacts early",
    DOCUMENTATION: "uses the changed files and verified evidence; does not re-send the repository",
    SYNTHESIS: "keeps the reviews and findings it combines whole",
    BROWSER: "keeps the page states and screenshots of its session",
    SHORT: "one bounded look: little context needed",
}


# Returns the profile's kind of work (KIND); a custom agent has its base's kind
# (agent_profiles.base_of); an unknown profile reads as SYNTHESIS.
def kind_of(profile_id: str) -> str:
    from harness.runtime import agent_profiles

    return KIND.get(profile_id) or KIND.get(agent_profiles.base_of(profile_id), SYNTHESIS)


# Returns the behaviour a mode means for a profile on a task of some complexity.
# Returns: "full" for Favor quality; for Conserve usage "lean", except "standard" for review
#   profiles (CONSERVE_FLOOR); for Auto (and any unknown mode) the AUTO_POLICY entry of the
#   profile's kind, an unknown complexity read as "standard".
def behaviour(profile_id: str, mode: str, complexity: str = MEDIUM) -> str:
    k = kind_of(profile_id)
    if mode == QUALITY:
        return FULL
    if mode == CONSERVE:
        return CONSERVE_FLOOR.get(k, LEAN)
    return AUTO_POLICY[k].get(complexity if complexity in COMPLEXITIES else MEDIUM, STANDARD)


# Workflow blueprints by how much context their work needs.
SMALL_WORK = frozenset({"implement", "diagnose-repair"})
LARGE_WORK = frozenset({"long-horizon", "implement-delegated", "prepare-delegated",
                        "computational-research", "measured-optimization"})


# Returns a run's task complexity from its definition's parameters.
# Returns: "large" when the stack holds a LARGE_WORK blueprint, builders is an int above 1,
#   delegation.enabled is True, or the stack has four or more entries; else "small" when the
#   stack is non-empty and only SMALL_WORK blueprints; else "standard" (also for no parameters).
def complexity_of(params: dict | None) -> str:
    p = params if isinstance(params, dict) else {}
    names = {str(x) for x in p.get("stack") or [] if isinstance(x, str)}
    builders = p.get("builders")
    builders = builders if isinstance(builders, int) and not isinstance(builders, bool) else 1
    deleg = p.get("delegation") if isinstance(p.get("delegation"), dict) else {}
    if names & LARGE_WORK or builders > 1 or deleg.get("enabled") is True \
            or len(p.get("stack") or []) >= 4:
        return LARGE
    if names and names <= SMALL_WORK:
        return SMALL
    return MEDIUM


_TASK: dict = {}


# Sets the task complexity of this process (harness.cli calls it once when a run starts); an
# unknown value is stored as "standard".
# Side effects: Writes the module-level _TASK.
def set_task(complexity: str) -> None:
    _TASK["complexity"] = complexity if complexity in COMPLEXITIES else MEDIUM


# Returns the complexity set_task stored, "standard" when none was set.
def task_complexity() -> str:
    return _TASK.get("complexity", MEDIUM)


# The saved Context management modes, immutable. profiles holds only the profiles that were
# set, each with a valid mode.
@dataclass(frozen=True)
class Settings:

    profiles: dict = field(default_factory=dict)
    saved_at: float = 0.0

    # Returns the profile's saved mode, "auto" when none is saved.
    def mode_of(self, profile_id: str) -> str:
        m = self.profiles.get(profile_id)
        return m if m in MODES else AUTO


# Returns the settings file path: <config dir>/context-management.json.
def _path():
    return private_json.config_dir() / NAME


# Converts a settings dict to Settings, keeping only string profile ids with a valid mode;
# a non-dict reads as empty.
# A saved_at that is not a number reads as 0.
def _of(doc) -> Settings:
    doc = doc if isinstance(doc, dict) else {}
    prof = doc.get("profiles") if isinstance(doc.get("profiles"), dict) else {}
    return Settings(profiles={k: v for k, v in prof.items() if isinstance(k, str) and v in MODES},
                    saved_at=private_json.number(doc.get("saved_at")))


# Returns the settings file as a dict; {} when it is missing, unreadable or not an object.
def _read() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns the modes in effect for this process.
# Returns: When ENV is set (non-empty), the modes from its JSON, or Settings() (every profile
#   Auto) when it does not parse; the file is then not read. Otherwise the file's modes.
def current() -> Settings:
    handed = os.environ.get(ENV)
    if handed:
        try:
            return _of(json.loads(handed))
        except ValueError:
            return Settings()
    return _of(_read())


# Returns the current modes as the JSON string for ENV: {"profiles": {...}}.
def handoff() -> str:
    return json.dumps({"profiles": current().profiles}, sort_keys=True)


# Saves one agent profile's Context management mode; its models, its Web search and other
# profiles are not changed.
# Inputs: profile_id must be in agent_profiles.BY_ID; mode must be auto, quality or conserve.
# Returns: {"ok": True, "profile", "mode"}, or {"ok": False, "error"} for an unknown profile
#   or mode (nothing is written then).
# Errors: OSError through private_json.write_json.
# Side effects: Holds the context-management.lock flock; rewrites the file from the file as
#   saved (never from ENV or current()) with this profile's mode set: every other key and
#   profile entry, an unusable one included (it reads as Auto), is written back as it was. A
#   "profiles" value that is not an object reads as every profile Auto and is replaced.
def save_profile(profile_id: str, mode: str) -> dict:
    from harness.runtime import agent_profiles as ap

    if profile_id not in ap.BY_ID:
        return {"ok": False, "error": f"no agent profile {profile_id!r}"}
    if mode not in MODES:
        return {"ok": False, "error": "Context management must be auto, quality or conserve"}
    with private_json.locked(LOCK):
        doc = _read()
        raw = doc.get("profiles")
        profiles = {**(raw if isinstance(raw, dict) else {}), profile_id: mode}
        private_json.write_json(_path(), {
            **doc, "version": 1,
            "profiles": dict(sorted(profiles.items(), key=lambda kv: str(kv[0]))),
            "saved_at": time.time()})
    return {"ok": True, "profile": profile_id, "mode": mode}


# The lean compaction point: this share of the model's window (and never
# above the window less its maximum output). The 2,453 recorded live-run
# requests carried at most 37,475 input tokens (p99 28,824), so half of even the smallest
# window here (200,000) holds several times the largest working request.
LEAN_SHARE = 0.5
# Haskap's condenser on an API key (harness.review.masking): recent tool
# outputs kept, by behaviour, as a share of the model's usual width.
MASK_SCALE = {FULL: 2.0, STANDARD: 1.0, LEAN: 0.5}
# Claude Code's documented setting that holds a 1M model to its smaller
# window; its figure is the registry's.
CLAUDE_HOLD = "CLAUDE_CODE_DISABLE_1M_CONTEXT"
CODEX_LIMIT = "model_auto_compact_token_limit"
KIMI_RESERVE = "reserved_context_size"
KIMI_OUTPUT = "KIMI_MODEL_MAX_COMPLETION_TOKENS"
TARGETED_NOTE = ("\n\nContext: read only the parts of files you need (search first, then the "
                 "lines that matter), do not re-read files that have not changed and do not repeat "
                 "long outputs. Where you need exact evidence, read the source again rather than "
                 "relying on a summary.")


# Returns a token count as the page says it: "unknown" for 0 or None; "<n>M" from 1,000,000
# (an exact multiple of 1,048,576 counts in those units, otherwise millions with up to two
# decimals); else thousands rounded, "<n>K".
def tokens(n: int | None) -> str:
    if not n:
        return "unknown"
    if n >= 1_000_000 or n % (1 << 20) == 0:
        # 1,048,576 is the "1M" its provider names; 1,050,000 is 1.05M.
        whole = n // (1 << 20) if n % (1 << 20) == 0 else n / 1_000_000
        return f"{whole:.2f}".rstrip("0").rstrip(".") + "M"
    return f"{round(n / 1000)}K"


# Returns the connection runtime's compaction control whose setting name contains setting,
# among those the provider documents and that were seen to work (documented_controls), or
# None (also for a route the registry does not know).
def _documented(route_id: str, setting: str):
    r = capabilities.route(route_id)
    if r is None:
        return None
    return next((c for c in r.compaction.documented_controls() if setting in c.setting), None)


# Returns where lean compacts: LEAN_SHARE of the window, lowered to the window less the
# maximum output (at least 1) when that is smaller; None for an unknown window.
def lean_point(window: int | None, max_output: int | None) -> int | None:
    if not window:
        return None
    point = int(window * LEAN_SHARE)
    if max_output and point > window - max_output:
        point = max(1, window - max_output)
    return point


# What one call's Context management comes to (built by concrete): the behaviour, the window
# that applies, where it compacts, the runtime settings to give, Haskap's own means (condenser
# width, targeted-reading note, larger-window suffix) and words for the person. Immutable.
@dataclass(frozen=True)
class Strategy:

    profile: str
    mode: str
    behaviour: str
    complexity: str
    route: str
    model: str
    # The window that applies on this connection (None: unknown, never guessed).
    window: int | None
    # Where the conversation is held: the whole window, or a smaller one the
    # runtime is told to keep to (None: unknown).
    working: int | None
    # Where it compacts, when Haskap sets it (None: the runtime's own point
    # near ``working``).
    compacts_at: int | None
    max_output: int | None
    reasoning: str
    # The runtime settings given, each documented by its provider.
    settings: dict
    # Haskap's own means: the API condenser's width (0: none), whether the
    # targeted-reading note is added, the larger-window suffix asked for.
    mask_scale: float
    targeted: bool
    large_window: str
    words: str
    unknown: tuple[str, ...] = ()

    # Returns the strategy for the page (without reasoning, mask_scale, targeted, large_window).
    def view(self) -> dict:
        return {"profile": self.profile, "mode": self.mode, "behaviour": self.behaviour,
                "complexity": self.complexity, "route": self.route, "model": self.model,
                "window": self.window, "working": self.working, "compacts_at": self.compacts_at,
                "max_output": self.max_output, "settings": dict(self.settings),
                "words": self.words, "unknown": list(self.unknown)}


# Returns the Strategy of a profile on a model reached through a connection.
# Inputs: route_id is a connection id ("chatgpt", not the plan provider name); complexity
#   defaults to task_complexity() when missing or invalid; mode defaults to the profile's
#   setting from current() when missing or invalid; level is passed to the window lookup.
def effective(profile_id: str, route_id: str, model: str, *, complexity: str | None = None,
              mode: str | None = None, level: str | None = None) -> Strategy:
    mode = mode if mode in MODES else current().mode_of(profile_id)
    complexity = complexity if complexity in COMPLEXITIES else task_complexity()
    return concrete(route_id, model, behaviour(profile_id, mode, complexity),
                    profile=profile_id, mode=mode, complexity=complexity, level=level)


# Returns the Strategy behaviour b means for a model on a connection, from the capability
# registry alone (harness.subscription.broker calls it for a plan session).
# Inputs: b is a behaviour (an unknown one reads as standard); level is passed to the window
#   lookup (the plan tier).
# Returns: For a route or model the registry does not know, a Strategy with no window, no
#   settings, the standard condenser width and "window" unknown. Otherwise, by runtime:
#   - claude-code with a large-window suffix (the GLM Coding Plan): lean asks for no suffix and
#     leaves the working window unknown; other behaviours ask for the suffix and set
#     CLAUDE_CODE_AUTO_COMPACT_WINDOW to the window when known.
#   - claude-code otherwise: lean sets CLAUDE_CODE_DISABLE_1M_CONTEXT=1 when that control is
#     documented and the window exceeds its held window; else no setting.
#   - codex: lean sets model_auto_compact_token_limit to lean_point when documented.
#   - kimi-code-cli: lean sets reserved_context_size to window less lean_point when documented;
#     KIMI_MODEL_MAX_COMPLETION_TOKENS is set to the maximum output whenever it is known.
#   - copilot-cli: no setting (its documented COPILOT_BACKGROUND_COMPACTION_THRESHOLD is not yet
#     seen to work in Haskap's sessions); only words.
#   - other (API keys): no runtime setting; only words.
#   targeted is b == lean in every case; for a known route and model, mask_scale is
#   MASK_SCALE[b] and model is the registry's reference. An unknown window replaces the
#   words with "Window unknown".
def concrete(route_id: str, model: str, b: str, *, profile: str = "", mode: str = AUTO,
             complexity: str = MEDIUM, level: str | None = None) -> Strategy:
    profile_id = profile
    b = b if b in BEHAVIOURS else STANDARD
    facts = capabilities.route(route_id)
    cap = capabilities.capability(route_id, model)
    if facts is None or cap is None:
        return Strategy(profile_id, mode, b, complexity, route_id, model, None, None, None, None,
                        capabilities.UNKNOWN, {}, MASK_SCALE[STANDARD], b == LEAN, "",
                        "Window unknown: Haskap asks for no larger window and leaves compaction "
                        "to the runtime.", ("window",))
    window = capabilities.window(route_id, cap.ref, level)
    out = cap.max_output
    unknown = tuple(f for f, v in (("window", window), ("max_output", out)) if not v)
    settings: dict = {}
    working, at, suffix = window, None, ""
    runtime = facts.runtime
    if runtime == "claude-code" and cap.large_window:
        # The GLM Coding Plan: the larger window is asked for by name (Z.ai's
        # documented "[1m]"), with Z.ai's documented compaction window.
        if b == LEAN:
            working = None
            unknown = (*unknown, "window") if "window" not in unknown else unknown
            words = ("1M window not asked for (no [1m]); Z.ai does not state the window without "
                     "it, so Claude Code compacts at its own point.")
        else:
            suffix = cap.large_window
            settings["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(window) if window else ""
            settings = {k: v for k, v in settings.items() if v}
            words = f"Whole {tokens(window)} window ({suffix}); Claude Code compacts near it."
    elif runtime == "claude-code":
        hold = _documented(route_id, CLAUDE_HOLD)
        held = int((hold.params or {}).get("window") or 0) if hold else 0
        if b == LEAN and hold and window and held and window > held:
            settings[CLAUDE_HOLD] = "1"
            working = held
            words = (f"Held to {tokens(held)} of its {tokens(window)} (Claude Code's documented "
                     "setting); compacts near that.")
        elif b == LEAN:
            words = (f"{tokens(window)} window; no documented setting compacts earlier, so Claude "
                     "Code compacts near it and Haskap sends less.")
        else:
            words = f"Whole {tokens(window)} window; Claude Code compacts near it."
    elif runtime == "codex":
        if b == LEAN and _documented(route_id, CODEX_LIMIT) and window:
            at = lean_point(window, out)
            settings[CODEX_LIMIT] = str(at)
            words = f"{tokens(window)} window; Codex compacts at {tokens(at)}."
        else:
            words = f"Whole {tokens(window)} window; Codex compacts near it."
    elif runtime == "kimi-code-cli":
        if b == LEAN and _documented(route_id, KIMI_RESERVE) and window:
            at = lean_point(window, out)
            settings[KIMI_RESERVE] = str(window - at)
            words = f"{tokens(window)} window; the Kimi Code CLI compacts at {tokens(at)}."
        else:
            words = f"Whole {tokens(window)} window; the Kimi Code CLI compacts near it."
        if out:
            # Its documented output cap, at the model's own maximum (else the
            # CLI asks for its whole window).
            settings[KIMI_OUTPUT] = str(out)
    elif runtime == "copilot-cli":
        # The GitHub Copilot CLI compacts at its own documented point (80% of the window);
        # its documented setting (COPILOT_BACKGROUND_COMPACTION_THRESHOLD) is not set until seen to work (models.yaml).
        words = (f"Whole {tokens(window)} window; the GitHub Copilot CLI compacts at 80% of it"
                 + (" and Haskap sends less." if b == LEAN else "."))
    else:
        kind = kind_of(profile_id)
        if kind == REVIEW:
            words = (f"Whole {tokens(window)} window; never condensed: a review stops rather than "
                     "judge a summary.")
        else:
            words = (f"Whole {tokens(window)} window; Haskap keeps the task and condenses old "
                     "tool output" + (" early." if b == LEAN else "."))
    if not window:
        words = ("Window unknown: Haskap asks for no larger window and leaves compaction to the "
                 "runtime.")
    return Strategy(profile_id, mode, b, complexity, route_id, cap.ref, window, working, at, out,
                    cap.reasoning, settings, MASK_SCALE[b], b == LEAN, suffix, words, unknown)


# Returns the Strategy of one call in a run, at the task complexity set_task stored.
# Inputs: provider is a plan runtime's provider name when plan is True (mapped to its
#   connection with capabilities.route_of), else an API adapter id used as the route.
def for_call(profile_id: str, provider: str, model: str, *, plan: bool) -> Strategy:
    return effective(profile_id, capabilities.route_of(provider) if plan else provider, model)


# Returns one Strategy view per chain position, each worked out on that position's own model,
# with its "slot" ("primary", "backup 1", ...); None for an entry without route or model.
# Inputs: complexity defaults to "standard" (not the task's); mode as in effective.
def positions(profile_id: str, chain: list[dict], *, mode: str | None = None,
              complexity: str | None = None) -> list[dict]:
    out = []
    for i, sel in enumerate(chain or ()):
        if not isinstance(sel, dict) or not sel.get("route") or not sel.get("model"):
            out.append(None)
            continue
        s = effective(profile_id, str(sel["route"]), str(sel["model"]), mode=mode,
                      complexity=complexity or MEDIUM)
        out.append({"slot": "primary" if i == 0 else f"backup {i}", **s.view()})
    return out


# Returns a profile's Context management for the Agent profiles page: its mode, whether it
# was saved, the default, the role's Auto description, the behaviour of every mode at every
# complexity, and each chain position's strategy at standard complexity.
# Inputs: settings defaults to current().
def profile_view(profile_id: str, chain: list[dict], settings: Settings | None = None) -> dict:
    s = settings or current()
    mode = s.mode_of(profile_id)
    kind = kind_of(profile_id)
    return {"mode": mode, "saved": profile_id in s.profiles, "default": AUTO,
            "role": AUTO_WORDS.get(kind, ""),
            "behaviours": {m: {c: behaviour(profile_id, m, c) for c in COMPLEXITIES}
                           for m in MODES},
            "positions": positions(profile_id, chain, mode=mode)}


__all__ = ("AUTO", "BEHAVIOURS", "CONSERVE", "ENV", "FULL", "LABEL", "LEAN", "MODES", "QUALITY",
           "STANDARD", "Settings", "Strategy", "behaviour", "complexity_of", "concrete", "current",
           "effective", "for_call", "handoff", "positions", "profile_view", "save_profile",
           "set_task", "task_complexity")
