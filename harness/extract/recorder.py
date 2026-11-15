# harness/extract/recorder.py
# Purpose: Reading what an instrumented clone recorded (the JSON lines its observe-only
#   patches wrote through injail/hx_observe.py) and turning it into branch arms of an
#   extracted spec: each recorder site maps to one of the spec's branch points; a branch
#   point decided inside a template (no code site) is classified from the trajectory's
#   messages by the patterns the spec gives. Also the coverage of a whole fidelity suite:
#   which reachable arms no case took, which arms declared unreachable were taken, and which
#   arms were observed that the spec does not declare (the extraction is then incomplete).
# Used by: harness.extract.fidelity, harness.extract.clone (sites the upstream tests reach),
#   tests/extract.

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path


# Returns: The events in the recorder file ``path`` (a missing file is no events; a line
#   that is not JSON is skipped).
def read(path: Path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


# Returns: The spec's branch points (metadata.haskap.branch_points of its root component).
def branch_points(doc: dict) -> list[dict]:
    return list(((doc.get("metadata") or {}).get("haskap") or {}).get("branch_points") or [])


# Returns: How many times each (branch point, arm) was taken according to the recorder
#   ``events`` and the ``messages`` of the same run; arms at sites the spec does not map
#   are counted under ("?<site>", arm), so the caller can report them.
def arms_from_clone(spec: dict, events: list[dict], messages: list[dict]) -> Counter:
    by_site = {bp["observe"]["site"]: bp["id"] for bp in branch_points(spec)
               if "site" in (bp.get("observe") or {})}
    out: Counter = Counter()
    for ev in events:
        if ev.get("ev") != "arm":
            continue
        site = str(ev.get("site"))
        out[(by_site.get(site, "?" + site), str(ev.get("arm")))] += 1
    out.update(arms_from_messages(spec, messages))
    return out


# Returns: The arms of the spec's template branch points (``observe.classify``) taken in
#   ``messages``: each message matching a branch point's filter counts once, under the
#   first arm whose pattern it matches.
def arms_from_messages(spec: dict, messages: list[dict]) -> Counter:
    out: Counter = Counter()
    for bp in branch_points(spec):
        rule = (bp.get("observe") or {}).get("classify")
        if not rule:
            continue
        for m in messages:
            if not _matches(m, rule.get("message") or {}):
                continue
            text = _text(m.get("content"))
            for arm, pattern in rule["arms"]:
                if re.search(pattern, text):
                    out[(bp["id"], arm)] += 1
                    break
    return out


def _matches(message: dict, want: dict) -> bool:
    extra = message.get("extra") or {}
    for key, value in want.items():
        have = message.get(key, extra.get(key))
        if have != value:
            return False
    return True


def _text(content) -> str:
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return "" if content is None else str(content)


# Returns: The prompts and the tool offerings the clone recorded:
#   {"prompts": [(role, content)...], "offered": [{"tools", "settings", "model"}...],
#    "subagents": [...]}.
def observed_declarations(events: list[dict]) -> dict:
    return {
        "prompts": [(e.get("role"), e.get("content")) for e in events if e.get("ev") == "prompt"],
        "offered": [{k: e.get(k) for k in ("tools", "settings", "model")}
                    for e in events if e.get("ev") == "offered"],
        "subagents": [{"name": e.get("name"), "inputs": e.get("inputs")}
                      for e in events if e.get("ev") == "subagent"],
    }


@dataclass
class Coverage:
    taken: Counter = field(default_factory=Counter)
    missing: list[str] = field(default_factory=list)     # reachable arms no case took
    forbidden: list[str] = field(default_factory=list)   # unreachable arms that were taken
    undeclared: list[str] = field(default_factory=list)  # observed arms the spec lacks

    @property
    def complete(self) -> bool:
        return not (self.missing or self.forbidden or self.undeclared)

    # Returns: (arms taken, reachable arms declared).
    def ratio(self, spec: dict) -> tuple[int, int]:
        reachable = [(bp["id"], a["id"]) for bp in branch_points(spec) for a in bp["arms"]
                     if a.get("reachable", True)]
        return sum(1 for k in reachable if self.taken.get(k)), len(reachable)


# Returns: The Coverage of ``taken`` (the arms of every case, summed) against the spec.
def coverage(spec: dict, taken: Counter) -> Coverage:
    cov = Coverage(taken=Counter(taken))
    declared: dict[tuple[str, str], bool] = {}
    for bp in branch_points(spec):
        for a in bp["arms"]:
            declared[(bp["id"], a["id"])] = bool(a.get("reachable", True))
    for key, reachable in declared.items():
        if reachable and not taken.get(key):
            cov.missing.append(":".join(key))
        if not reachable and taken.get(key):
            cov.forbidden.append(":".join(key))
    cov.undeclared = sorted(":".join(k) for k in taken if k not in declared)
    return cov
