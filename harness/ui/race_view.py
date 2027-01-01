# harness/ui/race_view.py
# Purpose: What is shown of a step two agents try at the same time (harness.host.race): on its plan's card
#   and graph who the two are, and in a run where each attempt stands, what Haskap's checks said of it,
#   what it changed, whose work went on and why. To the rest of the page the step stays one step.
# Used by: harness.ui.plan_runs, harness.ui.plan_graph, harness.ui.host_runs (RACES, for a run's graph),
#   tests/ui/test_race_ui.py.

from __future__ import annotations

import json
import time
from pathlib import Path

from harness.host import workflow as hw
from harness.platform import native
from harness.ui.words import _WORDS, N_, tr

# What a race is said with (harness/platform/shared/native/src/ui/races.rs says which when).
RACE_WORDS = {
    # An attempt, on its card.
    "waits": N_("Waiting for you"),
    "went_on": N_("Its work went on"),
    "kept": N_("Kept, not used"),
    "passed_all": N_("Passed the checks"),
    "not_passed": N_("Did not pass the checks"),
    # Haskap's checks of it, and how each ended.
    "check_outputs": N_("What it made"),
    "check_change": N_("Its change"),
    "check_protected": N_("Files it may not change"),
    "check_secrets": N_("Passwords and keys"),
    "check_tests": N_("The project's tests"),
    "check_named_tests": N_("The tests the plan names"),
    "passed": N_("passed"),
    "failed": N_("did not pass"),
    "not_told": N_("could not be told"),
    # The race, on one line.
    "whose": N_("{name}'s work went on"),
    "neither": N_("Neither attempt finished"),
    "pick": N_("You pick whose work goes on"),
    "compares": N_("Haskap compares the two"),
    "trying": N_("Two agents are trying it"),
}
RACES = native.part("races").Races(native.part("words").Sentences(RACE_WORDS, _WORDS))
# How long the names of two agents that have not started are kept: a run's page asks for them often.
NAMES_S = 60.0
_NAMES: dict[str, tuple[float, list[dict]]] = {}


# Returns: What the two agents that would try node ``n`` (of a workflow, as data) on ``model`` are called:
#   [{"name" (the agent with its model), "agent", "model" (its name)}], as far as is known before it starts.
#   With no model known, by their agents alone.
def planned(n: dict, model: str = "") -> list[dict]:
    from harness.host import race
    from harness.ui import step_details

    key = json.dumps([n, model], sort_keys=True, default=str)
    hit = _NAMES.get(key)
    if hit is not None and time.monotonic() - hit[0] < NAMES_S:
        return hit[1]
    try:
        kinds = {"entry": hw.EntryNode, "agent": hw.AgentNode, "extracted": hw.ExtractedNode}
        node = kinds[str(n.get("type"))].model_validate(n)
        pair = hw.attempt_nodes(node)
        names, refs = race.planned(node, model)
    except Exception:  # noqa: BLE001 - names that cannot be told are said as the two agents
        return [{"name": tr("Agent {n}", n=k), "agent": tr("Agent {n}", n=k), "model": ""} for k in (1, 2)]
    out = [{"name": name, "agent": race.agent_name(x), "model": step_details.model_name(ref) if ref else ""}
           for name, x, ref in zip(names, pair, refs, strict=True)]
    if len(_NAMES) > 200:
        _NAMES.clear()
    _NAMES[key] = (time.monotonic(), out)
    return out


# of_run(folder, wf, rows, on, model="") -> dict[str, dict]. Returns: {step id: what came of its race} of run ``folder``
#   of workflow ``wf`` from its records ``rows`` (``on``: whether it is at work; ``model`` its model): {"visit", "state"
#   (working | deciding | asking | decided), "winner" ("try1", "try2" or ""), "by", "words" (why, in the person's
#   language), "said" (one line: what goes on now, or whose work went on), "attempts": [{"id", "node", "name", "agent",
#   "model", "state", "line", "detail", "files", "more_files", "checks" ([{"name", "status", "words"}]), "won", "take"
#   (whether it can be taken instead), "patch" (whether there is a change to show), "team"? ({node: the step it does} of
#   the team it leads)}]}; a step that has not started is not in it.
#   (Rust: harness/platform/shared/native/src/ui/races.rs.)
of_run = RACES.of_run


# Returns: What attempt ``which`` ("try1") at step ``nid`` of run ``folder`` changed, as the page's Changes
#   shows a change (harness.host.deliverables.change_of); None when it kept none. ``visit``: 0 for the last.
def change(folder: Path, nid: str, which: str, visit: int = 0) -> dict | None:
    from harness.host import deliverables, race

    if which not in hw.TRIES or not nid or "/" in nid or nid.startswith("."):
        return None
    root = Path(folder) / "host" / race.FOLDER
    visits = sorted(int(v) for p in root.glob(f"{nid}-*") if (v := p.name.rpartition("-")[2]).isdigit()
                    and p.name == f"{nid}-{v}") if root.is_dir() else []
    if not visits or visit and visit not in visits:
        return None
    return deliverables.patch_change(folder, root / f"{nid}-{visit or visits[-1]}" / f"{which}.patch")


__all__ = ("RACES", "change", "of_run", "planned")
