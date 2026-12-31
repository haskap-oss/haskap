# harness/ui/run_finish.py
# Purpose: How a run ends in its conversation: one card per scenario, each with one clear first
#   button, and the simple finish, one card that changes in place (Done with Approve and Ask for
#   changes; Approved, the pull request open and GitHub's checks running; Ready, with Merge;
#   failed a check, someone asked for changes or a merge conflict, with Fix it and Show me;
#   merged). Approve opens the pull request through the existing publishing
#   (harness.host.publish) unless Settings says otherwise; Haskap then watches the pull request's
#   checks, reviews and mergeability through the GitHub connection, on an interval with backoff,
#   only while it is open, changing the same card, keeping its state in the conversation's ledger
#   and honouring a standing "merge it when it's green". Fix it runs a small follow-up round that
#   pushes to the same pull request with what GitHub said. Nothing is posted to GitHub without the
#   person's press, except what a standing request asked for. A repository whose changes go through a
#   saved workflow before they are merged is held at Ready until it finished (harness.ui.before_merge).
# Used by: harness.ui.host_runs (view parts, listing, routes), harness.voice.call_actions (the
#   card's presses said on a voice call: act, opens_pr), harness.ui.entries_routes
#   (GET/POST /api/finish-settings), page/run_cards.js, page/running_settings.js,
#   tests/ui/test_run_finish.py and the browser tests of the cards.
#
# Kept per run, in the window's folder for it (harness.ui.host_runs._ui_dir):
#   finish.json     the person's presses on the card: {"approved_at", "open_pr" (Approve opens
#                   the pull request), "request_id", "error", "recovery", "left_at" (Stop here),
#                   "merge_error", "outdated" (a round of the workflow before a merge whose pull
#                   request moved on: harness.ui.before_merge)}
#   scheduled.json  a resume or a new round to start at a time (Go on at <reset time>):
#                   {"at", "do": resume | rerun, "said"}
# Kept in the run's publishing folder (harness.host.publish WATCH): watch.json, the pull request
#   as last read: {"number", "url", "repo", "branch", "base", "head_sha", "phase" (pending |
#   draft | review | ready | failed | changes | conflict | merged | closed | fixing), "checks":
#   {"total", "done", "failed": [{"name", "url", "summary"}]}, "changes": [{"who", "body",
#   "url"}], "comments" (open review comments, read while it is ready, waits for a review or is
#   asked for changes: [{"who", "path", "line", "body", "url"}]), "methods" and "message" (the
#   Ready card's merge), "unknowns", "all_ok", "read_at", "next_at", "interval", "error",
#   "errors", "merged_by" (you | standing), "standing" (the request's words), "fix_run", "went_on"
#   (that round is another attempt at this one, gone back in: harness.ui.go_back),
#   "follow_up", "before" (the workflow before its merge: harness.ui.before_merge)}.
# Settings: <config dir>/finish.json {"open_pr": bool (When you approve, open a pull request;
#   on unless turned off), "merge_methods": {repository: the merge method last used there}}.
#
# Routes: POST /api/entry-runs/<id>/finish {"action": approve | merge | fix | leave | rerun |
#   schedule | switch | retry_open | before_run {confirmed} | before_skip, ...}; GET and POST /api/finish-settings.

from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from pathlib import Path

from harness.ui.words import tr

SETTINGS = "finish.json"
INTENT = "finish.json"
SCHEDULED = "scheduled.json"
# How often an open pull request is read: first after FIRST_POLL seconds, then each read that
# finds nothing new waits half as long again, up to MAX_POLL while GitHub's checks run and
# WAIT_POLL while it waits for the person; a read that fails waits twice as long, up to
# ERROR_POLL.
FIRST_POLL = 15.0
MAX_POLL = 300.0
WAIT_POLL = 900.0
ERROR_POLL = 1800.0
# How long after a push GitHub may show a pull request as ready while it lists none of its checks yet:
# GitHub Actions adds them some seconds later. Until then one with none counts as still being checked.
CHECKS_APPEAR = 30.0
# How often the watcher wakes to see what is due, in seconds.
TICK = 1.0
# The most characters of what GitHub said that a Fix it round's writing step is given.
MAX_FIX_NOTE = 6000
# Where a note from Haskap starts in a step's task (a later round replaces it).
NOTE_MARK = "\n\n## From Haskap: "
# The phases in which the pull request waits for the person (read slowly).
WAITING = ("ready", "failed", "changes", "conflict", "review", "draft")
# The phases after which nothing more is read.
DONE = ("merged", "closed", "fixing")
# A standing request that asks for a merge once the checks pass.
MERGE_GREEN = re.compile(r"\bmerge\b.*\b(green|checks?\s+(all\s+)?pass(es|ed)?|passes|passing)\b",
                         re.IGNORECASE)
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
# One lock per run, re-entrant: the watcher's advance (and its poll) and the person's Open pull
# request, Merge and Fix it each read the run's watch.json, ask GitHub, then write it. Under its
# run's lock none of them writes back a watch another changed meanwhile: a poll begun before Fix
# it no longer puts "fixing" back to "failed", and two callers never open the pull request at once.
_RUN_LOCKS: dict[str, threading.RLock] = {}
_RUN_LOCKS_MU = threading.Lock()


# Returns: run rid's lock, made on first use.
def _run_lock(rid: str) -> threading.RLock:
    with _RUN_LOCKS_MU:
        return _RUN_LOCKS.setdefault(str(rid), threading.RLock())


# Wraps fn(state, rid, ...) so that it runs holding run rid's lock (_run_lock).
# Returns: the wrapped function.
def _per_run(fn):
    import functools

    @functools.wraps(fn)
    def locked(state, rid, *args, **kwargs):
        with _run_lock(rid):
            return fn(state, rid, *args, **kwargs)
    return locked


def _read(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data) -> None:
    from harness.host import run_files

    run_files.write_json(Path(path), data)


# Removes a run's scheduled round (SCHEDULED in its folder of this window's files), through
#   harness.host.run_files: the UI writes nothing itself.
def _unschedule(state, rid: str) -> None:
    from harness.host import run_files

    with contextlib.suppress(OSError):
        run_files.discard(_ui(state, rid) / SCHEDULED)


def _now() -> float:
    return time.time()


# Returns: The language in force (harness.runtime.language), "en" when it cannot be read: a
#   sentence kept for later is kept per language.
def _language() -> str:
    try:
        from harness.runtime import language

        return language.current()
    except Exception:  # noqa: BLE001 - English as written
        return "en"


# ------------------------------------------------------------------ settings

# Returns: The finish settings: {"open_pr": whether Approve opens the pull request}.
def settings() -> dict:
    from harness.runtime import private_json

    got = _read(private_json.config_dir() / SETTINGS)
    return {"open_pr": not (isinstance(got, dict) and got.get("open_pr") is False)}


# Returns: The merge method last used on repository ``full`` ("" when none).
def remembered_method(full: str) -> str:
    from harness.runtime import private_json

    got = _read(private_json.config_dir() / SETTINGS)
    by = got.get("merge_methods") if isinstance(got, dict) else None
    return str(by.get(full) or "") if isinstance(by, dict) else ""


# Keeps ``method`` as the one to offer first on repository ``full``.
def remember_method(full: str, method: str) -> None:
    from harness.runtime import private_json

    with private_json.locked("finish.lock"):
        got = _read(private_json.config_dir() / SETTINGS)
        got = got if isinstance(got, dict) else {"version": 1}
        by = got.get("merge_methods") if isinstance(got.get("merge_methods"), dict) else {}
        private_json.write_json(private_json.config_dir() / SETTINGS,
                                {**got, "merge_methods": {**by, full: method}})


# Saves the finish settings from body {"open_pr": bool}.
# Returns: (200, {"ok", "settings"}) or (400, {"error"}).
def save_settings(body) -> tuple[int, dict]:
    from harness.runtime import private_json

    if not isinstance(body, dict) or not isinstance(body.get("open_pr"), bool):
        return 400, {"error": tr("Say whether Approve opens a pull request.")}
    with private_json.locked("finish.lock"):
        got = _read(private_json.config_dir() / SETTINGS)
        keep = {"merge_methods": got["merge_methods"]} if isinstance(got, dict) and isinstance(
            got.get("merge_methods"), dict) else {}
        private_json.write_json(private_json.config_dir() / SETTINGS,
                                {"version": 1, "open_pr": body["open_pr"], "saved_at": _now(),
                                 **keep})
    return 200, {"ok": True, "settings": settings()}


# ------------------------------------------------------------------ a run's facts

def _ui(state, rid: str) -> Path:
    from harness.ui import host_runs

    return host_runs._ui_dir(state, rid)


def _folder(state, rid: str) -> Path | None:
    from harness.ui import host_runs

    return host_runs.run_dir(state, rid)


def _intent(state, rid: str) -> dict:
    got = _read(_ui(state, rid) / INTENT)
    return got if isinstance(got, dict) else {}


def _set_intent(state, rid: str, **fields) -> dict:
    got = {**_intent(state, rid), **fields}
    _write(_ui(state, rid) / INTENT, got)
    return got


