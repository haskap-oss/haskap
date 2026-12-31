# harness/runtime/profile_defaults.py
# Purpose: Proposes, previews, applies, backs up and restores the recommended setup of every agent profile.
# Used by: harness.ui.server (Agent profiles page: summary, apply, restore; fills after a new
#   connection and at server start; suggest_for_run for a run's setup), harness.cli (register:
#   `harness profiles`), harness.runtime.agent_profiles (save calls note_owner),
#   harness.providers.model_evidence (kind_of).
# Proposes the recommended setup of every agent profile (a primary and up to MAX_BACKUPS
# backups per role), previews it as a diff, applies it on request after backing the profiles
# file up, restores a backup, and fills profiles that are still empty when a subscription
# connects. harness.runtime.recommend only gathers the inputs; the
# engine is propose. Apply changes a profile only when it is empty or still holds exactly what
# the recommended setup or an automatic fill saved there; a profile the person saved or
# restored, or one with no record of who chose it, is kept unless named in include.
# Eligibility (eligible): available now or only at a standing usage limit (placed after the
# others), a supported connection, a subscription or (when allowed) a paid API, every
# capability the profile needs, and for image work a route that sends images (the GLM Coding
# Plan sends none). A connection or run mode that route_policy restricts is Unavailable in
# harness.providers.availability and so never proposed. No subscription is excluded by name
# here: Kimi Code, like the others, is placed only by ORDERS and these rules, in every role.
# Paid API routes come after a chain's subscriptions; one is a primary only when no eligible
# subscription model lies outside the families the seat must avoid (an independent reviewer).
# Spending on one still needs it enabled in Settings and the run's spending approved
# (harness.runtime.dispatch_gate). Reviewers and the Evaluator begin outside every writer
# primary's family, or get no proposal and a gap. ORDERS rest on the public evidence in SOURCES and EVIDENCE; evidence that is
# vendor-reported only, or without an accepted Haskap run, is marked provisional. Paid web
# search is only described (selectable per run), never part of a default setup. Nothing here
# sends anything to a provider.
# Eligibility is harness.providers.eligibility's one rule (option_ok here); nothing below
# overrides it. Backups 2-5 prefer a quota account the chain does not use yet (two models on one
# subscription are one account), then no standing limit, then an account whose last usage
# reading is not nearly used up, then rank; diversity never reaches Primary or Backup 1, which
# come from the first (suitability) tier. A task's requirements (Haskap's closed
# vocabulary, kind_for) may only choose which ORDERS kind a seat is ranked by; local evidence
# (harness.providers.model_evidence) may only move a model one place within its tier. Without
# requirements and evidence the proposal is exactly the tiers' (golden-tested). A custom agent is
# ranked by its declared work kind, else its base's (kind_of).

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from harness.catalog import capabilities
from harness.platform import native
from harness.runtime import file_lock, role_setup
from harness.runtime import recommend as rc
from harness.runtime.agent_profiles import MAX_BACKUPS
from harness.runtime.model_orders import ORDERS
from harness.runtime.recommend import Option, Seat
from harness.ui.words import tr, tr_n

# The engine (src/runtime/profile_defaults.rs).
_ENGINE = native.part("profile_defaults")

# Routes whose adapter sends image bytes to the model (subscription or API).
IMAGE_ROUTES = capabilities.image_routes()

# What each profile asks of its model: light, standard or deep, with its
# reasoning setting and the guidance it follows (``role_setup.TIERS``).
DEMAND: dict[str, str] = {pid: t.demand for pid, t in role_setup.TIERS.items()}
# The public evidence the orders rest on, read 2026-10-16 unless said.
# Vendor-reported figures are the vendor's own; the Artificial Analysis index
# is an independent composite (general reasoning and agentic tasks, not a
# coding-agent score). No numeric score of Haskap's own is invented here.
SOURCES: dict[str, str] = {
    "aa-index": "https://artificialanalysis.ai/leaderboards/models (Intelligence Index v4.2, "
                "independent, read 2026-10-16): Opus 5.5 54 at high, 51 at medium; GPT-6 Astra "
                "51 high, 50 medium; GPT-6.1 Sol 50 high, 48 medium; Sonnet 5.5 47 high, 41 "
                "medium; GLM-5.3 45 at max, 34 at low; Kimi K3 44 at max; GLM-5.3-Flash 42; "
                "Haiku 5.5 34 at medium; Kimi K2.7 Code 26; GPT-6 Luna 22 at low, 33 at high. "
                "Output tokens/s: Haiku 5.5 ~181, GPT-6 Luna ~115, Sonnet 5.5 ~110, Opus 5.5 "
                "~85, GLM-5.3 70-81, GLM-5.3-Flash ~71, GPT-6.1 Sol 45-58, Kimi K3 ~42",
    "anthropic-5-5": "https://www.anthropic.com/news/claude-sonnet-5-5 (2026-09-28, "
                     "vendor-reported, read 2026-10-16): Terminal-Bench 4.0 Sonnet 5.5 70.6%, "
                     "Opus 5.5 66.4%; FrontierCode 1.1 Opus 54.4%, Sonnet 52.1% (xhigh), "
                     "GPT-6 Sol 49.3%; OSWorld 2.1 Opus 81.8%, Sonnet 80.1%; Chartography "
                     "(charts, no tools) Opus 64.4%, Sonnet 61.6%, GPT-6 Sol 53.6%; HLE with "
                     "tools Opus 67.7%, Sonnet 64.5%; Sonnet 5.5 'strongest at well-scoped "
                     "everyday tasks, fixing bugs, and creating polished documents'; Opus 5.5 "
                     "'built for complex work requiring careful judgment'",
    "zai-glm-5.3": "https://huggingface.co/zai-org/glm-5.3 and https://docs.z.ai/guides/llm/glm-5.3 "
                   "(vendor-reported by Z.ai against earlier closed models, read 2026-10-16): "
                   "Terminal-Bench 2.1 GLM-5.3 88.2 (GPT-5.6 Sol 88.8, Kimi K3 88.3, Fable 5 "
                   "88.0, Opus 4.8 85.0); DeepSWE v1.1 66.9 (GPT-5.6 Sol 72.7, K3 67.5, Opus 4.8 "
                   "58.0); SWE-Marathon 42.5; CyberGym 84.5 (GPT-5.6 Sol 83.6); HLE with tools "
                   "62.5; 'complex software engineering and agent capabilities', 'long-horizon "
                   "tasks'; 1M context, 128K output, text only, always reasons",
    "openai-models": "https://learn.chatgpt.com/docs/models (read 2026-10-16): GPT-6.1 Sol for "
                     "'complex coding and agentic work', 'use GPT-6.1 Sol when available to your "
                     "account and client'; Astra 'when a task needs the strongest capability "
                     "across steps and tools'; Luna 'Our most efficient model for focused, "
                     "high-volume tasks'. Plan credits per 1M output (learn.chatgpt.com/docs/"
                     "pricing, read 2026-10-11): Astra 1,250, GPT-6.1 Sol 250, Luna 12.5",
    "kimi-code-models": "https://www.kimi.com/code/docs/en/kimi-code/models.html (read 2026-10-16): "
                        "k3 'The most capable flagship coding model'; 'k3 (1M) consumes about "
                        "twice as much quota as k3-256k'; kimi-for-coding 'Performance close to "
                        "K3 with more efficient thinking; good at code completion and routine "
                        "development tasks'; HighSpeed about 3x quota. Moonshot's K3 launch "
                        "(as quoted by https://apidog.com/blog/kimi-k3-benchmarks/, read "
                        "2026-10-16): K3 'still trails the most powerful proprietary models'. Read "
                        "again 2026-12-15: 'K3 and K3 256K (`k3`, `k3-256k`) will be retired "
                        "from the Kimi Code Plan on 2026-12-18 at 20:00 (UTC+8)', 'switch your "
                        "sessions or configuration to K3.1 Pro (`k3.1-pro`)'",
    "glm-plan-usage": "https://docs.z.ai/devpack/overview: credits per output token 24 "
                      "(GLM-5.3) and 8 (GLM-5.3-Flash); 5-hour and weekly credit limits",
    "claude-usage": role_setup.SOURCES["claude-usage"],
    "live-evidence": role_setup.SOURCES["live-evidence"],
}

