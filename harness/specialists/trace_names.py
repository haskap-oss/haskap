# harness/specialists/trace_names.py
# Purpose: Recovers selector match counts and page names from a browser session's recorded trace.
# Used by: harness.specialists.runners.

# A browser assertion recorded without matches and page_names (its action raised) says only its
# error words. The session's Playwright trace (trace.zip beside it) kept every queryCount
# of the selector with its result and the page's DOM before each call. From it: matches, how
# many elements the selector matched, only when every count of exactly that selector agrees
# (nothing is guessed); and page_names, the page's names and labels in the DOM before the
# selector's last count, listed as browser_worker._PAGE_NAMES lists them, without visible (a DOM
# alone does not say). Both are page content (untrusted), bounded by the worker's limits
# (NAMES_LISTED, NAMES_CHARS). Nothing here starts a browser or the application.

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

NAMES_LISTED = 60
NAMES_CHARS = 120
_LISTED = {"button", "input", "select", "textarea", "label", "h1", "h2", "h3", "legend"}
_TEXTY = {"button", "a", "label", "h1", "h2", "h3", "legend"}
_SKIP = {"script", "noscript", "style", "template"}


# Returns the trace's records: every JSON object line of the .trace files in trace_zip; [] when
# the archive is missing or cannot be read.
def rows(trace_zip: Path) -> list[dict]:
    try:
        with zipfile.ZipFile(trace_zip) as z:
            names = [n for n in z.namelist() if n.endswith(".trace")]
            text = "".join(z.read(n).decode("utf-8", "replace") for n in names)
    except (OSError, zipfile.BadZipFile, KeyError):
        return []
    out = []
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


# Returns (call id, count) of each queryCount of exactly selector whose integer answer the trace
# holds, in order.
def _counts(trace: Sequence[Mapping], selector: str) -> list[tuple[str, int]]:
    after = {r.get("callId"): r for r in trace if r.get("type") == "after"}
    out = []
    for r in trace:
        if (r.get("type") == "before" and r.get("method") == "queryCount"
                and (r.get("params") or {}).get("selector") == selector):
            value = ((after.get(r.get("callId")) or {}).get("result") or {}).get("value")
            if isinstance(value, int):
                out.append((str(r.get("callId")), value))
    return out


# Returns how many elements selector matched when every count of it in the trace is the same;
# None when the trace holds none or they differ.
def matches(trace: Sequence[Mapping], selector: str) -> int | None:
    got = {v for _c, v in _counts(trace, selector)}
    return got.pop() if len(got) == 1 else None


# Returns snapshot i's DOM as nested (tag, attrs, children) tuples and strings, with its
# references to earlier snapshots of the same frame resolved.
# Errors: a malformed snapshot can raise TypeError, ValueError, IndexError, AttributeError or
#   RecursionError; page_names catches them.
def _tree(snaps: list[dict], i: int):
    frame = snaps[i].get("frameId")
    seq = [k for k, s in enumerate(snaps) if s.get("frameId") == frame]
    flat: dict[int, list] = {}

    # Returns the nodes of the frame's k-th snapshot in the order the trace's back-references index
    # them (each node after its descendants), computed once per snapshot.
    def nodes_of(k: int) -> list:
        if k not in flat:
            out: list = []

            # Appends n's descendants, then n.
            def visit(n):
                if isinstance(n, str):
                    out.append(n)
                elif isinstance(n, list) and n and isinstance(n[0], str):
                    has = len(n) > 1 and isinstance(n[1], dict)
                    for c in n[2:] if has else n[1:]:
                        visit(c)
                    out.append(n)
            visit(snaps[seq[k]].get("html"))
            flat[k] = out
        return flat[k]

    # Returns the (lower-case tag, attrs, children) tree of n in the frame's snapshot at; a
    # reference [[back, index]] is node index of the snapshot back steps earlier. None for a node
    # that cannot be read, or past depth 200.
    def build(n, at: int, depth: int = 0):
        if depth > 200:
            return None
        if isinstance(n, str):
            return n
        if isinstance(n, list) and n and isinstance(n[0], list):
            back, idx = (n[0] + [0, 0])[:2]
            ref = at - int(back)
            if 0 <= ref <= at:
                got = nodes_of(ref)
                if 0 <= int(idx) < len(got):
                    return build(got[int(idx)], ref, depth + 1)
            return None
        if not (isinstance(n, list) and n and isinstance(n[0], str)):
            return None
        has = len(n) > 1 and isinstance(n[1], dict)
        attrs = n[1] if has else {}
        kids = [build(c, at, depth + 1) for c in (n[2:] if has else n[1:])]
        return (n[0].lower(), attrs, [k for k in kids if k is not None])

    return build(snaps[i].get("html"), seq.index(i))