def _audit(folder: Path) -> list[dict]:
    from harness.record.jsonl import read_steps

    try:
        return [r for r in read_steps(Path(folder) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


def _first(text, n: int = 240) -> str:
    line = next((ln.strip() for ln in str(text or "").splitlines() if ln.strip()), "")
    return line if len(line) <= n else line[:n - 1] + "…"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


# Returns: "a", "a and b", "a, b and c".
def _and(items: list[str]) -> str:
    items = [x for x in items if x]
    return items[0] if len(items) == 1 else tr("{items} and {last}", items=", ".join(items[:-1]),
                                               last=items[-1]) \
        if items else ""


# Returns: The name a run is said by on its card: its plan's title, else its entry's name.
def _title(v: dict) -> str:
    return str(((v.get("plan") or {}).get("title")) or ((v.get("entry") or {}).get("name"))
               or "")


# Returns: The name of node ``nid`` of the run's flow (v["flow"]), else the id.
def _step_name(v: dict, nid: str) -> str:
    s = next((x for x in v.get("flow") or [] if x.get("id") == nid), None)
    if s:
        return tr("your decision") if s.get("type") == "person" else str(s.get("entry")
                                                                         or s.get("label") or nid)
    return tr("Haskap's checks") if nid == "check" else nid


# Returns: What a decision the run waits for is: {"kind": "step", "next" (the step it goes on
#   to)} when steps still follow it (the approval mode asks before a step), {"kind": "route"}
#   for one of a route that runs beside others, or where their work is brought together (the run
#   goes on after it, so it keeps nothing yet), else {"kind": "finish"} (the end of the run: the
#   simple finish's Done).
def decision_of(v: dict) -> dict | None:
    if v.get("state") != "waiting" or v.get("reason") != "person":
        return None
    node = str((v.get("status") or {}).get("node") or "")
    flow = v.get("flow") or []
    at = next((k for k, s in enumerate(flow) if s.get("id") == node), -1)
    after = [s for s in flow[at + 1:] if s.get("type") in ("entry", "agent", "extracted")] \
        if at >= 0 else []
    if after:
        return {"kind": "step", "next": str(after[0].get("label") or after[0].get("entry")
                                            or after[0].get("id"))}
    # (A routes node is none of the steps the person counts.)
    if node and flow and (at < 0 or flow[at].get("route")):
        return {"kind": "route"}
    return {"kind": "finish"}


# Returns: The person's last decision on the run (approve | revise | reject), from its
#   records, or "".
def _last_decision(folder: Path) -> str:
    rows = [r for r in _audit(folder) if r.get("event") == "host_step"
            and r.get("node_type") == "person"]
    out = str((rows[-1] if rows else {}).get("outcome") or "")
    return {"accept": "approve"}.get(out, out)


# Returns: Why an approval could not be applied (harness.host.graph records it as a reject with
#   "<who> chose approve, but the change was not applied: <why>"), or "" when the last
#   decision was not an approval that failed so.
def _approval_not_applied(folder: Path) -> str:
    rows = [r for r in _audit(folder) if r.get("event") == "host_step"
            and r.get("node_type") == "person"]
    detail = str((rows[-1] if rows else {}).get("detail") or "")
    mark = ", but the change was not applied: "
    return detail.split(mark, 1)[1].strip() if mark in detail else ""


# ------------------------------------------------------------------ the Done sentence

_SUMMARY: dict[str, tuple[str, dict]] = {}
# The gate's checks a person does not know by name: said after the others, or only counted.
QUIET_CHECKS = frozenset({"efficacy", "fail to pass", "denylist paths", "protected files",
                          "max diff files", "max diff lines", "verdict freshness",
                          "reviewer coverage", "test change analysis", "dependency scan"})


# Returns: What a check is called in a sentence ("required_check:tests" -> "tests").
def _check_name(check: str) -> str:
    # Split and joined, not str.replace: the UI's read-only AST test takes any .replace() call
    # for Path.replace.
    name = " ".join("".join(str(check or "").split("required_check:")).split("_")).strip()
    return tr("the build") if name == "build" else tr("tests") if name == "tests" \
        else tr("the lint") if name == "lint" else name


# Returns: {"fixes": {"number", "kind" (check | review | comments | conflict, or "" when not
#   recorded), "name" (the failed check's), "who" (the reviewer), "n" (how many comments)}} for
#   a round that fixes a pull request (Fix it), else {}.
def _fixes(state, rid: str, folder: Path) -> dict:
    from harness.host import publish

    started = _read(_ui(state, rid) / "started.json")
    got = started.get("fixes") if isinstance(started, dict) else None
    if isinstance(got, dict) and got.get("number"):
        return {"fixes": {"number": int(got["number"]), "kind": str(got.get("kind") or ""),
                          "name": str(got.get("name") or ""), "who": str(got.get("who") or ""),
                          "n": int(got.get("n") or 0)}}
    fu = publish.follow_up_of(_read(Path(folder) / "host" / "run.json") or {})
    return {"fixes": {"number": int(fu["number"]), "kind": ""}} if fu and fu.get("number") \
        else {}


# Returns: The Done card's facts of run ``folder`` (view ``v``): {"title", "changed": {"files",
#   "added", "removed"} or None, "made" (its deliverables' names, for a run that changed no
#   code), "checks" (one sentence), "review" (one sentence, or ""), "all_passed"}. Cached
#   while its records do not change.
def summary(folder: Path, v: dict) -> dict:
    try:
        st = (Path(folder) / "audit.jsonl").stat()
        sig = f"{st.st_size}:{st.st_mtime_ns}:{_language()}"
    except OSError:
        sig = ""
    got = _SUMMARY.get(str(folder))
    if got and got[0] == sig and sig:
        return got[1]
    out = _summary(folder, v)
    if len(_SUMMARY) > 200:
        _SUMMARY.clear()
    _SUMMARY[str(folder)] = (sig, out)
    return out


def _summary(folder: Path, v: dict) -> dict:
    from harness.host import deliverables, needs_you
    from harness.host.needs_you import suite_name

    changed, made = None, []
    with contextlib.suppress(Exception):    # a change that cannot be read is not said
        ch = deliverables.change_of(folder)
        files = ch.get("files") or []
        if files:
            changed = {"files": len(files), "added": int(ch.get("added") or 0),
                       "removed": int(ch.get("removed") or 0)}
    if changed is None:
        with contextlib.suppress(Exception):
            for g in deliverables.of_run(folder)["groups"]:
                made += [str(d["name"]) for d in g["deliverables"] if not d.get("pending")]
    ok, bad = [], []
    record = needs_you._candidate(Path(folder))
    for f in record.get("findings") or ():
        if not isinstance(f, dict) or f.get("check") in ("human_approval", "reviewer_consensus"):
            continue
        suites = record.get("suites") if f.get("check") == "required_check:tests" else None
        for s in suites or ():      # each by name, when more than the project's own ran
            (ok if s.get("passed") and not s.get("collected_nothing") else bad).append(suite_name(s))
        if not suites:
            (ok if f.get("passed") else bad).append(_check_name(str(f.get("check"))))
    review, review_bad = "", False
    latest: dict[tuple, dict] = {}
    for r in _audit(folder):
        if r.get("event") == "host_result_check":
            latest[(r.get("node"), r.get("check"))] = r
    for r in latest.values():
        check, status = str(r.get("check") or ""), str(r.get("status") or "")
        if check == "review":
            who = str(r.get("model") or "").split("/")[-1]
            found = [str(i.get("finding")) for i in r.get("items") or ()
                     if isinstance(i, dict) and i.get("finding")]
            name = tr("Reviewer ({model})", model=who) if who else tr("The reviewer")
            if status == "passed":
                first = _first(found[0], 200 if len(found) == 1 else 160) if found else ""
                # (A suggestion's own closing full stop is the sentence's.)
                said = first.removesuffix(".")
                review = tr("{reviewer} passed it with one small suggestion: {suggestion}.",
                            reviewer=name, suggestion=said) if len(found) == 1 else tr(
                    "{reviewer} passed it with {n} small suggestions, the first: {suggestion}.",
                    reviewer=name, n=len(found), suggestion=said) if found else tr(
                    "{reviewer} passed it.", reviewer=name)
                review_bad = "did not pass" in first
            elif status in ("failed", "blocked"):
                review = tr("{reviewer} did not pass it: {finding}.", reviewer=name,
                            finding=_first(found[0], 200)) if found else tr(
                    "{reviewer} did not pass it.", reviewer=name)
                review_bad = True
            elif status == "not_reviewed":
                review = tr("No model of another family was connected to review it.")
                review_bad = False
            continue
        name = _step_name(v, str(r.get("node") or "")) if check == "findings" \
            else tr("the quotations") if check == "quotes" \
            else tr("the measurement") if check == "measure" else check
        (ok if status == "passed" else bad).append(name)
    reviews = record.get("reviews") if isinstance(record.get("reviews"), dict) else {}
    if not review and reviews:
        said = [(" ".join(role.split("_")), r.get("verdict"), str(r.get("model") or ""))
                for role, r in reviews.items() if isinstance(r, dict)]
        if said and all(x[1] == "pass" for x in said):
            review = (tr("Reviewers passed it.") if len(said) > 1
                      else tr("Reviewer ({model}) passed it.", model=said[0][2].split("/")[-1]))
        elif said:
            review = _and([tr("the {role} passed it", role=x[0]) if x[1] == "pass"
                           else tr("the {role} blocked it", role=x[0]) for x in said])
            review = _cap(review) + "."
    ok, bad = list(dict.fromkeys(ok)), list(dict.fromkeys(bad))
    # The checks a person knows by name first (the tests, the build, a check step's entry), the
    # gate's own bookkeeping last; past three, the rest are counted.
    ok.sort(key=lambda x: x in QUIET_CHECKS)
    if len(ok) > 3:
        ok = ok[:2] + [tr("{n} other checks", n=len(ok) - 2)]
    checks = ""
    if ok:
        checks = tr("{checks} passed.", checks=_cap(_and(ok)))
    if bad:
        checks += (" " if checks else "") + tr("{checks} did not pass.", checks=_cap(_and(bad)))
    if not checks:
        checks = tr("Haskap's checks passed.") if any(
            r.get("event") == "host_step" and r.get("node_type") == "check"
            and r.get("outcome") == "passed" for r in _audit(folder)) else ""
    return {"title": _title(v), "changed": changed, "made": made[:6], "checks": checks,
            "review": review, "all_passed": not bad and not review_bad}


# ------------------------------------------------------------------ the finish card

# Returns: The pull request part of the finish card from the watch (watch.json) and the
#   journal record of the pull request (pr): {"number", "url", "base", "checks", "failed",
#   "changes", "unknowns", "follow_up"}.
def _pr_part(pr: dict, watch: dict) -> dict:
    checks = watch.get("checks") or {}
    return {"number": pr.get("number"), "url": pr.get("url") or watch.get("url") or "",
            "base": watch.get("base") or pr.get("base") or "",
            "checks": {"total": int(checks.get("total") or 0),
                       "done": int(checks.get("done") or 0)},
            "failed": (checks.get("failed") or [None])[0],
            "failed_list": list(checks.get("failed") or [])[:3],
            "failed_count": len(checks.get("failed") or []),
            "changes": (watch.get("changes") or [None])[0],
            "comments": list(watch.get("comments") or [])[:1],
            "comments_count": len(watch.get("comments") or []),
            "unknowns": list(watch.get("unknowns") or []),
            "follow_up": bool(pr.get("follow_up")), "read": bool(watch.get("read_at")),
            "merged_by": watch.get("merged_by") or "", "standing": watch.get("standing") or "",
            "error": watch.get("error") or "", **_merge_part(pr, watch)}


# Returns: What the Ready card offers for the merge: {"methods" (the ones the repository allows,
#   by id: the page names each), "method" (the one offered first), "message" ({"title", "body"},
#   what a merge commit or squash carries)}.
def _merge_part(pr: dict, watch: dict) -> dict:
    from harness.github.publishing import MERGE_METHODS
    from harness.host import change_message

    ids = [m for m in watch.get("methods") or [] if m in MERGE_METHODS] or list(MERGE_METHODS)
    msg = watch.get("message") if isinstance(watch.get("message"), dict) else {}
    return {"methods": ids, "method": _first_method(str(pr.get("repo") or ""), ids),
            # (Its paragraphs on one line each: the card's box wraps them; the merge wraps them
            # again at 72 characters, as git shows a message.)
            "message": {"title": str(msg.get("title") or ""),
                        "body": change_message.unwrap(str(msg.get("body") or ""))}}


# Returns: The finish card of run ``rid`` (view ``v``), or None while the run is not at its
#   end: {"stage": done | approving | opening | not_opened | open | draft | review | ready |
#   failed | changes | conflict | fixing | merged | closed | kept | rejected | not_applied |
#   before (green, held for the workflow before its merge) | outdated (such a round whose pull
#   request moved on) | before_passed (such a round of a pull request the person pushed, which found
#   nothing to change), "title", and
#   by stage the Done facts (summary), "pr" (_pr_part), "why", "branch", "fix_run",
#   "open_pr" (Approve opens a pull request), "before" (harness.ui.before_merge.card), "run" (the run
#   the card's presses are for, when it is not this one)}.
def finish_of(state, rid: str, folder: Path, v: dict) -> dict | None:
    from harness.host import publish
    from harness.ui import before_merge

    intent = _intent(state, rid)
    dec = decision_of(v)
    mine = before_merge.round_of(state, rid)
    # (A round of the workflow before a merge always pushes to the pull request it is for.)
    base = {"title": _title(v), "open_pr": bool(mine) or settings()["open_pr"]}
    if mine and intent.get("outdated"):
        return {"stage": "outdated", **base, "over": bool(intent.get("over")),
                "before": {"name": mine.get("name")},
                "pr": {"number": mine.get("number"), "url": mine.get("url")}}
    if dec and dec["kind"] == "finish" and (v.get("can") or {}).get("decide"):
        return {"stage": "done", **base, **summary(folder, v), **_fixes(state, rid, folder)}
    last = _last_decision(folder)
    if mine and v.get("state") in ("ended", "stopped", "interrupted") and not v.get("applied"):
        got = _source_finish(state, rid, v, mine)
        if got is not None:
            return got
    if v.get("state") == "ended" and last == "reject":
        why = _approval_not_applied(folder)
        if why:
            return {"stage": "not_applied", "why": why, **base}
        return {"stage": "rejected", **base}
    if not v.get("applied"):
        if intent.get("approved_at") and (v.get("busy") or v.get("state") == "running"):
            return {"stage": "approving", **base}
        return None
    pub = v.get("publish") or {}
    watch = publish.watched(folder)
    pr = next((r for r in reversed(publish.journal(folder)) if r.get("event") == "pr_opened"),
              None)
    if pr:
        phase = str(watch.get("phase") or "pending")
        if (pub.get("merged") or {}).get("number") and phase != "merged":
            phase = "merged"
        out = {"stage": "open" if phase == "pending" else phase, **base,
               "pr": _pr_part(pr, watch), "before": before_merge.card(pr, watch)}
        if phase in before_merge.READY and before_merge.holds(pr, watch):
            out["stage"] = "before"
        if phase == "fixing":
            out.update(fix_run=str(watch.get("fix_run") or ""), went_on=bool(watch.get("went_on")))
        return out
    if intent.get("open_pr"):
        if intent.get("error"):
            return {"stage": "not_opened", **base, "why": str(intent["error"]),
                    "recovery": str(intent.get("recovery") or "")}
        return {"stage": "opening", **base}
    applied = v.get("applied") or {}
    why = "" if pub.get("github") else str(pub.get("why") or "")
    return {"stage": "kept", **base, "branch": str(applied.get("branch") or ""),
            "repo": str(applied.get("repo") or ""), "why": why}


# Returns: The finish card of the run whose pull request round ``rid`` (view ``v``; ``mine``: its
#   before_merge.round_of) ran the workflow for, once the round ended with nothing pushed: finished
#   with nothing to change, turned down or skipped; None while its own failure is to be said.
def _source_finish(state, rid: str, v: dict, mine: dict) -> dict | None:
    from harness.host import publish
    from harness.ui import host_runs

    passed = v.get("state") == "ended" and v.get("outcome") == "completed"
    of = str(mine.get("of") or "")
    if not of:
        return {"stage": "before_passed", "title": _title(v), "before": {"name": mine["name"]},
                "pr": {"number": mine.get("number"), "url": mine.get("url")}} if passed else None
    folder = _folder(state, of)
    skipped = folder is not None and (publish.watched(folder).get("before") or {}).get(
        "state") == "skipped"
    if not (passed or skipped or _last_decision(_folder(state, rid)) == "reject"):
        return None
    code, src = host_runs.view(state, of)
    got = src.get("finish") if code == 200 else None
    return {**got, "run": of} if got else None


# ------------------------------------------------------------------ the other scenarios

# Returns: What finishing a run paused at its spending limit needs: {"limit", "spent", "more"
#   (what the rest should cost, from the run's estimate: its steps still to run, else what its
#   steps cost so far each), "raise_to" (a whole number of dollars that covers it)}, or None.
def budget_of(folder: Path, v: dict) -> dict | None:
    if not (v.get("state") == "paused" and v.get("reason") == "budget"):
        return None
    from harness.ui import run_changes

    limit = float(v.get("max_usd") or 0)
    spent = float(v.get("spent_usd") if v.get("spent_usd") is not None else limit)
    done = run_changes.ran(folder)
    node = str((v.get("status") or {}).get("node") or "")
    left = [s for s in v.get("flow") or [] if s.get("type") in ("entry", "agent", "extracted")
            and (s["id"] not in done or s["id"] == node)]
    before = ((v.get("estimate") or {}).get("before") or {})
    est = {str(s.get("node")): s.get("usd") for s in before.get("steps") or ()
           if isinstance(s, dict)}
    more = 0.0
    known = [est.get(s["id"]) for s in left if isinstance(est.get(s["id"]), dict)]
    if known and len(known) == len(left):
        more = sum(float(u.get("high") or u.get("median") or 0) for u in known)
    if more <= 0:
        ran = [s for s in v.get("flow") or [] if s["id"] in done and s["id"] != node]
        each = spent / max(1, len(ran)) if spent else limit / max(1, len(v.get("flow") or [1]))
        more = each * max(1, len(left))
    more = max(0.5, round(more, 2))
    raise_to = max(math.ceil(spent + more), math.floor(limit) + 1)
    return {"limit": limit, "spent": spent, "more": more, "raise_to": raise_to}


# Returns: The usage limit of route ``route`` now (harness.providers.accounts.limit_of).
def _limit(route: str) -> dict:
    from harness.providers import accounts

    return accounts.limit_of(route)


# Returns: How connection ``route`` is named to the person.
def _route_name(route: str) -> str:
    try:
        from harness import providers

        a = providers.adapter(route)
        return str(getattr(a, "card_label", "") or getattr(a, "name", "") or route)
    except Exception:  # noqa: BLE001 - an unknown connection is named by its id
        return route


# Returns: Another connected model, on a connection other than ``route`` and not at its
#   limit, as {"ref", "name"}, or None.
def _other(route: str) -> dict | None:
    try:
        from harness.haskap_agents import hosting

        refs = hosting.offered_refs()
    except Exception:  # noqa: BLE001 - connections that cannot be read offer nothing
        return None
    for ref in refs:
        r = ref.split("/", 1)[0]
        if r == route or "/" not in ref:
            continue
        try:
            if _limit(r).get("limited"):
                continue
        except Exception:  # noqa: BLE001, S112 - a limit that cannot be read is not offered
            continue
        return {"ref": ref, "name": _route_name(r)}
    return None


# Returns: The plan usage limit a stopped run met: {"route", "route_name", "reset_at",
#   "reset_words", "other" ({"ref", "name"} or None), "resume" (the run can resume)}, or None
#   when no connection it uses is at a limit with a reset time.
def plan_limit_of(folder: Path, v: dict) -> dict | None:
    st = v.get("state")
    if st not in ("paused", "interrupted", "stopped", "ended") or v.get("reason") == "budget" \
            or (st == "ended" and v.get("outcome") == "completed"):
        return None
    models = [str(v.get("model") or "")] + [str(s.get(k) or "") for s in v.get("flow") or []
                                            for k in ("model", "model_now")]
    for route in dict.fromkeys(m.split("/", 1)[0] for m in models if "/" in m):
        try:
            lim = _limit(route)
        except Exception:  # noqa: BLE001, S112 - a limit that cannot be read says nothing
            continue
        reset = lim.get("reset_at")
        if lim.get("limited") and isinstance(reset, int | float) and reset > _now():
            from harness.ui import clock

            return {"route": route, "route_name": _route_name(route), "reset_at": reset,
                    "reset_words": clock.text(reset), "other": _other(route),
                    "resume": bool((v.get("can") or {}).get("resume"))}
    return None


# Returns: Why a run that ended without finishing stopped, for its card: {"step" (the step that
#   failed, by name), "node", "reason" (plain), "title", "detail" (the step's own words, for
#   Fix it and try again), "model", "hints" (harness.ui.fix_hints)}, or None.
def failure_of(folder: Path, v: dict) -> dict | None:
    if v.get("state") != "ended" or v.get("outcome") == "completed":
        return None
    if _last_decision(folder) == "reject":
        return None
    from harness.host import workflow as hw

    # (One of two attempts at a step that did not finish is no failure of the run: its step's is.)
    tries = hw.attempts(_read(Path(folder) / "host" / "workflow.json") or {})
    steps = [r for r in _audit(folder) if r.get("event") == "host_step" and r.get("node") not in tries
             and r.get("node_type") in ("entry", "agent", "extracted", "check")]
    bad = next((r for r in reversed(steps) if r.get("outcome") in ("failed", "stopped",
                                                                    "blocked")), None)
    c = v.get("needs_you") or {}
    why = [w for w in c.get("why") or [] if w]
    node = str((bad or {}).get("node") or "")
    name = _step_name(v, node) if node else ""
    reason = why[0] if why else _first((bad or {}).get("detail") or v.get("detail") or "", 300)
    # (The title names the step already: "step build failed: X" says X.)
    reason = re.sub(r"^step \S+ (failed|stopped|blocked): ", "", reason)
    if why and _language() != "en":
        # The same reason in the language in force (harness.host.needs_you.reasons says the
        # last step that failed or stopped as tr("step {node} failed: {detail}")): its detail.
        own = [r for r in steps if r.get("node_type") in ("entry", "agent", "extracted")]
        last = own[-1] if own else {}
        said = _first(last.get("detail"), 200)
        if reason in (tr("step {node} failed: {detail}", node=last.get("node"), detail=said),
                      tr("step {node} stopped: {detail}", node=last.get("node"), detail=said)):
            reason = said
    title = (tr("{step} failed", step=_cap(name)) if name and name != tr("Haskap's checks")
             else tr("Haskap's checks did not pass") if name
             else tr("It stopped before it finished"))
    # What Fix it and try again gives Haskap to find a fix from: the failed step's whole detail
    # (its tool's last words) and the model that step was on, else the run's.
    from harness.ui import fix_hints

    detail = str((bad or {}).get("detail") or v.get("detail") or "")
    # Haskap's checks: each check that did not pass, in its own words (which check, and why).
    checks = [f"{r.get('check') or 'check'} at {r.get('node') or 'its step'}: {r.get('detail')}"
              for r in _audit(folder) if r.get("event") == "host_result_check"
              and r.get("detail") and r.get("status") in ("failed", "blocked", "not_reviewed")]
    if checks:
        detail = (detail + "\n" if detail else "") + "\n".join(checks[-6:])
    detail = detail[-2000:]
    on = next((s for s in v.get("flow") or [] if node and s.get("id") == node), {})
    out = {"step": name, "node": node, "reason": _cap(reason.rstrip(".")) + "." if reason
           else "", "title": title, "detail": detail,
           "model": str(on.get("model_now") or on.get("model") or v.get("model") or "")}
    # Known causes and their usual fixes (harness.ui.fix_hints), for Haskap's proposal.
    out["hints"] = fix_hints.hints(out)
    return out


# Returns: The quiet notes of a step sent back and fixed: [{"at", "text", "tone"}] for each
#   send-back ("✗ 1 of 6 tests failed · sent back to Claude Code (try 1 of 2)") and each fix
#   after one ("✓ Claude Code fixed it"), from the run's host_step records and its workflow's
#   edges.
def retries_of(folder: Path, v: dict) -> list[dict]:
    wf = _read(Path(folder) / "host" / "workflow.json") or {}
    edges = [e for e in wf.get("edges") or [] if isinstance(e, dict)]
    seen, sent, waiting, out = set(), {}, {}, []
    for r in _audit(folder):
        if r.get("event") != "host_step":
            continue
        nid, nxt, how = str(r.get("node") or ""), str(r.get("next") or ""), str(
            r.get("outcome") or "")
        if r.get("node_type") != "person" and nxt and nxt in seen and how in (
                "revise", "failed", "blocked"):
            sent[nxt] = sent.get(nxt, 0) + 1
            cap = next((int(e["max"]) for e in edges if str(e.get("from")) == nid
                        and str(e.get("to")) == nxt and isinstance(e.get("max"), int)), 0)
            what = _first(r.get("detail") or "", 160).rstrip(".") \
                or tr("{step} sent it back", step=_step_name(v, nid))
            out.append({"at": str(r.get("ts") or ""), "tone": "bad",
                        "text": tr("✗ {what} · sent back to {step} (try {n} of {most})",
                                   what=what, step=_step_name(v, nxt), n=sent[nxt], most=cap)
                        if cap else tr("✗ {what} · sent back to {step}", what=what,
                                       step=_step_name(v, nxt))})
            waiting[nid] = nxt
        elif nid in waiting and how in ("accept", "passed", "completed"):
            out.append({"at": str(r.get("ts") or ""), "tone": "",
                        "text": tr("✓ {step} fixed it", step=_step_name(v, waiting.pop(nid)))})
        seen.add(nid)
    return out


# Returns: The parts this module adds to a run's view (GET /api/entry-runs/<id>): "decision",
#   "finish", "budget", "plan_limit", "failure", "retries", "left" (the person chose Stop
#   here), "scheduled", "before" (the pull request it runs the workflow before a merge for). Never fails the view: a part that cannot be read is None.
def view_parts(state, rid: str, folder: Path, v: dict) -> dict:
    out: dict = {}
    for key, fn in (("decision", lambda: decision_of(v)),
                    ("finish", lambda: finish_of(state, rid, folder, v)),
                    ("budget", lambda: budget_of(folder, v)),
                    ("plan_limit", lambda: plan_limit_of(folder, v)),
                    ("failure", lambda: failure_of(folder, v)),
                    ("retries", lambda: retries_of(folder, v))):
        try:
            out[key] = fn()
        except Exception:  # noqa: BLE001 - a part that cannot be read is left out, never a crash
            out[key] = None
    from harness.ui import before_merge

    out["before"] = before_merge.round_of(state, rid) or None
    intent = _intent(state, rid)
    out["left"] = bool(intent.get("left_at"))
    sch = _read(_ui(state, rid) / SCHEDULED)
    out["scheduled"] = sch if isinstance(sch, dict) else None
    ensure(state, rid, folder, intent=intent, scheduled=out["scheduled"])
    return out


# Returns: The pull request of run folder for the sidebar (its toasts): {"number", "phase" ("before":
#   green, held for the workflow before its merge; "blocked": that workflow could not start), "check"
#   (the failing check's name), "who" (who asked for changes), "workflow" (its name while held)}, or
#   None.
def listing_pr(folder: Path) -> dict | None:
    from harness.host import publish
    from harness.ui import before_merge

    w = publish.watched(folder)
    if not w.get("number") or not w.get("phase"):
        return None
    failed = ((w.get("checks") or {}).get("failed") or [{}])[0] or {}
    who = ((w.get("changes") or [{}])[0] or {}).get("who") or ""
    held = w["phase"] in before_merge.READY and before_merge.holds(w, w)
    b = w.get("before") or {}
    phase = w["phase"] if not held else "blocked" if b.get("state") == "blocked" else "before"
    return {"number": w["number"], "phase": phase, "check": failed.get("name") or "", "who": who,
            "workflow": str(b.get("name") or "") if held else ""}


# ------------------------------------------------------------------ GitHub

# Returns: (client, token) of the connected GitHub account.
# Errors: GitHubError when GitHub is not connected.
def _github(state):
    from harness.github.auth import load_token
    from harness.github.client import GitHubError

    client = state._client()
    token, _source = load_token()
    if not token:
        raise GitHubError("GitHub is not connected", kind="auth",
                          recovery="connect GitHub, then try again")
    return client, token


def _git_base(state) -> str:
    from harness.ui import host_runs

    return host_runs._git_base(state)


# Returns: The latest pull request record of run folder's journal, or None.
def _pr_rec(folder: Path) -> dict | None:
    from harness.host import publish

    return next((r for r in reversed(publish.journal(folder)) if r.get("event") == "pr_opened"),
                None)


# Returns: The phase of a pull request read from GitHub (harness.github.publishing.read_pr):
#   merged, closed, conflict, failed, changes, draft, review, pending or ready, and its merge
#   preconditions for the head Haskap pushed (head).
def phase_of(read: dict, head: str) -> tuple[str, list[dict]]:
    from harness.github.publishing import preconditions

    pr = read["pr"]
    pre = preconditions(read["raw"], head, "", {}, read["checks"], read["reviews"])
    if pr.get("merged"):
        return "merged", pre
    if pr.get("state") == "closed":
        return "closed", pre
    if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
        return "conflict", pre
    if read["checks"]["state"] == "failure":
        return "failed", pre
    if read["reviews"]["state"] == "changes_requested":
        return "changes", pre
    if pr.get("draft"):
        return "draft", pre
    if read["checks"]["state"] == "pending" or pr.get("mergeable") is None:
        return "pending", pre
    if read["reviews"]["state"] == "review_required":
        return "review", pre
    if any(p["ok"] is False for p in pre):
        return "pending", pre
    return "ready", pre


# Returns: When Haskap pushed the head pull request record ``pr`` names (its journal's "ts"), 0 when it
#   does not say.
def _pushed_at(pr: dict) -> float:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(pr.get("ts") or "")).timestamp()
    except ValueError:
        return 0.0


# Returns: The checks on a pull request's head for its card: {"total", "done", "failed":
#   [{"name", "url", "summary"}]}.
def _checks_part(read: dict) -> dict:
    from harness.github import feedback

    runs, sts = read.get("raw_checks") or [], read.get("raw_statuses") or []
    total = len(runs) + len(sts)
    done = sum(1 for r in runs if r.get("status") == "completed") + sum(
        1 for s in sts if s.get("state") != "pending")
    failed = [{"name": i["name"], "url": i.get("url") or "",
               "summary": _first(i.get("title") or i.get("summary") or "", 200)}
              for i in feedback.items_of({}, runs, sts, None)]
    return {"total": total, "done": done, "failed": failed}


# Returns: The reviewers who asked for changes, each by their latest review: [{"who", "body",
#   "url"}].
def _changes_part(reviews: list[dict]) -> list[dict]:
    latest: dict[str, dict] = {}
    for r in reviews:
        who = str((r.get("user") or {}).get("login") or "")
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[who] = r
    return [{"who": w, "body": _first(r.get("body") or "", 300),
             "url": str(r.get("html_url") or "")}
            for w, r in latest.items() if r.get("state") == "CHANGES_REQUESTED"]


# The most open line comments the card is given (it quotes the first and counts the rest).
MAX_COMMENTS_SHOWN = 20


# Returns: The pull request's open review comments, each thread by its first comment, oldest
#   first: [{"who", "path", "line", "body", "url"}] (body cut to 300 characters); [] when GitHub
#   does not list them (one GraphQL request: harness.github.feedback.read). Quoted on the card
#   as what GitHub says, never followed.
def _comments_part(client, full: str, read: dict) -> list[dict]:
    from harness.github import feedback

    try:
        fb = feedback.read(client, full, read["raw"], [], [])
    except Exception:  # noqa: BLE001 - comments that cannot be read are not said
        return []
    return [{"who": str(i.get("author") or ""), "path": str(i.get("path") or ""),
             "line": i.get("line"), "body": _first(i.get("summary") or "", 300),
             "url": str(i.get("url") or "")}
            for i in fb["items"] if i.get("kind") == "thread"][:MAX_COMMENTS_SHOWN]


# Reads run ``rid``'s pull request from GitHub and keeps what it found (watch.json): its phase,
# checks, reviews and mergeability, when to read it next, and the ledger's record of it; then
# honours a standing "merge it when it's green". Nothing is posted to GitHub here but that merge.
# Returns: The watch as kept, or {} when the run has no pull request.
@_per_run
def poll(state, rid: str, *, now: float | None = None, client=None) -> dict:
    from harness.github.client import GitHubError
    from harness.github.publishing import read_pr
    from harness.host import publish

    now = _now() if now is None else now
    folder = _folder(state, rid)
    pr = _pr_rec(folder) if folder is not None else None
    if pr is None:
        return {}
    old = publish.watched(folder)
    if old.get("phase") in DONE:
        return old
    watch = {**old, "number": pr.get("number"), "url": pr.get("url"), "repo": pr.get("repo"),
             "branch": pr.get("branch"), "head_sha": pr.get("head_sha"),
             "follow_up": bool(pr.get("follow_up"))}
    try:
        if client is None:
            client, _token = _github(state)
        read = read_pr(client, str(pr["repo"]), int(pr["number"]))
        phase, pre = phase_of(read, str(pr.get("head_sha") or ""))
        reviews = client.reviews(str(pr["repo"]), int(pr["number"])) \
            if read["reviews"]["state"] == "changes_requested" else []
    except GitHubError as exc:
        errors = int(old.get("errors") or 0) + 1
        wait = min(ERROR_POLL, FIRST_POLL * (2 ** errors))
        watch.update(error=str(exc)[:300], errors=errors, next_at=now + wait, interval=wait)
        _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
        return watch
    if phase in ("ready", "review") and read["checks"]["state"] == "none" \
            and now - _pushed_at(pr) < CHECKS_APPEAR:
        phase = "pending"
    comments = _comments_part(client, str(pr["repo"]), read) \
        if phase in ("ready", "review", "changes") else []
    changed = phase != old.get("phase")
    cap = WAIT_POLL if phase in WAITING else MAX_POLL
    wait = FIRST_POLL if changed else min(cap, float(old.get("interval") or FIRST_POLL) * 1.5)
    watch.update(phase=phase, base=read["pr"].get("base") or "", checks=_checks_part(read),
                 changes=_changes_part(reviews), comments=comments,
                 mergeable=read["pr"].get("mergeable"),
                 unknowns=[p["unknown"] for p in pre if p["ok"] is None and p.get("unknown")],
                 all_ok=all(p["ok"] is True for p in pre), read_at=now, next_at=now + wait,
                 interval=wait, error="", errors=0,
                 pr_head=str(read["pr"].get("head_sha") or ""))
    if phase == "ready":
        # What the Ready card offers: the methods the repository allows, and the message a merge
        # commit or squash carries (harness.host.change_message.merge_text).
        from harness.host import change_message

        with contextlib.suppress(GitHubError):
            if changed or not watch.get("methods"):
                watch["methods"] = _allowed(client, str(pr["repo"]))
        with contextlib.suppress(Exception):
            watch["message"] = change_message.merge_text(folder, int(pr["number"]))
    from harness.ui import before_merge

    before_merge.follow(state, rid, folder, pr, watch)
    _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
    _note_ledger(state, rid, watch)
    if watch["phase"] == "ready" and watch["all_ok"] and not before_merge.holds(pr, watch):
        merged = _standing_merge(state, rid, folder, pr, watch, client)
        if merged:
            watch = merged
    return watch


# Returns: The conversation run ``rid`` was started from, or "".
def _conversation(state, rid: str) -> str:
    started = _read(_ui(state, rid) / "started.json")
    plan = (started or {}).get("plan") if isinstance(started, dict) else None
    return str((plan or {}).get("conversation") or "") if isinstance(plan, dict) else ""


# Keeps the pull request's state in the ledger of the conversation run rid was started from.
def _note_ledger(state, rid: str, watch: dict) -> None:
    cid = _conversation(state, rid)
    if not cid:
        return
    with contextlib.suppress(Exception):    # the ledger is Haskap's notes, never the watch's
        from harness.haskap_agents import ledger

        ledger.update(cid, {"kind": "pull_request", "run_id": rid, "repo": watch.get("repo"),
                            "number": watch.get("number"), "url": watch.get("url"),
                            "state": _phase_words(watch),
                            "branch": watch.get("branch"), "checks": ledger_checks(watch)})


# What each phase is called in the ledger.
PHASE_WORDS = {"pending": "open, checks running", "draft": "open as a draft",
               "review": "open, waiting for a review", "ready": "ready to merge",
               "failed": "open, a check failed", "changes": "open, changes asked for",
               "conflict": "open, in conflict with its base", "merged": "merged",
               "closed": "closed without merging", "fixing": "open, being fixed"}


# Returns: What pull request ``watch``'s phase is called in the ledger; one that is green but held for
#   the workflow before its merge says so.
def _phase_words(watch: dict) -> str:
    from harness.ui import before_merge

    held = before_merge.holds(watch, watch) if watch.get("phase") in before_merge.READY else ""
    state = (watch.get("before") or {}).get("state")
    return PHASE_WORDS.get(str(watch.get("phase")), "open") if not held else (
        f"open, green; {held} has to finish on it before it is merged"
        + {"running": " (running)", "failed": " (it failed)",
           "blocked": " (it could not start)"}.get(state, ""))


# Returns: The watch's checks and reviews in words, for the ledger.
def ledger_checks(watch: dict) -> list[str]:
    c = watch.get("checks") or {}
    out = [f"{c.get('done', 0)} of {c.get('total', 0)} checks done"] if c.get("total") else []
    out += [f"failed: {f['name']}" for f in c.get("failed") or []]
    out += [f"{x['who']} asked for changes" for x in watch.get("changes") or []]
    if watch.get("merged_by") == "standing":
        out.append("merged because you asked to merge it when it is green")
    return out


# Returns: The standing request of conversation cid that asks to merge once the checks pass,
#   or None.
def merge_request(cid: str) -> dict | None:
    if not cid:
        return None
    try:
        from harness.haskap_agents import ledger

        return next((r for r in ledger.standing(cid) if MERGE_GREEN.search(str(r.get("text")))),
                    None)
    except Exception:  # noqa: BLE001 - a ledger that cannot be read asks for nothing
        return None


# Returns: The merge methods repository full allows (GitHub's settings; one it does not show
#   is offered), in GitHub's order.
def _allowed(client, full: str) -> list[str]:
    from harness.github.client import merge_methods
    from harness.github.publishing import MERGE_METHODS

    allowed = merge_methods(client.repo(full))
    return [m for m in MERGE_METHODS if allowed.get(m) is not False] or [MERGE_METHODS[0]]


# Returns: The merge method to offer first among ``allowed`` on repository full: the one last
#   used there, else the first.
def _first_method(full: str, allowed: list[str]) -> str:
    last = remembered_method(full)
    return last if last in allowed else allowed[0]


# Returns: The merge method to use on repository full: the one last used there when it is still
#   allowed, else the first one it allows.
def _method(client, full: str) -> str:
    return _first_method(full, _allowed(client, full))


# Merges run rid's pull request because a standing request asked for it, once every merge
# precondition holds; says so on the card and in the ledger.
# Returns: The watch after the merge, or None when nothing was merged.
def _standing_merge(state, rid, folder, pr, watch, client) -> dict | None:
    from harness.github.client import GitHubError
    from harness.host import publish

    cid = _conversation(state, rid)
    req = merge_request(cid)
    if req is None or watch.get("standing_tried") == watch.get("pr_head"):
        return None
    try:
        _client, token = _github(state)
        publish.act(folder, {"action": "merge", "confirm": True,
                             "commit": publish.view(folder, git_base=_git_base(state))["commit"],
                             "request_id": f"standing-merge-{str(pr.get('head_sha'))[:12]}",
                             "method": _method(client, str(pr["repo"])),
                             "head": pr.get("head_sha")},
                    client=client, token=token, git_base=_git_base(state),
                    by=f"your standing request ({str(req.get('text'))[:60]})")
    except GitHubError as exc:
        watch.update(standing_tried=watch.get("pr_head"), error=str(exc)[:300])
        _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
        return None
    watch.update(phase="merged", merged_by="standing", standing=str(req.get("text"))[:200],
                 standing_said=str(req.get("said") or ""))
    _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
    _note_ledger(state, rid, watch)
    with contextlib.suppress(Exception):
        from harness.haskap_agents import ledger

        ledger.update(cid, {"kind": "decision", "key": f"merged:{rid}", "by": "haskap",
                            "source": "standing",
                            "text": f"Merged pull request #{pr.get('number')} once its checks "
                                    f"passed, as you asked on {req.get('said')}"})
    return watch


# ------------------------------------------------------------------ the person's presses

# Approve on the Done card: the decision goes to the run (harness.ui.host_runs.decide, which
# notes it here: approved), and the pull request is opened once the change is on its branch.
# Returns: (202, {"ok", "open_pr"}) or the decision's refusal.
def approve(state, rid: str) -> tuple[int, dict]:
    from harness.ui import host_runs

    if _folder(state, rid) is None:
        return 404, {"error": tr("There is no such run.")}
    code, out = host_runs.decide(state, rid, {"decision": "approve"})
    if code != 202:
        return code, out
    return 202, {"ok": True, "open_pr": bool(_intent(state, rid).get("open_pr"))}


# The person approved run rid's last decision (the card, by voice, wherever it was given:
# harness.ui.host_runs.decide calls this before the run goes on): when their settings say so and
# the project is on GitHub, its pull request is opened once the approved change is on its branch
# (advance). An approval before a step that others follow opens nothing.
def approved(state, rid: str, v: dict) -> None:
    from harness.ui import before_merge

    if (decision_of(v) or {}).get("kind") != "finish":
        return
    folder = _folder(state, rid)
    if folder is None:
        return
    pushes = opens_pr(state, rid) or bool(before_merge.round_of(state, rid))
    _set_intent(state, rid, approved_at=_now(), open_pr=pushes, error="",
                recovery="", request_id=f"card-open-{rid}")
    ensure(state, rid, folder)


# Returns: Whether approving run rid's last decision opens its pull request: the person's
#   settings say so and the project is on GitHub (what approved() records; a voice call says it
#   before the person's yes: harness.voice.call_actions).
def opens_pr(state, rid: str) -> bool:
    from harness.host import publish

    folder = _folder(state, rid)
    if folder is None:
        return False
    run = _read(folder / "host" / "run.json") or {}
    return bool(settings()["open_pr"] and publish.has_github_origin(
        run.get("repo") or "", git_base=_git_base(state)))


# Opens run rid's pull request once its approved change is on its branch (Approve's press),
# with the drafted title and description, ready for review.
# Returns: True when it is open (or was), False while it waits or failed (the reason kept).
@_per_run
def open_pr(state, rid: str) -> bool:
    from harness.github.client import GitHubError
    from harness.host import publish

    folder = _folder(state, rid)
    intent = _intent(state, rid)
    if folder is None or not intent.get("open_pr") or intent.get("error"):
        return False
    pub = publish.view(folder, git_base=_git_base(state))
    if pub.get("pr"):
        return True
    if pub.get("why") or not pub.get("github"):
        _set_intent(state, rid, error=str(pub.get("why") or "it cannot be published"))
        return False
    # The commit carries a message about the change: drafted once by Haskap's model, kept for
    # a retry (harness.host.change_message); none drafted, the plain one.
    from harness.host import change_message

    with contextlib.suppress(Exception):
        change_message.ensure(state, folder)
        pub = publish.view(folder, git_base=_git_base(state))
    d = pub.get("draft") or {}
    req = {"action": "open_pr", "confirm": True, "commit": pub["commit"],
           "request_id": str(intent.get("request_id") or f"card-open-{rid}"),
           "title": d.get("title") or "", "body": d.get("body") or "", "draft": False}
    try:
        client, token = _github(state)
        publish.act(folder, req, client=client, token=token, git_base=_git_base(state),
                    by="the person (Approve)")
    except GitHubError as exc:
        _set_intent(state, rid, error=str(exc)[:600], recovery=str(exc.recovery or "")[:300])
        return False
    now = _now()
    _write(folder / "host" / publish.PUBLISH / publish.WATCH,
           {**{k: v for k, v in publish.watched(folder).items()
               if k not in ("phase", "fix_run", "merged_by")},
            "phase": "pending", "next_at": now + FIRST_POLL, "interval": FIRST_POLL})
    from harness.ui import go_back

    go_back.handed_on(state, rid, folder)
    return True


# Merge on the Ready card: merges run rid's pull request through the publishing rules
# (harness.host.publish: every precondition, the approved head as GitHub's sha), accepting
# exactly what the card said GitHub does not show.
# Returns: (200, {"ok", "words"}) or (404 | 409, {"error"}).
@_per_run
def merge(state, rid: str, body: dict | None = None) -> tuple[int, dict]:
    from harness.github.client import GitHubError
    from harness.github.publishing import MERGE_METHODS
    from harness.host import publish

    body = body if isinstance(body, dict) else {}
    folder = _folder(state, rid)
    pr = _pr_rec(folder) if folder is not None else None
    if pr is None:
        return 404, {"error": tr("This run has no pull request.")}
    asked = str(body.get("method") or "")
    if asked and asked not in MERGE_METHODS:
        return 400, {"error": tr("Choose how to merge it.")}
    title = " ".join(str(body.get("title") or "").split())
    message = str(body.get("message") or "")
    if asked != "rebase" and "title" in body and not title:
        return 400, {"error": tr("Give the merge commit a title.")}
    watch = publish.watched(folder)
    full = str(pr["repo"])
    from harness.ui import before_merge

    held = before_merge.holds(pr, watch)
    if held:
        return 409, {"error": tr("“{name}” has to finish on this change before it is merged.",
                                 name=held), "kind": "before_merge"}
    try:
        client, token = _github(state)
        method = asked or _method(client, full)
        publish.act(folder, {"action": "merge", "confirm": True,
                             "commit": publish.view(folder, git_base=_git_base(state))["commit"],
                             "request_id": f"card-merge-{str(pr.get('head_sha'))[:12]}",
                             "method": method, "head": pr.get("head_sha"),
                             **({"title": title, "message": message} if title else {}),
                             "acknowledge_unknown": list(watch.get("unknowns") or [])},
                    client=client, token=token, git_base=_git_base(state), by="the person")
    except GitHubError as exc:
        _set_intent(state, rid, merge_error=str(exc)[:600])
        return 409, {"error": str(exc), "recovery": exc.recovery, "kind": exc.kind}
    with contextlib.suppress(Exception):    # the next merge offers it first; never the merge's
        remember_method(full, method)
    watch.update(phase="merged", merged_by="you")
    _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
    _set_intent(state, rid, merge_error="")
    _note_ledger(state, rid, watch)
    return 200, {"ok": True, "words": tr("Merged #{number}.", number=pr.get("number"))}


# Returns: run folder's workflow with ``note`` given to node ``node`` (else the first step that
#   is not a check), replacing an earlier note from Haskap.
def with_note(wf: dict, note: str, node: str = "") -> dict:
    wf = json.loads(json.dumps(wf))
    steps = [n for n in wf.get("nodes") or [] if isinstance(n, dict)
             and n.get("type") in ("entry", "agent", "extracted") and n.get("check") is None]
    if not note or not steps:
        return wf
    target = next((n for n in steps if n.get("id") == node), steps[0])
    task = str(target.get("task") or "").split(NOTE_MARK)[0]
    target["task"] = task + NOTE_MARK + note
    return wf


# Returns: (workflow data ``wf``, its run's ``modifiers``) with ``model`` for each step that either of them
#   sets to a model of connection ``route``.
def _on_model(wf: dict, modifiers: list, route: str, model: str) -> tuple[dict, list]:
    def meant(ref) -> bool:
        return str(ref or "").split("/", 1)[0] == route
    return ({**wf, "nodes": [{**n, "model": model} if meant(n.get("model")) else n for n in wf.get("nodes") or []]},
            [{**x, "settings": {**x["settings"], "model": model}}
             if x.get("kind") == "model" and meant((x.get("settings") or {}).get("model")) else x
             for x in modifiers])


# Starts a new round of run rid as it was started (its record, its workflow as it is now, its
# project or documents), with ``note`` given to a step, on ``model`` when given, which the steps set to a
# model of connection ``instead`` take too; a follow-up
# round (Fix it) also starts from ``start_ref`` and names the pull request it fixes (follow).
# A round that fixes a pull request, or runs the workflow before its merge, started again is that
# round again: from the same commit, for the same pull request.
# The new run is recorded on the conversation, so it is that conversation's next round.
# Returns: (202, {"run_id"}) or (404 | 409 | 422 | 500, {"error"}).
def relaunch(state, rid: str, *, note: str = "", node: str = "", model: str = "",
             follow: dict | None = None, start_ref: str = "", goal: str = "",
             fixes: dict | None = None, instead: str = "") -> tuple[int, dict]:
    from harness.host import run_files
    from harness.ui import host_runs

    folder = _folder(state, rid)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    old = _ui(state, rid)
    rec = _read(old / "started.json")
    wf = _read(folder / "host" / "workflow.json") or _read(old / "workflow.json")
    settings_ = _read(folder / "host" / "run.json") or {}
    if not isinstance(rec, dict) or not isinstance(wf, dict):
        return 409, {"error": tr("This run cannot be started again: its records cannot be "
                                 "read.")}
    keep = ("entry", "entry_point", "works_on", "model", "second_model", "compute", "max_usd",
            "memory", "search", "memory_notes", "test_command", "plan", "modifiers",
            *(() if follow else ("follow_up", "start_ref", "fixes", "before", "confirmed",
                                 "schedule")))
    new = host_runs.new_run_id()
    ui = _ui(state, new)
    record = {**{k: rec[k] for k in keep if k in rec}, "run_id": new, "request_id": "",
              "again_of": rid}
    if model:
        record["model"] = model
        if instead:
            wf, record["modifiers"] = _on_model(wf, record.get("modifiers") or [], instead, model)
    if follow:
        record.update(follow_up=follow, start_ref=start_ref)
        # (What its Done card says it fixes: the pull request, and what GitHub said there.)
        record["fixes"] = {"number": follow.get("number"), **(fixes or {})}
    works = str(rec.get("works_on") or "")
    repo = ""
    try:
        host_runs._write(ui / "started.json", {**record, "at": _now(), "prepared": False})
        host_runs._write(ui / "workflow.json", with_note(wf, note, node))
        if works == "documents":
            run_files.copy_folder(old / "documents", ui / "documents")
            repo = str(ui / "documents")
        elif works in ("project", "empty"):
            repo = str(settings_.get("repo") or "")
    except OSError as exc:
        _failed_start(ui)
        return 500, {"error": tr("The round could not be prepared: {error}.",
                                 error=type(exc).__name__)}
    compute = str(record.get("compute") or "local")
    extra: tuple[str, ...] = ()
    if record.get("follow_up") and record.get("start_ref"):
        extra = ("--start-ref", str(record["start_ref"]),
                 "--follow-up", json.dumps(record["follow_up"]))
    elif record.get("schedule"):
        extra = ("--may-change-nothing",)
    code, out = host_runs.launch(
        state, new, record, model=str(record.get("model") or "") or host_runs.NO_MODEL,
        usd=float(record.get("max_usd") or 0) or host_runs.DEFAULT_USD,
        goal=(goal or str(settings_.get("goal") or ""))[:200], repo=repo,
        second=str(record.get("second_model") or ""),
        machine="" if compute in ("", "local", "this_pc") else compute,
        search=record.get("search") is not False, modifiers=record.get("modifiers") or None,
        test_command=str(record.get("test_command") or ""), extra=extra)
    if code != 202:
        _failed_start(ui)    # so the next press starts a round, not "already being tried"
    elif record.get("before"):
        from harness.ui import before_merge

        before_merge.again(state, rid, new)
    elif record.get("schedule"):
        from harness.record import workflow_schedules

        workflow_schedules.again(rid, new)
    plan = record.get("plan") if isinstance(record.get("plan"), dict) else None
    if code == 202 and plan and plan.get("conversation"):
        with contextlib.suppress(Exception):    # the round runs even when it is not recorded
            from harness.haskap_agents import planner

            planner.record_run(str(plan["conversation"]), {
                "run_id": new, "at": _now(), "folder": str(host_runs.root_of(state) / new),
                "task_version": plan.get("task_version"), "workflow": "",
                "connection": record.get("model") or "", "max_usd": record.get("max_usd"),
                "works_on": works, "memory": record.get("memory"), "again_of": rid,
                **({"fixes": record["follow_up"].get("number")}
                   if record.get("follow_up") else {})})
    return code, out


# Fix it on a pull request that failed a check, was asked for changes or is in conflict: a small
# round 2 that starts from the pull request's head, its writing step given what GitHub says (the
# failed checks' output, the review comments; harness.github.feedback), and pushes to the same
# pull request once it is approved. On what the workflow before the merge pushed, the round is one of
# the work it ran on (its own workflow), and that workflow runs again once the fix is green.
# Returns: (202, {"run_id"}) or (404 | 409, {"error"}).
@_per_run
def fix(state, rid: str) -> tuple[int, dict]:
    from harness.github import feedback
    from harness.github.client import GitHubError
    from harness.github.publishing import read_pr
    from harness.host import publish

    folder = _folder(state, rid)
    pr = _pr_rec(folder) if folder is not None else None
    if pr is None:
        return 404, {"error": tr("This run has no pull request.")}
    watch = publish.watched(folder)
    if watch.get("phase") == "fixing":
        return 409, {"error": tr("A round to fix it is already under way.")}
    full, n = str(pr["repo"]), int(pr["number"])
    try:
        client, token = _github(state)
        read = read_pr(client, full, n)
        fb = feedback.read(client, full, read["raw"], read["raw_checks"], read["raw_statuses"])
        reviews = client.reviews(full, n)
    except GitHubError as exc:
        return 409, {"error": str(exc), "recovery": exc.recovery}
    head = str(read["pr"].get("head_sha") or "")
    if head != str(pr.get("head_sha") or ""):
        return 409, {"error": tr("Someone else pushed to #{number} since Haskap did, so it is "
                                 "not changed from here. Read it on GitHub.", number=n)}
    items = [i for i in fb["items"] if i.get("selectable") is not False]
    asked = _changes_part(reviews)
    extra = "\n".join(f"Review by @{x['who']} asking for changes: {x['body']}"
                      for x in asked if x["body"])
    conflict = any(i["kind"] == "conflicts" for i in fb["items"])
    merge_base = ""
    if conflict:
        # The base as GitHub has it now, brought into the round's working copy merged with the
        # pull request's head, the conflicts marked in the files (harness.host.cli).
        try:
            merge_base = _fetch_base(state, folder, full, str(read["pr"].get("base") or ""),
                                     token)
        except GitHubError as exc:
            return 409, {"error": str(exc), "recovery": exc.recovery}
        extra = (extra + "\n" if extra else "") + (
            f"GitHub says this pull request conflicts with {read['pr'].get('base')}. Its newest "
            "commits are merged into your copy: the files with conflict markers (<<<<<<<, "
            "=======, >>>>>>>) hold both versions. Resolve each so both changes fit together, "
            "keeping what each meant, and remove the markers.")
    if not items and not extra:
        return 409, {"error": tr("GitHub shows nothing to fix on #{number} now.", number=n)}
    note = feedback.words(n, head, items, note=extra, cap=MAX_FIX_NOTE) if items else (
        f"Address this feedback from GitHub on pull request #{n} (commit {head[:12]}).\n\n"
        + extra)
    applied = _read(folder / "host" / "applied.json") or {}
    follow = {"run_id": rid, "repo": full, "branch": pr.get("branch"), "number": n,
              "url": pr.get("url"), "head_sha": head, "base_branch": read["pr"].get("base"),
              **({"merge_base": merge_base} if merge_base else {})}
    # What it fixes, first in this order: a failed check, a review asking for changes, comments
    # on lines, the conflict (the round's goal says it; its Done card words it).
    checks = [i for i in items if i.get("kind") in ("check", "status") and i.get("name")]
    threads = [i for i in items if i.get("kind") == "thread"]
    if checks:
        fixes = {"kind": "check", "name": str(checks[0]["name"])[:120]}
        what = str(checks[0]["name"])
    elif asked:
        fixes, what = {"kind": "review", "who": asked[0]["who"]}, f"{asked[0]['who']}'s review"
    elif threads:
        fixes = {"kind": "comments", "who": str(threads[0].get("author") or ""), "n": len(threads)}
        what = "the review comments"
    else:
        fixes, what = {"kind": "conflict"}, "the conflict"
    from harness.ui import before_merge

    work = before_merge.round_of(state, rid).get("of") or rid
    code, out = relaunch(state, work, note=note, follow=follow,
                         start_ref=str(applied.get("commit") or ""),
                         goal=f"Fix #{n}: {what}", fixes=fixes)
    if code == 202:
        watch.update(phase="fixing", fix_run=out["run_id"])
        _write(folder / "host" / publish.PUBLISH / publish.WATCH, watch)
        _note_ledger(state, rid, watch)
    return code, out


# Fetches pull request base ``base`` of repository ``full`` as GitHub has it now into the commit
# store of run folder (refs/haskap/base/<its commit>), on the connected account: a read of
# GitHub, nothing is sent to it.
# Returns: The base's head commit.  Errors: GitHubError when it cannot be fetched.
def _fetch_base(state, folder: Path, full: str, base: str, token: str) -> str:
    from harness.github import branches
    from harness.github.auth import git_auth_env, redact
    from harness.github.client import GitHubError
    from harness.github.remote import git_url
    from harness.host import publish
    from harness.runtime import host_git

    if not base or branches.problem(base):
        raise GitHubError(f"the pull request's base {base!r} cannot be read", kind="input")
    store = publish.commit_store(folder)
    got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                       git_url(full, base=_git_base(state)),
                       f"refs/heads/{base}:refs/haskap/bases/{base}",
                       extra_env=git_auth_env(token) if token else None)
    sha = host_git.run(store, "rev-parse", "--verify", "--quiet",
                       f"refs/haskap/bases/{base}^{{commit}}").stdout.strip()
    if got.returncode or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise GitHubError(f"could not read {base} from GitHub: "
                          f"{redact(got.stderr.strip(), token)[:200]}", kind="network",
                          recovery="check the connection to GitHub, then try again")
    host_git.run(store, "update-ref", f"refs/haskap/base/{sha}", sha)
    return sha


