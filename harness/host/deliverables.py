# harness/host/deliverables.py
# Purpose: A run's deliverables: what its entries ended with, from the run's own records, the
#   same for every entry. Each deliverable is one declared output of one step (a set when it is
#   many files of one output: 24 sprites are one deliverable of 24 items), with its kind, the
#   entry that made it, its version (the step's round: each time it ran), whether Haskap can
#   show it (a document, an image, a video, a sound, a build, a code change, a findings table,
#   a 3D model) or only offer it to download, and the verdict of Haskap's check of it. Grouped
#   by the entry that made it, in the workflow's order; earlier versions kept and listed behind
#   the latest; while a step still runs, the files it has written so far of an output (its live
#   signals' file events) are its deliverable in progress.
# Used by: harness.ui.host_runs (GET /api/entry-runs/<id>/deliverables),
#   tests/host/test_deliverables.py.

from __future__ import annotations

import fnmatch
from pathlib import Path

# How Haskap shows each output kind on the run page; a kind not named is only downloaded.
VIEW = {
    **dict.fromkeys(("report", "document", "plan", "analysis", "assessment", "milestones",
                     "revision", "preregistration", "pdf", "paper", "cad-drawing", "deck",
                     "task"), "document"),
    **dict.fromkeys(("image", "figure", "diagram", "browser-screenshots", "cad-views"),
                    "image"),
    "video": "video", "audio": "audio", "game-build": "build",
    **dict.fromkeys(("scan-findings", "findings", "review-findings", "security-findings",
                     "verdict", "visual-findings"), "findings"),
    **dict.fromkeys(("files", "candidate", "acceptance-tests"), "code-diff"),
    **dict.fromkeys(("3d-model", "cad-model"), "3d-model"),
}
VIEW_WORDS = {"document": "Shown here", "image": "Shown here", "video": "Played here",
              "audio": "Played here", "build": "Played here", "findings": "Shown as a table",
              "code-diff": "Shown as a change", "3d-model": "Shown in 3D",
              "download": "Download only"}
CHECK_WORDS = {"passed": "Checks passed", "failed": "Checks did not pass",
               "not_reviewed": "Checked, not reviewed by another model family",
               "running": "Checked when it is done", "": "Not checked yet"}


def _kind_name(kid: str) -> str:
    from harness.entries import kinds

    k = kinds.get(kid)
    return k.name if k else kid


