# harness/host/publish.py
# Purpose: Publishing an approved change of a host run (an entry run, a plan run, a Designer
#   workflow on the LangGraph host) to GitHub, each step the person's own explicit request
#   from the run page or `harness host publish`: push the approved branch, open a pull
#   request whose description says what was asked, which catalog entries did the work (with
#   their credit and pinned versions), what Haskap's checks found and what it cost, mark it
#   ready for review, and merge it where the publishing rules allow the merge.
# Used by: harness.ui.host_runs (the run page's publishing actions), harness.host.cli
#   (`harness host publish`), tests/host/test_publish.py.
#
# What it enforces, with the shared publishing code (harness.github.publishing, client,
# identity, remote, branches):
#   * Never on its own. Nothing here runs unless the person asks for that one step; the
#     approval mode (harness.host.apply.mode_decision) never publishes, and under an
#     automatic mode a project with a GitHub origin is left for the person to approve.
#   * Only what was approved and checked. The change is the branch an approval made
#     (host/applied.json), holding the candidate Haskap's checks passed (host/candidate.json),
#     its frozen commit unchanged; anything else is refused.
#   * The final commit is made by `git commit-tree` from the checked tree, with the run's
#     base as its parent, in a commit store Haskap owns (host/publish/commits.git), by the
#     connected GitHub account (harness.github.identity: never made up, never from git
#     config), at a time fixed by the first request, so its id is known before it exists and
#     a retry makes the same commit. Its tree, parent, message and author are read back.
#   * Pushed by object id, never with a force flag or a "+" refspec, hooks off, the token only
#     in git's environment. A branch on GitHub holding other work is never overwritten. The
#     default branch is never the head branch.
#   * The base branch must hold the run's base; when it has moved on, publishing waits for the
#     person to accept exactly the head it moved to (the checks say nothing about the new
#     commits).
#   * An open pull request on the branch is adopted only when it is this run's (same head
#     commit, base and repository; harness.github.publishing.pr_not_ours); a pull request is
#     never opened twice. Its title and description are exactly the ones the person saw.
#   * A merge is refused unless every merge precondition holds
#     (harness.github.publishing.preconditions: open, at the approved head, not a draft, no
#     conflicts, checks complete and passing, the required reviews, GitHub's rules) and the
#     method is allowed; what GitHub does not show is refused unless the person acknowledges
#     exactly that; GitHub is sent the approved head as the merge's sha. No administrator
#     bypass, no automatic merge, the branch kept unless the person asks to delete it.
#   * Journaled: every request and step is appended to host/publish/journal.jsonl, and each
#     completed step is a host_published event in the run's audit log. A repeated request id
#     returns what it did; a retry after a failure reuses what exists (the stored commit, the
#     pushed branch, the open pull request).
#   * A follow-up round (the conversation's Fix it on a pull request: harness.ui.run_finish)
#     is a run whose settings name the pull request it fixes (run.json "follow_up": {"run_id"
#     of the run that last pushed it, "repo", "branch", "number", "url", "head_sha" (the head
#     it fixes), "base_branch", "began" (the commit it began from, when that is not the head: one
#     gone back in, harness.host.go_back)}). It started from that head's checked tree, so its final commit
#     has the head as its parent (the trees are checked equal), and it is pushed to the same
#     branch as a fast-forward only while GitHub still shows the branch at that head; the same
#     pull request is then adopted, never another opened, and its title and description are
#     left as they are. A round that fixes a merge conflict also names the base's head it
#     brought in ("merge_base", fetched into the first run's commit store by
#     harness.ui.run_finish), which is its final commit's second parent.
#
# Files, in the run's host folder:
#   publish/journal.jsonl  every request and step, in order
#   publish/commits.git    the commit store: the final commit pushed to GitHub
#   publish/lock           held while one request is carried out
#   publish/watch.json     the pull request as Haskap last read it from GitHub, written by
#                          harness.ui.run_finish (watched); read by the ledger and the card

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import stat
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

from harness.github import branches
from harness.github import identity as git_identity
from harness.github.auth import git_auth_env, redact
from harness.github.client import GitHubError, merge_methods
from harness.github.publishing import (
    MERGE_METHODS,
    MERGE_SAYS,
    MERGE_WORDS,
    PublishRefused,
    commit_message_of,
    freshness,
    pr_not_ours,
    preconditions,
    predicted_commit,
    push_failed,
    read_pr,
    refuse,
)
from harness.github.remote import GITHUB_WEB, git_url, repo_of
from harness.host import change_message, run_files
from harness.platform import native
from harness.record import jsonl, redaction
from harness.runtime import file_lock, host_git

# (What the run's records say, read in Rust: harness/platform/shared/native/src/host/publish.rs.)
_native = native.part("publish")
# (harness/platform/shared/native/src/host/stands_on.rs)
_stands_on = native.part("stands_on")

HOST_DIR = "host"
PUBLISH = "publish"
JOURNAL = "journal.jsonl"
STORE = "commits.git"
WATCH = "watch.json"
ACTIONS = ("push", "open_pr", "mark_ready", "merge")
# GitHub's limits on a pull request's title and body.
MAX_TITLE = 256
# The longest merge commit title sent (GitHub keeps longer ones; a title is one line).
MAX_MERGE_TITLE = 256
MAX_BODY = 65536
# The most of the task, of each check's words and of the files list the description holds.
TASK_CHARS = 3000
DETAIL_CHARS = 400
MAX_FILES = 60
_SHA = re.compile(r"[0-9a-f]{40}")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
# The journal record that says each action is done.
FINAL_EVENT = {"push": "pushed", "open_pr": "pr_opened", "mark_ready": "pr_marked_ready",
               "merge": "merged"}
# The words of each step a journal records as done, for the page.
DONE_WORDS = {"pushed": "pushed", "pr_opened": "pull request opened",
              "pr_marked_ready": "marked ready for review", "merged": "merged"}


# ------------------------------------------------------------------ reading the run

# Returns: The JSON at path, or None.
def _read(path: Path):
    return run_files.read_json(path)


# Returns: The run's publishing folder (made when missing).
def _folder(run_dir: Path) -> Path:
    d = Path(run_dir) / HOST_DIR / PUBLISH
    d.mkdir(parents=True, exist_ok=True)
    return d


# Returns: Every journal record of the run, oldest first ([] when none).
def journal(run_dir: Path) -> list[dict]:
    return _native.rows(Path(run_dir) / HOST_DIR / PUBLISH / JOURNAL)


# Returns: The pull request as Haskap last read it from GitHub (publish/watch.json, written by
#   harness.ui.run_finish), or {} before it was read.
def watched(run_dir: Path) -> dict:
    got = _read(Path(run_dir) / HOST_DIR / PUBLISH / WATCH)
    return got if isinstance(got, dict) else {}


# Returns: The pull request a follow-up round fixes (run.json "follow_up"), or None for a run
#   that is not one.
def follow_up_of(settings: dict) -> dict | None:
    fu = (settings or {}).get("follow_up")
    if not isinstance(fu, dict) or not fu.get("branch") or not _SHA.fullmatch(
            str(fu.get("head_sha") or "")):
        return None
    return fu


# Appends one record to the run's journal (with its time), all of it or nothing, fsynced.
def _append(run_dir: Path, rec: dict) -> dict:
    rec = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), **rec}
    jsonl.append_text(_folder(run_dir) / JOURNAL, json.dumps(rec, ensure_ascii=False))
    return rec


