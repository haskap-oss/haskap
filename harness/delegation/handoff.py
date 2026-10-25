# harness/delegation/handoff.py
# Purpose: What a helper is given, and what its parent is told back.
# Used by: harness.delegation, harness.delegation.runner, harness.delegation.tool.
#
# A helper receives an explicit handoff, never its parent's transcript: the
# assignment and what is expected back, the paths it may change, the checks it
# must run, the findings that apply, what its parent chose to tell it, the
# accepted task the run is for, and where it works. A reviewer's helper is told
# the candidate's opaque label, never a branch, a builder or a model: the
# reviewer's blinding is its helper's too.
#
# What goes back is the helper's answer with its blockers and unfinished work
# whole (incomplete, uncertainties, every test's command and outcome, changes
# outside the assigned scope, and the error, each bounded per item only);
# reports, findings and evidence are capped, with a count of what the record
# holds beyond the cap and where that record is. Asking for one helper's
# results returns it with larger caps.

from __future__ import annotations

import fnmatch
import json
from pathlib import PurePosixPath

from harness.runtime.tool_paths import in_copy

# Caps on what one helper's result shows its parent: (all helpers, one helper).
REPORT = (4000, 20000)
ITEM = (1500, 8000)
ITEMS = (30, 200)
# Text that is never dropped is still bounded per item.
KEPT_ITEM = 4000
LIMIT = 40_000


# Returns: Up to 50 unique scope paths or globs relative to the working copy:
#   an absolute entry inside root (the working copy) made relative to it
#   (harness.runtime.tool_paths.in_copy), any other leading "/" stripped, entries
#   containing "..", empty or longer than 400 characters dropped.
def clean_scope(scope, root: str = "") -> list[str]:
    out: list[str] = []
    for raw in scope or ():
        p = str(raw).strip()
        rel = in_copy(root, p) if root and p.startswith("/") else "!"
        p = rel if not rel.startswith("!") else p.lstrip("/")
        if not p or ".." in PurePosixPath(p).parts or len(p) > 400:
            continue
        if p not in out:
            out.append(p)
    return out[:50]


# Returns: True when path is inside the assigned scope (equal to an entry,
#   under a folder entry, or matching a glob); everything is in an empty scope.
def in_scope(path: str, scope: list[str]) -> bool:
    if not scope:
        return True
    for s in scope:
        s = s.rstrip("/")
        if path == s or path.startswith(s + "/") or fnmatch.fnmatch(path, s):
            return True
    return False


# Returns: The changed paths outside scope, sorted and unique.
def outside(changed, scope: list[str]) -> list[str]:
    return sorted(f for f in set(changed or ()) if not in_scope(f, scope))


# Builds the helper's opening message: assignment, expected output, a loop
# run's constraints and references, scope (builders), required checks (plus
# the run's test command for builders), the findings that apply (builders),
# the parent's context, the accepted task (cut to 20000 characters), where it
# works and what it may change there, an optional note, and what its answer
# must hold.
# Returns: (message, identity): identity is the message with the workspace path
#   replaced by <workspace>, for the conversation key.
def brief(node, parent, workspace, *, accepted: dict, test_command: str = "",
          note: str = "") -> tuple[str, str]:
    perm = node.permissions
    who = parent.role.replace("_", " ")
    where = f", round {node.round}" if node.round else ""
    parts = [f"ASSIGNMENT {node.id} from the {who} ({parent.label}{where}):\n{node.task}"]
    parts.append("EXPECTED OUTPUT:\n" + (node.expected_output or
                                         "A report of what you found or did, with its evidence."))
    loop = _loop_sections(node)
    if loop:
        parts.append(loop)
    if perm == "builder":
        parts.append("SCOPE: " + (
            "you may change only these paths; a change anywhere else is reported to the agent "
            "that asked and flagged when it takes your work:\n"
            + "\n".join(f"- {s}" for s in node.scope) if node.scope else
            "no paths were named; change only what the assignment needs."))
    checks = list(node.checks)
    if perm == "builder" and test_command:
        checks.append(f"the run's test command: {test_command}")
    if checks:
        parts.append("REQUIRED CHECKS (run each; report its command and outcome under `tests`):\n"
                     + "\n".join(f"- {c}" for c in checks))
    findings = str((parent.brief or {}).get("findings") or "").strip()
    if findings and perm == "builder":
        parts.append("FINDINGS THAT APPLY (what the previous round's reviews and coordinator "
                     "asked to be fixed):\n" + findings[:8000])
    parts.append("CONTEXT FROM THAT AGENT:\n" + (node.context or "(none given)"))
    if accepted.get("text"):
        tid = accepted.get("ticket_id")
        parts.append(f"THE ACCEPTED TASK the whole run is for{' (' + tid + ')' if tid else ''}"
                     ". Your assignment is one part of it; it does not change it:\n"
                     + str(accepted["text"])[:20000])
    if perm == "reviewer":
        ident = (f"You work on a private copy of candidate {node.candidate_id}'s review snapshot."
                 if node.candidate_id else "You work on a private copy of a review snapshot.")
    else:
        base = str((parent.brief or {}).get("base") or "")
        ident = ("You work on the run's working copy"
                 + (f" at commit {base[:12]}" if base else "")
                 + (f", for candidate {node.candidate_id}" if node.candidate_id else "") + ".")
    access = ("It is your own copy: change it as the assignment needs; your changes go back to "
              "the agent that asked only if it takes them." if perm in ("builder", "reviewer")
              else "You may read it and change nothing.")
    parts.append(f"WHERE YOU WORK: {workspace}\n{ident} {access}")
    if note:
        parts.append(note)
    parts.append("YOUR ANSWER: what you did and found, each test or check you ran with its "
                 "command and outcome (`tests`), what you could not finish (`incomplete`) and "
                 "what you could not establish (`uncertainties`). The agent that asked decides "
                 "what to do with it.")
    message = "\n\n".join(parts)
    identity = message.replace(str(workspace), "<workspace>") if workspace else message
    return message, identity