# The order each kind of role tries models in, by tiers (harness.runtime.model_orders, where
# they moved: a run's safety check reads them too).
ROLE_ORDER: dict[str, str] = {
    "spec": "conversation",
    "research": "deep",
    "reviewer-security": "deep", "reviewer-architecture": "deep",
    "evaluator": "deep",
    "builder": "code", "documentation": "code", "test-engineer": "code",
    "coordinator": "light", "risk-checker": "light",
    "browser-acceptance": "vision", "visual-inspector": "vision",
    # Haskap's own capability agents (harness.catalog.custom.builtin_agents).
    "attacker": "deep",
}
# Haskap's work words (schemas.RequirementsOut) a custom agent may also declare, as
# the ORDERS kind each reads as.
WORK_KINDS = {"coding": "code", "planning": "split", "reasoning": "deep", "research": "deep",
              "scientific_analysis": "deep", "documentation": "code", "ui": "vision"}
# The work words and difficulty that make an implementation seat ("code") rank by "deep" for
# one task: reasoning-heavy or scientific work, or a task the planner calls hard.
DEEP_WORK = frozenset({"reasoning", "scientific_analysis"})

# What a chain's paid API position is noted with.
PAID_NOTE = _ENGINE.PAID_NOTE


# Returns the built-in profile a profile runs as: a custom agent's base
# (agent_profiles.base_of), else the profile itself.
def base_of(profile: str) -> str:
    from harness.runtime import agent_profiles as ap

    fn = getattr(ap, "base_of", None)
    try:
        return str(fn(profile)) if fn is not None else profile
    except Exception:  # noqa: BLE001 - an unreadable custom store: ranked as itself
        return profile


# Returns the ORDERS kind a profile is ranked by: ROLE_ORDER's; for a custom agent (or one of
# Haskap's own capability agents, custom.builtin_agents) its declared work_kind (an ORDERS key or a WORK_KINDS word), else its base's; "code" when none is known.
def kind_of(profile: str) -> str:
    if profile in ROLE_ORDER:
        return ROLE_ORDER[profile]
    declared = ""
    try:
        from harness.catalog import catalog, custom

        rec = custom.builtin_agent(profile) or (getattr(catalog(), "custom", None) or {}).get(profile)
        declared = str(getattr(rec, "work_kind", "") or "")
    except Exception:  # noqa: BLE001 - an unreadable catalogue: the base decides
        declared = ""
    if declared in ORDERS:
        return declared
    if declared in WORK_KINDS:
        return WORK_KINDS[declared]
    return ROLE_ORDER.get(base_of(profile), "code")


# Returns requirements (schemas.RequirementsOut, its dict, or None) as {"work": [known words],
# "difficulty": "routine"|"hard"|"", "long_context": bool, "vision": bool}, or {} when nothing
# usable is in it. Unknown words are dropped.
def requirements_of(requirements) -> dict:
    if requirements is None:
        return {}
    if hasattr(requirements, "model_dump"):
        requirements = requirements.model_dump()
    if not isinstance(requirements, dict):
        return {}
    work = [w for w in requirements.get("work") or () if isinstance(w, str) and w in WORK_KINDS]
    diff = requirements.get("difficulty")
    out = {"work": list(dict.fromkeys(work)),
           "difficulty": diff if diff in ("routine", "hard") else "",
           "long_context": requirements.get("long_context") is True,
           "vision": requirements.get("vision") is True}
    return out if (out["work"] or out["difficulty"] or out["long_context"]
                   or out["vision"]) else {}


# Returns the ORDERS kind a profile is ranked by for one task: kind_of, except that an
# implementation seat ("code") ranks by "deep" when the task is hard or its work includes
# DEEP_WORK. Nothing else changes: helpers stay light, image roles stay on image tiers.
def kind_for(profile: str, requirements=None) -> str:
    kind = kind_of(profile)
    req = requirements_of(requirements)
    if kind == "code" and req and (req["difficulty"] == "hard" or DEEP_WORK & set(req["work"])):
        return "deep"
    return kind


# Returns the ORDERS tiers for the seat: of its kind (the seat's own, else kind_of its profile).
def _order(a: Seat) -> tuple[tuple[str, ...], ...]:
    return ORDERS[a.kind or kind_of(a.profile)]


# Returns whether the option's model is in the first tier of the seat's order.
def suited(o: Option, a: Seat) -> bool:
    return _ENGINE.suited(o, _order(a))


# Returns the profile's demand (light, standard or deep) from DEMAND, else its base's;
# "standard" when neither is listed.
def _demand(a: Seat) -> str:
    return DEMAND.get(a.profile) or DEMAND.get(base_of(a.profile), "standard")


