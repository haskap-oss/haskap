# harness/ui/specialist_scope.py
# Purpose: Says what a browser specialist's result rests on (assertions checked, states seen) beside its outcome.
# Used by: harness.ui.execution, harness.ui.reader.
#
# "All 7 assertions held" says nothing of what was asserted. Browser acceptance is said
# with the count and kinds of its recorded assertions, how many only look for text
# anywhere on the page, and the criteria its own account ties to recorded assertions
# (answer.checks, the link harness.decide.completeness also uses). The visual
# inspection is said with the states it was shown: the harness loads the page and takes
# its screenshots without using it (harness.specialists.runners.visual_inspection), so
# tiles and overviews are the page as it first loads. Read only, from the
# specialist_checked record.

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from harness.decide.completeness import criteria_named

_KIND = {"assert_text": ("text check", "text checks"),
         "assert_visible": ("visibility check", "visibility checks"),
         "assert_count": ("count check", "count checks"),
         "assert_url": ("address check", "address checks"),
         "assert_value": ("field value check", "field value checks"),
         "assert_timeout": ("wait", "waits")}
# A text assertion on one of these looks for the words anywhere on the page.
_WHOLE_PAGE = {"body", "html", ":root", "main", "*"}
# Screenshots the inspector takes of the page as it first loads.
_FIRST_LOAD = {"tile", "overview"}


# Joins xs as "a", "a and b" or "a, b and c".
def _ids(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


# Returns [[words, count]] per assertion kind in first-seen order, with the singular or
# plural words for the count.
def _kinds(assertions: list[dict]) -> list[list[Any]]:
    out: dict[str, int] = {}
    for a in assertions:
        k = str(a.get("kind") or "")
        out[k] = out.get(k, 0) + 1
    return [[_KIND.get(k, (k.removeprefix("assert_") or "other",) * 2)[0 if n == 1 else 1], n]
            for k, n in out.items()]


# Says what a browser acceptance result rests on.
# Returns: {"count", "kinds", "page_text", "criteria", "not_checked", "sentence"}, or
#   None without recorded assertions. "criteria" are the criteria a check with outcome
#   "checked" ties to a recorded assertion; "not_checked" the other criteria the checks
#   name; "page_text" counts text assertions on a whole-page selector.
def acceptance(assertions: list | None, answer: dict | None) -> dict | None:
    xs = [a for a in assertions or [] if isinstance(a, dict)]
    if not xs:
        return None
    measured = {a.get("id") for a in xs}
    checked: list[str] = []
    named_only: list[str] = []
    for chk in (answer or {}).get("checks") or []:
        if not isinstance(chk, dict):
            continue
        ids = criteria_named([str(chk.get("criterion") or "")])
        held = [a for a in chk.get("assertions") or [] if a in measured]
        for i in ids:
            if chk.get("outcome") == "checked" and held:
                if i not in checked:
                    checked.append(i)
            elif i not in named_only:
                named_only.append(i)
    not_checked = [i for i in named_only if i not in checked]
    page_text = sum(1 for a in xs if a.get("kind") == "assert_text"
                    and str(a.get("selector") or "").strip().lower() in _WHOLE_PAGE)
    kinds = _kinds(xs)
    n = len(xs)
    sentence = (f"It checked {n} assertion{'' if n == 1 else 's'}: "
                + ", ".join(f"{c} {w}" for w, c in kinds) + ".")
    if page_text:
        sentence += (f" {page_text} of them only look{'s' if page_text == 1 else ''} for text "
                     "anywhere on the page.")
    if checked:
        sentence += f" Criteria its assertions are tied to: {_ids(checked)}."
    else:
        sentence += " Its account ties no assertion to a criterion."
    if not_checked:
        sentence += f" Not checked in the browser: {_ids(not_checked)}."
    return {"count": n, "kinds": kinds, "page_text": page_text, "criteria": checked,
            "not_checked": not_checked, "sentence": sentence}


# Says which states a visual inspection was shown.
# Returns: {"states", "paths", "viewports", "first_load_only", "sentence"}, or None
#   without screenshots. Tile and overview screenshots count as the state "first load";
#   others by their name or id.
def inspection(screenshots: list | None) -> dict | None:
    shots = [s for s in screenshots or [] if isinstance(s, dict)]
    if not shots:
        return None
    paths: list[str] = []
    viewports: list[str] = []
    states: list[str] = []
    for s in shots:
        p = urlsplit(str(s.get("url") or "")).path or "/"
        if p not in paths:
            paths.append(p)
        vp = s.get("viewport") or []
        v = "×".join(str(x) for x in vp) if len(vp) == 2 else ""
        if v and v not in viewports:
            viewports.append(v)
        st = "first load" if s.get("kind") in _FIRST_LOAD else str(s.get("name") or s.get("id") or "")
        if st not in states:
            states.append(st)
    first_only = states == ["first load"]
    at = f" at {_ids(viewports)}" if viewports else ""
    where = _ids(paths)
    if first_only:
        sentence = (f"It saw only the page as it first loads ({where}){at}: nothing was added, "
                    "clicked or filled in, so states reached by using the page were not shown to it.")
    else:
        sentence = f"It saw {_ids(states)} ({where}){at}."
    return {"states": states, "paths": paths, "viewports": viewports,
            "first_load_only": first_only, "sentence": sentence}


# Returns the scope line for one specialist_checked record by its role (acceptance for
# browser_acceptance, inspection for visual_inspector), or None for other roles.
def of(role: str, assertions: list | None, answer: dict | None, screenshots: list | None) -> dict | None:
    if role == "browser_acceptance":
        return acceptance(assertions, answer)
    if role == "visual_inspector":
        return inspection(screenshots)
    return None