# Holds the run's publishing lock while one request is carried out.
# Errors: PublishRefused ("busy") when another request holds it.
@contextlib.contextmanager
def _locked(run_dir: Path):
    p = _folder(run_dir) / "lock"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | file_lock.NOFOLLOW | file_lock.CLOEXEC, 0o600)
    try:
        try:
            file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        except OSError:
            raise refuse("another publishing step of this run is under way", "busy",
                         "wait for it to finish") from None
        yield
    finally:
        os.close(fd)


# Returns: What publishing needs of a host run's folder: {"run_id", "settings" (run.json),
#   "applied" (applied.json, the approved branch), "candidate" (candidate.json, the checked
#   change), "checks" (the candidate's checks.json), "status" (status.json)}.
# Errors: PublishRefused ("not_applied") when no approved change was put on a branch, or the
#   checked candidate is not the approved one.
def facts(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    host = run_dir / HOST_DIR
    applied = _read(host / "applied.json")
    if not isinstance(applied, dict) or not applied.get("ok"):
        raise refuse("this run has no approved change on a branch to publish", "not_applied",
                     "approve the change first; it is then put on the branch "
                     f"haskap/{run_dir.name}")
    cand = _read(host / "candidate.json")
    if not isinstance(cand, dict) or cand.get("commit") != applied.get("commit") \
            or cand.get("tree") != applied.get("tree"):
        raise refuse("the approved branch does not hold the change Haskap last checked",
                     "candidate_changed", "check and approve the change again")
    checks = _read(Path(str(cand.get("folder") or "/nonexistent")) / "checks.json")
    settings = _read(host / "run.json")
    status = _read(host / "status.json")
    return {"run_id": run_dir.name, "settings": settings if isinstance(settings, dict) else {},
            "applied": applied, "candidate": cand,
            "checks": checks if isinstance(checks, dict) else {},
            "status": status if isinstance(status, dict) else {}}


# Returns: "" when the approved change can be published as it stands, else why not: the run
#   still running, its candidate's frozen commit moved, the approved branch moved in the
#   person's repository.
def _not_publishable(run_dir: Path, f: dict) -> str:
    live = _read(Path(run_dir) / HOST_DIR / "live.json")
    if isinstance(live, dict) and live.get("pid"):
        from harness.runtime import run_control

        if run_control.pid_alive(live["pid"]):
            return "the run is still running; publish once it has stopped or ended"
    cand, applied = f["candidate"], f["applied"]
    tip = host_git.run(cand.get("frozen") or "/nonexistent", "rev-parse", "--verify",
                       "--quiet", "refs/frozen/candidate^{commit}")
    if tip.returncode != 0 or tip.stdout.strip() != cand["commit"]:
        return "the checked candidate's commit cannot be read as it was checked"
    if not cand.get("gate_passed"):
        return "Haskap's checks of the change did not pass"
    leaked = _run_key_in(cand)
    if leaked:
        return (f"the change holds the value of your key {leaked} (Settings, Machines & keys): "
                "it is never published")
    repo = Path(str(applied.get("repo") or "/nonexistent"))
    now = host_git.run_confined(repo, "rev-parse", "--verify", "--quiet",
                                f"refs/heads/{applied['branch']}^{{commit}}", persons=True).stdout.strip()
    if now != applied["commit"]:
        return (f"the branch {applied['branch']} in {repo} is no longer at the approved "
                f"commit {applied['commit'][:12]}")
    return ""


# Returns: The name of the first key for runs (harness.runtime.run_keys) whose value is in the
#   frozen candidate ``cand``'s change from its base, or "" (also when there are no keys).
#   A backstop beside the candidate's secrets scan, read again here before anything is pushed.
def _run_key_in(cand: dict) -> str:
    from harness.checks.secrets import _run_key_values, scan_change
    from harness.runtime import git_ops

    known = _run_key_values()
    if not known or not cand.get("base"):
        return ""
    try:
        diff = git_ops.diff_between(cand.get("frozen") or "/nonexistent", str(cand["base"]), str(cand["commit"]))
    except (OSError, git_ops.GitError):
        return next(iter(known.values()))
    # (On any line of the change; and, as the scan finds one, split by what nobody sees, or in a file that is no text.)
    held = [f.excerpt for f in scan_change(diff, known=known) if f.kind == "run_key"]
    return next((name for value, name in known.items() if value and value in diff.patch or any(
        said.endswith(f" {name}") for said in held)), "")


# Returns: The "owner/name" of the GitHub repository the run's repository comes from (its
#   origin, harness.github.remote.repo_of), or None for one with no GitHub origin.
def destination(f: dict, git_base: str = GITHUB_WEB) -> str | None:
    repo = f["applied"].get("repo") or f["settings"].get("repo")
    return repo_of(Path(repo), base=git_base) if repo else None


# Returns: Whether the person's repository at repo has a GitHub origin (harness.host.apply
#   asks before an approval mode approves for the person).
def has_github_origin(repo, git_base: str = GITHUB_WEB) -> bool:
    try:
        return bool(repo and repo_of(Path(repo), base=git_base))
    except (OSError, ValueError):
        return False


# ------------------------------------------------------------------ the description

# Returns: text with GitHub's @mentions and #references neutralised and control characters
#   removed (an untrusted text in a pull request must not notify anyone), on one line when
#   one_line.
def _plain(text: str, one_line: bool = False) -> str:
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(text or ""))
    s = s.replace("@", "@\u200b")
    if one_line:
        s = " ".join(s.split())
    return s


# Returns: text as a fenced block GitHub shows verbatim (no mention, link or markup in it
#   is acted on): a fence longer than any run of backticks in it.
def _fenced(text: str) -> str:
    runs = [len(m) for m in re.findall(r"`+", text)]
    fence = "`" * max(3, (max(runs) + 1) if runs else 3)
    return f"{fence}text\n{text.rstrip()}\n{fence}"


# Returns: The catalog entries the run's steps ran, in the order they first started, each
#   {"id", "name", "repo", "version", "commit", "licence", "connection", "model", "host"}:
#   from the run's adapter_started events and the entries' pinned manifests.
def credits(run_dir: Path) -> list[dict]:
    return [{"id": eid, **_entry(eid), "commit": commit, "connection": connection, "model": model, "host": host}
            for eid, commit, connection, model, host in _native.starts(Path(run_dir) / "audit.jsonl")]


# Returns: What credits says of catalog entry ``eid`` itself, whatever run it is in.
def _entry(eid: str) -> dict:
    from harness.entries import registry

    try:
        m = registry.ran(eid).manifest
        return {"name": m.name, "repo": m.upstream.repo, "licence": m.upstream.licence,
                "version": m.upstream.tag or (m.upstream.commit or "")[:12]}
    except (ValueError, AttributeError):
        return {"name": eid, "repo": "", "licence": "", "version": ""}


# Returns: What the run cost: {"usd" (spent against its allowance), "max_usd", "requests"
#   (model requests answered), "models" ({model: requests}), "plan_requests" (those on a
#   subscription plan, which cost no dollars), "searches"}.
def cost(run_dir: Path, f: dict) -> dict:
    ledger = _read(Path(run_dir) / HOST_DIR / "ledger.json")
    usd = ledger.get("usd") if isinstance(ledger, dict) else None
    models, plan = _native.requests(Path(run_dir) / "proxy.jsonl")
    return {"usd": usd if isinstance(usd, int | float) else None,
            "max_usd": f["settings"].get("max_usd"), "requests": sum(n for _m, n in models), "models": dict(models),
            "plan_requests": plan, "searches": _native.searches(Path(run_dir) / "searches.jsonl")}


