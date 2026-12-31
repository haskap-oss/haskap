# harness/host/deliverables.py
# Purpose: A run's deliverables: what its entries ended with, from the run's own records, the
#   same for every entry. Each deliverable is one declared output of one step (a set when it is
#   many files of one output: 24 sprites are one deliverable of 24 items), with its kind, the
#   entry that made it, its version (the step's round: each time it ran), whether Haskap can
#   show it (a document, an image, a video, a sound, a build, a code change, a findings table,
#   a 3D model) or only offer it to download, and the verdict of Haskap's check of it. Grouped
#   by the entry that made it, in the workflow's order; earlier versions kept and listed behind
#   the latest, with what the step said it made in its own words; while a step still runs, the files it has written so far of an output (its live
#   signals' file events) are its deliverable in progress. A code change is shown as its diff
#   (``change_of``), read from what the run recorded: the patch of the change Haskap's checks
#   took (its candidate's change.patch), else the run's working copy against its base; never
#   the person's repository.
# Used by: harness.ui.host_runs (GET /api/entry-runs/<id>/deliverables and .../change),
#   tests/host/test_deliverables.py.

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

# How Haskap shows each output kind on the run page; a kind not named is only downloaded.
VIEW = {
    **dict.fromkeys(("report", "document", "plan", "analysis", "assessment", "milestones",
                     "revision", "preregistration", "pdf", "paper", "deck", "task"), "document"),
    **dict.fromkeys(("image", "figure", "diagram", "browser-screenshots"), "image"),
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


# A line that says no more than that the step finished.
_ONLY_DONE = re.compile(r"^(done|completed|ok)?\.?$|\bfinished its (task|turn)\b", re.IGNORECASE)


# Returns: The name of kind ``kid`` in the person's language (the catalog's words), or the id.
def _kind_name(kid: str) -> str:
    from harness.entries import kinds
    from harness.ui.words import catalog_text

    k = kinds.get(kid)
    return catalog_text(k.name) if k else kid


# Returns: The run's records (harness.record.jsonl.read_steps); ``signals``: its files and log lines instead.
def _records(run_dir: Path, signals: bool = False) -> list[dict]:
    from harness.record.jsonl import read_jsonl, read_steps

    path = Path(run_dir) / "audit.jsonl"
    try:
        return [r for r in read_jsonl(path) if r.get("event") == "adapter_signal"] if signals else read_steps(path)
    except (OSError, ValueError):
        return []


# Returns: The ids of the workflow's steps that make things (entry, agent, extracted), in the
#   workflow's order: from its start along its edges, then any left.
def order(wf: dict) -> list[str]:
    nodes = [n for n in wf.get("nodes") or [] if isinstance(n, dict)]
    # (A step without an id, as a damaged file may have, makes nothing that can be named.)
    nodes = [n for n in nodes if isinstance(n.get("id"), str)]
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


# Returns: What a step that ended with record ``f`` (adapter_finished) said it made: its agent's
#   closing message, else its tool's own line ("DuckDB ran the query: 12
#   rows."); "" for one that says only that it finished, or did not.
def _said(f: dict) -> str:
    detail = str(f.get("detail") or "").strip()
    if f.get("status") != "completed":
        return ""
    if f.get("said"):
        return str(f["said"]).strip()
    line = detail.splitlines()[0].strip() if detail else ""
    return "" if _ONLY_DONE.search(line) else line[:400]


def _item(o: dict, run_dir: Path) -> dict:
    p = Path(run_dir) / str(o.get("path") or "")
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    return {"name": Path(str(o.get("path") or "")).name, "path": str(o.get("path") or ""),
            "sha256": str(o.get("sha256") or ""), "size": size}


# Returns: What step ``node`` that two agents try at the same time (harness.host.race) made, by records ``recs``:
#   (the node of the agent whose work went on, the ids its records are under, {"finished" (each time the work
#   of one went on, how that attempt ended), "running"}). Until one is picked, both are at work.
def _raced(node: dict, recs: list[dict]) -> tuple[dict, set[str], dict]:
    from harness.host import workflow as hw

    ids = {hw.attempt_id(str(node["id"]), t): t for t in hw.TRIES}
    last, finished, won, going = {}, [], "", False
    for r in recs:
        if r.get("event") == "adapter_started" and r.get("state") in ids:
            going = True
        elif r.get("event") == "adapter_finished" and r.get("state") in ids:
            last[ids[r["state"]]] = r
        elif r.get("event") == "host_race" and r.get("node") == node["id"]:
            going, won = False, str(r.get("winner") or "")
            if (r := last.get(won or hw.TRIES[0])) is not None:
                finished.append(r)
    if going or not won:
        return node, set(ids), {"finished": finished, "running": going}
    k = hw.TRIES.index(won)
    return hw.doers(node)[k], {hw.attempt_id(str(node["id"]), won)}, {"finished": finished, "running": False}


# Returns: GET /api/entry-runs/<id>/deliverables of run folder ``run_dir``: {"groups": [{"node",
#   "entry", "entry_name", "state", "said" (_said), "site" (the web page it built: harness.host.sites.of, or None), "check", "check_words", "deliverables": [{"id", "name"
#   (the output's), "kind", "kind_name", "entry", "node", "version", "versions" (how many),
#   "set", "items" ([{"name", "path", "sha256", "size"}]), "progress" ({"made", "expected"}),
#   "view", "view_words", "renderable", "check", "check_words", "check_detail", "earlier"
#   ([{"version", "items", "check"}]), "in_progress"}]}], "total", "ready"}.
def of_run(run_dir: Path, expected: dict | None = None) -> dict:
    from harness.custom_entries import registry as custom_registry
    from harness.entries import leftovers, registry
    from harness.host import run_files, sites

    run_dir = Path(run_dir)
    wf = run_files.read_json(run_dir / run_files.HOST_DIR / run_files.WORKFLOW) or {}
    recs, signals = _records(run_dir), None
    steps = [r for r in recs if r.get("event") == "host_step"]
    checks = [r for r in recs if r.get("event") == "host_result_check"]
    expected = expected or run_files.read_json(run_dir / run_files.HOST_DIR / "expected.json") or {}
    by_node = {n["id"]: n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    groups = []
    total = ready = 0
    for nid in order(wf):
        node, mine, ended = by_node.get(nid) or {}, {nid}, None
        if node.get("race") is not None:
            node, mine, ended = _raced(node, recs)
        eid = str(node.get("entry") or node.get("agent") or "")
        try:
            e = registry.get(eid) if eid else None
        except ValueError:
            e = None
        m = e.manifest if e is not None else None
        # (A custom entry's name always says that it is one, and who made it.)
        called = "" if m is None else custom_registry.named(e) if getattr(e, "custom", False) else m.name
        started = [r for r in recs if r.get("event") == "adapter_started" and r.get("state") in mine]
        finished = [r for r in recs if r.get("event") == "adapter_finished"
                    and r.get("state") == nid] if ended is None else ended["finished"]
        running = len(started) > len(finished) if ended is None else ended["running"]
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
            signals = _records(run_dir, signals=True) if signals is None else signals
            for r in signals:
                if r.get("state") in mine \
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
                "entry_name": called or leftovers.name_of(eid), "node": nid,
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
        groups.append({"node": nid, "entry": eid, "entry_name": called or leftovers.name_of(eid),
                       "state": state, "said": _said(finished[-1]) if finished and not running else "",
                       "site": sites.of(run_dir, nid), "check": verdict, "check_words": CHECK_WORDS.get(
                           verdict, verdict), "deliverables": dels})
    return {"groups": groups, "total": total, "ready": ready}


# ------------------------------------------------------------------ a code change's diff

# The most of a patch that is read, the most files and the most lines of one file it shows.
MAX_PATCH_BYTES = 4_000_000
MAX_FILES = 300
MAX_FILE_LINES = 6000
# The most of a new file not yet in the working copy's history that is shown.
MAX_NEW_FILE_BYTES = 400_000
SOURCE_WORDS = {"candidate": "The change as Haskap checked it, against the run's base.",
                "working_copy": "The run's working copy against its base (not checked yet)."}


# Returns: ``patch`` (a git unified diff) by file: [{"path", "old_path", "status" ("added" |
#   "removed" | "changed"), "binary", "added", "removed", "hunks": [{"header", "lines": [[kind
#   ("add" | "del" | "ctx" | "note"), old line number or None, new line number or None,
#   text]]}], "cut" (lines past MAX_FILE_LINES left out)}], at most MAX_FILES of them.
def parse_patch(patch: str) -> list[dict]:
    files: list[dict] = []
    f: dict | None = None
    hunk: dict | None = None
    old = new = 0
    shown = 0

    def path_of(text: str, prefix: str) -> str:
        text = text.strip()
        if text.startswith('"') and text.endswith('"'):
            text = text[1:-1]
        return text.removeprefix(prefix)

    for line in patch.splitlines():
        if line.startswith("diff --git "):
            if len(files) >= MAX_FILES:
                f = None
                break
            rest = line[len("diff --git "):]
            a, _sep, b = rest.partition(" b/")
            f = {"path": b if _sep else rest, "old_path": path_of(a, "a/"), "status": "changed",
                 "binary": False, "added": 0, "removed": 0, "hunks": [], "cut": 0}
            files.append(f)
            hunk, shown = None, 0
            continue
        if f is None:
            continue
        if hunk is None or line[:1] not in (" ", "+", "-", "\\"):
            if line.startswith("new file mode"):
                f["status"] = "added"
                continue
            if line.startswith("deleted file mode"):
                f["status"] = "removed"
                continue
            if line.startswith(("Binary files ", "GIT binary patch")):
                f["binary"] = True
                continue
            if line.startswith("--- "):
                if line[4:].strip() != "/dev/null":
                    f["old_path"] = path_of(line[4:], "a/")
                continue
            if line.startswith("+++ "):
                if line[4:].strip() != "/dev/null":
                    f["path"] = path_of(line[4:], "b/")
                continue
            if line.startswith("@@"):
                head = line.split("@@")
                nums = head[1].split() if len(head) > 1 else []
                try:
                    old = int(nums[0].lstrip("-").split(",")[0])
                    new = int(nums[1].lstrip("+").split(",")[0])
                except (IndexError, ValueError):
                    old = new = 0
                hunk = {"header": line[:300], "lines": []}
                f["hunks"].append(hunk)
                continue
            continue
        kind = {" ": "ctx", "+": "add", "-": "del"}.get(line[:1], "note")
        if kind == "add":
            f["added"] += 1
        elif kind == "del":
            f["removed"] += 1
        if shown >= MAX_FILE_LINES:
            f["cut"] += 1
            if kind == "add":
                new += 1
            elif kind == "del":
                old += 1
            elif kind == "ctx":
                old, new = old + 1, new + 1
            continue
        shown += 1
        if kind == "add":
            hunk["lines"].append(["add", None, new, line[1:]])
            new += 1
        elif kind == "del":
            hunk["lines"].append(["del", old, None, line[1:]])
            old += 1
        elif kind == "ctx":
            hunk["lines"].append(["ctx", old, new, line[1:]])
            old, new = old + 1, new + 1
        else:
            hunk["lines"].append(["note", None, None, line[1:].strip()])
    return files


# Returns: The text of ``path`` (at most ``limit`` bytes; whether it was cut), or None when it
#   is not a plain file inside ``root``.
def _read_inside(root: Path, path: Path, limit: int) -> tuple[str, bool] | None:
    try:
        real = path.resolve()
        if path.is_symlink() or not real.is_file() or Path(root).resolve() not in real.parents:
            return None
        with open(real, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return None
    return data[:limit].decode("utf-8", errors="replace"), len(data) > limit


# Returns: The run's working copy ``ws`` against commit ``base`` as a git patch: what git says
#   changed in its tracked files, then each new file not in its history, as git shows one.
#   git runs confined there (host_git.run_confined, nothing writable): the copy is the
#   agents'. Errors: ValueError when git cannot read it.
def _working_patch(ws: Path, base: str) -> str:
    from harness.runtime import host_git

    proc = host_git.run_confined(ws, "--no-optional-locks", "diff", *host_git.DIFF_FLAGS,
                                 "--end-of-options", base, "--", timeout=60)
    if proc.returncode != 0:
        raise ValueError("git could not read the run's working copy")
    parts = [proc.stdout[:MAX_PATCH_BYTES]]
    listed = host_git.run_confined(ws, "--no-optional-locks", "ls-files", "--others",
                                   "--exclude-standard", "-z", timeout=60)
    if listed.returncode != 0:
        raise ValueError("git could not list the run's working copy")
    size = len(parts[0])
    for rel in [x for x in listed.stdout.split("\0") if x][:MAX_FILES]:
        got = _read_inside(ws, ws / rel, MAX_NEW_FILE_BYTES)
        if got is None:
            continue
        text, cut = got
        if "\0" in text:
            body = f"diff --git a/{rel} b/{rel}\nnew file mode 100644\nBinary files /dev/null and b/{rel} differ\n"
        else:
            lines = text.splitlines()
            body = (f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n"
                    f"+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n"
                    + "".join("+" + x + "\n" for x in lines)
                    + ("\\ Shown in part: the file is longer\n" if cut else ""))
        size += len(body)
        if size > MAX_PATCH_BYTES:
            break
        parts.append(body)
    return "".join(parts)


# Returns: GET /api/entry-runs/<id>/change of run folder ``run_dir``: its code change as a diff,
#   read from what the run recorded: {"source" ("candidate": the patch of the change Haskap's
#   checks took, host/candidates/<id>/change.patch; "working_copy": host/workspace against the
#   run's base; "" for none), "source_words", "files" (parse_patch), "added", "removed",
#   "truncated" (the patch was longer than MAX_PATCH_BYTES), "why" (when there is none)}.
#   ``now``: the working copy as it is, never the change as the checks last took it (steps may
#   have run since).
def change_of(run_dir: Path, *, now: bool = False) -> dict:
    from harness.host import run_files

    run_dir = Path(run_dir)
    host = run_dir / run_files.HOST_DIR
    patch, source, truncated = "", "", False
    cand = None if now else run_files.read_json(host / "candidate.json")
    folder = Path(str(cand.get("folder") or "")) if isinstance(cand, dict) else None
    if folder is not None and str(folder):
        got = _read_inside(run_dir, folder / "change.patch", MAX_PATCH_BYTES)
        if got is not None:
            (patch, truncated), source = got, "candidate"
    why = ""
    if not source:
        settings = run_files.read_json(host / "run.json") or {}
        ws, base = host / "workspace", str(settings.get("base") or "")
        if ws.is_dir() and not ws.is_symlink() and base:
            try:
                patch, source = _working_patch(ws, base), "working_copy"
                truncated = len(patch) >= MAX_PATCH_BYTES
            except Exception:  # noqa: BLE001 - confinement refused, git missing, a timeout
                why = "The run's working copy could not be read."
        else:
            why = "The run kept no copy of the project to show its change from."
    return _change(patch, source, truncated, why)


# Returns: The change kept as patch file ``path`` in run folder ``run_dir``, as change_of gives one; None when
#   there is none (harness.ui.race_view: an attempt whose work did not go on).
def patch_change(run_dir: Path, path: Path) -> dict | None:
    got = _read_inside(run_dir, path, MAX_PATCH_BYTES)
    return None if got is None else _change(got[0], "attempt", got[1], "")


# Returns: change_of's answer for ``patch``.
def _change(patch: str, source: str, truncated: bool, why: str) -> dict:
    files = parse_patch(patch) if source else []
    return {"source": source, "source_words": SOURCE_WORDS.get(source, ""), "files": files,
            "added": sum(f["added"] for f in files), "removed": sum(f["removed"] for f in files),
            "truncated": truncated, "why": why if not source else
            ("" if files else "It changed no file.")}