# Returns the options a seat may be proposed, in their given order: those
# harness.providers.eligibility.option_ok admits (available now or only at a standing usage
# limit, a supported connection, a subscription or with allow_api a paid API, every capability
# the seat needs, images where it needs vision). An option route_policy restricts, or on a
# connection turned off or disconnected, is unavailable, so it is dropped; so is a model its
# provider has said it retires there (models.yaml ``retired``), from the day that is recorded: a
# setup proposed today must not stop working on a known day.
def eligible(options: list[Option], a: Seat, *, allow_api: bool = True) -> list[Option]:
    return _ENGINE.eligible(options, a.needs, IMAGE_ROUTES, allow_api)


# Returns the seat's side for independence: its own "writer" or "reviewer"; else "other".
def _side(a: Seat) -> str:
    return a.side if a.side in ("writer", "reviewer") else "other"


# Builds a seat's chain: the primary and up to MAX_BACKUPS backups.
# Inputs: pool is the seat's eligible options.
# Returns: A list of Options, primary first, at most MAX_BACKUPS + 1 long.
# Legacy models (catalogue order 500 or more) are used only when the pool holds nothing else.
# When the primary is a subscription, Backup 1 is the best suited subscription option: another
# route than the primary's first, then no standing limit, then rank.
# Further subscription options follow by key below. When any paid API option is eligible, one
# position is kept for it, and paid options fill whatever positions the subscriptions leave,
# families outside the chain's own first, then no standing limit and rank.
# A paid primary skips the Backup 1 step.
def _chain(a: Seat, primary: Option, pool: list[Option]) -> list[Option]:
    return _ENGINE.chain(primary, pool, _order(a), MAX_BACKUPS)


# Computes the recommended setup for a set of seats.
# Inputs: options maps profile id to its Options (recommend.option_list). aux: paid auxiliary
#   routes (recommend.aux_routes). needs: "long_context" prefers long windows. allow_api False
#   leaves paid API routes out. api_would: seat id to whether a paid API could fill it, only
#   for gap wording (computed from options when None). kept: profiles whose saved chain stays;
#   their saved primary families steer the others.
# Returns: {"agents", "gaps", "limits", "aux", "families", "spread", "exclude_api",
#   "allow_api", "subscription_only"}. Each agent row holds the current and proposed chains
#   (proposed None when nothing suits), labels, billing, positions, reason, evidence, the
#   reasoning settings and sources, and "changed" when the proposal differs from the saved
#   chain. A kept seat still gets a proposal; plan decides it is not written.
# Order of choice: the writers' primaries (builder, Documentation, then the other writers),
# each in a family the writers already use or one that still leaves every
# unkept reviewer a model outside them; then reviewers and the Evaluator outside every writer
# primary family (none, and a gap, when impossible); then the rest, Research outside the
# Evaluator's family when it can. Chains come from _chain with those families as constraints.
# Reads no records and sends nothing.
# requirements (requirements_of) choose the ORDERS kind each seat is ranked by (kind_for) and add
# long_context; evidence (a model_evidence store) reorders within a tier only (nudge, for the
# requirements' difficulty, else "hard" for deep and conversation kinds and "routine" for the
# others). Neither is given: the tiers alone decide.
def propose(agents: list[Seat], options: dict[str, list[Option]], *, aux=(), needs=(),
            allow_api: bool = True, api_would=None, kept=frozenset(), requirements=None,
            evidence: dict | None = None) -> dict[str, Any]:
    return _setup(agents, options, None, aux=aux, needs=needs, allow_api=allow_api,
                  api_would=api_would, kept=kept, requirements=requirements, evidence=evidence)


# propose(), or with options None the setup of every model on the connections rts (the options are
# then worked out and kept where the engine is, and none is made here).
def _setup(agents: list[Seat], options: dict[str, list[Option]] | None, rts, *, aux, needs,
           allow_api: bool, kept, evidence: dict | None, api_would=None,
           requirements=None) -> dict[str, Any]:
    import dataclasses

    from harness.providers import model_evidence
    from harness.runtime import agent_profiles as ap

    req = requirements_of(requirements)
    if req.get("long_context"):
        needs = (*tuple(needs or ()), "long_context")
    seats = []
    for a in agents:
        kind = a.kind or (kind_for(a.profile, req) if req else kind_of(a.profile))
        cls = req.get("difficulty") or ("hard" if kind in ("deep", "conversation")
                                        else "routine")
        tiers = (model_evidence.nudge(ORDERS[kind], kind, cls, store=evidence)
                 if evidence else ORDERS[kind])
        seats.append((dataclasses.replace(a, kind=kind),
                      (tiers, cls, _demand(a), _tiered(a.profile))))
    return _ENGINE.propose(seats, options, rts, {
        "aux": aux, "long_context": "long_context" in (needs or ()), "allow_api": allow_api,
        "api_would": api_would, "kept": kept, "evidence": evidence, "images": IMAGE_ROUTES,
        "backups": MAX_BACKUPS,
        "research": [p.id for p in ap.PROFILES if p.role == "rnd_compare"]})


# Returns the profile role_setup's tables are read for: the profile when it has a TIERS entry,
# else its base (a custom agent runs as its base).
def _tiered(profile: str) -> str:
    return profile if profile in role_setup.TIERS else base_of(profile)


# ------------------------------------------------------------------ local records


# Returns one Seat per agent profile (agent_profiles.PROFILES) with its side, needs and saved
# chain. A custom agent takes its base's side. saved maps profile id to Config; None reads
# agent_profiles.saved().
def profile_seats(saved: dict | None = None) -> list[Seat]:
    from harness.runtime import agent_profiles as ap

    saved = ap.saved() if saved is None else saved
    return [Seat(id=p.id, profile=p.id, name=p.name,
                 side=rc.side_of(p.id if p.id in ROLE_ORDER else base_of(p.id)), needs=p.needs,
                 current=tuple(saved[p.id].chain()) if p.id in saved else ())
            for p in ap.PROFILES]


# Computes the recommended setup for every agent profile, from local records only.
# Inputs: rts is the connection routes map (None: accounts.routes()); saved as in
#   profile_seats; kept, allow_api and needs as in propose; evidence True reads the local
#   model evidence (model_evidence.load), False leaves it out, a dict is used as the store.
# Returns: propose's result. Paid web search is considered (recommend.aux_routes) when any
#   profile has the research engine role (rnd_compare).
def for_profiles(rts=None, saved: dict | None = None, kept=frozenset(), *,
                 allow_api: bool = True, needs=(), evidence=True) -> dict:
    from harness.providers import accounts, model_evidence
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    seats = profile_seats(saved)
    research = any(p.role == "rnd_compare" for p in ap.PROFILES)
    store = (model_evidence.load() if evidence is True else evidence
             if isinstance(evidence, dict) else None)
    return _setup(seats, None, rts, aux=rc.aux_routes(rts, research), kept=kept,
                  allow_api=allow_api, needs=needs, evidence=store)