# Returns: What Haskap's checks of the approved change found, in order: [{"check", "passed",
#   "words"}] from its gate findings, then each independent review [{"check": "<role>
#   review", "passed", "words"}].
def findings(f: dict) -> list[dict]:
    out = []
    for x in f["checks"].get("findings") or []:
        if not isinstance(x, dict) or x.get("check") == "human_approval":
            continue
        detail = str(x.get("detail") or "").split(" — ")[0]
        out.append({"check": str(x.get("check") or ""), "passed": bool(x.get("passed")),
                    "words": detail[:DETAIL_CHARS]})
    for role, r in (f["checks"].get("reviews") or {}).items():
        if not isinstance(r, dict):
            continue
        verdict = r.get("verdict")
        out.append({"check": f"{role.replace('_', ' ')}", "passed": verdict == "pass",
                    "words": (f"{verdict} by {r.get('model')} ({r.get('family')})" if verdict
                              else f"no verdict: {r.get('missing') or 'none given'}")})
    return out


# The pull request's own text a step of the run wrote, when its entry writes one (a skill pack
# whose ship skill writes the pull request it would have opened, as its brief tells it: gstack's
# gstack-ship), in the step's outputs folder: its first heading the title, the rest the body.
PR_TEXT = "pull-request.md"


# Returns: (title, body) of the newest pull-request.md (PR_TEXT) among the run's steps'
#   outputs (host/nodes/<node>-<visit>/outputs/), a plain file read without following a link:
#   its first heading line (or, with none, its first line) as the title, without its #
#   marks, on one line; every line after it as the body. None when no step wrote one, or it
#   has no title. ``clean`` takes what is secret out of it.
def run_pr_text(run_dir: Path, clean: Callable = redaction.for_others) -> tuple[str, str] | None:
    nodes = Path(run_dir) / HOST_DIR / "nodes"
    found = []
    for p in nodes.glob(f"*/outputs/{PR_TEXT}") if nodes.is_dir() else ():
        try:
            st = p.lstat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and not p.parent.is_symlink():
            found.append((st.st_mtime_ns, p))
    if not found:
        return None
    try:
        fd = os.open(max(found)[1], os.O_RDONLY | file_lock.NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            text = fh.read(MAX_BODY * 2).decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = clean(text).splitlines()
    at = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("#")), None)
    if at is None:
        at = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if at is None:
        return None
    title = _plain(re.sub(r"^\s*#+\s*", "", lines[at]), one_line=True)[:MAX_TITLE].strip()
    body = "\n".join([*lines[:at], *lines[at + 1:]]).strip()
    return (title, body) if title else None


# Returns: The pull request's title and description, and the final commit's message, from the
#   run's records: {"title", "body", "commit_message", "taken_out" (whether what looked like a secret was left out of
#   them, which the person is told)}. Where a step of the run wrote the pull
#   request's own text (run_pr_text), its title is the title and its body opens the
#   description, before what Haskap's records say of who did the work, its checks and its cost.
def draft(run_dir: Path, f: dict | None = None) -> dict:
    f = f or facts(run_dir)
    goal = str(f["settings"].get("goal") or "").strip()
    if not goal:
        wf = _read(Path(run_dir) / HOST_DIR / "workflow.json")
        nodes = wf.get("nodes") if isinstance(wf, dict) else None
        goal = next((str(n.get("task") or "") for n in nodes or []
                     if isinstance(n, dict) and n.get("task")), "")
    # (Others read all of this: what is secret is taken out first, while it is whole.)
    clean = redaction.cleaning()
    goal = clean(goal)
    first = next((ln.strip() for ln in goal.splitlines() if ln.strip()), "")
    first = re.sub(r"^[#>*\-\s]+", "", first)
    title = _plain(first, one_line=True)[:72].rstrip() or f"Changes from Haskap run {f['run_id']}"
    who = credits(run_dir)
    spent = cost(run_dir, f)
    found = findings(f)
    parts = ["## What was asked", _fenced(_plain(goal)[:TASK_CHARS] or "(no task was given)")]
    parts.append("## Who did the work")
    if who:
        rows = []
        for c in who:
            name = f"[{_plain(c['name'], True)}]({c['repo']})" if c["repo"] else _plain(c["name"])
            pin = ", ".join(x for x in (c["version"] and f"{c['version']}",
                                        c["commit"] and f"commit `{c['commit'][:12]}`",
                                        c["licence"]) if x)
            on = f" on {_plain(c['model'], True)}" if c["model"] else ""
            rows.append(f"- {name} ({pin}), run unmodified in its own sandbox{on}")
        parts.append("\n".join(rows))
    else:
        parts.append("No catalog entry is recorded for this run.")
    parts.append("## What Haskap's checks found")
    rows = [f"- {'Passed' if x['passed'] else 'Did not pass'}: {_plain(x['check'], True)}"
            + (f" — {_plain(x['words'], True)}" if x["words"] else "") for x in found]
    parts.append("\n".join(rows) if rows else "No check results are recorded.")
    by = _plain(str(f["applied"].get("by") or "the person"), True)
    parts.append(f"Approved by {by}. The commit's tree is exactly the one these checks ran on.")
    files = list(f["checks"].get("files_changed") or [])
    if files:
        shown = ", ".join(f"`{_plain(str(p), True)}`" for p in files[:MAX_FILES])
        more = f" and {len(files) - MAX_FILES} more" if len(files) > MAX_FILES else ""
        parts.append(f"Files changed: {shown}{more}.")
    parts.append("## Cost")
    money = (f"${spent['usd']:.2f}" if isinstance(spent["usd"], int | float) else "not recorded")
    limit = (f" of a ${float(spent['max_usd']):.2f} spending limit"
             if isinstance(spent["max_usd"], int | float) else "")
    lines = [f"- Spent {money}{limit}."]
    if spent["requests"]:
        each = ", ".join(f"{n} on {_plain(m, True)}" for m, n in sorted(spent["models"].items()))
        plan = (f" ({spent['plan_requests']} on a subscription plan's usage, at no dollar cost)"
                if spent["plan_requests"] else "")
        lines.append(f"- {spent['requests']} model request"
                     f"{'' if spent['requests'] == 1 else 's'}: {each}{plan}.")
    if spent["searches"]:
        lines.append(f"- {spent['searches']} web search{'' if spent['searches'] == 1 else 'es'}"
                     ", each recorded in the run's Activity.")
    parts.append("\n".join(lines))
    parts.append(f"<sub>Haskap run `{f['run_id']}`. Every entry ran under the same controls: "
                 "a sandbox, a check before every command, the run's spending limit and the "
                 "person's approval.</sub>")
    written = run_pr_text(run_dir, clean)
    if written is not None:
        # The run's own pull request text first, then Haskap's record of the run (what was
        # asked stays in the commit; the entries, checks and cost stay with the pull request).
        title = written[0]
        parts = [*([_plain(written[1])] if written[1] else []), "---",
                 *parts[parts.index("## Who did the work"):]]
    body = clean("\n\n".join(parts))[:MAX_BODY]
    # The commit's message is about the change alone (harness.host.change_message): the one
    # drafted for the approved commit, else the plain one.
    kept = change_message.stored(run_dir, str(f["applied"].get("commit") or ""))
    message = change_message.text(kept or change_message.plain(
        {"asked": goal, "files": [{"path": str(p)}
                                  for p in f["checks"].get("files_changed") or []]}, clean), clean)
    return {"title": title[:MAX_TITLE], "body": body, "commit_message": message,
            "taken_out": redaction.taken_out(title, body, message)}


