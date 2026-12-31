# harness/host/apply.py
# Purpose: What a host run's person step does with the owner's approval mode and with an
#   approved code change. The approval mode (Settings, Approval:
#   harness.runtime.approval_settings) decides first: ask every time, approve when every one of Haskap's checks
#   passed, or full auto, and a run whose entries can act in the real world (risk tier R3)
#   always asks. An approved code change is then put into the person's repository as a
#   branch holding the checked candidate commit (the person's own: harness.host.commits), fetched
#   from the frozen candidate Haskap owns; the person's working tree, index and checked-out branch are never written,
#   and nothing is pushed (publishing it to GitHub is each time the person's own step:
#   harness.host.publish). Under an automatic mode, a change to a project with a GitHub
#   origin is left for the person to approve, so nothing that publishes
#   is ever approved for them. Approval never stands in for a check: the change must be the one
#   Haskap's candidate checks passed (harness.host.checks), unchanged since.
# Used by: harness.host.graph (person nodes), tests/host.
#
# Files, in the run's host folder:
#   approvals/<node>-<visit>.json  the approval mode's decision for one visit of a person
#                                  step (made once; a resume reads it back)
#   applied.json                   the branch an approved change was put on

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from harness.host.run_files import APPLIED

# The branch an approved change of run <id> is put on in the person's repository.
BRANCH_PREFIX = "haskap/"


# Returns: (the run's risk tier, the entries it ran), read from its audit log as the UI
#   reads a loop run's (harness.entries.tiers.risk_of); R3 (always ask) when it cannot
#   be read.
def risk_of(run) -> tuple[str, list[str]]:
    from harness.record.jsonl import read_jsonl

    try:
        from harness.entries.tiers import risk_of as tier_of

        raw = [r for r in read_jsonl(Path(run.run_dir) / "audit.jsonl") if isinstance(r, dict)]
        return tier_of(raw)
    except Exception:  # noqa: BLE001 - a tier that cannot be read always asks
        return "R3", []


# Returns: Why the latest checked candidate cannot be applied now, or "": none was checked,
#   its checks did not pass, its frozen commit moved, or the run's copy changed since.
def not_appliable(run, cand: dict | None) -> str:
    from harness.host import run_files
    from harness.runtime import host_git

    if not isinstance(cand, dict) or not cand.get("commit"):
        return "Haskap has not checked this change (a check step must run on it first)"
    if not cand.get("gate_passed"):
        failed = ", ".join(c for c in cand.get("failures") or () if c != "human_approval")
        return f"Haskap's checks of the change did not pass ({failed or 'not every check'})"
    tip = host_git.run(cand.get("frozen") or "/nonexistent", "rev-parse", "--verify",
                       "--quiet", "refs/frozen/candidate^{commit}")
    if tip.returncode != 0 or tip.stdout.strip() != cand["commit"]:
        return "the checked candidate's commit cannot be read as it was checked"
    now = hashlib.sha256(json.dumps(run_files.snapshot(run.workspace), sort_keys=True)
                         .encode()).hexdigest() if run.workspace is not None else ""
    if now != cand.get("workspace_sha256"):
        return "the change was changed after Haskap checked it; check it again"
    return ""


# Returns: (whether every one of Haskap's checks on what person step `node` decides passed,
#   why not): each node it shows completed with no problem, the latest check of them
#   passed and its result was reviewed by a model of another family (one that could not be
#   is not every check passing: it is said, and never approved as checked), and for a code
#   change the checked candidate can be applied (not_appliable).
def checks_of(run, node, results: dict, *, change: bool) -> tuple[bool, str]:
    from harness.host import checks, run_files

    shown = list(node.of) or [n for n in results if (results.get(n) or {}).get("shared")]
    for n in shown:
        r = results.get(n) or {}
        if r.get("status") != "completed" or r.get("problems"):
            return False, f"{n} did not finish cleanly"
    covering = [c.id for c in run.workflow.nodes if c.type == "check" and c.id in results
                and (not node.of or set(c.of) & set(node.of))]
    if not covering:
        return False, "no Haskap check of this work ran"
    bad = [c for c in covering if (results.get(c) or {}).get("outcome") != "passed"]
    if bad:
        return False, f"the check {', '.join(bad)} did not pass"
    unreviewed = [c for c in covering if (results.get(c) or {}).get("not_reviewed")]
    if unreviewed:
        return False, ("the result was not reviewed by a model of another family: "
                       + str(results[unreviewed[0]]["not_reviewed"]))
    if change:
        why = not_appliable(run, run_files.read_json(Path(run.host_dir) / checks.LATEST))
        if why:
            return False, why
    return True, ""


# Returns: Whether the run's repository has a GitHub origin (harness.host.publish); a
#   repository whose origin cannot be read counts as having one, so it is never approved
#   for the person by mistake.
def _github_origin(run) -> bool:
    from harness.host import publish

    if not run.repo:
        return False
    try:
        return publish.has_github_origin(run.repo)
    except Exception:  # noqa: BLE001 - unreadable: treated as publishing, the person decides
        return True


