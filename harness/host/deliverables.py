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
import os
import re
import stat
from pathlib import Path

from harness.platform import native

# (Patches and a running step's files, read in Rust: harness/platform/shared/native/src/host/deliverables.rs.)
_native = native.part("deliverables")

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


# Returns: The run's records (harness.record.jsonl.run_steps: nobody changes them), [] when they
#   cannot be read.
def _records(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import run_steps

    return run_steps(run_dir)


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


# Returns: Whether more of the steps ``ids`` started than ended after that, by the run's records ``recs``. (One that was
#   made ready and never started may have an ending too: harness.entries.run._told_all_the_same.)
def _going(recs: list[dict], ids: set[str]) -> bool:
    going = 0
    for r in recs:
        if r.get("state") in ids and r.get("event") in ("adapter_started", "adapter_finished"):
            going = going + 1 if r["event"] == "adapter_started" else max(going - 1, 0)
    return going > 0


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
    recs = _records(run_dir)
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
        running = _going(recs, mine) if ended is None else ended["running"]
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
            seen = _native.written(run_dir / "audit.jsonl", list(mine), str(started[-1].get("ts") or ""))
            for port in ports:
                pat = port.glob or port.name
                got = [(p, size) for p, size in seen if fnmatch.fnmatch(p.split("/", 1)[1], pat)]
                if got:
                    live[port.name] = [{"name": Path(p).name, "path": p, "sha256": "",
                                        "size": int(size or 0)} for p, size in got]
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
# What a checked change left out, in its candidate's folder (harness.host.checks): {"left": [[path, why]], "copied"}.
LEFT_OUT = "left_out.json"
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
    return _native.parse_patch(patch, MAX_FILES, MAX_FILE_LINES)


# Returns: Patch ``text`` with each character nobody sees, or that ends a line for some programs though not for git, written
#   out ("<U+000D>"), as the change's page shows one: for a model, whose tools may read it as a line of its own.
def visible(text: str) -> str:
    return _native.visible(text)


# Returns: The bytes of ``path`` (at most ``limit``; whether it was cut), or None when it
#   is not a plain file inside ``root``. Read by a walk from ``root`` that follows no link
#   (harness.runtime.anchored): agents work in there, and one could put a link to a file of
#   the person's in the place of its own between a check of the path and its reading.
def _bytes_inside(root: Path, path: Path, limit: int) -> tuple[bytes, bool] | None:
    from harness.runtime import anchored

    try:
        if path.is_symlink():
            return None
        top = Path(root).resolve()
        data = anchored.read_bytes(top, path.resolve().relative_to(top).as_posix(), limit + 1)
    except (OSError, ValueError):
        return None
    if data is None:
        return None
    return data[:limit], len(data) > limit


# Returns: _bytes_inside() as text.
def _read_inside(root: Path, path: Path, limit: int) -> tuple[str, bool] | None:
    got = _bytes_inside(root, path, limit)
    return None if got is None else (got[0].decode("utf-8", errors="replace"), got[1])


# Returns: What reads the contents the last look at working copy ``ws`` names (harness.host.own_view): those of before from
#   the look's own repository, those of now, which that does not hold, from the copy itself (none of one longer than is shown).
def _contents_of(ws: Path):
    from harness.host import own_view
    from harness.runtime import changed

    class Contents(changed.Contents):
        def each(self, wanted):
            before = super().each([w for w in wanted if not w[2]])
            for _id, path, now in wanted:
                if now:
                    data, cut = _bytes_inside(ws, ws / path, changed.MOST_SHOWN) or (b"", False)
                    yield len(data) + cut, [data]
                else:
                    yield next(before)

    repo, objects = own_view.repository(ws.parent)
    return Contents(repo, confined=True, readable=objects)


# Returns: (the run's working copy ``ws`` against its base as a git patch: what changed in the files the base has, then each
#   new file, as git shows one; the look it is of), as harness.host.own_view sees them: the copy is the agents', and so
#   is its .git. ``settings``: the run's (run.json).
# Errors: GitError when git cannot read it.
def _working_patch(ws: Path, settings: dict):
    from harness.host import own_view, run_key_files
    from harness.runtime import changed

    look = own_view.look(ws.parent, ws, str(settings["base"]), repo=str(settings.get("repo") or ""),
                         hidden=(run_key_files.ENV,) if settings.get("run_keys") else ())
    parts = [changed.read(look.patch, _contents_of(ws), keys=False).patch[:MAX_PATCH_BYTES]]
    size = len(parts[0])
    for k, rel in enumerate(look.new):
        body = _new_file(ws, rel)
        size += len(body or "")
        if k >= MAX_FILES or size > MAX_PATCH_BYTES:
            break
        parts.append(body or "")
    return "".join(parts), look


# Returns: ``path`` with git's ``side`` ("a/", "b/") before it, as git names it in a patch: in quotes where it holds what
#   would end the name there. (Letters that are no ASCII stay to be read.)
def _named(side: str, path: str) -> str:
    said = {"\a": "\\a", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\v": "\\v", "\f": "\\f", "\r": "\\r", '"': '\\"', "\\": "\\\\"}
    told = "".join(said.get(c) or (f"\\{ord(c):03o}" if c < " " or c == "\x7f" else c) for c in path)
    return f"{side}{path}" if told == path else f'"{side}{told}"'


# Returns: New file ``rel`` of ``ws`` as git shows one (a link as what it names); None for one that cannot be read.
def _new_file(ws: Path, rel: str) -> str | None:
    name = _named("b/", rel)
    head = f"diff --git {_named('a/', rel)} {name}\nnew file mode "
    # (A name with a space ends with a tab there, as git has it.)
    tail = f"--- /dev/null\n+++ {name}" + ("\t" if " " in rel else "") + "\n@@ -0,0 +1"
    try:
        mode = os.lstat(ws / rel).st_mode
        if stat.S_ISLNK(mode):
            return f"{head}120000\n{tail}{_added(os.readlink(ws / rel))}"
    except OSError:
        return None
    head += "100755\n" if mode & stat.S_IXUSR else "100644\n"
    got = _bytes_inside(ws, ws / rel, MAX_NEW_FILE_BYTES)
    if got is None:
        return None
    data, cut = got
    # (One with a NUL in it is shown all the same where most of it is text, or it is a program.)
    read = native.part("changed").as_text(rel, data) if b"\0" in data else (data, False)
    if read is None:
        return f"{head}Binary files /dev/null and {name} differ\n"
    text = read[0].decode("utf-8", errors="replace")
    if not text:
        return head
    return f"{head}{tail}{_added(text)}" + ("\\ Shown in part: the file is longer\n" if cut else "")


# Returns: ``text`` as git shows what was added: how many lines, then each one. (A line ends at a line feed alone.)
def _added(text: str) -> str:
    lines = text.split("\n")
    whole = not lines[-1] and len(lines) > 1
    lines = lines[:-1] if whole else lines
    return ("" if len(lines) == 1 else f",{len(lines)}") + " @@\n" + "".join(f"+{x}\n" for x in lines) + (
        "" if whole else "\\ No newline at end of file\n")


# Returns: GET /api/entry-runs/<id>/change of run folder ``run_dir``: its code change as a diff,
#   read from what the run recorded: {"source" ("candidate": the patch of the change Haskap's
#   checks took, host/candidates/<id>/change.patch; "working_copy": host/workspace against the
#   run's base; "" for none), "source_words", "files" (parse_patch), "added", "removed",
#   "truncated" (the patch was longer than MAX_PATCH_BYTES), "why" (when there is none), "left_out" [{"path", "why"}]:
#   what changed in the copy and is not in it (harness.host.own_view's reasons), at most MAX_FILES, "left_more" how many
#   others there are, "copied_base" (the base was read from the agents' copy: harness.host.own_view)}.
#   ``now``: the working copy as it is, never the change as the checks last took it (steps may
#   have run since).
def change_of(run_dir: Path, *, now: bool = False) -> dict:
    from harness.host import run_files

    run_dir = Path(run_dir)
    host = run_dir / run_files.HOST_DIR
    patch, source, truncated, left, changed, copied = "", "", False, [], (), False
    cand = None if now else run_files.read_json(host / "candidate.json")
    folder = Path(str(cand.get("folder") or "")) if isinstance(cand, dict) else None
    if folder is not None and str(folder):
        got = _read_inside(run_dir, folder / "change.patch", MAX_PATCH_BYTES)
        if got is not None:
            (patch, truncated), source = got, "candidate"
            said = run_files.read_json(folder / LEFT_OUT) if _read_inside(run_dir, folder / LEFT_OUT, 1) else None
            if isinstance(said, dict):
                left, copied = [tuple(x) for x in said.get("left") or ()], bool(said.get("copied"))
    why = ""
    if not source:
        settings = run_files.read_json(host / "run.json") or {}
        ws, base = host / "workspace", str(settings.get("base") or "")
        if ws.is_dir() and not ws.is_symlink() and base:
            try:
                (patch, look), source = _working_patch(ws, settings), "working_copy"
                left, changed, copied = look.left, look.changed, look.copied
                truncated = len(patch) >= MAX_PATCH_BYTES
            except Exception:  # noqa: BLE001 - confinement refused, git missing, a timeout
                why = "The run's working copy could not be read."
        else:
            why = "The run kept no copy of the project to show its change from."
    return _change(patch, source, truncated, why, left, changed, copied=copied)


# Returns: The change kept as patch file ``path`` in run folder ``run_dir``, as change_of gives one; None when
#   there is none (harness.ui.race_view: an attempt whose work did not go on).
def patch_change(run_dir: Path, path: Path) -> dict | None:
    got = _read_inside(run_dir, path, MAX_PATCH_BYTES)
    return None if got is None else _change(got[0], "attempt", got[1], "")


# Returns: change_of's answer for ``patch``. ``left``: [(path, why)] of what is not in it; ``changed``: every path that
#   should be (each that is in neither, one that cannot be read or is past what is shown, is named with those).
def _change(patch: str, source: str, truncated: bool, why: str, left=(), changed=(), *, copied: bool = False) -> dict:
    from harness.host import own_view

    files = parse_patch(patch) if source else []
    told = {f["path"] for f in files} | {p for p, _why in left}
    left = [*left, *((p, own_view.UNREAD) for p in changed if p not in told)]
    # (More files than are shown is a change longer than it: a line of a file never begins so.)
    truncated = truncated or f"\n{patch}".count("\ndiff --git ") > MAX_FILES
    return {"source": source, "source_words": SOURCE_WORDS.get(source, ""), "files": files,
            "added": sum(f["added"] for f in files), "removed": sum(f["removed"] for f in files),
            "truncated": truncated, "why": why if not source else
            ("" if files or left else "It changed no file."),
            "left_out": [{"path": p, "why": w} for p, w in left[:MAX_FILES]], "left_more": len(left[MAX_FILES:]),
            "copied_base": copied}