# Returns: sha256 hex of a pull request's title and body as the person saw them.
def text_sha256(title: str, body: str) -> str:
    return hashlib.sha256(json.dumps({"title": title, "body": body}, sort_keys=True,
                                     ensure_ascii=False).encode("utf-8", "backslashreplace")).hexdigest()


# ------------------------------------------------------------------ the state, for the page

# Returns: The latest record of event in the journal (matching every key in where), or None.
def _last(records: list[dict], event: str, **where) -> dict | None:
    return next((r for r in reversed(records) if r.get("event") == event
                 and all(r.get(k) == v for k, v in where.items())), None)


# Returns: Where the run's publishing stands, from its records only (no network): {"github"
#   (whether its repository has a GitHub origin), "repo", "why" (why nothing can be
#   published, or ""), "branch", "commit" (the approved one), "final_commit", "pushed",
#   "pr" ({"number", "url", "draft", "state"} or None), "merged" ({"number", "method",
#   "sha"} or None), "draft" (the pull request's title and body: draft()), "text_sha256",
#   "methods" (the merge methods, in GitHub's words), "done" (the steps done, in words),
#   "last_failure" ({"action", "error", "kind", "recovery"} or None), "can" ({"push",
#   "open_pr", "mark_ready", "merge"})}.
#   The run page asks every few seconds: while nothing the answer stands on is another, it is given again and
#   Git is not started.
def view(run_dir: Path, *, git_base: str = GITHUB_WEB) -> dict:
    run_dir = Path(run_dir)
    key = (str(run_dir), git_base)
    with _VIEWS_LOCK:
        kept = _VIEWS.get(key)
    if kept and _stands_on.looks(kept.files)[0] == kept.looks and _besides(kept.pid, kept.entries) == kept.besides:
        return copy.deepcopy(kept.view)
    # (How they look is taken before they are read: one written after that is seen the next time.)
    first, _at = _stands_on.looks(_records(run_dir))
    try:
        f = facts(run_dir)
    except PublishRefused as exc:
        return {"github": False, "why": str(exc), "can": dict.fromkeys(ACTIONS, False)}
    files = _files(run_dir, f)
    looks, written = _stands_on.looks(files or [])
    live = _read(run_dir / HOST_DIR / "live.json")
    pid = live.get("pid") if isinstance(live, dict) else None
    entries = [row[0] for row in _native.starts(run_dir / "audit.jsonl")]
    besides = _besides(pid, entries)
    out = _view(run_dir, f, git_base)
    if files and looks.startswith(first) and time.time_ns() - written > SETTLED_NS and _files(run_dir, f) == files:
        with _VIEWS_LOCK:
            _VIEWS.pop(key, None)
            if len(_VIEWS) >= VIEWS:
                del _VIEWS[next(iter(_VIEWS))]
            _VIEWS[key] = _Kept(files, looks, pid, entries, besides, copy.deepcopy(out))
    return out


# A view that was given, with what it stands on: the ``files`` and how they looked, whether process ``pid`` lives, and
# what else is no file of the run's (_besides).
class _Kept(NamedTuple):
    files: list
    looks: bytes
    pid: object
    entries: list
    besides: tuple
    view: dict


# As many views as are kept (each a few kB), and how long ago the newest file one stands on must have been written: two
# writes within a tick of the disk's clock look the same.
VIEWS, SETTLED_NS = 32, 2_000_000_000
_VIEWS: dict[tuple[str, str], _Kept] = {}
_VIEWS_LOCK = threading.Lock()


# Returns: The records of the run that view reads.
def _records(run_dir: Path) -> list[Path]:
    host = run_dir / HOST_DIR
    return [*(host / f"{n}.json" for n in ("applied", "candidate", "run", "status", "live", "workflow", "ledger")),
            host / PUBLISH / JOURNAL, change_message.path(run_dir),
            *(run_dir / f"{n}.jsonl" for n in ("audit", "proxy", "searches"))]


# Returns: Every file view reads of a run whose facts are ``f``, itself or through Git; None when they cannot all be told.
def _files(run_dir: Path, f: dict) -> list[Path] | None:
    cand, applied, nodes = f["candidate"], f["applied"], run_dir / HOST_DIR / "nodes"
    commit, at = str(applied.get("commit") or ""), f"refs/heads/{applied.get('branch')}"
    repos = [_stands_on.repository(Path(str(cand.get("frozen") or "/nonexistent")), "refs/frozen/candidate", commit),
             *(_stands_on.repository(Path(str(r or "/nonexistent")), at, commit)
               for r in dict.fromkeys((applied.get("repo"), f["settings"].get("repo"))))]
    if None in repos:
        return None
    try:
        steps = [nodes / n for n in sorted(os.listdir(nodes))] if nodes.is_dir() else []
    except OSError:
        return None
    return [*_records(run_dir), Path(str(cand.get("folder") or "/nonexistent")) / "checks.json", nodes,
            *(p for s in steps for p in (s / "outputs", s / "outputs" / PR_TEXT)), *(p for r in repos for p in r)]


# Returns: What view stands on that is no file of the run's: whether the process ``pid`` of the run lives, the keys for
#   runs (as a sha256: their values are kept nowhere else) and what the catalog says of ``entries``.
def _besides(pid, entries: list[str]) -> tuple:
    from harness.checks.secrets import _run_key_values
    from harness.runtime import run_control

    keys = json.dumps(sorted(_run_key_values().items())).encode()
    return (bool(pid) and run_control.pid_alive(pid), hashlib.sha256(keys).digest(), [_entry(e) for e in entries])


# Returns: view's, read anew, for a run whose facts are ``f``.
def _view(run_dir: Path, f: dict, git_base: str) -> dict:
    full = destination(f, git_base)
    records = journal(run_dir)
    pushed = _last(records, "pushed")
    pr = _last(records, "pr_opened")
    ready = _last(records, "pr_marked_ready")
    merged = _last(records, "merged")
    failed = next((r for r in reversed(records) if r.get("event") in
                   ("failed", "pushed", "pr_opened", "pr_marked_ready", "merged")), None)
    why = "" if full else ("this project has no GitHub origin, so its change stays on the "
                           f"local branch {f['applied']['branch']}")
    why = why or _not_publishable(run_dir, f)
    d = draft(run_dir, f)
    pr_view = None
    if pr:
        pr_view = {"number": pr.get("number"), "url": pr.get("url"),
                   "draft": bool(pr.get("draft")) and not ready, "state": "open"}
        if merged:
            pr_view["state"] = "merged"
    ok = not why
    out = {"github": bool(full), "repo": full or "", "why": why,
           "branch": (pushed or {}).get("branch") or f["applied"]["branch"],
           "commit": f["applied"]["commit"], "base": str(f["candidate"].get("base") or ""),
           "final_commit": str((pushed or _last(records, "prepared") or {}).get("final_commit")
                               or ""),
           "pushed": bool(pushed), "pr": pr_view,
           "merged": ({"number": merged.get("number"), "method": merged.get("method"),
                       "sha": merged.get("merge_sha")} if merged else None),
           "draft": d, "text_sha256": text_sha256(d["title"], d["body"]),
           "methods": [{"id": m, "words": MERGE_WORDS[m], "says": MERGE_SAYS[m]}
                       for m in MERGE_METHODS],
           "done": [DONE_WORDS[r["event"]] for r in records if r.get("event") in DONE_WORDS],
           "last_failure": ({k: failed.get(k) for k in ("action", "error", "kind", "recovery",
                                                        "base_head")}
                            if failed and failed.get("event") == "failed" else None)}
    fu = follow_up_of(f["settings"])
    out["follow_up"] = ({k: fu.get(k) for k in ("number", "url", "branch", "head_sha")}
                        if fu else None)
    out["can"] = {"push": ok and not pushed,
                  "open_pr": ok and not pr,
                  "mark_ready": ok and bool(pr_view and pr_view["draft"] and not merged),
                  "merge": ok and bool(pr_view and not pr_view["draft"] and not merged)}
    return out