def _records(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [r for r in read_jsonl(Path(run_dir) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


# Returns: The ids of the workflow's steps that make things (entry, agent, extracted), in the
#   workflow's order: from its start along its edges, then any left.
def order(wf: dict) -> list[str]:
    nodes = [n for n in wf.get("nodes") or [] if isinstance(n, dict)]
    makers = {n["id"] for n in nodes if n.get("type") in ("entry", "agent", "extracted")}
    seen, todo, out = set(), [str(wf.get("start") or "")], []
    while todo:
        nid = todo.pop(0)
        if nid in seen or not nid:
            continue
        seen.add(nid)
        if nid in makers:
            out.append(nid)
        todo += [str(e.get("to")) for e in wf.get("edges") or [] if e.get("from") == nid]
    return out + [n["id"] for n in nodes if n["id"] in makers and n["id"] not in seen]


# Returns: The verdict of Haskap's checks of step ``nid``: the latest check step that checks
#   it and ran ("passed", "failed", "not_reviewed"), "" when none ran yet.
def _verdict(nid: str, wf: dict, steps: list[dict], checks: list[dict]) -> tuple[str, str]:
    covering = {n["id"] for n in wf.get("nodes") or [] if isinstance(n, dict)
                and n.get("type") == "check" and nid in (n.get("of") or [])}
    ran = [s for s in steps if s.get("node") in covering]
    if not ran:
        return "", ""
    last = ran[-1]
    found = [c for c in checks if c.get("node") == last.get("node")]
    if last.get("outcome") == "passed" and any(c.get("status") == "not_reviewed"
                                                 for c in found):
        return "not_reviewed", str(last.get("detail") or "")[:400]
    return ("passed" if last.get("outcome") == "passed" else "failed",
            str(last.get("detail") or "")[:400])


def _item(o: dict, run_dir: Path) -> dict:
    p = Path(run_dir) / str(o.get("path") or "")
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    return {"name": Path(str(o.get("path") or "")).name, "path": str(o.get("path") or ""),
            "sha256": str(o.get("sha256") or ""), "size": size}


# Returns: GET /api/entry-runs/<id>/deliverables of run folder ``run_dir``: {"groups": [{"node",
#   "entry", "entry_name", "state", "check", "check_words", "deliverables": [{"id", "name"
#   (the output's), "kind", "kind_name", "entry", "node", "version", "versions" (how many),
#   "set", "items" ([{"name", "path", "sha256", "size"}]), "progress" ({"made", "expected"}),
#   "view", "view_words", "renderable", "check", "check_words", "check_detail", "earlier"
#   ([{"version", "items", "check"}]), "in_progress"}]}], "total", "ready"}.
def of_run(run_dir: Path, expected: dict | None = None) -> dict:
    from harness.entries import registry
    from harness.host import graph

    run_dir = Path(run_dir)
    wf = graph.read_json(run_dir / graph.HOST_DIR / graph.WORKFLOW) or {}
    recs = _records(run_dir)
    steps = [r for r in recs if r.get("event") == "host_step"]
    checks = [r for r in recs if r.get("event") == "host_result_check"]
    expected = expected or graph.read_json(run_dir / graph.HOST_DIR / "expected.json") or {}
    by_node = {n["id"]: n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    groups = []
    total = ready = 0
    for nid in order(wf):
        node = by_node.get(nid) or {}
        eid = str(node.get("entry") or node.get("agent") or "")
        try:
            e = registry.get(eid) if eid else None
        except ValueError:
            e = None
        m = e.manifest if e is not None else None
        started = [r for r in recs if r.get("event") == "adapter_started" and r.get("state") == nid]
        finished = [r for r in recs if r.get("event") == "adapter_finished"
                    and r.get("state") == nid]
        running = len(started) > len(finished)
        verdict, detail = _verdict(nid, wf, steps, checks)
        if running:
            verdict = "running"
        point = None
        if m is not None:
            pid = str(node.get("entry_point") or "") or (started[-1].get("entry_point")
                                                         if started else "")
            point = next((p for p in m.entry_points if p.id == pid), None) or m.entry_points[0]
        ports = list(point.outputs) if point is not None else []
        # Each version (each time the step ended): its outputs by name.
        versions = [{} for _ in finished]
        for v, f in enumerate(finished):
            for o in f.get("outputs") or ():
                versions[v].setdefault(str(o.get("name") or ""), []).append(
                    {**o, "kind": str(o.get("kind") or "")})
        # The files written so far while it runs (its live signals), by output.
        live: dict[str, list[dict]] = {}
        if running and started:
            t0 = str(started[-1].get("ts") or "")
            seen: dict[str, dict] = {}
            for r in recs:
                if r.get("event") == "adapter_signal" and r.get("state") == nid \
                        and r.get("signal") == "file" and str(r.get("ts") or "") >= t0:
                    path = str(r.get("path") or "")
                    if r.get("change") == "removed":
                        seen.pop(path, None)
                    elif path.startswith("outputs/"):
                        seen[path] = r
            for port in ports:
                pat = port.glob or port.name
                got = [r for p, r in seen.items() if fnmatch.fnmatch(p.split("/", 1)[1], pat)]
                if got:
                    live[port.name] = [{"name": Path(str(r["path"])).name,
                                        "path": str(r["path"]), "sha256": "",
                                        "size": int(r.get("size") or 0)} for r in got]
        dels = []
        # Its declared outputs, then any other it recorded (an output its entry point named
        # differently, a run of an earlier version of it).
        names = [p.name for p in ports]
        names += sorted({n for v in versions for n in v} - set(names))
        for name in names:
            port = next((p for p in ports if p.name == name), None)
            kind = port.kind if port is not None else next(
                (o["kind"] for v in versions for o in v.get(name, [])), "")
            code = kind in ("files", "candidate", "acceptance-tests")
            made = [v.get(name, []) for v in versions]
            if code:
                made = [[{"path": "host/changes.json", "sha256": "", "kind": kind}]
                        if (f.get("status") == "completed") else [] for f in finished]
            have = [(i, items) for i, items in enumerate(made) if items]
            view = VIEW.get(kind, "download")
            exp = (expected.get(nid) or {}).get(name) if isinstance(expected.get(nid), dict) \
                else None
            if running and (live.get(name) or not have):
                items = live.get(name, [])
                latest_v, latest = len(finished) + 1, items
                in_progress = True
            elif have:
                latest_v, latest = have[-1][0] + 1, [_item(o, run_dir) for o in have[-1][1]]
                in_progress = False
            else:
                latest_v, latest, in_progress = 0, [], False
            pending = not latest and not in_progress
            if port is not None and not port.required and pending and not running:
                continue
            total += 1
            ready += bool(latest) and not in_progress
            dels.append({
                "id": f"{nid}:{name}", "name": "Code change" if code else name,
                "kind": kind, "kind_name": _kind_name(kind), "entry": eid,
                "entry_name": m.name if m is not None else eid, "node": nid,
                "version": latest_v, "versions": len(have) + (1 if in_progress else 0),
                "set": len(latest) > 1 or bool(port is not None and "*" in (port.glob or "")
                                               and (exp or in_progress)),
                "items": latest[:500], "more_items": max(0, len(latest) - 500),
                "progress": {"made": len(latest), "expected": int(exp) if exp else None},
                "view": view, "view_words": VIEW_WORDS[view], "renderable": view != "download",
                "check": verdict if not pending else "", "check_words": CHECK_WORDS.get(
                    verdict if not pending else "", verdict),
                "check_detail": detail if not pending else "",
                "earlier": [{"version": i + 1, "items": [_item(o, run_dir) for o in items]}
                            for i, items in have[:-1]] if not in_progress
                else [{"version": i + 1, "items": [_item(o, run_dir) for o in items]}
                      for i, items in have],
                "in_progress": in_progress, "pending": pending})
        state = ("working" if running else str(finished[-1].get("status")) if finished
                 else "waiting")
        groups.append({"node": nid, "entry": eid, "entry_name": m.name if m else eid,
                       "state": state, "check": verdict, "check_words": CHECK_WORDS.get(
                           verdict, verdict), "deliverables": dels})
    return {"groups": groups, "total": total, "ready": ready}
