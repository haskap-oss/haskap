# harness/record/run_build.py
# Purpose: Tells whether a run was made by this build of Haskap. Only such a run is shown,
#   resumed, approved, published or used as evidence.
# Used by: harness.cli, harness.github.publish, harness.record.{events,resume_preview},
#   harness.subscription.request_ledger, harness.ui.reader, harness.workflow.definition.
# A run is unsupported (unsupported_because) when its `run_start` records another schema
# (harness.record.events.SCHEMA) or not exactly this build's in-run behaviours (FEATURES),
# or its saved definition is not one this build makes (definition_refusal). Such a run was
# made by an unsupported development version: its records are kept on disk as they are,
# never converted or read as current, and it cannot be resumed (refusal_of also checks the
# runs it continues), approved or published.

from __future__ import annotations

from pathlib import Path

# The in-run behaviours every run this build makes has, recorded in its
# run_start:
# the dependency check on a revision's repair baseline, whose refusal joins
# the next round's findings (``pipeline._baseline_dependencies``), and the
# test engineer's correction turn for tests that fail at the same assertion
# round after round (``harness.specialists.engine.Hooks``); and loop states that run a
# catalog entry in its own jail (``adapter``: harness.entries, recorded by the
# adapter_started / adapter_control / adapter_finished events).
FEATURES = ("dependency_check_between_rounds", "persistent_test_correction",
            "adapter_steps")

WORDS = "made by an unsupported development version of Haskap"
# What every view says of an unsupported run, in place of its records.
SENTENCE = "This record was made by an unsupported development version and cannot be shown."

# Loop workflows whose state machine this build changed: a saved plan that records another
# machine for one of them is not resumed (definition_refusal). Every other workflow's plan is
# held only to the compiler revision. Computational research: it chooses its stages from the
# question (no baseline state, an analysis only when the design names one, completion when
# every research question is answered).
CHANGED_LOOPS = ("computational-research", "illustrate", "author-paper")


# Returns: Why the run that recorded `run_start` is not this build's (another schema, its
#   `features` list is missing or not exactly FEATURES, or its agents were not given their
#   role instructions the way this build gives them), or "".
def refusal(run_start: dict | None) -> str:
    from harness.record import events

    start = run_start or {}
    if start.get("schema_version") != events.SCHEMA:
        return f"the run was {WORDS} (schema {start.get('schema_version')!r})"
    got = start.get("features")
    if not isinstance(got, list) or {str(f) for f in got} != set(FEATURES):
        return f"the run was {WORDS} (other in-run behaviours)"
    if not events.instructed(start):
        return f"the run was {WORDS} (no role instructions recorded)"
    return ""


# Returns: Why a saved workflow definition is not one this build makes, or "": another
#   version than definition.CURRENT, no agents' model chains, no stack of workflows, an
#   application named in its settings (parameters.app), a web_search setting, a plan
#   compiled by another compiler revision, custom agents of another schema
#   (_other_snapshot), a plan of
#   several loops that records no hand-offs, or a plan whose loop phase of a CHANGED_LOOPS
#   workflow records a machine other than the one
#   this build has (_changed_loop). "" for a value that is not a dict.
def definition_refusal(definition: dict | None, *, for_read: bool = False) -> str:
    if not isinstance(definition, dict):
        return ""
    from harness.workflow import blueprints, stack
    from harness.workflow import definition as wf

    if definition.get("version") != wf.CURRENT:
        return f"its workflow definition (version {definition.get('version')!r}) was {WORDS}"
    params = definition.get("parameters")
    if not isinstance(params, dict) or not isinstance(params.get("agents"), dict):
        # Every agent's chain is the one routing a run has (harness.agents.chain).
        return f"its workflow definition (no agents' model chains) was {WORDS}"
    if not stack.is_stack(params):
        return f"its workflow definition (no stack of workflows) was {WORDS}"
    if "app" in params:
        return (f"its workflow definition (an application start command in its settings) was "
                f"{WORDS}")
    if "web_search" in params:
        # This build says a run's search with search_mode and search_connection.
        return f"its workflow definition (a web_search setting) was {WORDS}"
    if _other_snapshot(params):
        return f"its workflow definition (custom agents of another schema) was {WORDS}"
    stack = definition.get("stack") if isinstance(definition.get("stack"), dict) else {}
    plan = stack.get("plan") if isinstance(stack.get("plan"), dict) else None
    if plan is not None and plan.get("format") == blueprints.FORMAT and not for_read \
            and int(plan.get("compiler") or 1) != blueprints.COMPILER:
        return (f"its plan (compiler revision {int(plan.get('compiler') or 1)}) was {WORDS}")
    loops = [ph for ph in (plan or {}).get("phases") or ()
             if isinstance(ph, dict) and ph.get("kind", "loop") == "loop" and ph.get("loop")]
    if len(loops) >= 2 and any("final" not in ph for ph in loops):
        # This build's compiler records each loop's hand-off and final verdict in a
        # plan of several loops (harness.workflow.blueprints.phases).
        return f"its plan (several loops without hand-offs) was {WORDS}"
    changed = _changed_loop(plan)
    if changed:
        return f"its plan (an earlier {changed} state machine) was {WORDS}"
    return ""


# Returns: True when params carry a custom agents snapshot (parameters.custom_agents) that
#   is not an object of records of this build's schema (harness.catalog.custom.SCHEMA).
def _other_snapshot(params: dict) -> bool:
    if "custom_agents" not in params:
        return False
    from harness.catalog import custom

    snap = params["custom_agents"]
    return not isinstance(snap, dict) or any(
        not isinstance(r, dict) or r.get("schema") != custom.SCHEMA for r in snap.values())