# Returns: The pull request as GitHub reports it now, with every merge precondition
#   (harness.github.publishing.read_pr, preconditions) for method, or None when no pull
#   request was opened. Network: reads GitHub.
def live(run_dir: Path, client, *, method: str = "", git_base: str = GITHUB_WEB) -> dict | None:
    records = journal(run_dir)
    pr = _last(records, "pr_opened")
    if pr is None:
        return None
    f = facts(run_dir)
    full = destination(f, git_base)
    read = read_pr(client, full, int(pr["number"]))
    methods = merge_methods(client.repo(full))
    pre = preconditions(read["raw"], str(pr.get("head_sha") or ""), method, methods,
                        read["checks"], read["reviews"])
    return {"pr": read["pr"], "checks": read["checks"], "reviews": read["reviews"],
            "preconditions": pre, "methods": methods}


# ------------------------------------------------------------------ carrying out a request

# Returns: The request's id: its own when it is one (_REQUEST_ID), else a new one.
def _request_id(req: dict) -> str:
    rid = str(req.get("request_id") or "")
    return rid if _REQUEST_ID.match(rid) else f"req-{int(time.time() * 1000)}-{os.getpid()}"


# Returns: The run's commit store, a bare repository Haskap owns (made when missing).
# Errors: PublishRefused ("internal") when it cannot be made.
def commit_store(run_dir: Path) -> Path:
    store = _folder(run_dir) / STORE
    if not (store / "HEAD").is_file():
        out = host_git.run(store.parent, "init", "-q", "--bare", str(store))
        if out.returncode:
            raise refuse(f"could not create the commit store: {out.stderr.strip()[:200]}",
                         "internal", "check the disk, then try again")
    if store.is_symlink() or not store.is_dir():
        raise refuse("the commit store is not a folder Haskap made", "internal",
                     "remove host/publish/commits.git, then try again")
    return store


# Makes the final commit in the commit store, or finds it there: the checked tree, the run's
# base as its parent, the message, by the connected account at the time the first request
# fixed. Read back and checked.
# Returns: The prepared record ({"final_commit", "identity", "epoch", "message", "parent",
#   "tree"}).
# Errors: PublishRefused: "no_identity", "identity_changed", "approval_mismatch",
#   "tree_mismatch", "internal".
def _prepare(run_dir: Path, f: dict, viewer, records: list[dict]) -> dict:
    cand, applied = f["candidate"], f["applied"]
    done = _last(records, "prepared", commit=applied["commit"])
    ident = git_identity.require((done or {}).get("identity"), viewer)
    fu = follow_up_of(f["settings"])
    if done is None:
        d = draft(run_dir, f)
        epoch = int(time.time())
        message = commit_message_of(d["commit_message"])
        parent = str(cand.get("base") or "")
        if not _SHA.fullmatch(parent):
            raise refuse("the run's base commit is not recorded, so the change cannot be put "
                         "on it", "internal", "run the task again on a Git repository")
        parents = [parent]
        if fu:
            # A follow-up round: on the pull request's head, whose tree the round started from;
            # one that brought the base in (a conflict fixed) also has the base's head as its
            # second parent, so GitHub sees the base merged.
            parents = [str(fu["head_sha"])] + ([str(fu["merge_base"])]
                                                if _SHA.fullmatch(str(fu.get("merge_base") or ""))
                                                else [])
        final = _predicted(applied["tree"], parents, message, ident, epoch)
        done = {"event": "prepared", "commit": applied["commit"], "tree": applied["tree"],
                "parent": parents[0], "parents": parents, "message": message,
                "identity": ident, "epoch": epoch, "final_commit": final}
    store = commit_store(run_dir)
    parents = list(done.get("parents") or [done["parent"]])
    if fu:
        _fetch_head(run_dir, store, fu, str(cand.get("base") or ""), str(cand.get("frozen") or ""))
        for extra in parents[1:]:
            _fetch_from_old(run_dir, store, fu, f"refs/haskap/base/{extra}", extra)
    final = done["final_commit"]
    have = git_identity.commit_facts(store, final)
    if not have:
        keep = f"refs/haskap/candidates/{applied['commit']}"
        got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                           "--end-of-options", str(cand["frozen"]),
                           f"refs/frozen/candidate:{keep}")
        if got.returncode:
            raise refuse(f"could not copy the checked change into the commit store: "
                         f"{got.stderr.strip()[:200]}", "internal", "try again")
        made = host_git.run(store, "-c", "commit.gpgSign=false", "commit-tree", done["tree"],
                            *[x for p in parents for x in ("-p", p)],
                            "-m", done["message"].rstrip("\n"),
                            extra_env=git_identity.commit_env(done["identity"],
                                                              f"@{int(done['epoch'])} +0000"))
        sha = made.stdout.strip()
        if made.returncode or not _SHA.fullmatch(sha):
            raise refuse(f"could not make the commit: {made.stderr.strip()[:200]}", "internal",
                         "try again")
        if sha != final:
            raise refuse(f"git made commit {sha[:12]}, not the predicted {final[:12]}",
                         "approval_mismatch", "try again")
        host_git.run(store, "update-ref", f"refs/haskap/final/{sha}", sha)
        have = git_identity.commit_facts(store, final)
    if have.get("tree") != applied["tree"]:
        raise refuse(f"commit {final[:12]} does not hold the checked tree", "tree_mismatch",
                     "nothing was published")
    if have.get("parents") != parents or have.get("message") != done["message"]:
        raise refuse(f"commit {final[:12]} is not the approved change on the run's base",
                     "approval_mismatch", "nothing was published")
    git_identity.refuse_other_author(have, done["identity"])
    if _last(records, "prepared", commit=applied["commit"]) is None:
        _append(run_dir, {k: v for k, v in done.items() if k != "ts"})
    return done


# Returns: The id git gives the commit with this tree, parents, message and author and committer
#   at epoch, UTC (harness.github.publishing.predicted_commit, for one or more parents).
def _predicted(tree: str, parents: list[str], message: str, identity: dict, epoch: int) -> str:
    if len(parents) == 1:
        return predicted_commit(tree, parents[0], message, identity, epoch)
    who = f"{identity['name']} <{identity['email']}> {int(epoch)} +0000"
    body = (f"tree {tree}\n" + "".join(f"parent {p}\n" for p in parents)
            + f"author {who}\ncommitter {who}\n\n{message}").encode("utf-8", "replace")
    return hashlib.sha1(b"commit %d\0" % len(body) + body).hexdigest()