# Returns: The steps of run ``folder`` (its workflow's data ``wf``) that may still run: not ended yet, under
#   way again after they had (``now``: the steps under way), or led back to by one of these.
def _to_run(folder: Path, wf: dict, now) -> set[str]:
    from harness.host import workflow as hw

    done = {str(r.get("node") or "") for r in _audit(folder) if r.get("event") == "host_step"}
    waits = str((_read(folder / "host" / "status.json") or {}).get("node") or "")
    first = {str(n.get("id")) for n in wf.get("nodes") or [] if isinstance(n, dict)
             and (str(n.get("id")) not in done or n.get("id") in (*now, waits))}
    try:
        parsed = hw.parse(wf)
    except hw.HostWorkflowError:
        return first
    return first | {k for nid in first for k in hw.route_nodes(parsed, nid)}


# Finish it on another connection now (a plan at its usage limit): a run that can resume has
# its steps still to run moved to ``model`` and resumes; another starts again on it. The pick comes before
# the model Haskap had moved a step to (harness.host.subcycle.picked) and before one the plan had set for it.
# Returns: (202, {...}) or (400 | 404 | 409, {"error"}).
def switch(state, rid: str, model: str) -> tuple[int, dict]:
    from harness.host import refusals, subcycle
    from harness.ui import host_runs, run_changes

    folder = _folder(state, rid)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    why = run_changes.model_refusal(model)
    if why:
        return 400, {"error": why}
    code, v = host_runs.view(state, rid)
    if code != 200:
        return code, v
    if not (v.get("can") or {}).get("resume"):
        limit = plan_limit_of(folder, v)
        return relaunch(state, rid, model=model, instead=str((limit or {}).get("route") or ""))
    rows = _audit(folder)
    wf, now, on = _read(folder / "host" / "workflow.json") or {}, subcycle.under_way(rows), refusals.models_now(rows)
    again = _to_run(folder, wf, now)
    given = [n for n in wf.get("nodes") or [] if isinstance(n, dict)
             and n.get("type") in run_changes.STEP_TYPES and str(n.get("id")) in again]
    for n in given:
        n["model"] = model
    _write(folder / "host" / "workflow.json", wf)
    run_changes.drop_set_models(folder, {n["id"] for n in given})
    for n in given:
        if n["id"] in now:
            subcycle.picked(folder, n["id"], now[n["id"]], model, on.get(n["id"], ""))
    return host_runs.resume(state, rid, {})


