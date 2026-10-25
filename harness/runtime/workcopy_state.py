# harness/runtime/workcopy_state.py
# Purpose: Keeps a run's working state (candidate commits, set-aside files) beside its record, and finds or restores its copy for a resume.
# Used by: harness.cli, harness.agents.sdk_stages, harness.ui.server, harness.runtime.repo_copy,
#   harness.record.resume_preview, and 4 other modules.
# A run's working state, kept where it survives its working copy. Builders commit each
# candidate to a branch in the copy (harness.runtime.repo_copy) and backups kept out of a
# candidate are copied aside; that is what a paused run continues from. The copy is a folder
# a person can move or delete, and copy_root can change between pause and resume, so:
# save_candidate keeps each candidate's commits as a git bundle and its set-aside files as a
# tar in <run>/working-state/, with sha256 digests and the commit and tree they restore to,
# plus the copy's identity (a random id in its .git); status finds the copy and verifies its
# branches hold the recorded commits and trees, and a resume whose copy is not found is
# refused before anything runs; locate (a folder a person names, verified to be the same
# copy) and restore (the verified snapshot into a new folder) are the two explicit ways
# back. The working-state files are appended to, never rewritten; relocations.jsonl says
# where the copy is now and how that was established.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tarfile
import time
import uuid
from pathlib import Path, PurePosixPath

from harness.review import tree_binding
from harness.runtime import host_git

DIR = "working-state"
INDEX = "index.jsonl"
RELOCATIONS = "relocations.jsonl"
# In the copy's git directory: which working copy this is.
COPY_ID = "haskap-copy-id"
# Set by the supervisor of a sandboxed resume: the copy it verified, which
# the sandbox binds writable.
RESUME_COPY_ENV = "HASKAP_RESUME_COPY"


# Raised when the working state cannot be verified, located or restored.
class StateError(RuntimeError):
    pass


# ---------------------------------------------------------------- recording