# Copies ``ref`` (commit ``sha``) of the commit store of the run that pushed the pull request a
# follow-up round fixes (a sibling folder) into this run's store, unless it holds it already.
# Errors: PublishRefused ("internal") when it cannot be read.
def _fetch_from_old(run_dir: Path, store: Path, fu: dict, ref: str, sha: str) -> None:
    if git_identity.commit_facts(store, sha):
        return
    old = str(fu.get("run_id") or "")
    src = Path(run_dir).parent / old / HOST_DIR / PUBLISH / STORE
    if not old or "/" in old or old in (".", "..") or not (src / "HEAD").is_file():
        raise refuse("the commit store of the run that opened the pull request cannot be "
                     "read", "internal", "nothing was published")
    got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                       "--end-of-options", str(src), f"{ref}:refs/haskap/heads/{sha}")
    if got.returncode or not git_identity.commit_facts(store, sha):
        raise refuse(f"could not copy {sha[:12]} into the commit store: "
                     f"{got.stderr.strip()[:200]}", "internal", "nothing was published")


# Puts the head a follow-up round fixes into its commit store, from the commit store of the
# run that pushed it (a sibling folder), and checks that the round started from exactly that
# head's tree (its base, in its frozen candidate repository).
# Errors: PublishRefused ("internal", "approval_mismatch") when it cannot be read or differs.
def _fetch_head(run_dir: Path, store: Path, fu: dict, base: str, frozen: str) -> None:
    head = str(fu["head_sha"])
    if head == base and not git_identity.commit_facts(store, head):
        # A pull request the person pushed themselves (harness.ui.before_merge): the round began
        # from that very commit, which its frozen candidate holds as its parent.
        got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                           "--end-of-options", frozen or "/nonexistent",
                           f"refs/frozen/candidate:refs/haskap/heads/{head}")
        if got.returncode:
            raise refuse(f"could not copy {head[:12]} into the commit store: "
                         f"{got.stderr.strip()[:200]}", "internal", "nothing was published")
    _fetch_from_old(run_dir, store, fu, f"refs/haskap/final/{head}", head)
    # (A round gone back in after its fix was pushed goes on top of that fix, and began where the fix did:
    # harness.host.go_back.)
    had = host_git.run(store, "rev-parse", "--verify", "--quiet", f"{fu.get('began') or head}^{{tree}}")
    began = host_git.run(frozen or "/nonexistent", "rev-parse", "--verify", "--quiet",
                         f"{base}^{{tree}}")
    if had.returncode or began.returncode or had.stdout.strip() != began.stdout.strip():
        raise refuse(f"this round did not start from pull request #{fu.get('number')}'s head "
                     f"{head[:12]}", "approval_mismatch", "nothing was published")


# Records one completed step as a host_published event in the run's audit log.
# Only to a log that exists (the run's own), never through a link.
def _audit_event(run_dir: Path, action: str, **fields) -> None:
    from harness.record import events
    from harness.record.audit import AuditLog

    path = Path(run_dir) / "audit.jsonl"
    if path.is_symlink() or not path.is_file():
        return
    log = AuditLog(Path(run_dir).parent, Path(run_dir).name)
    try:
        log.record(events.HostPublished(action=action, **fields))
    finally:
        log.close()


# Carries out one publishing request of the person on the run in run_dir.
# Inputs: req {"action" (push | open_pr | mark_ready | merge), "confirm": true, "request_id",
#   "commit" (the approved commit the person saw), "branch" (push and open_pr: the head
#   branch, default the approved branch's name), "accept_stale_base" (the base head the
#   person accepts publishing against), "title" and "body" (open_pr: exactly what is
#   published), "draft" (open_pr), "method" (merge), "title" and "message" (merge: the merge
#   commit's or squash's message, default the drafted one: change_message.merge_text),
#   "acknowledge_unknown" (merge: the unknowns accepted), "delete_branch" (merge)}; client a GitHubClient; token the GitHub
#   token for the push; git_base where git pushes (GitHub, or a test's stand-in); by who
#   asks.
# Returns: {"ok": True, "action", "repeated", "record", "view"}.
# Errors: PublishRefused (nothing was sent for the refused step) and GitHubError; each is
#   recorded as a "failed" journal record.
def act(run_dir: Path, req: dict, *, client, token: str | None, git_base: str = GITHUB_WEB,
        by: str = "the person") -> dict:
    run_dir = Path(run_dir)
    req = req if isinstance(req, dict) else {}
    action = str(req.get("action") or "")
    if action not in ACTIONS:
        raise refuse(f"choose one of {', '.join(ACTIONS)}", "input")
    if req.get("confirm") is not True:
        raise refuse("each publishing step is done only when you confirm it", "input",
                     "confirm the step")
    rid = _request_id(req)
    with _locked(run_dir):
        records = journal(run_dir)
        prior = next((r for r in records if r.get("request_id") == rid
                      and r.get("event") == FINAL_EVENT[action]), None)
        if prior is not None:
            return {"ok": True, "action": action, "repeated": True, "record": prior,
                    "view": view(run_dir, git_base=git_base)}
        _append(run_dir, {"event": "requested", "request_id": rid, "action": action,
                          "by": by[:80], **{k: req.get(k) for k in (
                              "commit", "branch", "draft", "method", "accept_stale_base",
                              "acknowledge_unknown", "delete_branch") if k in req},
                          **({"text_sha256": text_sha256(str(req.get("title") or ""),
                                                         str(req.get("body") or ""))}
                             if action == "open_pr" else {})})
        try:
            if client is None:
                raise refuse("GitHub is not connected", "auth", "connect GitHub, then retry")
            rec = _carry_out(run_dir, req, action, rid, client=client, token=token,
                             git_base=git_base)
        except GitHubError as exc:
            _append(run_dir, {"event": "failed", "request_id": rid, "action": action,
                              "kind": exc.kind, "error": redact(str(exc), token)[:1000],
                              "recovery": exc.recovery,
                              **({"base_head": exc.base_head}
                                 if getattr(exc, "base_head", "") else {})})
            raise
    return {"ok": True, "action": action, "repeated": False, "record": rec,
            "view": view(run_dir, git_base=git_base)}


# The checks and steps of one request (act, under the lock).
# Returns: The journal record of the step done.
def _carry_out(run_dir: Path, req: dict, action: str, rid: str, *, client, token, git_base):
    f = facts(run_dir)
    why = _not_publishable(run_dir, f)
    if why:
        raise refuse(f"nothing was published: {why}", "not_publishable")
    want = str(req.get("commit") or "")
    if want != f["applied"]["commit"]:
        raise refuse(f"you asked to publish {want[:12] or 'no commit'}, and the approved change "
                     f"is {f['applied']['commit'][:12]}", "candidate_changed",
                     "reload the run and decide again")
    full = destination(f, git_base)
    if not full:
        raise refuse("this project has no GitHub origin, so nothing can be published; the "
                     f"change is on the local branch {f['applied']['branch']}", "no_destination")
    records = journal(run_dir)
    if action in ("push", "open_pr"):
        return _push_and_open(run_dir, f, req, action, rid, full, records, client=client,
                              token=token, git_base=git_base)
    pr = _last(records, "pr_opened")
    if pr is None:
        raise refuse("no pull request was opened for this run", "no_pr",
                     "open the pull request first")
    if action == "mark_ready":
        return _mark_ready(run_dir, pr, rid, full, client)
    return _merge(run_dir, pr, req, rid, full, client)