# Returns: In a loop run (harness.context.continuity.ACTIVE set and a saved
#   state), every constraint of the run verbatim and the rec: references the
#   helper can read with run_records (those named in its task and context,
#   and the run's state); else "".
def _loop_sections(node) -> str:
    from harness.context import brief as briefs
    from harness.context import continuity

    call = continuity.ACTIVE.get()
    if call is None:
        return ""
    try:
        from harness.loop import state as st

        cur = st.latest(call.run_dir)
    except Exception:  # noqa: BLE001 - no state: nothing to add
        return ""
    if cur is None:
        return ""
    import re

    refs = sorted(set(re.findall(r"rec:[\w./#@:-]+", f"{node.task}\n{node.context or ''}")))
    refs.append(f"rec:state/v{int(cur['version']):06d}.json (the run's state)")
    return (briefs.constraints_section(cur) + "\n\nREFERENCES (read them with run_records):\n"
            + "\n".join(f"- {r}" for r in refs) + "\n\nYour answer's `evidence` names the "
            "references, sources, measurements or tests each claim rests on; a claim without one "
            "is kept as your account, not as established.")


# Returns: text cut to n characters with a count of what was cut.
def _cap(text, n: int) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + f" ... ({len(text) - n:,} more characters)"


# Returns: One helper as its parent sees it in results: identity, status and
#   where it worked, and its result with the parts that are never dropped
#   (incomplete, uncertainties, tests, out-of-scope changes, error) and the
#   capped parts (report, findings, evidence, alternatives); full selects the
#   larger caps.
def for_parent(node, *, full: bool) -> dict:
    i = 1 if full else 0
    out = {"id": node.id, "status": node.status, "task": node.task[:300],
           "permissions": node.permissions, "depends_on": node.depends_on,
           "depth": node.depth, "model": node.model, "billing": node.billing}
    if node.agent:
        out["agent"] = node.agent
    if node.branch:
        out["branch"] = node.branch
    if node.tip:
        out["commit"] = node.tip
    if node.error:
        out["error"] = _cap(node.error, KEPT_ITEM)
    if node.integrated:
        out["integrated"] = True
        if node.conflicts:
            out["conflicts"] = node.conflicts
    if node.status in ("resumable",):
        out["note"] = ("an earlier attempt of this run did not finish it; ask for its results "
                       "or assign it again to run it")
    r = node.result
    if r is not None:
        res: dict = {}
        # Never cut: what is unfinished, unknown, failing or out of scope.
        for k in ("incomplete", "uncertainties"):
            if r.get(k):
                res[k] = [_cap(x, KEPT_ITEM) for x in r[k]]
        if r.get("tests"):
            res["tests"] = [{"command": _cap(t.get("command"), 500), "outcome": t.get("outcome"),
                             "detail": _cap(t.get("detail"), ITEM[i])}
                            for t in r["tests"] if isinstance(t, dict)]
        if node.out_of_scope:
            res["out_of_scope"] = list(node.out_of_scope)
        if r.get("error"):
            res["error"] = _cap(r["error"], KEPT_ITEM)
        res["report"] = _cap(r.get("report"), REPORT[i])
        for k in ("findings", "evidence", "alternatives"):
            items = list(r.get(k) or [])
            if items:
                res[k] = [_cap(x, ITEM[i]) for x in items[:ITEMS[i]]]
                if len(items) > ITEMS[i]:
                    res[k].append(f"... {len(items) - ITEMS[i]} more in the record")
        if r.get("changed_files"):
            res["changed_files"] = list(r["changed_files"])[:500]
        out["result"] = res
        out["record"] = f"delegations/{node.id}.json"
    return out


# Returns: The results answer as JSON text within limit: findings, evidence and
#   alternatives are cut first (to 10, 3, then 0 items) and reports last; the
#   parts that are never cut stay whole, so the final text may still exceed
#   limit.
def fit(views: list[dict], limit: int = LIMIT) -> str:
    text = json.dumps(views, ensure_ascii=False, indent=1)
    if len(text) <= limit:
        return text
    for keep in (10, 3, 0):
        for v in views:
            res = v.get("result") or {}
            for k in ("findings", "evidence", "alternatives"):
                if k in res and len(res[k]) > keep:
                    dropped = len(res[k]) - keep
                    more = (f"... {dropped} more: ask for this helper's results alone, or "
                            f"read {v.get('record')}")
                    res[k] = [_cap(x, 600) for x in res[k][:keep]] + [more]
            if "report" in res and keep == 0:
                res["report"] = _cap(res["report"], 1500)
        text = json.dumps(views, ensure_ascii=False, indent=1)
        if len(text) <= limit:
            return text
    return json.dumps(views, ensure_ascii=False)