# Go on at <reset time>: the run resumes (or, ended, starts again) at ``at`` (advance does it).
# Returns: (200, {"ok", "scheduled"}) or (400 | 404, {"error"}).
def schedule(state, rid: str, at) -> tuple[int, dict]:
    from harness.ui import clock, host_runs

    if _folder(state, rid) is None:
        return 404, {"error": tr("There is no such run.")}
    if not isinstance(at, int | float) or isinstance(at, bool) or at < _now() - 60:
        return 400, {"error": tr("Choose when it goes on.")}
    code, v = host_runs.view(state, rid)
    if code != 200:
        return code, v
    sch = {"at": float(at), "do": "resume" if (v.get("can") or {}).get("resume") else "rerun",
           "said": clock.text(at)}
    _write(_ui(state, rid) / SCHEDULED, sch)
    ensure(state, rid)
    return 200, {"ok": True, "scheduled": sch}


# Marks the round whose folder is ``ui`` as one that never started (live_again passes over it).
def _failed_start(ui: Path) -> None:
    rec = _read(ui / "started.json")
    if isinstance(rec, dict):
        with contextlib.suppress(OSError):
            from harness.ui import host_runs

            host_runs._write(ui / "started.json", {**rec, "failed": True})


# Returns: The id of a round started again from run ``rid`` (its started.json's again_of) that is
#   still starting or under way (running, waiting, paused; or its process not yet seen, for its
#   first minute), or "".
def live_again(state, rid: str) -> str:
    from harness.ui import host_runs

    base = host_runs.root_of(state) / host_runs.UI_DIR
    try:
        dirs = sorted((d for d in base.iterdir() if d.is_dir() and not d.is_symlink()),
                      key=lambda d: d.name, reverse=True)
    except OSError:
        return ""
    for d in dirs[:200]:
        rec = _read(d / "started.json")
        if not isinstance(rec, dict) or rec.get("again_of") != rid or rec.get("failed"):
            continue
        if rec.get("prepared") is False and _now() - float(rec.get("at") or 0) < 60:
            return d.name
        code, v = host_runs.view(state, d.name)
        st = v.get("state") if code == 200 else ""
        if st in ("starting", "running", "waiting", "paused"):
            return d.name
        if st == "not_started" and _now() - float(rec.get("at") or 0) < 60:
            return d.name
    return ""