# The words a task's requirements are said in (suggest_for_run's why).
REQ_WORDS = {"reasoning": "careful reasoning", "scientific_analysis": "scientific analysis",
             "research": "research", "coding": "coding", "planning": "planning",
             "documentation": "documentation", "ui": "work on screens"}


# Returns the proposal as text lines: per agent with a proposal "Name: primary; then backups.
#   Reasoning: <setting>. <action words; now: current labels>. <reason>" (paid API positions
#   marked), else "Name: unchanged. <reason>"; then one "Note: <gap>" line per gap.
# The action part appears only when plan added "action"; the current labels only for keep,
# unknown, replace and update.
def mapping_lines(out: dict) -> list[str]:
    lines = []
    for a in out["agents"]:
        if a["proposed"]:
            labels = [x["label"] + (" (paid API, used only if enabled and approved)"
                                    if x["billing"] == "api" else "")
                      for x in a.get("positions") or ()] or a["proposed_labels"]
            text = f"{a['name']}: {labels[0]}"
            if labels[1:]:
                text += "; then " + ", ".join(labels[1:])
            if a.get("reasoning_words"):
                text += f". Reasoning: {a['reasoning_words']}"
            if a.get("action"):
                act = a["action_words"]
                if a["action"] in ("keep", "unknown", "replace", "update") and a.get("current_labels"):
                    act += "; now: " + ", ".join(a["current_labels"])
                text += f". {act}"
            lines.append(f"{text}. {a['reason']}")
        else:
            lines.append(f"{a['name']}: unchanged. {a['reason']}")
    lines += [f"Note: {g}" for g in out["gaps"]]
    return lines


# ------------------------------------------------------------------ apply, back up, restore

BACKUP_DIR = "agent-profiles-backups"
_NAME = re.compile(r"^agent-profiles-\d{8}-\d{6}(-\d+)?\.json$")


# Returns Haskap's config directory (harness.paths.config_dir).
def _config() -> Path:
    from harness.paths import config_dir

    return config_dir()


# Returns the backup directory, creating it if missing and setting its mode to 0700.
# Errors: OSError from mkdir or chmod.
def _backup_dir() -> Path:
    d = _config() / BACKUP_DIR
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns the path of this module's state file, profile-defaults.json in the config directory.
def _state_path() -> Path:
    return _config() / "profile-defaults.json"


# Writes data as JSON to path atomically: a 0600 temporary file in the same directory, fsynced,
# then os.replace. Creates the parent directory if missing.
# Errors: Re-raises any failure (OSError, TypeError for data JSON cannot encode) after removing
#   the temporary file.
def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# The state file's keys and the JSON type each must have: seen (usable subscription route ids
# when last looked), a list of strings; auto
# (profile -> {"chain", "saved_at"} an automatic fill wrote), recommended (the same for Apply)
# and owner (profile -> the saved_at of the person's own save), objects; events and applied,
# lists of objects.
_STATE_LISTS = ("seen",)
_STATE_MAPS = ("auto", "recommended", "owner")
_STATE_ROWS = ("events", "applied")


# Returns this module's state file as a dict; {} when it is missing, unreadable, not UTF-8 JSON
# or not an object. Each _STATE_* key whose value has the wrong type is left out (it reads as
# never recorded), and so are the items of a list that have the wrong type. Other keys are kept.
# Nothing is written here.
def state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for k in _STATE_LISTS + _STATE_MAPS + _STATE_ROWS:
        v = data.get(k)
        if k not in data:
            continue
        if k in _STATE_MAPS:
            ok = isinstance(v, dict)
        else:
            ok = isinstance(v, list)
            if ok:
                data[k] = [x for x in v if isinstance(x, str if k in _STATE_LISTS else dict)]
        if not ok:
            del data[k]
    return data


# Returns: v as a float when it is a finite JSON number (not a bool), the form every time stamp
#   here is written in; else None. Two stamps are equal only when both are numbers, so a
#   damaged stamp never matches (the profile then reads as kept, never as Haskap's to replace).
def _stamp(v) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


# Returns: Whether the saved_at of raw[pid] (an entry of the profiles file) and stamp are the
#   same number; False when either is missing or not a number.
def _same_stamp(raw: dict, pid: str, stamp) -> bool:
    row = raw.get(pid)
    mine = _stamp(row.get("saved_at")) if isinstance(row, dict) else None
    return mine is not None and mine == _stamp(stamp)


# Keeps only the last 20 entries of events and applied (in data itself), then writes the state
# file. Errors: through _write_json.
def _save_state(data: dict) -> None:
    for k in ("events", "applied"):
        if isinstance(data.get(k), list):
            data[k] = data[k][-20:]
    _write_json(_state_path(), data)


# Returns a copy of the profiles file's "profiles" mapping ({} when the file is missing or
# unreadable).
def _profiles_raw() -> dict:
    from harness.runtime import agent_profiles as ap

    return ap.profiles_raw()


# Returns a saved profile entry's chain, primary then backups, each normalised
# (agent_profiles.normalise) and invalid ones dropped; [] for an entry that is not a dict.
def _chain_of(raw: dict | None) -> list[dict]:
    from harness.runtime import agent_profiles as ap

    if not isinstance(raw, dict):
        return []
    listed = raw.get("backups") if isinstance(raw.get("backups"), list) else []
    return [x for x in (ap.normalise(raw.get("primary")),
                        *(ap.normalise(b) for b in listed)) if x]


# Writes a backup of profiles as agent-profiles-<local time>.json (with a "-<n>" suffix on a
# name clash), with the reason and the changes made after it.
# Returns: The backup's file name.
# Errors: OSError through _backup_dir and _write_json.
# Side effects: Creates the backup directory (0700); the file is 0600.
def _write_backup(profiles: dict, *, reason: str, changes: list[dict]) -> str:
    d = _backup_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name, n = f"agent-profiles-{stamp}.json", 1
    while (d / name).exists():
        name, n = f"agent-profiles-{stamp}-{n}.json", n + 1
    _write_json(d / name, {"version": 1, "taken_at": time.time(), "reason": reason,
                           "profiles": profiles, "changes": changes})
    return name


