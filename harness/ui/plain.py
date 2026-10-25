# harness/ui/plain.py
# Purpose: Shortens a provider's refusal text to one plain sentence without links, for a headline.
# Used by: harness.ui.reader, harness.ui.story.
#
# Providers word refusals for their own pages. Kimi's plan refusal, for example,
# repeats its "Upgrade:" label and ends with a tracking link. A headline says what
# happened once, in Haskap's words, without links. The provider's own text stays
# unchanged where the details and the troubleshooting report show it (``error`` on
# an Activity entry, the events in the report).

from __future__ import annotations

import re

_URL = re.compile(r"\s*\(?\bhttps?://\S+\)?")
_NO_ACCESS = re.compile(r"(?:subscription|plan|account)\s+does not have access to\s+([\w\-/]+(?:\.[\w\-]+)*)", re.IGNORECASE)
# The repeated label a provider puts before its link ("Upgrade: Upgrade: <url>").
_LABEL_RUN = re.compile(r"(?:\b(Upgrade|Details|More info|See)\s*:\s*)+(?=\s|$)", re.IGNORECASE)


# Looks up the catalogue display name of a model.
# Inputs: model_id is qualified as "<route>/<model_id>" when it has no "/" and route is set.
# Returns: the display name, or model_id when the catalogue has no other name for it
#   or the lookup raises (the error is swallowed: a name never makes the page fail).
def _model_name(model_id: str, route: str = "") -> str:
    from harness.workflow import resolve

    ref = model_id if "/" in model_id else (f"{route}/{model_id}" if route else model_id)
    try:
        name = resolve.model_name(ref)
    except Exception:  # noqa: BLE001 - a name, never a reason the page fails
        name = ""
    return name if name and name != ref else model_id


# Returns the name of the provider adapter registered for route, or "" when route
# is empty or names no adapter.
def _plan_name(route: str) -> str:
    from harness import providers

    a = providers.adapter(route) if route else None
    return a.name if a is not None else ""


# Removes links and the label runs in front of them ("Upgrade: Upgrade:"),
# collapses repeated whitespace and drops trailing whitespace, colons, semicolons
# and commas.
# Returns: the cleaned text ("" for empty or None input).
def strip_links(text: str) -> str:
    t = _URL.sub("", str(text or ""))
    t = _LABEL_RUN.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return re.sub(r"[\s:;,]+$", "", t)


# Turns a provider's refusal into one plain sentence for a headline.
# Inputs: route names the provider adapter whose name is the plan; model, when
#   given, replaces the model id found in the text.
# Returns: for a "does not have access to <model>" refusal, "<model name> is not
#   included in your <plan> plan", or "<model name> is not available to this account"
#   when route names no adapter. For other text that holds a link or a label run,
#   its first sentence without them, at most 200 characters, with no final period.
#   Otherwise "" (callers then keep the text they had).
def refusal(text: str, *, route: str = "", model: str = "") -> str:
    raw = str(text or "")
    if not raw:
        return ""
    m = _NO_ACCESS.search(raw)
    if m:
        plan = _plan_name(route)
        name = _model_name(model or m.group(1), route)
        if plan:
            # The catalogue name may already end in "(<plan>)"; the sentence names the plan.
            name = re.sub(r"\s*\(" + re.escape(plan) + r"\)$", "", name)
        return f"{name} is not included in your {plan} plan" if plan else f"{name} is not available to this account"
    if _URL.search(raw) or _LABEL_RUN.search(raw):
        # Its first sentence, without links or the labels in front of them.
        return strip_links(raw).split(". ")[0].rstrip(".")[:200]
    return ""