# Decides person step `node` (its visit) by the owner's approval mode, once: the mode in
# force now (when the checks it follows have finished), the run's risk tier and whether
# every check passed (approval_settings.decide); an automatic approval of a change Haskap's
# checks would not let be applied is left to the person. An automatic mode's decision is
# recorded as approval_mode_applied; under Ask every time nothing is recorded (as for a
# loop run) and the step simply asks.
# Returns: {"mode", "mode_name", "decision": "approved" | "asked", "risk_tier",
#   "checks_passed", "why", "candidate_commit", "recorded"}.
def mode_decision(run, node, visit: int, results: dict, *, change: bool) -> dict:
    from harness.host import checks, run_files
    from harness.record import events
    from harness.runtime import approval_settings

    path = Path(run.host_dir) / run_files.APPROVALS / f"{node.id}-{visit}.json"
    done = run_files.read_json(path)
    if isinstance(done, dict) and done.get("decision") in ("approved", "asked"):
        return done
    try:
        mode = approval_settings.mode_at(time.time())
    except Exception:  # noqa: BLE001 - a mode that cannot be read asks
        mode = approval_settings.DEFAULT
    # This run's approval mode (its modifier, harness.host.modifiers): any mode; what follows
    # (real-world actions, a change no other family reviewed, a GitHub project) asks as ever.
    from harness.host import modifiers

    mode = modifiers.approval_mode(run, mode)
    risk, _entries = risk_of(run)
    passed, failing = checks_of(run, node, results, change=change)
    d = approval_settings.decide(mode, checks_passed=passed, risk=risk)
    why = d["why"] if passed or not failing else f"{d['why']} ({failing})"
    decision = "approved" if d["approve"] else "asked"
    cand = run_files.read_json(Path(run.host_dir) / checks.LATEST) if change else None
    if decision == "approved" and change:
        refused = not_appliable(run, cand)
        if refused:
            decision = "asked"
            why = (f"Haskap's check did not let it be approved for you: {refused}. Approve "
                   "it yourself if you still want it.")
        elif (cand or {}).get("not_reviewed"):
            # A change no model of another family reviewed is never applied for the person,
            # whatever the mode: only they can approve it.
            decision = "asked"
            why = ("This change was not reviewed by a model of another family, so Haskap "
                   "does not approve it for you: approve it yourself if you want it.")
    if decision == "approved" and change and _github_origin(run):
        # A project with a GitHub origin is never published automatically, so its
        # approval is the person's own.
        decision = "asked"
        why = ("Your approval mode would approve this, but this project publishes to GitHub, "
               "and Haskap never publishes for you: approve it yourself.")
    rec = {"mode": mode, "mode_name": approval_settings.MODES[mode][0], "decision": decision,
           "risk_tier": risk, "checks_passed": passed, "why": why,
           "candidate_commit": str((cand or {}).get("commit") or ""),
           "recorded": mode != "ask"}
    if mode != "ask":
        run.record(events.ApprovalModeApplied(
            mode=mode, decision=decision, risk_tier=risk, checks_passed=passed,
            reason=why[:1000], candidate_commit=rec["candidate_commit"]))
    run_files.write_json(path, rec)
    return rec


# Puts the approved change into the person's repository: the checked candidate commit,
# fetched from its frozen repository into a new branch haskap/<run id> (confined git,
# writing only the repository's .git; never with force, never the checked-out branch).
# A candidate an older Haskap checked is first made the person's commits (checks.signed_again).
# Approving again the same commit is a repeat; a branch of that name at another commit is
# refused.
# Returns: {"ok": True, "repo", "branch", "commit", "tree", "base", "repeated", "patch"} or
#   {"ok": False, "why", "patch" (the change as a patch, when one was checked)}.
# Side effects: the branch; a host_applied event; host/applied.json.
def apply_change(run, node_id: str, *, by: str) -> dict:
    from harness.host import modifiers

    to = (modifiers.of(run, "deliverables_to") or {}).get("to", "branch")
    if to in ("run_only", "folder"):
        # Where its deliverables go (its modifier): kept in the run (and copied to a folder by
        # deliver_to_folder), never put into the repository.
        return {"ok": True, "kept": to, "branch": "", "repo": "", "by": by, "node": node_id}
    return _apply_branch(run, node_id, by=by, branch_name=(
        modifiers.of(run, "deliverables_to") or {}).get("branch") or "")


# Copies what ``results`` of the nodes ``of`` (the run's last results) made into ``folder``
# (a deliverables_to folder modifier, after the person's approval): each output as
# <node>/<file>, never over a file there, and a code change as its patch.
# Returns: The paths written.
def deliver_to_folder(run, of: list[str], results: dict, folder: str) -> list[str]:
    import shutil

    from harness.host import checks, run_files

    dest = Path(folder).expanduser()
    out = []
    for n in of or list(results):
        for o in (results.get(n) or {}).get("outputs") or ():
            src = run_files._inside(run.run_dir, str(o.get("path") or ""))
            if src is None or not src.is_file() or src.is_symlink():
                continue
            target, k = dest / n / src.name, 1
            while target.exists():
                k += 1
                target = dest / n / f"{src.stem}-{k}{src.suffix}"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            out.append(str(target))
    cand = run_files.read_json(Path(run.host_dir) / checks.LATEST)
    patch = Path(cand["folder"]) / "change.patch" if isinstance(cand, dict) \
        and cand.get("folder") else None
    if patch is not None and patch.is_file():
        target = dest / f"{run.run_id}.patch"
        if not target.exists():
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(patch, target)
            out.append(str(target))
    return out