# Lists the readable backups, newest first.
# Returns: One {"name", "taken_at", "reason", "changed", "profiles"} per file whose name
#   matches _NAME and that holds a JSON object with a "profiles" object; changed and profiles
#   are counts. Other files are skipped; [] when the directory is missing. A taken_at that is
#   not a number reads as the file's modification time; changes that are not a list count 0.
def backups() -> list[dict]:
    d = _config() / BACKUP_DIR
    out = []
    for p in sorted(d.glob("agent-profiles-*.json"), reverse=True) if d.is_dir() else []:
        if not _NAME.match(p.name):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            continue
        taken = _stamp(data.get("taken_at"))
        out.append({"name": p.name, "taken_at": taken if taken else p.stat().st_mtime,
                    "reason": str(data.get("reason") or ""),
                    "changed": len(data["changes"]) if isinstance(data.get("changes"), list) else 0,
                    "profiles": len(data["profiles"])})
    out.sort(key=lambda b: (b["taken_at"], b["name"]), reverse=True)
    return out


REASON_WORDS = {"apply-defaults": "Before the recommended setup was applied",
                "restore": "Before an earlier backup was restored"}


# Raised by restore for a backup that cannot be restored; its message says why and is shown as
# it is.
class RestoreError(ValueError):
    pass


# Raised by apply when what it would change no longer matches the preview's digest; nothing is
# written.
class PreviewChanged(ValueError):
    pass


# What Apply does to each profile (``plan``), in the words the preview uses.
ACTIONS = {"fill": "Fills an empty profile",
           "update": "Updates the earlier recommended setup",
           "replace": "Replaces your own choice, as you asked",
           "keep": "Keeps your own choice",
           # Saved, with no record of who chose it: kept unless ticked.
           "unknown": "No record of who chose this; kept unless you tick it",
           "same": "Already matches",
           # A change the person unticked in the preview: left as it is.
           "skip": "Left as it is, as you chose",
           "none": "No connected subscription suits it; kept as it is"}


# Returns profile -> {"chain", "saved_at"} for what the recommended setup or an automatic fill
# wrote there: the state's "recommended" marks, then "auto" over them. A state without them
# marks nothing, so its profiles read as having no record of who chose them.
def _marks(st: dict) -> dict[str, dict]:
    marks = {k: v for k, v in (st.get("recommended") or {}).items() if isinstance(v, dict)}
    marks.update({k: v for k, v in (st.get("auto") or {}).items() if isinstance(v, dict)})
    return marks


# Records that the person saved profile pid at saved_at (agent_profiles.save calls it for every
# save): standing reads the profile as "custom" while its saved_at still equals it.
# Errors: ValueError or TypeError for a non-numeric saved_at; OSError through _save_state.
# Side effects: Rewrites the state file.
def note_owner(pid: str, saved_at: float) -> None:
    st = state()
    owner = st.get("owner") if isinstance(st.get("owner"), dict) else {}
    owner[pid] = float(saved_at)
    st["owner"] = owner
    _save_state(st)


# Returns whether the state's owner record for pid equals the saved_at of raw[pid]; False when
# either is missing or not a number.
def _owned(st: dict, pid: str, raw: dict) -> bool:
    owner = st.get("owner") if isinstance(st.get("owner"), dict) else {}
    return pid in owner and _same_stamp(raw, pid, owner[pid])


# Classifies a profile's saved entry.
# Returns: "empty" (no saved chain); "recommended" (chain and saved_at equal its mark, as an
#   automatic fill or Apply wrote it); "custom" (the state's owner record matches its
#   saved_at, or st is None); else "unknown" (saved, with no record of who chose it).
def standing(pid: str, raw: dict, marks: dict, st: dict | None = None) -> str:
    if pid not in raw or not _chain_of(raw.get(pid)):
        return "empty"
    m = marks.get(pid)
    chain = m.get("chain") if isinstance(m, dict) else None
    if isinstance(chain, list) and _chain_of(raw.get(pid)) == [x for x in chain
                                                             if isinstance(x, dict)] \
            and _same_stamp(raw, pid, m.get("saved_at")):
        return "recommended"
    if st is None or _owned(st, pid, raw):
        return "custom"
    return "unknown"


# Returns the first 16 hex characters of the SHA-256 of each agent whose proposal differs from
# its saved chain (profile, current, proposed, standing), so Apply applies only what the preview
# showed.
def _digest(agents: list[dict]) -> str:
    rows = [[a["profile"], a["current"], a["proposed"], a["standing"]]
            for a in agents if a["proposed"] and a["changed"]]
    text = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# Computes what Apply would do, without writing anything.
# Inputs: include: saved profiles otherwise kept (custom or unknown) to replace too. skip:
#   profiles Apply would fill or update to leave as they are (include wins). raw and st: the
#   profiles file and state when already read (apply passes them under its lock).
# Returns: {"proposal" (for_profiles, each agent with standing, action and action_words added),
#   "changes" ({profile, before, after, action} for fill, update and replace), "digest",
#   "kept", "skipped", "unknown", "marks"}.
# Saved profiles that are custom, unknown or skipped are passed to for_profiles as kept, so the
# rest is fitted around them.
# Errors: through agent_profiles.get and for_profiles.
def plan(rts=None, *, include=(), skip=(), raw: dict | None = None,
         st: dict | None = None) -> dict:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    raw = _profiles_raw() if raw is None else raw
    st = state() if st is None else st
    saved = {pid: c for pid in raw if (c := ap.get(pid)) is not None}
    marks = _marks(st)
    wanted = {str(x) for x in include or ()}
    skipped = {str(x) for x in skip or ()} - wanted
    # The person's own choices Apply keeps: the rest is fitted around them.
    # (A profile nobody is recorded as choosing is kept too: it may be theirs.)
    out = for_profiles(rts, saved, kept={pid for pid in saved if pid not in wanted and (
        pid in skipped or standing(pid, raw, marks, st) in ("custom", "unknown"))})
    changes = []
    for a in out["agents"]:
        pid = a["profile"]
        a["standing"] = standing(pid, raw, marks, st)
        if not a["proposed"]:
            a["action"] = "none"
        elif not a["changed"]:
            a["action"] = "same"
        elif a["standing"] in ("empty", "recommended") and pid in skipped:
            a["action"] = "skip"
        elif a["standing"] == "empty":
            a["action"] = "fill"
        elif a["standing"] == "recommended":
            a["action"] = "update"
        else:
            # Customised, or with no record of who chose it: replaced only
            # when the person ticks it; the preview shows which it is.
            a["action"] = "replace" if pid in wanted else (
                "keep" if a["standing"] == "custom" else "unknown")
        a["action_words"] = ACTIONS[a["action"]]
        if a["action"] in ("fill", "update", "replace"):
            changes.append({"profile": pid, "before": a["current"], "after": a["proposed"],
                            "action": a["action"]})
    return {"proposal": out, "changes": changes, "digest": _digest(out["agents"]),
            "kept": [a["profile"] for a in out["agents"] if a["action"] in ("keep", "unknown")],
            "skipped": [a["profile"] for a in out["agents"] if a["action"] == "skip"],
            "unknown": [a["profile"] for a in out["agents"] if a["action"] == "unknown"],
            "marks": marks}