# The card's presses (POST /api/entry-runs/<id>/finish {"action", ...}).
# Returns: (status, body).
def act(state, rid: str, body) -> tuple[int, dict]:
    body = body if isinstance(body, dict) else {}
    action = str(body.get("action") or "")
    if action == "approve":
        return approve(state, rid)
    if action == "merge":
        return merge(state, rid, body)
    if action == "fix":
        return fix(state, rid)
    if action == "leave":
        if _folder(state, rid) is None:
            return 404, {"error": tr("There is no such run.")}
        _set_intent(state, rid, left_at=_now())
        _unschedule(state, rid)
        return 200, {"ok": True, "words": tr("Left as it is.")}
    if action == "rerun":
        note = str(body.get("note") or "")[:MAX_FIX_NOTE]
        with _run_lock(rid):
            # Fix it and try again pressed twice (or on two pages): the round already started
            # for this run, never a second one beside it.
            again = live_again(state, rid)
            if again:
                return 202, {"run_id": again, "repeated": True,
                             "words": tr("It is already being tried again.")}
            code, out = relaunch(state, rid, note=note, node=str(body.get("node") or ""))
        if code == 202:
            out = {**out, "words": out.get("words") or tr("Trying it again as a new round.")}
        return code, out
    if action == "schedule":
        return schedule(state, rid, body.get("at"))
    if action in ("before_run", "before_skip"):
        from harness.ui import before_merge

        ticked = body.get("confirmed") if isinstance(body.get("confirmed"), list) else []
        return before_merge.press(state, rid, skip=action == "before_skip",
                                  confirmed=[str(x) for x in ticked])
    if action == "switch":
        return switch(state, rid, str(body.get("model") or ""))
    if action == "retry_open":
        intent = _intent(state, rid)
        if not intent.get("open_pr"):
            return 409, {"error": tr("Approve did not ask for a pull request.")}
        _set_intent(state, rid, error="", recovery="")
        return (200, {"ok": True}) if open_pr(state, rid) else (
            409, {"error": _intent(state, rid).get("error") or tr("It is not open yet.")})
    return 400, {"error": tr("Choose what to do.")}


