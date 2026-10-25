# harness/research/dependency_search.py
# Purpose: The Dependency check's web search rule and the run's search evidence it is handed.
# Used by: harness.agents.sdk_stages, harness.record.resume_identity, harness.research.run.

# The Dependency check's web search rule and the search evidence its brief is handed.
# Judging a dependency that a change adds or upgrades needs current release information
# (whether the version exists, when it was released, whether an advisory names it),
# which a model's memory cannot give.
# NEEDED is set by harness.agents.sdk_stages.check_dependencies around its call: True
# when the changes it judges add or upgrade a dependency. Under Auto with the kept reason
# "not needed" the check is then given web search for that call only
# (search_policy.dependency_auto, read by harness.research.run.RunResearch.tools_for).
# Profile Off, run Disable and Settings' switch still deny it, and the run's search limit
# counts its searches. evidence_lines gives the run's searches that name one of the
# packages, as untrusted web data.

from __future__ import annotations

import contextvars
import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from harness.subscription.search_cap import PER_CALL

# The end of the check's brief: what blocks, what does not. Only what it
# could not establish (a package or version that may not exist, or whose
# source is unknown) is could-not-complete; residual uncertainty and upgrade
# or compatibility notes are its notes, so they never block the gate as an
# unverified dependency would.
BRIEF = ("\n\nReport a finding only for a risk you can show. Put in unverified only a "
         "package or version whose existence, or where it comes from, you could not "
         "establish: it is recorded as a check that could not complete, not as a refusal of "
         "the change. Residual uncertainty (finding no advisory is not proof there is none), "
         "upgrade notes and compatibility go in notes: they do not block the change. If you "
         f"have web search, this check may make at most {PER_CALL['dependency_check']} "
         "searches.")
# Whether the call being made judges an added or upgraded dependency; None
# outside a dependency check's call.
NEEDED: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "haskap_dependency_search_needed", default=None)


# Whether dependency changes add or upgrade a dependency (any change with added set; an
# upgrade is the old line removed and the new one added).
def needs_search(changes: Iterable) -> bool:
    return any(getattr(c, "added", False) for c in changes)


# Returns text lower-cased with runs of "-", "_" and "." made one "-".
def _norm(text: str) -> str:
    # PEP 503's normalised name, applied to free text: python_slugify,
    # Python.Slugify and python-slugify are the same package.
    return re.sub(r"[-_.]+", "-", str(text or "").lower())


# Returns the searches of found (evidence.searches entries) whose query, citations, or a
# result's title, address or snippet names one of the packages (names compared in
# normalized form, as whole words).
def relevant(found: Sequence[dict], names: Iterable[str]) -> list[dict]:
    wanted = {_norm(n) for n in names if str(n or "").strip()}
    if not wanted:
        return []
    out = []
    for s in found:
        text = _norm(" ".join([str(s.get("query") or ""), *(str(c) for c in s.get("citations") or []),
                               *(" ".join(str(h.get(k) or "") for k in ("title", "url", "snippet"))
                                 for h in s.get("results") or [])]))
        if any(re.search(r"(?<![a-z0-9-])" + re.escape(w) + r"(?![a-z0-9])", text) for w in wanted):
            out.append(s)
    return out


# Returns evidence.searches of the run and of the runs it continues, oldest run first,
# each search once (by query, route and result URLs), each with its run name. A resumed
# run may hold no search of its own while its origin holds it. An unreadable lineage
# gives the run's own searches.
def searches_of_lineage(run_dir: Path | str) -> list[dict]:
    from harness.record import lineage as runs
    from harness.research import evidence

    run_dir = Path(run_dir)
    try:
        dirs = [*reversed(runs.before(run_dir)), run_dir]
    except Exception:  # noqa: BLE001 - an unreadable lineage: the run's own
        dirs = [run_dir]
    out, seen = [], set()
    for d in dirs:
        for s in evidence.searches(d):
            key = (s.get("query"), s.get("route"), tuple(h.get("url") for h in s.get("results") or ()))
            if key not in seen:
                seen.add(key)
                out.append({**s, "run": d.name})
    return out


# Returns the brief's block of the run's web evidence about these packages
# (evidence.untrusted_block), or [] when there is no run_dir or no search names them.
def evidence_lines(run_dir: Path | str | None, names: Iterable[str]) -> list[str]:
    if not run_dir:
        return []
    from harness.research import evidence

    found = relevant(searches_of_lineage(run_dir), list(names))
    return evidence.untrusted_block(found, origin="this run's research") if found else []


_FENCE = re.compile(r"(untrusted content )[0-9a-f]{8,}( -----)")


# Returns text with the random token of the untrusted-content markers replaced by
# "<marker>", so a call's identity does not change with the token (used by sdk_stages and
# harness.record.resume_identity).
def stable(text: str) -> str:
    return _FENCE.sub(r"\1<marker>\2", text)