# Applies the plan: writes the profiles plan marks fill, update or replace.
# Inputs: by records who applied (ui, cli, demo). dry_run only computes. include and skip as in
#   plan. expected: the preview's digest.
# Returns: {"proposal", "changes", "kept", "unknown", "skipped", "digest", "backup" (the backup
#   file name; None when nothing was written), "lines" (mapping_lines), "dry_run"}.
# Errors: PreviewChanged when expected is given and differs from the digest;
#   agent_profiles.SelectionRefused (its profile attribute names the profile) when
#   agent_profiles.validate refuses any changed chain.
#   Nothing is written in either case. OSError through the writes.
# Side effects: Unless dry_run or there is no change: under agent_profiles' lock, copies a
#   damaged profiles file aside, writes a 0600 backup of the current profiles, then the
#   profiles file with the new chains (saved_at now). After the lock is released, the state
#   file gets seen, recommended (what Apply wrote, plus earlier marks still unchanged), an
#   empty auto and an applied entry. A dry run takes no lock and writes nothing.
def apply(rts=None, *, by: str = "ui", dry_run: bool = False, include=(), skip=(),
          expected: str | None = None) -> dict:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()

    # Returns apply's result dict for plan p and the backup name.
    def result(p: dict, backup) -> dict:
        return {"proposal": p["proposal"], "changes": p["changes"], "kept": p["kept"],
                "unknown": p["unknown"], "skipped": p["skipped"], "digest": p["digest"],
                "backup": backup, "lines": mapping_lines(p["proposal"]),
                "dry_run": dry_run}

    if dry_run:
        # Reads only: no lock file, no backup, no record.
        return result(plan(rts, include=include, skip=skip), None)
    with ap._locked():
        raw = _profiles_raw()
        st = state()
        p = plan(rts, include=include, skip=skip, raw=raw, st=st)
        if expected is not None and expected != p["digest"]:
            raise PreviewChanged("The recommended setup or your profiles changed since the "
                                 "preview; review it again.")
        out = result(p, None)
        if not p["changes"]:
            return out
        for c in p["changes"]:
            # The same validation every saved chain passes; one refusal stops
            # the whole Apply before anything is written.
            problems = ap.validate(c["profile"], c["after"][0], c["after"][1:], rts=rts)
            if problems:
                refused = ap.SelectionRefused(problems)
                refused.profile = c["profile"]
                raise refused
        ap._keep_damaged()
        out["backup"] = _write_backup(raw, reason="apply-defaults", changes=p["changes"])
        now = time.time()
        for c in p["changes"]:
            raw[c["profile"]] = {"primary": c["after"][0], "backups": c["after"][1:],
                                 "saved_at": now}
        ap._write(raw)
    # What the recommended setup holds from now on: the profiles it wrote, and
    # the earlier ones nobody has changed since. A later Apply may update
    # these; anything else is the person's own.
    marks = {pid: m for pid, m in p["marks"].items()
             if standing(pid, raw, p["marks"]) == "recommended"}
    for c in p["changes"]:
        marks[c["profile"]] = {"chain": c["after"], "saved_at": now}
    st["seen"] = sorted(_connected(rts))
    st["recommended"] = marks
    # Applied on request: never changed by a later automatic fill.
    st["auto"] = {}
    st.setdefault("applied", []).append({"at": now, "by": by, "backup": out["backup"],
                                         "changed": len(p["changes"])})
    _save_state(st)
    return out


# Puts a backup's profiles back in place of the current ones.
# Inputs: name is a backup file name matching _NAME.
# Returns: {"restored": name, "backup": the backup taken of the profiles before it,
#   "changes": [{profile, before, after}] for the chains that differ}.
# Errors: RestoreError for a name that does not match, a missing or unreadable file, or one
#   without a "profiles" object. OSError through the writes.
# Side effects: Under agent_profiles' lock: copies a damaged profiles file aside, backs the
#   current profiles up, then replaces the profiles file with the backup's entries for known
#   profile ids (a profile absent from the backup is removed; restored chains are not
#   validated again). Then the state: auto and recommended cleared, owner set for every
#   restored profile with a chain, and an applied entry.
def restore(name: str, *, by: str = "ui") -> dict:
    from harness.runtime import agent_profiles as ap

    if not isinstance(name, str) or not _NAME.match(name):
        raise RestoreError("No such backup.")
    path = _config() / BACKUP_DIR / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RestoreError("No such backup.") from exc
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, dict):
        raise RestoreError("That backup cannot be read.")
    known = {p.id for p in ap.PROFILES}
    profiles = {k: v for k, v in profiles.items() if isinstance(v, dict) and k in known}
    with ap._locked():
        raw = _profiles_raw()
        changes = [{"profile": pid, "before": _chain_of(raw.get(pid)),
                    "after": _chain_of(profiles.get(pid))}
                   for pid in sorted(set(raw) | set(profiles))
                   if _chain_of(raw.get(pid)) != _chain_of(profiles.get(pid))]
        ap._keep_damaged()
        kept = _write_backup(raw, reason="restore", changes=changes)
        ap._write(profiles)
    st = state()
    st["auto"] = {}
    # Restored on request: the person's own choices, kept by a later Apply.
    st["recommended"] = {}
    st["owner"] = {pid: _stamp(v.get("saved_at")) for pid, v in profiles.items()
                   if _chain_of(v) and _stamp(v.get("saved_at")) is not None}
    st.setdefault("applied", []).append({"at": time.time(), "by": by, "restored": name,
                                         "backup": kept, "changed": len(changes)})
    _save_state(st)
    return {"restored": name, "backup": kept, "changes": changes}


# ------------------------------------------------------------------ new connections


# Returns the ids of model connections usable now (not in NEVER_ROUTES).
def _connected(rts) -> set[str]:
    return {rid for rid, r in rts.items()
            if r.usable
            and rid not in rc.NEVER_ROUTES}