# Returns a file's sha256 hex digest, read in 1 MiB blocks. Errors: OSError.
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Appends rec, with "ts" added first, as one JSON line to <run_dir>/working-state/<name>,
# flushed and fsynced; creates the directory.
# Returns: The row written.
# Errors: OSError.
def _append(run_dir: Path, name: str, rec: dict) -> dict:
    d = Path(run_dir) / DIR
    d.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.time(), **rec}
    with open(d / name, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return rec


# Returns the JSON objects of <run_dir>/working-state/<name>; [] when the file cannot be
# read; lines that do not parse or are not objects are skipped.
def _read(run_dir: Path, name: str) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for line in (Path(run_dir) / DIR / name).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                rec = json.loads(line)
                if isinstance(rec, dict):
                    out.append(rec)
    return out


# Returns the working copy's identity from .git/haskap-copy-id, read through anchored (no
# link followed); "" when absent, unreadable, or not 32 lowercase hex characters. An identity
# file under any other name is not read.
def copy_id(path: Path) -> str:
    from harness.runtime import anchored

    raw = b""
    with contextlib.suppress(OSError):
        raw = anchored.read_bytes(Path(path), f".git/{COPY_ID}") or b""
    text = raw.decode("ascii", errors="replace").strip()
    return text if len(text) == 32 and all(c in "0123456789abcdef" for c in text) else ""


# Returns the copy's identity, writing a new random one (uuid4 hex) into .git first when it
# has none; "" when that write fails (OSError suppressed).
def ensure_copy_id(path: Path) -> str:
    from harness.runtime import anchored

    have = copy_id(path)
    if have:
        return have
    new = uuid.uuid4().hex
    with contextlib.suppress(OSError):
        anchored.write_bytes(Path(path), f".git/{COPY_ID}", (new + "\n").encode())
        return new
    return ""


# Appends to the run's working-state index which copy it works in: path, origin, base sha,
# empty_base (with base_identity, the empty base commit's author, when it has one), copy id
# (given one if it has none) and root-relative references for both paths.
# Returns: The row written, or None when writing fails (OSError).
def record_copy(run_dir: Path, *, path: Path, origin: Path, base_sha: str,
                empty_base: bool, base_identity: dict | None = None) -> dict | None:
    from harness.paths import ref

    try:
        return _append(run_dir, INDEX, {
            "kind": "copy", "path": str(path), "origin": str(origin), "base": base_sha,
            "empty_base": bool(empty_base), "copy_id": ensure_copy_id(path),
            # The author of an empty base commit, so a resume makes the same commit again.
            **({"base_identity": {"name": str(base_identity["name"]),
                                  "email": str(base_identity["email"])}}
               if empty_base and base_identity else {}),
            # Root-relative too: found again if the data root moves.
            "ref": ref(path, "copies"), "origin_ref": ref(origin, "projects")})
    except OSError:
        return None


# Keeps one candidate's work in the run's directory and appends its index row.
# Inputs: frozen is the frozen candidate (git_ops.freeze; harness-written) holding
#   refs/frozen/candidate; aside are (path, reason) pairs set aside into aside_dir, which
#   is only archived when it lies inside copy_path.
# Returns: The row written (branch, commit, base, tree, and when made: bundle and
#   set-aside tar names with sha256 digests and the aside folder relative to the copy).
#   On any Exception, a row with "kept": False and the error; None if that write fails too.
#   Never raises an Exception, so keeping state cannot fail the run.
# Side effects: Writes <name>.bundle (only when sha differs from run_base: the commits since
#   run_base, or the whole branch when run_base is not in its history) and
#   <name>.set-aside.tar (regular files only, no links) under working-state/.
def save_candidate(run_dir: Path, *, frozen: Path, sha: str, run_base: str, branch: str,
                   copy_path: Path, candidate_id: str, builder_id: str, round_no: int,
                   snapshot: str, aside_dir: Path | None, aside: tuple = (),
                   parent: str = "") -> dict | None:
    d = Path(run_dir) / DIR
    name = f"{candidate_id}-r{round_no}"
    rec: dict = {"kind": "candidate", "branch": branch, "commit": sha, "base": run_base,
                 "candidate_id": candidate_id, "builder_id": builder_id, "round": round_no,
                 "snapshot": snapshot, **({"parent": parent} if parent else {})}
    try:
        d.mkdir(parents=True, exist_ok=True)
        rec["tree"] = tree_binding.tree_of(frozen, sha)
        if not rec["tree"]:
            raise StateError(f"the tree of {sha[:12]} could not be read")
        if sha != run_base:
            bundle = d / f"{name}.bundle"
            tmp = d / f".{name}.bundle.tmp"
            proc = host_git.run(frozen, "bundle", "create", str(tmp), "refs/frozen/candidate",
                                f"^{run_base}")
            if proc.returncode != 0:
                # The base is not in its history (a builder rewrote it): the
                # whole branch, which needs nothing to restore into.
                proc = host_git.run(frozen, "bundle", "create", str(tmp), "refs/frozen/candidate")
            if proc.returncode != 0:
                raise StateError((proc.stderr or proc.stdout).strip()[:300])
            os.replace(tmp, bundle)
            rec.update(bundle=bundle.name, bundle_sha256=_sha256(bundle))
        files = [p for p, _why in aside]
        if aside_dir is not None and files \
                and Path(aside_dir).resolve().is_relative_to(Path(copy_path).resolve()):
            tar = d / f"{name}.set-aside.tar"
            with tarfile.open(tar, "w") as t:
                for rel in files:
                    src = Path(aside_dir) / rel
                    if src.is_file() and not src.is_symlink():
                        t.add(src, arcname=rel, recursive=False)
            rec.update(set_aside=tar.name, set_aside_sha256=_sha256(tar),
                       set_aside_dir=str(Path(aside_dir).resolve().relative_to(
                           Path(copy_path).resolve())))
        return _append(run_dir, INDEX, rec)
    except Exception as exc:  # noqa: BLE001 - recorded as not kept, never fatal
        with contextlib.suppress(OSError):
            return _append(run_dir, INDEX, {**rec, "kept": False, "error": str(exc)[:300]})
        return None


# ---------------------------------------------------------------- reading

# Returns the run's audit.jsonl rows; [] when it cannot be read or parsed.
def _audit(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except (OSError, ValueError):
        return []


# Returns what the run recorded of its working copy: {"copy": ..., "candidates": [...],
# "relocation": last relocation row or None}, paths mapped to where they are now (_now).
# Inputs: lineage=True adds the candidates the runs it resumes committed in the same copy
#   (_lineage_candidates), unless this run recorded the same branch.
# A run recorded without a working-state index names its copy and branches only in its audit
# log, with no commit or tree.
def recorded(run_dir: Path, *, lineage: bool = False) -> dict:
    got = _recorded(run_dir)
    if lineage:
        have = {c["branch"] for c in got["candidates"]}
        got["candidates"] += [c for c in _lineage_candidates(Path(run_dir), got["copy"])
                              if c["branch"] not in have]
    return got


# Returns the candidates the runs run_dir continues (nearest first) committed in the same
# copy, each with from_run_dir (the folder its snapshot is kept in). Same copy means the same
# copy id, or the same recorded path when this run recorded no id. A resumed run that takes
# up an earlier run's candidate builds nothing itself, yet continues from that commit.
def _lineage_candidates(run_dir: Path, copy: dict) -> list[dict]:
    from harness.record import lineage

    out: list[dict] = []
    for d in lineage.before(Path(run_dir)):
        was = _recorded(d)
        same = (was["copy"].get("copy_id") == copy.get("copy_id") if copy.get("copy_id")
                else bool(copy.get("path")) and was["copy"].get("path") == copy.get("path"))
        if same:
            out += [{**c, "from_run_dir": str(d)} for c in was["candidates"]]
    return out


# recorded for this run alone: the last copy row of the index (else the last working_copy
# audit event), every candidate row by branch (last wins), completed by build audit events
# for branches the index lacks, and the last relocation, with paths mapped by _now.
def _recorded(run_dir: Path) -> dict:
    index = _read(run_dir, INDEX)
    copies = [r for r in index if r.get("kind") == "copy"]
    audit = _audit(run_dir)
    wc = [e for e in audit if e.get("event") == "working_copy"]
    copy = dict(copies[-1]) if copies else (
        {"path": wc[-1].get("path", ""), "origin": wc[-1].get("origin", ""),
         "base": wc[-1].get("base_sha", ""), "copy_id": "", "empty_base": False} if wc else {})
    by_branch: dict[str, dict] = {}
    for r in index:
        if r.get("kind") == "candidate" and r.get("branch"):
            by_branch[r["branch"]] = r
    for e in audit:
        # Every candidate the run committed is state a resume continues from;
        # one whose index row could not be written (save_candidate gives None
        # when even its failure row fails) is named by its branch only.
        if e.get("event") == "build" and e.get("branch") and e["branch"] not in by_branch:
            by_branch[e["branch"]] = {"kind": "candidate", "branch": e["branch"],
                                      "base": e.get("base_ref", ""), "round": e.get("round"),
                                      "builder_id": e.get("builder_id", ""), "commit": ""}
    relocs = _read(run_dir, RELOCATIONS)
    return {"copy": _now(copy, "path", "origin"), "candidates": list(by_branch.values()),
            "relocation": _now(relocs[-1], "path") if relocs else None}


# Returns a copy of rec with each named path where it is now (harness.paths.current_path, else
# its root-relative reference); the recorded value under recorded_<name> when it differs. A
# path in another Haskap installation's data (own_data.refusal) is not used: it is replaced by
# its reference in this installation when that exists, else by "" with <name>_refusal saying
# why. rec itself is not changed.
def _now(rec: dict, *names: str) -> dict:
    from harness.paths import current_path, from_ref
    from harness.runtime import own_data

    out = dict(rec)
    for name in names:
        was = str(rec.get(name) or "")
        if not was:
            continue
        foreign = own_data.refusal(was, "the recorded folder")
        now = Path(was) if foreign else current_path(was)
        if foreign or not now.exists():
            moved = from_ref(rec.get("ref" if name == "path" else f"{name}_ref"))
            if moved is not None and moved.exists():
                now, foreign = moved, ""
        if foreign:
            out[name], out[f"recorded_{name}"], out[f"{name}_refusal"] = "", was, foreign
        elif str(now) != was:
            out[name], out[f"recorded_{name}"] = str(now), was
    return out


# Returns a branch's tip read from the copy's files (loose ref, then packed-refs) through
# anchored, without running git; "" when neither has it. Not verified: the copy's files are
# agent-writable.
def _ref_quick(path: Path, branch: str) -> str:
    from harness.runtime import anchored

    with contextlib.suppress(OSError):
        raw = anchored.read_bytes(path, f".git/refs/heads/{branch}")
        if raw:
            return raw.decode("ascii", errors="replace").strip()
    with contextlib.suppress(OSError):
        packed = (anchored.read_bytes(path, ".git/packed-refs") or b"").decode(
            "utf-8", errors="replace")
        for line in packed.splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == f"refs/heads/{branch}":
                return parts[0].strip()
    return ""


# Returns branch -> (commit, tree) for the branches that could be read, from the copy's
# harness/* branches fetched into a temporary repository the harness owns (repo_copy.
# _branches_room). A branch the fetch did not bring, or a failed fetch, leaves it out, which
# verify reports as missing work.
def _tips_verified(path: Path, branches: list[str]) -> dict[str, tuple[str, str]]:
    from harness.runtime import repo_copy

    out: dict[str, tuple[str, str]] = {}
    with repo_copy._branches_room(path) as room:
        for b in branches:
            c = tree_binding.commit_of(room, f"refs/heads/{b}")
            t = tree_binding.tree_of(room, f"refs/heads/{b}")
            if c and t:
                out[b] = (c, t)
    return out


# Says whether candidate row c is work a copy must hold: False for one that built nothing (its
# kept commit is the run's base and nothing was set aside), whose branch a later run may delete
# as contained in its target (repo_copy.prepare); the base is all a resume of it needs, and
# repo_copy.prepare checks that. A row with no commit (named by its build record only) is work.
def holds_work(c: dict) -> bool:
    empty = (bool(c.get("commit")) and c.get("commit") == c.get("base")
             and not c.get("set_aside") and c.get("kept", True) is not False)
    return not empty


# Says whether path is the run's working copy holding its recorded state.
# Inputs: rec is recorded()'s result; expect_id the copy id the run recorded ("" skips the
#   identity check); full=True reads the branches through _tips_verified and compares
#   commits and trees; full=False reads tip commits from the copy's files (_ref_quick) and
#   compares commits only, for a page that asks often.
# Returns: "" when it is; otherwise why not: not a directory or a link, no real .git
#   directory, another or no identity, a branch missing, a different commit, a different
#   tree. A candidate recorded without a commit is checked for presence only; one that built
#   nothing (holds_work) is not checked.
def verify(path: Path, rec: dict, *, expect_id: str = "", full: bool = True) -> str:
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        return f"{path} is not there"
    if not (path / ".git").is_dir() or (path / ".git").is_symlink():
        return f"{path} is not a working copy (it has no git directory of its own)"
    have = copy_id(path)
    if expect_id and have and have != expect_id:
        return f"{path} is another working copy (its identity is not the run's)"
    if expect_id and not have:
        return f"{path} has no working-copy identity; it is not the run's copy"
    wanted = [c for c in rec.get("candidates") or [] if c.get("branch") and holds_work(c)]
    if full and wanted:
        tips = _tips_verified(path, [c["branch"] for c in wanted])
    else:
        tips = {c["branch"]: (_ref_quick(path, c["branch"]), "") for c in wanted}
    for c in wanted:
        commit, tree = tips.get(c["branch"], ("", ""))
        if not commit:
            return f"{path} does not hold the run's work (branch {c['branch']} is missing)"
        if c.get("commit") and commit != c["commit"]:
            return (f"{path} holds different work on {c['branch']} "
                    f"({commit[:12]}, the run recorded {c['commit'][:12]})")
        if full and c.get("tree") and tree != c["tree"]:
            return f"{path}: the content of {c['branch']} is not what the run recorded"
    return ""


# Says whether every candidate's state has a snapshot whose digests verify.
# Returns: "" when it does; otherwise the reason: the origin is refused or was not recorded,
#   a candidate has no recorded tree, its bundle (needed when its commit differs from its
#   base) is missing or does not match its digest, or its set-aside tar does not.
# Side effects: Reads and hashes every snapshot file.
def restorable(run_dir: Path, rec: dict | None = None) -> str:
    rec = rec or recorded(run_dir, lineage=True)
    if rec.get("copy", {}).get("origin_refusal"):
        return rec["copy"]["origin_refusal"]
    if not rec.get("copy", {}).get("origin"):
        return "the run did not record the repository its copy was made from"
    for c in rec.get("candidates") or []:
        d = _kept_in(run_dir, c)
        if not c.get("tree"):
            return (f"no verified snapshot of {c.get('branch')} was kept (the run was recorded "
                    "before snapshots were kept, or keeping it failed)")
        if c.get("commit") != c.get("base"):
            if not c.get("bundle") or not (d / c["bundle"]).is_file():
                return f"the snapshot of {c['branch']} is missing"
            if _sha256(d / c["bundle"]) != c.get("bundle_sha256"):
                return f"the snapshot of {c['branch']} does not match its recorded digest"
        if c.get("set_aside"):
            tar = d / c["set_aside"]
            if not tar.is_file() or _sha256(tar) != c.get("set_aside_sha256"):
                return f"the set-aside files of {c['branch']} do not match their recorded digest"
    return ""


# Returns the working-state folder a candidate's snapshot is in: its from_run_dir's (a
# candidate taken up from an earlier run), else run_dir's.
def _kept_in(run_dir: Path, c: dict) -> Path:
    return Path(c.get("from_run_dir") or run_dir) / DIR


# Finds where a resume of run_dir continues, or why it cannot yet.
# Inputs: prefer is a copy a supervisor already verified; default_path where the
#   configuration puts the copy now; full as for verify.
# Returns: {"state": "not_needed"} when the run holds no work in a copy ("nothing_built" when its
#   only candidates built nothing, holds_work); {"state": "present",
#   "path", "recorded_path", "moved"} for the first place that verifies, trying prefer, the
#   last relocation, default_path, then the recorded path; else {"state": "missing",
#   "reason", "tried", "can_restore", "restore_reason", "candidates", "origin", ...}.
# Side effects: Reads git state of each place tried (temporary fetches when full); writes
#   nothing to the run.
def status(run_dir: Path, *, default_path: Path | None = None, prefer: Path | None = None,
           full: bool = True) -> dict:
    rec = recorded(run_dir, lineage=True)
    copy = rec["copy"]
    if not any(holds_work(c) for c in rec["candidates"]):
        return {"state": "not_needed", "path": "", "recorded_path": copy.get("path", ""),
                "nothing_built": bool(rec["candidates"])}
    places: list[tuple[Path, str]] = []
    reloc = rec["relocation"]
    if prefer:
        places.append((Path(prefer), (reloc or {}).get("copy_id") or copy.get("copy_id", "")))
    if reloc and reloc.get("path"):
        places.append((Path(reloc["path"]), reloc.get("copy_id") or copy.get("copy_id", "")))
    if default_path:
        places.append((Path(default_path), copy.get("copy_id", "")))
    if copy.get("path"):
        places.append((Path(copy["path"]), copy.get("copy_id", "")))
    # A place in another installation's data is not tried (harness.runtime.own_data).
    reasons = [r["path_refusal"] for r in (copy, reloc or {}) if r.get("path_refusal")]
    seen = set()
    for p, want in places:
        if str(p) in seen:
            continue
        seen.add(str(p))
        why = verify(p, rec, expect_id=want, full=full)
        if not why:
            return {"state": "present", "path": str(p),
                    "recorded_path": copy.get("path") or copy.get("recorded_path", ""),
                    "moved": str(p) != copy.get("path", "")}
        reasons.append(why)
    why_not = restorable(run_dir, rec)
    return {"state": "missing", "path": "", "recorded_path": copy.get("path") or copy.get("recorded_path", ""),
            "reason": reasons[-1] if reasons else "the run recorded no working copy",
            "tried": reasons, "can_restore": not why_not, "restore_reason": why_not,
            "candidates": len(rec["candidates"]), "origin": copy.get("origin", "")}


# ---------------------------------------------------------------- locate

# Records that the run's copy is now at folder, after verifying it.
# Inputs: folder must be an absolute path and not a link; by names who said so.
# Returns: The relocation row appended to relocations.jsonl.
# Errors: StateError when folder is empty, relative or a link, the run holds no work in a
#   copy, verify (full, with the recorded identity) fails, or is_in_use is True for it. A
#   lock whose state is unknown (None) does not refuse. OSError from the append.
# Side effects: Runs confined git worktree repair and prune in the folder (writable the
#   folder only); their failures, ConfinementRefused included, are suppressed. Nothing is
#   written when it refuses.
def locate(run_dir: Path, folder: str | Path, *, by: str = "you") -> dict:
    from harness.runtime import repo_copy

    raw = str(folder or "").strip()
    if not raw:
        raise StateError("say which folder holds the working copy")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise StateError("give the folder's full path")
    if p.is_symlink():
        raise StateError(f"{p} is a link; give the folder itself")
    p = p.resolve()
    rec = recorded(run_dir, lineage=True)
    if not rec["candidates"]:
        raise StateError("this run holds no work in a working copy; it resumes without one")
    want = rec["copy"].get("copy_id", "")
    why = verify(p, rec, expect_id=want, full=True)
    if why:
        raise StateError(why)
    if repo_copy.is_in_use(p) is True:
        raise StateError(f"{p} is in use by another run")
    # Worktrees that moved with it point at the old place, and the copy's
    # records of them too: `git worktree repair` re-registers both. Confined:
    # git runs in an agent-written copy with write access to it alone.
    trees = p / repo_copy.WORKTREE_DIR
    wts = sorted(str(x) for x in trees.iterdir() if (x / ".git").is_file()) if trees.is_dir() else []
    with contextlib.suppress(Exception):
        host_git.run_confined(p, "worktree", "repair", *wts, writable=(p,))
        host_git.run_confined(p, "worktree", "prune", writable=(p,))
    from harness.paths import ref

    return _append(run_dir, RELOCATIONS, {
        "action": "located", "path": str(p), "ref": ref(p, "copies"), "copy_id": copy_id(p) or want,
        "from": rec["copy"].get("path", ""), "branches": [c["branch"] for c in rec["candidates"]],
        "worktrees": len(wts), "by": by})


# ---------------------------------------------------------------- restore

# Creates and returns a folder under copy_root that did not exist: base_name, then
# base_name-2 up to -99 (mkdir fails rather than taking an existing one).
# Errors: StateError when every name is taken.
# Side effects: Creates copy_root if needed.
def _new_folder(copy_root: Path, base_name: str) -> Path:
    copy_root.mkdir(parents=True, exist_ok=True)
    for n in range(1, 100):
        p = copy_root / (base_name if n == 1 else f"{base_name}-{n}")
        try:
            p.mkdir()
        except FileExistsError:
            continue
        return p
    raise StateError(f"no free folder name for {base_name} under {copy_root}")


# Extracts the set-aside tar into dest: regular files only, at relative paths without "..",
# never over an existing file (open mode "x").
# Inputs: root is the folder dest lies in (default dest); no folder between root and a
#   written file may be a link, so a link the checked-out tree holds cannot send a file
#   outside root.
# Returns: The relative paths written.
# Errors: StateError for any other kind of entry, an absolute or ".." path, or a link
#   among the parent folders; FileExistsError when a file is already there; OSError,
#   tarfile.TarError.
def _safe_extract(tar_path: Path, dest: Path, root: Path | None = None) -> list[str]:
    root = root or dest
    out = []
    with tarfile.open(tar_path, "r") as t:
        for m in t.getmembers():
            rel = PurePosixPath(m.name)
            if not m.isfile() or rel.is_absolute() or ".." in rel.parts:
                raise StateError(f"the set-aside snapshot holds an unexpected entry {m.name!r}")
            target = dest / rel
            p = root
            for part in target.parent.relative_to(root).parts:
                p = p / part
                if p.is_symlink():
                    raise StateError(f"the set-aside file {m.name!r} would be written "
                                     f"through the link {p}")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = t.extractfile(m)
            if src is None:
                continue
            with open(target, "xb") as f:
                shutil.copyfileobj(src, f)
            out.append(str(rel))
    return out


# Restores the run's verified snapshot into a new folder under copy_root: a clone of the
# origin (no hardlinks) at the recorded base, each candidate's branch fetched from its
# verified bundle (or set to its commit when it has none), checked against the recorded
# commit and tree, and the set-aside files extracted beside it.
# Returns: The relocation row appended ("action": "restored").
# Errors: StateError when the run holds no work, restorable refuses, the origin is not a
#   repository, the clone, base, checkout or bundle step fails, or a branch does not land
#   on the recorded commit and tree; GitError through host_git.out; anything from
#   _safe_extract. On any exception the new folder is removed and the exception re-raised.
# Side effects: Creates the folder (never an existing one), the worktree folder, the local
#   exclude and a new copy id; appends to relocations.jsonl. git runs unconfined here: the
#   folder is a fresh clone the harness made.
def restore(run_dir: Path, *, copy_root: Path, by: str = "you") -> dict:
    from harness.runtime import repo_copy

    rec = recorded(run_dir, lineage=True)
    if not rec["candidates"]:
        raise StateError("this run holds no work in a working copy; it resumes without one")
    why = restorable(run_dir, rec)
    if why:
        raise StateError(why)
    copy = rec["copy"]
    origin = Path(copy["origin"])
    if not (origin / ".git").exists() and not (origin / "HEAD").exists():
        raise StateError(f"the repository the copy was made from, {origin}, is not there")
    name = f"{repo_copy.key_for(origin)}-restored-{Path(run_dir).name}"
    target = _new_folder(Path(copy_root).expanduser().resolve(), name)
    try:
        proc = host_git.run(target.parent, "clone", "--quiet", "--no-hardlinks", "--no-checkout",
                            "--", str(origin), str(target))
        if proc.returncode != 0:
            raise StateError(f"could not copy {origin}: {(proc.stderr or proc.stdout).strip()[:300]}")
        base = copy.get("base", "")
        if copy.get("empty_base"):
            made, _by = repo_copy.remake_empty_base(target, base,
                                                    identity=copy.get("base_identity"))
            if base and made != base:
                raise StateError("the run's empty base commit could not be made again")
        elif base and host_git.run(target, "cat-file", "-e", f"{base}^{{commit}}").returncode != 0:
            raise StateError(f"{origin} no longer has the commit the run started from "
                             f"({base[:12]}); its snapshot cannot be applied to it")
        if base:
            out = host_git.run(target, "checkout", "--quiet", "--detach", base)
            if out.returncode != 0:
                raise StateError(f"could not check out {base[:12]}: {out.stderr.strip()[:200]}")
        restored = []
        for c in sorted(rec["candidates"], key=lambda c: (c.get("round") or 0, c["branch"])):
            d = _kept_in(run_dir, c)
            if c.get("bundle"):
                b = d / c["bundle"]
                for args in (("bundle", "verify", "--quiet", str(b)),
                             ("fetch", "--quiet", "--no-tags", str(b),
                              f"+refs/frozen/candidate:refs/heads/{c['branch']}")):
                    out = host_git.run(target, *args)
                    if out.returncode != 0:
                        raise StateError(f"the snapshot of {c['branch']} could not be applied: "
                                         f"{(out.stderr or out.stdout).strip()[:200]}")
            else:
                host_git.out(target, "branch", "-f", c["branch"], c["commit"])
            tip = tree_binding.commit_of(target, f"refs/heads/{c['branch']}")
            tree = tree_binding.tree_of(target, f"refs/heads/{c['branch']}")
            if not tree_binding.same(tip, c["commit"]) or not tree_binding.same(tree, c["tree"]):
                raise StateError(f"{c['branch']} restored to {tip[:12]}, not the recorded "
                                 f"{c['commit'][:12]}")
            files = []
            if c.get("set_aside"):
                files = _safe_extract(d / c["set_aside"], target / c["set_aside_dir"], target)
            restored.append({"branch": c["branch"], "commit": tip, "set_aside": files})
        (target / repo_copy.WORKTREE_DIR).mkdir(exist_ok=True)
        repo_copy._exclude_locally(target)
        new_id = ensure_copy_id(target)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    from harness.paths import ref

    return _append(run_dir, RELOCATIONS, {
        "action": "restored", "path": str(target), "ref": ref(target, "copies"), "copy_id": new_id,
        "from": copy.get("path", ""), "restored": restored, "by": by})