# Pushes the final commit to the head branch (a push, or the first part of open_pr), then for
# open_pr adopts this run's open pull request on it or opens one with the approved text.
def _push_and_open(run_dir, f, req, action, rid, full, records, *, client, token, git_base):
    fu = follow_up_of(f["settings"])
    if fu:
        return _push_follow_up(run_dir, f, fu, action, rid, full, records, client=client,
                               token=token, git_base=git_base)
    branch = str(req.get("branch") or f["applied"]["branch"])
    bad = branches.problem(branch)
    if bad:
        raise refuse(bad, "branch_ineligible", "choose another branch name")
    repo = client.repo(full)
    viewer = client.viewer()
    if not repo.can_push:
        raise refuse(f"@{viewer.login} cannot push to {full}", "permission",
                     "use a token with write access to this repository")
    base = repo.default_branch
    if branch == base:
        raise refuse(f"{branch} is the repository's default branch; the change goes on a "
                     "branch of its own and a pull request", "branch_ineligible",
                     "choose another branch name")
    prepared = _prepare(run_dir, f, viewer, records)
    final, parent = prepared["final_commit"], prepared["parent"]
    pushed = _last(records, "pushed", branch=branch, final_commit=final)
    if pushed is None:
        relation = client.base_is_on(full, base, parent)
        if relation == "missing":
            raise refuse(f"the run's base commit {parent[:12]} is not on GitHub", "base_missing",
                         "push the commit the run started from (or run the task again on "
                         f"{base} as GitHub has it)")
        if relation == "not_contained":
            raise refuse(f"the run's base commit is not on {base}", "base_elsewhere",
                         "the pull request would carry commits nobody checked; run the task "
                         f"again from {base}")
        fresh = freshness(SimpleNamespace(base_sha=parent), client, full, base)
        if not fresh["fresh"] and str(req.get("accept_stale_base") or "") != fresh["head_sha"]:
            stale = refuse(f"{base} has moved {fresh['ahead_by']} commit(s) past the base "
                           f"Haskap's checks ran on ({parent[:12]} -> "
                           f"{fresh['head_sha'][:12]})", "stale_base",
                           "decide again: publish against the new head, which the checks did "
                           "not see, or run the task again on it")
            stale.base_head = fresh["head_sha"]
            raise stale
        remote = client.branch_sha(full, branch)
        if remote not in (None, final):
            raise refuse(f"{full} already has a branch {branch} holding other work; it is not "
                         "overwritten", "branch_taken", "choose another branch name")
        if remote is None:
            client.check_connection()
            out = host_git.run(commit_store(run_dir), "push", "--porcelain", "--no-verify",
                               git_url(full, base=git_base), f"{final}:refs/heads/{branch}",
                               extra_env=git_auth_env(token) if token else None)
            if out.returncode:
                raise push_failed(out, branch, token)
            if client.branch_sha(full, branch) != final:
                raise refuse(f"GitHub does not show {final[:12]} on {branch} after the push",
                             "api", "retry; nothing is pushed twice")
        pushed = _append(run_dir, {"event": "pushed", "request_id": rid, "repo": full,
                                   "branch": branch, "final_commit": final, "base": base,
                                   "base_head": fresh["head_sha"], "base_fresh": fresh["fresh"],
                                   "reused": remote == final, "identity": prepared["identity"]})
        _audit_event(run_dir, "push", repo=full, branch=branch, commit=final)
    if action == "push":
        return pushed
    title, body = str(req.get("title") or ""), str(req.get("body") or "")
    if not title.strip() or len(title) > MAX_TITLE or len(body) > MAX_BODY:
        raise refuse(f"a pull request needs a title of at most {MAX_TITLE} characters and a "
                     f"description of at most {MAX_BODY}", "input")
    mine = [r for r in records if r.get("event") == "pr_opened" and r.get("branch") == branch]
    pr = client.open_pull_for(full, branch)
    adopted = pr is not None
    if pr is not None:
        why = pr_not_ours(pr, full=full, head=branch, sha=final, base=base, recorded=mine)
        if why:
            raise refuse(f"{full} already has an open pull request from {branch} "
                         f"(#{pr.get('number')}) that is not this one: {why}", "pr_mismatch",
                         f"close or retarget #{pr.get('number')} on GitHub, then retry")
    else:
        client.check_connection()
        try:
            pr = client.create_pull(full, head=branch, base=base, title=title, body=body,
                                    draft=bool(req.get("draft", True)))
        except GitHubError as exc:
            if exc.kind in ("network", "rate_limit", "auth", "disconnected", "permission",
                            "draft_unsupported"):
                raise
            raise GitHubError(f"the branch is pushed, but GitHub did not open the pull "
                              f"request: {exc}", status=exc.status, kind="pr_create_failed",
                              recovery="retry: the push is reused and an open pull request "
                                       "on the branch is adopted, never duplicated") from None
        why = pr_not_ours(pr, full=full, head=branch, sha=final, base=base, recorded=[])
        if why:
            raise refuse(f"GitHub opened #{pr.get('number')}, but {why}", "pr_mismatch",
                         "read the pull request on GitHub before going on")
        if pr.get("title") != title or (pr.get("body") or "") != body:
            raise refuse(f"pull request #{pr.get('number')} does not hold the approved title "
                         "and description", "approval_mismatch",
                         "correct it on GitHub, or close it and open it again")
    rec = _append(run_dir, {"event": "pr_opened", "request_id": rid, "repo": full,
                            "branch": branch, "base": base, "number": pr.get("number"),
                            "url": pr.get("html_url"), "node_id": pr.get("node_id"),
                            "draft": bool(pr.get("draft")), "head_sha": final,
                            "title": pr.get("title"), "adopted": adopted,
                            "text_sha256": text_sha256(title, body)})
    _audit_event(run_dir, "open_pr", repo=full, branch=branch, commit=final,
                 number=int(pr.get("number") or 0), url=str(pr.get("html_url") or ""))
    return rec


# How long GitHub is given to show a pushed commit on its pull request: the seconds between reads.
HEAD_WAITS = (1, 1, 2, 3, 5, 8, 10)


