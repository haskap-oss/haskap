# harness/ui/notifications_routes.py
# Purpose: Notifications (the bell in the sidebar's foot, its list, the cards and the system
#   notifications the page shows from it): the API over the list Haskap keeps
#   (harness.runtime.notifications), and the watcher that records each event where it happens,
#   whether or not a page is open: a turn of Haskap answered or stopped, a question for the
#   person, a run waiting for their decision or at its spending limit, a run that finished or
#   failed, a pull request that became ready, failed a check, was asked for changes, conflicts
#   or was merged, the workflow before a merge that could not start on a pull request the person
#   pushed, a saved workflow's set times (missed, skipped, could not start, did not finish:
#   harness.ui.workflow_schedules), and entries' services and scheduled jobs (harness.entries.services notices).
# Used by: harness.ui.server (Handler.do_GET and _do_post hand these paths here, after the
#   owner's session and the same-site rule were checked; UIState's run-control loop calls scan
#   every few seconds); harness/ui/page/notifications.js.
#
# GET  /api/notifications[?scan=1]       {items (newest first), needs, unread, rev, keep, settings,
#                                         login (Start Haskap when I log in, for a Haskap run from its
#                                         source: {can, on}, harness.runtime.login_start)}
#                                         (scan=1 reads the sources first, now)
# POST /api/notifications/read {ids} | {all: true}   marks them read (on every device)
# POST /api/notifications/act {id}       the person acted on it: read, and a failure seen is done
# POST /api/notifications/dismiss {id}   removes it from the list
# POST /api/notifications/clear {}       clears the list but what still needs the person
# POST /api/notifications/settings {...} Settings > Notifications (harness.runtime.notifications)
# POST /api/notifications/login {on}     turns the start at login on or off
#
# The watcher only reads: runs' folders (harness.host.runs), conversations
# (harness.haskap_agents) and services' notices; what it last saw is kept with the list, so a change is said once, also when it
# happened while Haskap was closed. The first read of a source records what needs the person
# now and nothing that already finished.

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from harness.platform import native
from harness.ui.words import _WORDS, N_, as_sayings, tr

# The least time between two reads of the sources, unless one is asked for (scan=1).
MIN_GAP = 2.0
_SCAN = threading.Lock()
_LAST = [0.0]

# What the notifications are said with (harness/platform/shared/native/src/ui/notices.rs says which when).
NOTICE_WORDS = {
    "question": N_("A question for you"),
    "answer": N_("Answer"),
    "review": N_("Review"),
    "open": N_("Open"),
    "open_run": N_("Open the run"),
    # Where it is.
    "conversation": N_("Conversation"),
    "conversation_of": N_("Conversation · {title}"),
    "catalog": N_("Catalog · {name}"),
    "catalog_job": N_("Catalog · {name} · scheduled job"),
    "catalog_jobs": N_("Catalog · {name} · scheduled jobs"),
    "run": N_("Run{#a run}"),
    "schedule": N_("Schedule"),
    "crews": N_("Crews"),
    # A conversation with Haskap.
    "haskap_waits": N_("Haskap is waiting for your answer."),
    "turn_stopped": N_("Haskap’s turn stopped"),
    "answered": N_("Haskap answered"),
    # A run.
    "an_extra": N_("An extra"),
    "the_run": N_("The run"),
    "approval": N_("Approval needed"),
    "run_decision": N_("{goal}: the run waits for your decision."),
    "run_limit": N_("{goal}: paused at its spending limit."),
    "asks": N_("{name} is waiting for your answer: {question}"),
    "run_finished": N_("Run finished"),
    "run_failed": N_("The run failed"),
    "job_failed": N_("A scheduled job failed"),
    "not_finished": N_("{goal}: it ended without finishing."),
    "run_stopped": N_("The run stopped unexpectedly"),
    "job_stopped": N_("A scheduled job stopped unexpectedly"),
    "run_not_started": N_("The run did not start"),
    "job_not_started": N_("A scheduled job did not start"),
    # Its pull request.
    "pull_blocked": N_("#{n} waits: “{name}” could not start"),
    "pull_ready": N_("#{n} is ready to merge"),
    "pull_merged": N_("#{n} was merged"),
    "pull_failed": N_("#{n} failed a check"),
    "pull_changes": N_("#{n}: {who} asked for changes"),
    "pull_changes_of_one": N_("#{n}: a reviewer asked for changes"),
    "pull_conflict": N_("#{n} has a merge conflict"),
    # A service.
    "service_answering": N_("{name} is answering"),
    "service_off": N_("{name} is off"),
    "service_stopped": N_("{name} stopped"),
    "service_failing": N_("{name} keeps failing"),
    "service_limit": N_("{name} reached its spending limit"),
    "service_skipped": N_("A scheduled job was skipped"),
    # A crew's invite.
    "asked_to_join": N_("Asked to join a crew"),
    "invite_of": N_("{who} asked you to join {crew}."),
    "invite": N_("Someone asked you to join {crew}."),
    # The workflow before a merge, on a pull request the person pushed.
    "pushed_confirm": N_("“{name}” needs your confirmation before it runs on #{n}"),
    "pushed_blocked": N_("“{name}” could not start on #{n}"),
    # A workflow that runs at set times.
    "runs_late": N_("Runs now, after a missed time: {name}"),
    "late_times": N_("It was due {when}, when Haskap was not running. {n} times were missed; it "
                     "runs once."),
    "late_once": N_("It was due {when}, when Haskap was not running."),
    "was_skipped": N_("“{name}” was skipped this time"),
    "still_going": N_("Its last run was still going at {when}."),
    "schedule_confirm": N_("“{name}” needs your confirmation before it runs"),
    "schedule_blocked": N_("“{name}” could not run at its time"),
    "schedule_failed": N_("“{name}” did not finish"),
}
_NOTICES = native.part("notices").Notices(native.part("words").Sentences(NOTICE_WORDS, _WORDS))