# Fills profiles when a model connection has become usable since the last look (a
# sign-in completed, a key was saved).
# Returns: None when no usable connection is new; else the event {"at", "routes",
#   "route_names", "filled", "gaps"} (filled may be empty).
# Fills profiles with no saved entry, and refreshes ones whose chain and saved_at still equal
# what an automatic fill last wrote ("auto"); every other saved profile is kept and the proposal
# is fitted around it. A proposal agent_profiles.validate refuses is skipped. A seen connection
# now missing or not connected is forgotten, so signing in again counts as new; one turned off
# or at a limit stays seen.
# Errors: through for_profiles and the writes.
# Side effects: Under agent_profiles' lock, writes the profiles file when something is filled
#   (a damaged file is copied aside first). Then writes the state file: seen, auto, and the
#   event when something was filled. With nothing new, only forgotten connections are saved.
def fill_new_connections(rts=None) -> dict | None:
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap

    rts = rts if rts is not None else accounts.routes()
    now_on = _connected(rts)
    st = state()
    seen = set(st.get("seen") or [])
    new = sorted(now_on - seen)
    # Turned off or at a limit, a connection stays seen: turning it on again
    # changes no profile. Signed out or disconnected, it is forgotten, so a new
    # sign-in counts as a new connection.
    gone = {rid for rid in seen if rid not in rts or not rts[rid].connected}
    if not new:
        if gone:
            st["seen"] = sorted(seen - gone)
            _save_state(st)
        return None
    auto = dict(st.get("auto") or {})
    filled: list[str] = []
    with ap._locked():
        raw = _profiles_raw()
        saved = {pid: c for pid in raw if (c := ap.get(pid)) is not None}

        # Returns whether pid's saved chain and saved_at still equal what the last
        # automatic fill wrote.
        def untouched(pid: str) -> bool:
            mine = auto.get(pid)
            return (isinstance(mine, dict) and pid in raw
                    and _chain_of(raw.get(pid)) == mine.get("chain")
                    and _same_stamp(raw, pid, mine.get("saved_at")))

        # Every profile not written by an automatic fill stays: what is filled
        # is fitted around them.
        out = for_profiles(rts, saved, kept={pid for pid in saved if not untouched(pid)})
        stamp = time.time()
        for a in out["agents"]:
            pid = a["profile"]
            if not a["proposed"]:
                continue
            if pid in raw and not untouched(pid):
                continue          # not an automatic fill's: never replaced
            if pid in raw and _chain_of(raw.get(pid)) == a["proposed"]:
                continue
            if ap.validate(pid, a["proposed"][0], a["proposed"][1:], rts=rts):
                continue
            raw[pid] = {"primary": a["proposed"][0], "backups": a["proposed"][1:],
                        "saved_at": stamp}
            auto[pid] = {"chain": a["proposed"], "saved_at": stamp}
            filled.append(pid)
        if filled:
            ap._keep_damaged()
            ap._write(raw)
    from harness import providers

    event = {"at": time.time(), "routes": new,
             "route_names": [getattr(providers.adapter(x), "name", x) for x in new],
             "filled": filled, "gaps": out["gaps"]}
    st["seen"] = sorted(now_on | (seen - gone))
    st["auto"] = auto
    if filled:
        st.setdefault("events", []).append(event)
    _save_state(st)
    return event


# Returns the sentence a notice adds when the chain an automatic fill recorded for one of
# filled has an entry on a connection that is not a subscription; else "".
def _paid_note(st: dict, filled: list[str]) -> str:
    from harness import providers

    # Returns whether a chain entry's connection is not a subscription; False for an unknown one.
    def paid(entry) -> bool:
        try:
            return providers.adapter(str(entry.get("route") or "")).route != providers.SUBSCRIPTION
        except Exception:  # noqa: BLE001 - an unknown connection is not said to be paid
            return False

    auto = st.get("auto") or {}
    chains = [m.get("chain") for pid in filled if isinstance(m := auto.get(pid), dict)]
    if not any(paid(c) for chain in chains if isinstance(chain, list) for c in chain
               if isinstance(c, dict)):
        return ""
    if any(paid(chain[0]) for chain in chains if isinstance(chain, list) and chain):
        return " " + tr("Paid API choices are used only within approved API spending; "
                        "selecting a model does not approve charges.")
    return " " + tr("Where a paid API backup was added, after the subscriptions, it is used only "
                    "within a run's approved API spending.")


# How long the line about the last automatic fill stays on the page.
NOTICE_SECONDS = 24 * 3600


# Returns the Agent profiles page's line about the last event that filled a profile, or "" when
# there is none, the page has shown it once already (notice_seen), it is more than
# NOTICE_SECONDS away (now overrides the current time) or it names no connection. The line
# names the connections (fill_new_connections) and adds _paid_note's sentence. Reads the state
# file.
def notice(now: float | None = None) -> str:
    st = state()
    events = [e for e in st.get("events") or [] if isinstance(e.get("filled"), list)
              and e["filled"] and _stamp(e.get("at")) is not None]
    if not events or events[-1].get("noticed"):
        return ""
    e = events[-1]
    at = _stamp(e.get("at")) or 0.0
    # An event stamped further in the future than the notice lasts is not shown either.
    if abs((time.time() if now is None else now) - at) > NOTICE_SECONDS:
        return ""
    n = len(e["filled"])
    paid = _paid_note(st, [x for x in e["filled"] if isinstance(x, str)])
    from harness.ui import clock

    # Where the person viewing the page is (harness.ui.clock), not the computer's zone.
    day = tr("%d %b %H:%M{#a day, its month and a time}")
    when = clock.text(at, day, day).lstrip("0")
    got = [str(x) for x in next((v for v in (e.get("route_names"), e.get("routes"))
                                 if isinstance(v, list) and v), [])]
    if not got:
        return ""
    names = got[0] if len(got) == 1 else tr("{names} and {last}", names=", ".join(got[:-1]),
                                            last=got[-1])
    return tr_n(n, "{names} connected {when}: defaults filled {n} empty agent profile. Saved "
                   "choices were not changed.",
                "{names} connected {when}: defaults filled {n} empty agent profiles. Saved "
                "choices were not changed.", names=names, when=when) + paid


# Returns: The time stamp of the event notice() speaks of, or None when it says nothing: what the
#   page sends back to notice_seen once it has shown the line.
def notice_at(now: float | None = None) -> float | None:
    if not notice(now):
        return None
    return _stamp(next(e for e in reversed(state().get("events") or [])
                       if isinstance(e.get("filled"), list) and e["filled"]
                       and _stamp(e.get("at")) is not None).get("at"))