# A follow-up round's push and open_pr: its final commit pushed to the pull request's branch as
# a fast-forward from the head it fixes (only while GitHub shows the branch there; a branch
# that moved is never overwritten), then that same pull request adopted, its words unchanged.
def _push_follow_up(run_dir, f, fu, action, rid, full, records, *, client, token, git_base):
    branch, number = str(fu["branch"]), int(fu.get("number") or 0)
    if fu.get("repo") and fu["repo"] != full:
        raise refuse(f"pull request #{number} is on {fu['repo']}, not {full}", "pr_mismatch",
                     "nothing was published")
    repo = client.repo(full)
    viewer = client.viewer()
    if not repo.can_push:
        raise refuse(f"@{viewer.login} cannot push to {full}", "permission",
                     "use a token with write access to this repository")
    prepared = _prepare(run_dir, f, viewer, records)
    final = prepared["final_commit"]
    pushed = _last(records, "pushed", branch=branch, final_commit=final)
    if pushed is None:
        remote = client.branch_sha(full, branch)
        if remote not in (fu["head_sha"], final):
            raise refuse(f"{branch} on GitHub is no longer at {str(fu['head_sha'])[:12]}, the head "
                         "this round fixed; it is not overwritten", "branch_taken",
                         "read the pull request on GitHub, then ask for another round")
        if remote != final:
            client.check_connection()
            out = host_git.run(commit_store(run_dir), "push", "--porcelain", "--no-verify",
                               git_url(full, base=git_base), f"{final}:refs/heads/{branch}",
                               extra_env=git_auth_env(token) if token else None)
            if out.returncode:
                raise push_failed(out, branch, token)
            if client.branch_sha(full, branch) != final:
                raise refuse(f"GitHub does not show {final[:12]} on {branch} after the push",
                             "api", "retry; nothing is pushed twice")
        pushed = _append(run_dir, {"event": "pushed", "request_id": rid, "repo": full,
                                   "branch": branch, "final_commit": final,
                                   "base": str(fu.get("base_branch") or ""),
                                   "follow_up": number, "fixes": fu["head_sha"],
                                   "reused": remote == final, "identity": prepared["identity"]})
        _audit_event(run_dir, "push", repo=full, branch=branch, commit=final)
    if action == "push":
        return pushed
    # GitHub shows a pull request at its old head for a moment after a push to its branch.
    for wait in (*HEAD_WAITS, None):
        pr = client.open_pull_for(full, branch)
        if pr is None or int(pr.get("number") or 0) != number:
            raise refuse(f"pull request #{number} is no longer open on {branch}", "pr_closed",
                         "the fix is pushed to the branch; open a pull request for it on GitHub")
        if str((pr.get("head") or {}).get("sha") or "") != str(fu["head_sha"]):
            break
        if wait is None:
            raise refuse(f"GitHub does not show {final[:12]} on pull request #{number} yet",
                         "api", "retry in a moment; nothing is pushed twice")
        time.sleep(wait)
    why = pr_not_ours(pr, full=full, head=branch, sha=final,
                      base=str(fu.get("base_branch") or (pr.get("base") or {}).get("ref") or ""),
                      recorded=[])
    if why:
        raise refuse(f"pull request #{number} is not the one this round fixed: {why}",
                     "pr_mismatch", "read the pull request on GitHub before going on")
    rec = _append(run_dir, {"event": "pr_opened", "request_id": rid, "repo": full,
                            "branch": branch, "base": str((pr.get("base") or {}).get("ref") or ""),
                            "number": number, "url": pr.get("html_url"),
                            "node_id": pr.get("node_id"), "draft": bool(pr.get("draft")),
                            "head_sha": final, "title": pr.get("title"), "adopted": True,
                            "follow_up": True})
    return rec


# Marks the run's draft pull request ready for review, only while it is open, a draft and at
# the approved head.
def _mark_ready(run_dir, pr_rec, rid, full, client):
    n, sha = int(pr_rec["number"]), str(pr_rec["head_sha"])
    pr = client.pull(full, n)
    head = str((pr.get("head") or {}).get("sha") or "")
    if pr.get("state") != "open" or pr.get("merged"):
        raise refuse(f"#{n} is {'merged' if pr.get('merged') else pr.get('state')}",
                     "pr_closed", "nothing was changed")
    if head != sha:
        raise refuse(f"#{n} is at {head[:12]}, not the approved {sha[:12]}", "head_moved",
                     "read the new head before marking it ready")
    if pr.get("draft"):
        client.check_connection()
        done = client.mark_ready(str(pr.get("node_id") or pr_rec.get("node_id") or ""))
        if done.get("draft"):
            raise refuse(f"GitHub still shows #{n} as a draft", "api", "retry")
    rec = _append(run_dir, {"event": "pr_marked_ready", "request_id": rid, "repo": full,
                            "number": n, "head_sha": sha, "was_ready": not pr.get("draft")})
    _audit_event(run_dir, "mark_ready", repo=full, branch=str(pr_rec.get("branch") or ""),
                 commit=sha, number=n, url=str(pr_rec.get("url") or ""))
    return rec


# Merges the run's pull request when every merge precondition holds.
def _merge(run_dir, pr_rec, req, rid, full, client):
    n, sha = int(pr_rec["number"]), str(pr_rec["head_sha"])
    method = str(req.get("method") or "")
    if method not in MERGE_METHODS:
        raise refuse(f"choose a merge method: {', '.join(MERGE_METHODS)}", "input")
    if str(req.get("head") or sha) != sha:
        raise refuse("the head you asked to merge is not the approved commit", "head_moved",
                     "reload the run and decide again")
    methods = merge_methods(client.repo(full))
    read = read_pr(client, full, n)
    raw = read["raw"]
    if raw.get("merged") and (raw.get("head") or {}).get("sha") == sha:
        rec = _append(run_dir, {"event": "merged", "request_id": rid, "repo": full,
                                "number": n, "method": method, "head_sha": sha,
                                "merge_sha": str(raw.get("merge_commit_sha") or ""),
                                "observed": True})
        return rec
    if read["pr"]["base"] != pr_rec.get("base"):
        raise refuse(f"#{n} now targets {read['pr']['base']}, not {pr_rec.get('base')}",
                     "approval_mismatch", "read the pull request again before merging")
    pre = preconditions(raw, sha, method, methods, read["checks"], read["reviews"])
    acked = {str(x) for x in (req.get("acknowledge_unknown") or [])
             if isinstance(req.get("acknowledge_unknown"), list)}
    for p in pre:
        if p["ok"] is False or (p["ok"] is None and p["name"] == "conflicts"):
            raise refuse(f"#{n} cannot be merged: {p['why']}", p["kind"],
                         {"mergeable_unknown": "retry in a moment",
                          "head_moved": "only the approved commit is merged"}.get(
                              p["kind"], "resolve it on GitHub, then ask to merge again"))
    unknown = [p for p in pre if p["ok"] is None and p.get("unknown")
               and p["unknown"] not in acked]
    if unknown:
        raise refuse(f"#{n} cannot be merged: GitHub did not show "
                     + "; ".join(f"{p['unknown'].replace('_', ' ')} ({p['why']})"
                                 for p in unknown), "precondition_unknown",
                     "find out on GitHub, then ask again acknowledging exactly what stays "
                     "unknown, or leave it unmerged")
    # The merge commit's or squash's message: the person's from the card, else the drafted one
    # (harness.host.change_message.merge_text); a rebase keeps each commit's own.
    words = {"title": "", "body": ""}
    if method != "rebase":
        words = change_message.merge_text(run_dir, n)
        if str(req.get("title") or "").strip():
            words = {"title": " ".join(str(req["title"]).split())[:MAX_MERGE_TITLE],
                     "body": change_message.wrap(str(req.get("message") or ""))[:MAX_BODY]}
    client.check_connection()
    res = client.merge_pull(full, n, method=method, sha=sha, title=words["title"],
                            message=words["body"])
    if not res.get("merged"):
        raise refuse(f"GitHub did not merge #{n}: {res.get('message') or 'no reason given'}",
                     "not_mergeable", "read the pull request on GitHub")
    rec = _append(run_dir, {"event": "merged", "request_id": rid, "repo": full, "number": n,
                            "method": method, "head_sha": sha,
                            "merge_sha": str(res.get("sha") or ""), "observed": False,
                            "preconditions": pre, "commit_title": words["title"],
                            "commit_message": words["body"]})
    _audit_event(run_dir, "merge", repo=full, branch=str(pr_rec.get("branch") or ""),
                 commit=sha, number=n, url=str(pr_rec.get("url") or ""), method=method)
    if req.get("delete_branch") is True and pr_rec.get("branch"):
        client.delete_branch(full, str(pr_rec["branch"]))
        _append(run_dir, {"event": "branch_deleted", "request_id": rid, "repo": full,
                          "branch": pr_rec["branch"]})
    return rec