# ------------------------------------------------------------------ the watcher

_WATCHED: dict[str, object] = {}
_LOCK = threading.Lock()
_THREAD: list[threading.Thread] = []
# Off in unit tests that drive advance() themselves: a watcher an earlier test left ends too.
AUTO = True


# Watches run rid while something is due for it: a pull request to open after Approve, an
# open pull request to read, or a scheduled resume.
def ensure(state, rid: str, folder: Path | None = None, *, intent: dict | None = None,
           scheduled: dict | None = None) -> None:
    from harness.host import publish

    if not _RUN_ID.match(rid or ""):
        return
    folder = folder or _folder(state, rid)
    if folder is None:
        return
    intent = _intent(state, rid) if intent is None else intent
    sch = scheduled if scheduled is not None else _read(_ui(state, rid) / SCHEDULED)
    phase = publish.watched(folder).get("phase")
    pending = intent.get("open_pr") and not intent.get("error") and _pr_rec(folder) is None
    live = _pr_rec(folder) is not None and phase not in DONE
    if not (pending or live or isinstance(sch, dict)):
        return
    with _LOCK:
        _WATCHED[rid] = state
        if AUTO and not (_THREAD and _THREAD[0].is_alive()):
            t = threading.Thread(target=_loop, name="pull-request-watch", daemon=True)
            _THREAD[:] = [t]
            t.start()