# Marks the fill event stamped `at` as shown, so the page says it once: after a reload it is
#   gone. Returns: Whether such an event was found (marked now or before).
# Side effects: Writes the state file when it marks one.
def notice_seen(at) -> bool:
    stamp = _stamp(at)
    if stamp is None:
        return False
    from harness.runtime import agent_profiles as ap

    with ap._locked():
        st = state()
        hit = next((e for e in st.get("events") or [] if _stamp(e.get("at")) == stamp), None)
        if hit is None:
            return False
        if not hit.get("noticed"):
            hit["noticed"] = time.time()
            _save_state(st)
    return True


# Returns what the Agent profiles page shows: plan's proposal, lines, changes, kept, unknown,
# skipped and digest, with ACTIONS, the backups, the notice (and notice_at, its event's stamp),
# REASON_WORDS and the source texts.
# include and skip as in plan. Reads local records; writes nothing.
# runs_roots, when given, are scanned for finished runs not yet in the local model evidence
# (model_evidence.scan, within a short time budget) before the proposal is computed. The answer
# also carries "catalog" (catalog_refresh.view: each connection's last model-list refresh and
# "due") and "not_supported" (models a provider lists that Haskap does not support yet: never
# an option).
def summary(rts=None, *, include=(), skip=(), runs_roots=None) -> dict:
    from harness.providers import catalog_refresh, model_evidence

    if runs_roots:
        try:
            model_evidence.scan(runs_roots)
        except OSError:
            pass                      # evidence is a nudge; the proposal stands without it
    p = plan(rts, include=include, skip=skip)
    cat = catalog_refresh.view(rts)
    return {"proposal": p["proposal"], "lines": mapping_lines(p["proposal"]),
            "changes": p["changes"], "kept": p["kept"], "unknown": p["unknown"],
            "skipped": p["skipped"],
            "digest": p["digest"],
            "actions": ACTIONS, "backups": backups(), "notice": notice(), "notice_at": notice_at(),
            "reasons": REASON_WORDS, "sources": source_texts(p["proposal"]),
            "catalog": cat, "not_supported": catalog_refresh.not_supported(cat)}


# Returns source key -> text (SOURCES, else role_setup.SOURCES) for every source a proposal's
# evidence or roles cite, in order of first citation; keys without a text are left out.
def source_texts(proposal: dict) -> dict[str, str]:
    keys = [k for a in proposal.get("agents") or ()
            for k in (*(a.get("evidence") or {}).get("sources", ()), *a.get("sources", ()))]
    return {k: SOURCES.get(k) or role_setup.SOURCES.get(k, "") for k in dict.fromkeys(keys)
            if SOURCES.get(k) or role_setup.SOURCES.get(k)}


# ------------------------------------------------------------------ the command line


# Adds the "profiles" command to the CLI's subparsers: "apply-defaults" (--dry-run, --replace
# PROFILE, --json) and "restore [backup]".
def register(subparsers) -> None:
    p = subparsers.add_parser("profiles", help="agent profiles: apply the recommended "
                                               "setup, or restore a backup")
    sub = p.add_subparsers(dest="profiles_command", required=True)
    a = sub.add_parser("apply-defaults", help="back up the saved profiles, then apply the "
                                              "recommended setup to every agent")
    a.add_argument("--dry-run", action="store_true", help="print the complete mapping and "
                                                          "change nothing")
    a.add_argument("--replace", action="append", default=[], metavar="PROFILE",
                   help="also replace this profile's own (customised) choice; repeatable. "
                        "Without it a customised profile is kept")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_apply_defaults)
    r = sub.add_parser("restore", help="restore saved profiles from a backup")
    r.add_argument("backup", nargs="?", default="", help="the backup's file name (omit to list)")
    r.set_defaults(func=cmd_restore)


# Runs "harness profiles apply-defaults": apply (or a dry run) recorded as by "cli", then prints
# the mapping lines and what was kept, changed or backed up; with --json prints the result.
# A refused chain (agent_profiles.SelectionRefused: nothing is written) is printed with
# its profile and problems on stderr, or with --json as {"ok": false, "error", "profile",
# "problems"} on stdout.
# Returns: 0; 1 when a chain was refused.
# Errors: OSError through apply.
def cmd_apply_defaults(args) -> int:
    from harness.runtime import agent_profiles as ap

    try:
        out = apply(by="cli", dry_run=bool(args.dry_run),
                    include=getattr(args, "replace", None) or ())
    except ap.SelectionRefused as exc:
        profile = getattr(exc, "profile", "")
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc), "profile": profile,
                              "problems": exc.problems}, indent=1, default=str))
        else:
            print(f"not applied: the recommended models for {profile or 'an agent'} were "
                  f"refused ({exc}). Nothing was changed. Check the connections in Model "
                  "providers, or choose the models in Agents & workflows.", file=sys.stderr)
        return 1
    if getattr(args, "json", False):
        print(json.dumps({k: v for k, v in out.items()}, indent=1, default=str))
        return 0
    for line in out["lines"]:
        print(line)
    mine = [x for x in out["kept"] if x not in out["unknown"]]
    if mine:
        print(f"Kept {len(mine)} customised profile(s): {', '.join(mine)}. "
              "Name one with --replace PROFILE to replace it too.")
    if out["unknown"]:
        print(f"Kept {len(out['unknown'])} profile(s) with no record of who chose them: "
              f"{', '.join(out['unknown'])}. Name one with --replace PROFILE to replace it too.")
    if args.dry_run:
        print(f"Dry run: {len(out['changes'])} agent(s) would change; nothing was written.")
    elif out["backup"]:
        print(f"Applied to {len(out['changes'])} agent(s). Previous profiles kept as "
              f"{BACKUP_DIR}/{out['backup']}; undo with: harness profiles restore {out['backup']}")
    else:
        print("Nothing to change: the saved profiles already match.")
    return 0


# Runs "harness profiles restore": lists the backups without an argument, else restores the
# named one.
# Returns: 0; 1 after printing the RestoreError message.
# Errors: OSError through restore and backups.
def cmd_restore(args) -> int:
    if not args.backup:
        rows = backups()
        if not rows:
            print("No backups.")
        for b in rows:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(b["taken_at"]))
            print(f"{b['name']}  {when}  {REASON_WORDS.get(b['reason'], b['reason'])} "
                  f"({b['changed']} agent(s) changed after it)")
        return 0
    try:
        out = restore(args.backup, by="cli")
    except RestoreError as exc:
        print(str(exc))
        return 1
    print(f"Restored {out['restored']} ({len(out['changes'])} agent(s) changed). The profiles "
          f"before it are kept as {out['backup']}.")
    return 0
