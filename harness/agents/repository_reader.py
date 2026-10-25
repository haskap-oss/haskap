# harness/agents/repository_reader.py
# Purpose: The Task Planner's repository reader: the turn's delegation tree through which the planner sends a read-only helper to read a large repository in a conversation of its own, and what the conversation shows of it.
# Used by: harness.agents.spec (metered_run, _ask), harness.delegation.runner (INSTRUCTIONS),
#   harness.ui.server (turn_activity), harness.ui.troubleshooting (run_brief).
#
# One mechanism: Haskap's delegation (harness.delegation). A Task Planner turn (not a Designer
# conversation's) with requests to spare gets a tree of its own in the turn's run directory.
# It declares the Task Planner ("spec") with one helper under it, the repository reader
# (agent_profiles.SYSTEM_HELPERS), both on the chain entry the planner's call runs on now (aim,
# before each call). So the reader uses the planner's connection and model, under the turn's
# billing frame and the planner's active entry: the same subscription or API policy, and a
# paid entry only within the conversation's approved spending (its API calls are carved from
# the planner call's own allowance). The planner asks with its `delegate` tool. The reader runs
# as a helper with reader permissions: file viewer, code search, git history, the planner
# call's project context and its answer (HelperOut: a short report, findings with file:line
# references); no terminal, no edits, no web. Its requests count in the conversation's request
# ledger, and its spending in the turn's ledger and so in the conversation's spend
# (Session.add_spend), as every request of the turn does. Each call is bounded
# (SYSTEM_HELPERS' requests per call) and a turn sends at most PER_TURN readers: a further
# assignment is refused with LIMIT_REFUSAL. What each reader was asked, its result and the
# entry it ran on are kept in the turn's records (delegations/, the audit log's delegation
# events); its tool calls go to the turn's hooks.jsonl, as the planner's do.

from __future__ import annotations

import contextlib
from pathlib import Path

PROFILE = AGENT = "repository-reader"
LEAD = "spec"
# Readers one turn may send.
PER_TURN = 2
LIMIT_REFUSAL = (f"A Task Planner turn may send at most {PER_TURN} repository readers, and this "
                 "turn has sent them. Answer from what you have read, or read what is left "
                 "yourself.")
# Added to the helper's instructions (config.variant_instructions["helper"]).
INSTRUCTIONS = """\
REPOSITORY READER

You read the repository for the Task Planner, which is planning a task with a
person and asked you the question in your assignment. You read in your own
conversation so that the Task Planner's stays small: read as much as the
question needs, and hand back only what answers it.

Use code_search to find where things are, the file viewer to read them and
git_history (log, blame, show) for when and why they changed. You change
nothing and run nothing.

Answer with finish: in `report`, the answer in a few sentences; in `findings`,
each fact with its reference as path:line (or a commit), one per entry, the
most important first; in `uncertainties`, what you could not establish. Keep
facts apart from inferences. Never state a finding you did not look up."""


# Returns: The turn's delegation tree for the repository reader, in run_dir with the turn's
#   audit log: one level deep, at most PER_TURN helpers, one at a time, no helper declared
#   until aim names the entry. None when the conversation has fewer requests left than one
#   reader's bound and a planner call after it.
def tree_for(run_dir: Path, audit, *, requests_left: int | None):
    from harness import delegation as dlg
    from harness.runtime.agent_profiles import SYSTEM_HELPERS

    bound = SYSTEM_HELPERS[PROFILE][2]
    if requests_left is not None and requests_left < bound + 2:
        return None
    tree = dlg.DelegationTree(
        dlg.Limits(enabled=True, max_depth=1, max_children=PER_TURN, concurrency=1,
                   subscription_concurrency=1, api_concurrency=1),
        run_dir=Path(run_dir), audit=audit, agents={})
    tree.limit_refusal = LIMIT_REFUSAL
    return tree


# Declares the Task Planner and its reader on one chain entry (route, model), the one the
# planner's next call runs on. A stop the previous call reached (a plan's limit, which the turn
# moves past to its next entry) does not hold this call back: any stop the turn does not move
# past ends the turn itself.
def aim(tree, route: str, model: str) -> None:
    from harness.delegation import agents as agent_mod

    tree.clear_halt()
    entry = [{"route": route, "model": model}]
    tree.roster = agent_mod.Roster({
        LEAD: {"profile": LEAD, "parent": None, "chain": entry},
        AGENT: {"profile": PROFILE, "parent": LEAD, "chain": entry}})


# Runs the block with tree as the turn's delegation tree (harness.delegation.TREE), and ends
# every reader still at work when the block ends.
@contextlib.asynccontextmanager
async def turn(tree):
    from harness import delegation as dlg

    if tree is None:
        yield
        return
    token = dlg.TREE.set(tree)
    try:
        yield
    finally:
        dlg.TREE.reset(token)
        with contextlib.suppress(Exception):
            await tree.close(reason="ended")


# Returns: Each repository reader a turn sent, from the turn's records (run_dir's delegation
#   tree), in order: {"id", "question", "status", "line" (what the conversation says of its
#   result), "findings" (count), "report" (its first 500 characters), "model", "route",
#   "requests_bound"}. [] when the turn sent none or its records cannot be read.
def turn_lines(run_dir: Path) -> list[dict]:
    from harness.delegation import durable
    from harness.runtime.agent_profiles import SYSTEM_HELPERS

    try:
        _head, recs = durable.load_nodes(Path(run_dir))
    except Exception:  # noqa: BLE001 - unreadable records: nothing to show
        return []
    out = []
    for r in recs:
        if str(r.get("agent") or "") != AGENT:
            continue
        found = r.get("result") if isinstance(r.get("result"), dict) else {}
        n = len(found.get("findings") or [])
        status = str(r.get("status") or "")
        if status in ("done", "replayed") and found.get("error"):
            line = f"It ended without an answer ({found.get('error')})."
        elif status in ("done", "replayed"):
            line = (f"It answered with {n} finding{'' if n == 1 else 's'}." if n
                    else "It answered with no findings.")
        elif status == "refused":
            line = "Not sent: " + str(r.get("error") or "refused")
        elif status in ("queued", "admitted", "running"):
            line = "Reading."
        else:
            line = "It stopped without an answer: " + (str(r.get("error") or status) or status)
        out.append({"id": str(r.get("id") or ""), "question": str(r.get("task") or ""),
                    "status": status, "line": line[:400], "findings": n,
                    "report": str(found.get("report") or r.get("summary") or "")[:500],
                    "model": str(r.get("model") or ""), "route": str(r.get("route") or ""),
                    "requests_bound": SYSTEM_HELPERS[PROFILE][2]})
    return out