# Does what is due for run rid now: opens its pull request once Approve's change is on its
# branch, reads its open pull request when its interval has passed, starts a scheduled resume.
# Returns: Whether anything is still to watch for it.
@_per_run
def advance(state, rid: str, *, now: float | None = None) -> bool:
    from harness.host import publish
    from harness.ui import host_runs

    now = _now() if now is None else now
    folder = _folder(state, rid)
    if folder is None:
        return False
    more = False
    sch = _read(_ui(state, rid) / SCHEDULED)
    if isinstance(sch, dict):
        more = True
        if float(sch.get("at") or 0) <= now:
            _unschedule(state, rid)
            if sch.get("do") == "resume":
                host_runs.resume(state, rid, {})
            else:
                relaunch(state, rid)
            more = False
    intent = _intent(state, rid)
    if intent.get("open_pr") and not intent.get("error") and _pr_rec(folder) is None:
        # (Read from the run's records only, not its whole view: this runs every tick while
        # the host acts on the approval.)
        if host_runs._busy(rid):
            return True
        desc = host_runs._describe(folder) or {}
        if desc.get("applied"):
            open_pr(state, rid)
        elif desc.get("state") in ("ended", "interrupted"):
            _set_intent(state, rid, error="The approved change was not put on a branch, so "
                                          "there is nothing to open a pull request for.")
            return more
        else:
            return True
    if _pr_rec(folder) is not None:
        w = publish.watched(folder)
        if w.get("phase") in DONE:
            return more
        from harness.ui import before_merge

        if float(w.get("next_at") or 0) <= now or before_merge.moved_on(state, rid, w, now):
            w = poll(state, rid, now=now)
        more = more or w.get("phase") not in DONE
    return more