# ------------------------------------------------------------------ reading the sources

# Returns: {cid: {"title", "speaking", "asking", "stop", "runs": [run ids]}} for the
#   conversations with Haskap, or None when they could not be read.
def _planner() -> dict | None:
    try:
        from harness.ui import agents_routes

        rows = agents_routes.sidebar()["planner"]
    except Exception:  # noqa: BLE001 - not read now: kept as last seen
        return None
    out = {}
    for r in rows:
        cid = str(r.get("id") or "")
        if not cid:
            continue
        speaking = bool(r.get("speaking"))
        out[cid] = {"title": str(r.get("title") or tr("Conversation with Haskap")),
                    "speaking": speaking, "stop": str(r.get("stop") or ""),
                    "asking": r.get("state") == "asking" and not speaking and not r.get("stop"),
                    "runs": [str(x.get("run_id") or "") for x in r.get("runs") or []]}
    return out


# Returns: {run id: what the notifications need of it} for the newest host runs, or None. (Read in Rust:
#   harness/platform/shared/native/src/ui/run_lists.rs.)
def _runs(state) -> dict | None:
    try:
        from harness.ui import host_runs

        return native.part("run_lists").noted(host_runs.root_of(state), host_runs.LISTED)
    except Exception as exc:  # noqa: BLE001 - not read now: kept as last seen
        print(f"notifications: runs: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


# Returns: What run ``folder``, at work, asks you, and what its browser does: ("", "") for nothing. (A question's first
#   line: what Haskap itself asks says more below it.)
def _asked(folder: Path) -> tuple[str, str]:
    from harness.ui import host_runs

    asked, browser = host_runs.asking_of(folder), host_runs.browser_approval_of(folder)
    return ((str(asked[0].get("question") or "").split("\n")[0] or tr("It asks a question.")) if asked else "",
            (str(browser.get("question") or "") or tr("Its browser waits for your approval.")) if browser else "")


# Returns: (the services' notices after ``after``, its "now"), or None when not read.
def _services(after: float):
    try:
        from harness.entries import services

        d = services.notices(after)
        return d.get("notices") or [], float(d.get("now") or time.time())
    except Exception:  # noqa: BLE001 - not read now
        return None


# Returns: The crews this Haskap's person was asked to join, waiting for Join or Decline
#   (Settings, Crews, "Ask before joining a crew"): {crew id: {"name", "host_name"}}; None when
#   they cannot be read now.
def _crew_invites() -> dict | None:
    try:
        from harness.crews import store

        return {r["crew"]: {"name": r["name"], "host_name": r["host_name"]}
                for r in store.Place().invites() if not r["joining"]}
    except Exception:  # noqa: BLE001 - not read now
        return None


# Returns: The person's own pull requests the workflow before a merge could not start on
#   (harness.ui.before_merge.pushed; one that ran or runs is said by its run): {"<repo>#<number>":
#   {"number", "name", "why", "confirm" (it waits for their confirmation)}}; None when not read.
def _pushed(state) -> dict | None:
    try:
        from harness.ui import before_merge

        return {f"{p['repo']}#{p['number']}": {
            "number": p["number"], "name": p["name"], "confirm": bool(p["confirm"]),
            "why": p["why"] or " ".join(c["text"] for c in p["confirm"])}
            for p in before_merge.pushed(state) if p["state"] == "blocked"}
    except Exception:  # noqa: BLE001 - not read now
        return None


# Returns: What there is to say of the workflows that run at set times
#   (harness.ui.workflow_schedules.signals), or None when not read.
def _schedules(state) -> dict | None:
    try:
        from harness.ui import workflow_schedules

        return workflow_schedules.signals(state)
    except Exception as exc:  # noqa: BLE001 - not read now
        print(f"notifications: schedules: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


# Reads the sources and records what changed since the last read (all in the list's lock).
# Returns: The items added.
def scan(state, force: bool = False) -> list[dict]:
    if not force and time.monotonic() - _LAST[0] < MIN_GAP:
        return []
    if not _SCAN.acquire(blocking=force):
        return []
    try:
        _LAST[0] = time.monotonic()
        planner = _planner()
        runs = _runs(state)
        invites = _crew_invites()
        pushed = _pushed(state)
        timed = _schedules(state)
        from harness.runtime import notifications

        def decide(seen: dict):
            # (Every text worded here keeps its saying: the list says it in the language in
            # force whenever it is read, not the one of the moment it happened.)
            with as_sayings():
                # (Since now at the first look: what the services said before is no news.)
                is_first = "services_after" not in seen
                services = _services(time.time() if is_first else float(seen["services_after"] or 0))
                return _NOTICES.decide(seen, services, planner, runs, invites, pushed, timed)

        return notifications.observe(decide)
    except Exception as exc:  # noqa: BLE001 - the next read tries again
        print(f"notifications: {type(exc).__name__}: {exc}", file=sys.stderr)
        return []
    finally:
        _SCAN.release()


# ------------------------------------------------------------------ the API

def _full(extra: dict | None = None) -> dict:
    from harness.runtime import login_start, notifications

    return {**notifications.view(), "settings": notifications.settings(),
            "login": login_start.state(), **(extra or {})}


def get(handler, path: str, query: dict) -> bool:
    if path != "/api/notifications":
        return False
    scan(handler.state, force=(query.get("scan") or [""])[0] == "1")
    handler._json(200, _full())
    return True


def _ids(body) -> list[str] | None:
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids or len(ids) > 200 \
            or not all(isinstance(i, str) and 0 < len(i) <= 80 for i in ids):
        return None
    return ids


def _one(body) -> str | None:
    iid = body.get("id") if isinstance(body, dict) else None
    return iid if isinstance(iid, str) and 0 < len(iid) <= 80 else None


def post(handler, path: str, body: dict) -> bool:
    if not path.startswith("/api/notifications/"):
        return False
    from harness.runtime import notifications

    what = path[len("/api/notifications/"):]
    if what == "read":
        if isinstance(body, dict) and body.get("all") is True:
            notifications.mark_read(None)
        else:
            ids = _ids(body)
            if ids is None:
                handler._json(400, {"error": tr("Say which notifications to mark read.")})
                return True
            if not notifications.mark_read(ids):
                handler._json(404, {"error": tr("There is no such notification.")})
                return True
        handler._json(200, _full({"ok": True}))
        return True
    if what in ("act", "dismiss"):
        iid = _one(body)
        if iid is None:
            handler._json(400, {"error": tr("Say which notification.")})
            return True
        found = notifications.act(iid) if what == "act" else notifications.dismiss(iid)
        if not found:
            handler._json(404, {"error": tr("There is no such notification.")})
            return True
        handler._json(200, _full({"ok": True}))
        return True
    if what == "clear":
        gone = notifications.clear()
        handler._json(200, _full({"ok": True, "cleared": gone}))
        return True
    if what == "settings":
        got = notifications.save_settings(body)
        handler._json(200 if got["ok"] else 400, got)
        return True
    if what == "login":
        from harness.runtime import login_start

        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            handler._json(400, {"error": tr("A switch is either on or off.")})
            return True
        try:
            login_start.turn(on)
        except OSError as exc:
            handler._json(409, {"error": tr("The file that starts Haskap at login could not be "
                                            "changed: {error}.", error=exc.strerror or str(exc)),
                                "login": login_start.state()})
            return True
        handler._json(200, _full({"ok": True}))
        return True
    handler._json(404, {"error": tr("There is no such notifications action.")})
    return True