# Returns: What changed since a definition about to start took its snapshot, one sentence
#   each: a custom agent of parameters.custom_agents now saved at another version, turned
#   off or deleted, and the same for the custom workflow it was made from
#   (parameters.custom_workflow; never Haskap's own, marked "builtin"). [] when nothing
#   did, or for a value that is not a definition. Only Start asks this: a resumed run runs
#   its own snapshot and is never compared with what is saved now.
def stale_snapshot(definition: dict | None) -> list[str]:
    params = (definition or {}).get("parameters") if isinstance(definition, dict) else None
    if not isinstance(params, dict):
        return []
    from harness.catalog import custom

    out: list[str] = []
    snap = params.get("custom_agents") if isinstance(params.get("custom_agents"), dict) else {}
    for cid, rec in sorted(snap.items()):
        name = str((rec or {}).get("name") or cid) if isinstance(rec, dict) else cid
        now = custom.get(cid)
        if now is None:
            out.append(f"{name} was deleted after this plan was made.")
        elif not now.enabled:
            out.append(f"{name} was turned off after this plan was made.")
        elif not isinstance(rec, dict) or now.version != rec.get("version"):
            out.append(f"{name} changed after this plan was made.")
    cw = params.get("custom_workflow")
    if isinstance(cw, dict) and cw.get("id") and not cw.get("builtin"):
        from harness.workflow import custom_workflows

        name = str(cw.get("name") or cw["id"])
        now = custom_workflows.get(str(cw["id"]))
        if now is None:
            out.append(f"{name} was deleted after this plan was made.")
        elif not getattr(now, "enabled", True):
            out.append(f"{name} was turned off after this plan was made.")
        elif getattr(now, "version", None) != cw.get("version"):
            out.append(f"{name} changed after this plan was made.")
    return out


# Returns: The name of the first CHANGED_LOOPS workflow whose loop phase in plan records a
#   machine other than this build's: its recorded loop_sha256, else the sha256 of the
#   machine it records (a recorded machine that does not validate is another one); "" when
#   there is none or no plan.
def _changed_loop(plan: dict | None) -> str:
    if not isinstance(plan, dict):
        return ""
    from harness.loop import spec as loop_spec
    from harness.workflow import blueprints

    for ph in plan.get("phases") or ():
        if not isinstance(ph, dict) or ph.get("blueprint") not in CHANGED_LOOPS:
            continue
        bp = blueprints.blueprints().get(ph["blueprint"])
        if bp is None or bp.loop is None:
            continue
        got = str(ph.get("loop_sha256") or "")
        if not got and isinstance(ph.get("loop"), dict):
            try:
                got = loop_spec.LoopSpec.model_validate(ph["loop"]).sha256()
            except ValueError:
                got = "unreadable"
        if got and got != bp.loop.sha256():
            return bp.name
    return ""


# Returns: The run's audit records, or [] when they cannot be read.
def _rows(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except (OSError, ValueError):
        return []


# Returns: Why this build did not make the run at run_dir ("" when it did), or None when the
#   run has no readable `run_start`. rows are its audit records when already read.
def _why(run_dir: Path, rows: list[dict] | None = None, *, for_read: bool = False) -> str | None:
    from harness.workflow import definition as wf

    rows = _rows(run_dir) if rows is None else rows
    start = next((e for e in rows if e.get("event") == "run_start"), None)
    if start is None:
        return None
    saved = wf.load_saved(run_dir)
    return refusal(start) or definition_refusal(saved, for_read=for_read) or _unknown_workflows(saved)


# Returns: Why a saved definition's stack names a workflow this build does not have (a
#   saved run's definition; a submitted one is answered per entry by its validation), or "".
def _unknown_workflows(definition: dict | None) -> str:
    from harness.workflow import blueprints

    params = (definition or {}).get("parameters") if isinstance(definition, dict) else None
    ids = params.get("stack") if isinstance(params, dict) and isinstance(params.get("stack"), list) else []
    try:
        known = set(blueprints.blueprints())
    except ValueError:      # BlueprintError and CatalogError: the library cannot be read
        return ""
    from harness.workflow import composed

    if composed.steps_of(params) and not composed.problems(params):
        # A person's agent steps: the in-memory workflow their plan records.
        known.add(composed.COMPONENT)
    if any(not isinstance(x, str) or x not in known for x in ids):
        return f"its workflow definition (a workflow this build does not have) was {WORDS}"
    return ""


# Returns: True when the run at run_dir (that run only, not its lineage) was made by an
#   unsupported development version; a run with no readable start is not.
def made_earlier(run_dir: Path | str) -> bool:
    return bool(_why(Path(run_dir)))


# Returns: Why the run at run_dir (that run only) is unsupported: a sanitized reason naming
#   only what does not match (schema, features, definition shape), never record content.
#   "" for a run this build made, and for one with no readable start (damaged or empty
#   logs are reported as such by their readers). rows: its audit records, when read.
def unsupported_because(run_dir: Path | str, rows: list[dict] | None = None, *,
                        for_read: bool = False) -> str:
    return _why(Path(run_dir), rows, for_read=for_read) or ""


# Returns: Why this build does not resume the run at run_dir: it, or a run of its lineage,
#   is unsupported (a continued run is named in the text). "" when every run of the
#   lineage was made by this build.
def refusal_of(run_dir: Path | str) -> str:
    from harness.record import lineage

    run_dir = Path(run_dir)
    for n, d in enumerate(lineage.dirs(run_dir)):
        why = _why(d)
        if why:
            return why if n == 0 else f"the run it continues, {d.name}: {why}"
    return ""