# Watches every run of the host runs folder that has something due (its pull request still open,
# one still to open after an Approve, a scheduled resume): called when the server starts, so the
# watch goes on with no page open.
def watch_all(state) -> None:
    from harness.host import runs
    from harness.ui import host_runs

    for r in runs.list_runs(host_runs.root_of(state))[:200]:
        ensure(state, r["run_id"], Path(r["folder"]))


# The watcher's loop: every TICK seconds, advance each watched run; a run with nothing left to
# watch is dropped; the loop ends when none is left, or AUTO is off.
def _loop() -> None:
    while True:
        time.sleep(TICK)
        with _LOCK:
            todo = list(_WATCHED.items())
            if not todo or not AUTO:
                _THREAD.clear()
                return
        for rid, state in todo:
            try:
                keep = advance(state, rid)
            except Exception:  # noqa: BLE001 - one run's failure never stops the watcher
                keep = True
            if not keep:
                with _LOCK:
                    if _WATCHED.get(rid) is state:
                        del _WATCHED[rid]


# Where a run keeps what its browser shows while it waits for an approval (a PNG per approval,
# written by harness.runtime.browser_relay), and the most bytes one is served.
SCREENS = "browser-screens"
MAX_SCREEN = 8 * 1024 * 1024
_APPROVAL_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


# Returns: The picture of what run rid's browser shows while approval ``aid`` waits (PNG
#   bytes), or None when there is none.
def screen(state, rid: str, aid: str) -> bytes | None:
    folder = _folder(state, rid)
    if folder is None or not _APPROVAL_ID.match(aid or ""):
        return None
    p = folder / SCREENS / f"{aid}.png"
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_SCREEN:
            return None
        return p.read_bytes()
    except OSError:
        return None


# Answers this module's routes. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path == "/api/finish-settings":
        handler._json(200, settings())
        return True
    m = re.match(r"^/api/entry-runs/([^/]+)/screen$", path)
    if m:
        got = query.get("id") if isinstance(query, dict) else ""
        aid = str((got[0] if isinstance(got, list) and got else got) or "")
        data = screen(handler.state, m.group(1), aid)
        if data is None:
            handler._json(404, {"error": tr("There is no picture of its screen.")})
        else:
            handler._send(200, data, "image/png")
        return True
    return False


def post(handler, path: str, body) -> bool:
    if path == "/api/finish-settings":
        handler._json(*save_settings(body))
        return True
    m = re.match(r"^/api/entry-runs/([^/]+)/finish$", path)
    if m:
        handler._json(*act(handler.state, m.group(1), body))
        return True
    return False


__all__ = ("act", "advance", "approve", "approved", "budget_of", "decision_of", "ensure",
           "failure_of", "finish_of", "fix", "listing_pr", "merge", "open_pr", "opens_pr",
           "phase_of",
           "plan_limit_of", "poll", "relaunch", "retries_of", "save_settings", "schedule",
           "settings", "summary", "switch", "view_parts", "watch_all", "with_note")