# Returns: Where the run's repository fetches the frozen candidate from: the frozen repository
#   itself, or on Windows a bundle of its refs/frozen/candidate made beside it in ``folder``
#   (the candidate's folder; the caller deletes it). Git fetches from a local repository by
#   starting git-upload-pack through its MSYS sh, which cannot start in Windows' sandbox;
#   a bundle is read by git itself (its objects checked by index-pack as a fetch's are).
#   The bundle is made by Haskap's own git from the frozen repository, which Haskap wrote
#   and no agent can reach (git_ops.freeze).
# Errors: host_git.GitError when the bundle cannot be made.
def _fetch_source(folder: Path, frozen: str) -> str:
    from harness.runtime import host_git

    if sys.platform != "win32":
        return frozen
    bundle = folder / "candidate.bundle"
    bundle.unlink(missing_ok=True)
    host_git.out(Path(frozen), "bundle", "create", "--quiet", str(bundle), "refs/frozen/candidate")
    return str(bundle)


def _apply_branch(run, node_id: str, *, by: str, branch_name: str = "") -> dict:
    from harness.host import checks, run_files
    from harness.record import events
    from harness.runtime import git_ops, host_git

    cand = run_files.read_json(Path(run.host_dir) / checks.LATEST)
    patch = str(Path(cand["folder"]) / "change.patch") if isinstance(cand, dict) \
        and cand.get("folder") else ""
    why = not_appliable(run, cand)
    if why:
        return {"ok": False, "why": why, "patch": patch}
    repo = Path(run.repo) if run.repo else None
    try:
        git_dir = git_ops.copy_git_dir(repo) if repo is not None else None
    except git_ops.GitError:
        git_dir = None
    if repo is None or git_dir is None:
        return {"ok": False, "patch": patch,
                "why": "the run's repository is not a Git repository with a .git folder of "
                       f"its own, so no branch can be made there; the change is in {patch}"}
    branch = branch_name or BRANCH_PREFIX + run.run_id
    ref = f"refs/heads/{branch}"
    have = host_git.run_confined(repo, "rev-parse", "--verify", "--quiet",
                                 f"{ref}^{{commit}}", persons=True).stdout.strip()
    if have and have != cand["commit"]:
        return {"ok": False, "patch": patch,
                "why": f"the branch {branch} already exists in {repo} at another commit"}
    if not have and not cand.get("author"):
        # Checked by an older Haskap, whose own name is on its commits.
        try:
            cand = checks.signed_again(run, cand)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "patch": patch,
                    "why": f"the checked change could not be made your commit: {exc}"[:900]}
        patch = str(Path(cand["folder"]) / "change.patch")
        why = not_appliable(run, cand)
        if why:
            return {"ok": False, "why": why, "patch": patch}
    if not have:
        try:
            source = _fetch_source(Path(cand["folder"]), str(cand["frozen"]))
        except host_git.GitError as exc:
            return {"ok": False, "patch": patch, "why": f"git could not make the branch: {exc}"[:330]}
        try:
            proc = host_git.run_confined(
                repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                "--end-of-options", source, f"refs/frozen/candidate:{ref}",
                writable=(git_dir,), readable=(source,), persons=True)
        finally:
            if source != str(cand["frozen"]):
                Path(source).unlink(missing_ok=True)
        if proc.returncode != 0:
            return {"ok": False, "patch": patch,
                    "why": f"git could not make the branch: {proc.stderr.strip()[:300]}"}
    tip = host_git.run_confined(repo, "rev-parse", "--verify", "--quiet",
                                f"{ref}^{{commit}}", persons=True).stdout.strip()
    tree = host_git.run_confined(repo, "rev-parse", "--verify", "--quiet",
                                 f"{ref}^{{tree}}", persons=True).stdout.strip()
    if tip != cand["commit"] or tree != cand["tree"]:
        return {"ok": False, "patch": patch,
                "why": f"the branch {branch} does not hold the checked commit and tree"}
    out = {"ok": True, "repo": str(repo), "branch": branch, "commit": tip, "tree": tree,
           "base": str(cand.get("base") or ""), "repeated": bool(have), "patch": patch,
           "by": by, "node": node_id}
    run.record(events.HostApplied(node=node_id, repo=str(repo), branch=branch, commit=tip,
                                  tree=tree, base=out["base"], by=by[:80],
                                  repeated=bool(have), checked=str(cand.get("checked_commit") or "")))
    run_files.write_json(Path(run.host_dir) / APPLIED, out)
    return out