# Returns a node's text: its strings joined, without script, noscript, style and template content.
def _text(node) -> str:
    if isinstance(node, str):
        return node
    tag, _a, kids = node
    return "" if tag in _SKIP else "".join(_text(k) for k in kids)


# Returns v with whitespace runs made one space, stripped and cut to NAMES_CHARS.
def _sq(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:NAMES_CHARS]


# Returns the DOM's names and labels as browser_worker._PAGE_NAMES lists them: at most
# NAMES_LISTED elements in document order, only their non-empty fields, and no visible field.
def names(root) -> list[dict]:
    els: list[tuple[tuple, list]] = []          # (element, the labels around it)
    by_id: dict[str, tuple] = {}
    labels_for: dict[str, tuple] = {}

    # Collects the listed elements under n with the labels around them, the first element of each
    # id and the first label for each id; script, noscript, style and template are skipped.
    def walk(n, around: list) -> None:
        if isinstance(n, str) or n[0] in _SKIP:
            return
        tag, attrs, kids = n
        if attrs.get("id"):
            by_id.setdefault(str(attrs["id"]), n)
        if tag == "label" and attrs.get("for"):
            labels_for.setdefault(str(attrs["for"]), n)
        if (tag in _LISTED or (tag == "a" and attrs.get("href")) or attrs.get("role")
                or attrs.get("aria-label")):
            els.append((n, list(around)))
        for k in kids:
            walk(k, around + [n] if tag == "label" else around)

    if root is not None and not isinstance(root, str):
        walk(root, [])
    out = []
    for (tag, attrs, _kids), around in els[:NAMES_LISTED]:
        label = ""
        if attrs.get("aria-labelledby"):
            label = " ".join(_text(by_id[i]) for i in str(attrs["aria-labelledby"]).split()
                             if i in by_id)
        if not label and attrs.get("id") and tag != "label" and str(attrs["id"]) in labels_for:
            label = _text(labels_for[str(attrs["id"])])
        if not label and tag != "label" and around:
            label = _text(around[-1])
        texty = tag in _TEXTY or bool(attrs.get("role"))
        e = {"tag": tag, "id": _sq(attrs.get("id")), "role": _sq(attrs.get("role")),
             "type": _sq(attrs.get("type")), "aria_label": _sq(attrs.get("aria-label")),
             "label": _sq(label), "text": _sq(_text((tag, attrs, _kids))) if texty else "",
             "placeholder": _sq(attrs.get("placeholder")),
             "for": _sq(attrs.get("for")) if tag == "label" else ""}
        out.append({k: v for k, v in e.items() if v})
    return out


# Returns the page's names and labels in the main frame's snapshot taken before the selector's
# last count; [] when the trace has no count of it or no such snapshot, or it cannot be read.
def page_names(trace: Sequence[Mapping], selector: str) -> list[dict]:
    counts = _counts(trace, selector)
    if not counts:
        return []
    call = counts[-1][0]
    snaps = [r["snapshot"] for r in trace
             if r.get("type") == "frame-snapshot" and isinstance(r.get("snapshot"), dict)]
    at = next((k for k, s in enumerate(snaps) if s.get("callId") == call
               and s.get("phase") == "before" and s.get("isMainFrame", True)), None)
    if at is None:
        return []
    try:
        return names(_tree(snaps, at))
    except (TypeError, ValueError, IndexError, AttributeError, RecursionError):
        return []


# Fills in place what the trace shows for each failed element assertion (TARGET_KINDS, with a
# selector) recorded without matches, or with matches 0 and no page_names: matches when the
# trace's counts agree, then page_names when matches is 0. Each filled one gets from_trace, the
# fields filled.
# Returns: the ids of the assertions filled.
# Side effects: reads trace_zip, only when an assertion needs it.
def fill(assertions: Sequence[dict], trace_zip: Path) -> list[str]:
    from harness.specialists.selector_fix import TARGET_KINDS

    want = [a for a in assertions if isinstance(a, dict) and not a.get("passed")
            and a.get("kind") in TARGET_KINDS and a.get("selector")
            and ("matches" not in a or (a.get("matches") == 0 and not a.get("page_names")))]
    if not want:
        return []
    trace = rows(Path(trace_zip))
    if not trace:
        return []
    done = []
    for a in want:
        sel = str(a["selector"])
        took = []
        if "matches" not in a:
            m = matches(trace, sel)
            if m is not None:
                a["matches"] = m
                took.append("matches")
        if a.get("matches") == 0 and not a.get("page_names"):
            got = page_names(trace, sel)
            if got:
                a["page_names"] = got
                took.append("page_names")
        if took:
            a["from_trace"] = took
            done.append(str(a.get("id")))
    return done
