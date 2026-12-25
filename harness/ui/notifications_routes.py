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

from harness.runtime import language
from harness.ui.words import as_sayings, tr

# The least time between two reads of the sources, unless one is asked for (scan=1).
MIN_GAP = 2.0
_SCAN = threading.Lock()
_LAST = [0.0]

# What event each pull request phase is.
PR_WORDS = {"ready": "done", "merged": "done", "failed": "failed", "changes": "failed",
            "conflict": "failed", "blocked": "failed"}
# What event each kind of service notice is (harness.entries.services NOTIFY).
SERVICE_EVENTS = {"answering": "done", "off": "done", "stopped": "failed", "failing": "failed",
                  "limit": "failed", "skipped": "failed", "asking": "question"}


# Returns: The title of pull request number n's phase (a PR_WORDS key); who asked for changes;
#   workflow: the one before its merge that could not start.
def _pr_title(phase: str, n, who: str, workflow: str = "") -> str:
    if phase == "blocked":
        return tr("#{n} waits: “{name}” could not start", n=n, name=workflow)
    if phase == "ready":
        return tr("#{n} is ready to merge", n=n)
    if phase == "merged":
        return tr("#{n} was merged", n=n)
    if phase == "failed":
        return tr("#{n} failed a check", n=n)
    if phase == "changes":
        return (tr("#{n}: {who} asked for changes", n=n, who=who) if who
                else tr("#{n}: a reviewer asked for changes", n=n))
    return tr("#{n} has a merge conflict", n=n)


# Returns: The title of a service notice of kind (a SERVICE_EVENTS key) for the service name.
def _service_title(kind: str, name: str) -> str:
    if kind == "answering":
        return tr("{name} is answering", name=name)
    if kind == "off":
        return tr("{name} is off", name=name)
    if kind == "stopped":
        return tr("{name} stopped", name=name)
    if kind == "failing":
        return tr("{name} keeps failing", name=name)
    if kind == "limit":
        return tr("{name} reached its spending limit", name=name)
    if kind == "skipped":
        return tr("A scheduled job was skipped")
    return tr("A question for you")
LIVE = ("running", "starting", "waiting", "paused")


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


# Returns: {run id: what the notifications need of it} for the newest 50 host runs, or None.
def _runs(state) -> dict | None:
    try:
        from harness.host import runs
        from harness.ui import host_runs, run_finish

        out = {}
        for r in runs.list_runs(host_runs.root_of(state))[:50]:
            r = host_runs.listed_run(state, r)
            folder = Path(r["folder"])
            st = r["state"]
            started = host_runs._read(folder.parent / host_runs.UI_DIR / r["run_id"] / "started.json")
            started = started if isinstance(started, dict) else {}
            status = r.get("status") or {}
            row = {"state": str(st or ""), "outcome": str(status.get("outcome") or ""),
                   "reason": str(status.get("reason") or ""), "goal": str(r.get("goal") or ""),
                   "purpose": str(started.get("purpose") or ""),
                   "point": str(started.get("entry_point") or ""), "entry": "", "entry_name": "",
                   "question": "", "browser": "", "pr": None,
                   "schedule": bool(started.get("schedule")),
                   "outdated": bool(run_finish._intent(state, r["run_id"]).get("outdated"))}
            if row["purpose"]:
                wf = host_runs._read(folder / "host" / "workflow.json")
                row["entry"] = str(host_runs._entry_node(wf).get("entry") or "")
                row["entry_name"] = str((host_runs._entry_view(row["entry"]).get("entry") or {})
                                        .get("name") or row["entry"]) if row["entry"] else ""
            if st == "running":
                asked = host_runs.asking_of(folder)
                if asked:
                    # (Its first line: what Haskap itself asks says more below it.)
                    row["question"] = (str(asked[0].get("question") or "").split("\n")[0]
                                       or tr("It asks a question."))
                b = host_runs.browser_approval_of(folder)
                if b:
                    row["browser"] = (str(b.get("question") or "")
                                      or tr("Its browser waits for your approval."))
            row["pr"] = run_finish.listing_pr(folder)
            out[r["run_id"]] = row
        return out
    except Exception as exc:  # noqa: BLE001 - not read now: kept as last seen
        print(f"notifications: runs: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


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


# ------------------------------------------------------------------ deciding what to say

class _Out:
    def __init__(self):
        self.adds: list[dict] = []
        self.resolves: set[str] = set()

    def add(self, event, title, words="", where="", **kw):
        self.adds.append({"event": event, "title": title, "words": words, "where": where, **kw})


def _conv_of(planner: dict, rid: str) -> tuple[str, str]:
    for cid, c in (planner or {}).items():
        if rid in c.get("runs", []):
            return cid, c.get("title") or ""
    return "", ""


# Says the changes of the conversations with Haskap: an answer, a stop, a question.
def _say_planner(out: _Out, before: dict | None, now: dict) -> None:
    first = before is None
    before = before or {}
    for cid, c in now.items():
        b = before.get(cid)
        where = tr("Conversation · {title}", title=c["title"])
        common = {"open": {"kind": "planner", "id": cid}, "conversation": cid, "part": "turn-toast",
                  "name": c["title"]}
        key = f"planner:{cid}:ask"
        if c["asking"] and (b is None or not b.get("asking")):
            out.add("question", tr("A question for you"), tr("Haskap is waiting for your answer."),
                    where, key=key, action=tr("Answer"), **common)
        elif not c["asking"] and b and b.get("asking"):
            out.resolves.add(key)
        if first or b is None or not b.get("speaking") or c["speaking"] or c["asking"]:
            continue
        if c["stop"]:
            out.add("done", tr("Haskap’s turn stopped"), c["title"], tr("Conversation"), bad=True,
                    **common)
        else:
            out.add("done", tr("Haskap answered"), c["title"], tr("Conversation"), **common)


# Says the changes of host runs: a decision, a question, a browser approval, a spending limit,
# the end, and its pull request.
def _say_runs(out: _Out, before: dict | None, now: dict, planner: dict) -> None:
    before = before or {}
    for rid, r in now.items():
        b = before.get(rid)
        cid, ctitle = _conv_of(planner, rid)
        name = r["entry_name"] or r["entry"] or tr("An extra")
        if cid:
            where = tr("Conversation · {title}", title=ctitle)
        elif r["purpose"] == "scheduled":
            where = tr("Catalog · {name} · scheduled job", name=name)
        elif r["purpose"]:
            where = tr("Catalog · {name}", name=name)
        else:
            where = tr("Run{#a run}")
        goal = r["goal"] or (name if r["purpose"] else tr("The run"))
        part = "service-toast" if r["purpose"] == "service" else "run-toast"
        common = {"open": {"kind": "entryrun", "id": rid}, "conversation": cid, "run": rid}

        def need(flag: bool, was: bool, key: str, event: str, title: str, words: str, action: str,
                 *, where=where, part=part, common=common):
            if flag and not was:
                out.add(event, title, words, where, key=key, action=action, part=part, **common)
            elif not flag and was:
                out.resolves.add(key)

        bb = b or {}
        # (A round before a merge that Haskap is ending asks for nothing any more.)
        asks_you = not r.get("outdated")
        need(r["state"] == "waiting" and asks_you, bb.get("state") == "waiting" and not bb.get("outdated"), f"run:{rid}:decide",
             "approval", tr("Approval needed"),
             tr("{goal}: the run waits for your decision.", goal=goal), tr("Review"))
        # (A service's spending limit is said by the service's own notice.)
        budget = r["state"] == "paused" and r["reason"] == "budget" and r["purpose"] != "service" \
            and asks_you
        need(budget, bb.get("state") == "paused" and bb.get("reason") == "budget"
             and not bb.get("outdated"),
             f"run:{rid}:budget", "approval", tr("Approval needed"),
             tr("{goal}: paused at its spending limit.", goal=goal), tr("Review"))
        asks = (tr("{name} is waiting for your answer: {question}", name=name,
                   question=r["question"]) if r["purpose"] and r["question"]
                else r["question"] or "")
        need(bool(r["question"]), bool(bb.get("question")), f"run:{rid}:ask", "question",
             tr("A question for you"), asks, tr("Answer"))
        need(bool(r["browser"]), bool(bb.get("browser")), f"run:{rid}:browser", "approval",
             tr("Approval needed"), r["browser"] or "", tr("Review"))
        # Its end, said once, when it was live at the last read (a service's or a setup step's
        # end is said by the service's own notices or its page).
        # (An agent's own run, the Researcher's GPT Researcher, is said by the agent in the chat; a
        # round before a merge that Haskap ended, its pull request having moved on, did not fail.)
        if bb.get("state") in LIVE and r["state"] not in LIVE \
                and r["purpose"] not in ("service", "setup", "agent") and not r.get("outdated"):
            job = r["purpose"] == "scheduled"
            if r["state"] == "ended" and r["outcome"] == "completed":
                if r["purpose"] != "scheduled":
                    out.add("done", tr("Run finished"), goal, where, part=part, **common)
            elif r.get("schedule"):
                pass        # (Said once while the reason is the same: _say_schedules.)
            elif r["state"] == "ended" and r["outcome"] != "rejected":
                title = tr("A scheduled job failed") if job else tr("The run failed")
                out.add("failed", title, tr("{goal}: it ended without finishing.", goal=goal),
                        where, action=tr("Open the run"), part=part, key=f"run:{rid}:end",
                        **common)
            elif r["state"] in ("interrupted", "not_started"):
                if r["state"] == "interrupted":
                    title = (tr("A scheduled job stopped unexpectedly") if job
                             else tr("The run stopped unexpectedly"))
                else:
                    title = (tr("A scheduled job did not start") if job
                             else tr("The run did not start"))
                out.add("failed", title, goal, where, action=tr("Open the run"), part=part,
                        key=f"run:{rid}:end", **common)
        # Retire earlier blockers even when the new phase (pending, closed, ...) is silent.
        p = r.get("pr") or {}
        phase = p.get("phase")
        if not phase or phase == (bb.get("pr") or {}).get("phase"):
            continue
        for previous, kind in PR_WORDS.items():
            if kind == "failed" and previous != phase:
                out.resolves.add(f"run:{rid}:pr:{previous}")
        event = PR_WORDS.get(phase)
        # On first seeing a run, say only what still needs the person.
        if not event or (b is None and event == "done"):
            continue
        words = p.get("check") if phase == "failed" else ""
        out.add(event, _pr_title(phase, p.get("number"), p.get("who") or "",
                               p.get("workflow") or ""),
                words or ctitle or goal, where,
                action=tr("Open the run") if event == "failed" else "",
                part="pr-toast", key=f"run:{rid}:pr:{phase}" if event == "failed" else "",
                **common)


# Says the services' and scheduled jobs' notices.
def _say_services(out: _Out, notices: list[dict]) -> None:
    for n in notices:
        kind = str(n.get("kind") or "")
        if kind not in SERVICE_EVENTS:
            continue
        event = SERVICE_EVENTS[kind]
        name = str(n.get("name") or n.get("entry_name") or n.get("entry") or "")
        cron = n.get("point") == "cron"
        place = str(n.get("entry_name") or name)
        where = (tr("Catalog · {name} · scheduled jobs", name=place) if cron
                 else tr("Catalog · {name}", name=place))
        run = str(n.get("run") or "")
        asking = kind == "asking" and run
        # (A service's words kept with their saying: the list says them in the language in
        # force when it is read.)
        said = n.get("say")
        words = language.kept(said) if isinstance(said, dict) else str(n.get("words") or "")
        out.add(event, _service_title(kind, name), words, where,
                open={"kind": "entryrun", "id": run} if asking else {"kind": "catalog", "id": str(n.get("entry") or "")},
                run=run, part="service-toast",
                action=tr("Answer") if asking else (tr("Open") if event != "done" else ""),
                key=f"run:{run}:ask" if asking else "")


# Says each crew invite that arrived (it needs the person: Join or Decline in Settings, Crews),
#   and resolves the ones answered.
def _say_crew_invites(out: _Out, before: dict | None, now: dict) -> None:
    before = before or {}
    for cid, row in now.items():
        if cid not in before:
            words = (tr("{who} asked you to join {crew}.", who=row["host_name"], crew=row["name"])
                     if row["host_name"]
                     else tr("Someone asked you to join {crew}.", crew=row["name"]))
            out.add("question", tr("Asked to join a crew"), words, tr("Crews"),
                    open={"kind": "settings", "id": "crews"}, key=f"crew-invite:{cid}",
                    action=tr("Answer"), part="crew-invite-toast")
    for cid in before:
        if cid not in now:
            out.resolves.add(f"crew-invite:{cid}")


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


# Says each of those once, and again when what it waits for changed; resolves the ones gone.
def _say_pushed(out: _Out, before: dict | None, now: dict) -> None:
    before = before or {}
    for key, p in now.items():
        what = "confirm" if p["confirm"] else "blocked"
        if (before.get(key) or {}).get("what") == what:
            continue
        out.resolves.add(f"pushed:{key}:{'blocked' if p['confirm'] else 'confirm'}")
        title = (tr("“{name}” needs your confirmation before it runs on #{n}", name=p["name"],
                    n=p["number"]) if p["confirm"]
                 else tr("“{name}” could not start on #{n}", name=p["name"], n=p["number"]))
        out.add("approval" if p["confirm"] else "failed", title, p["why"], key.rsplit("#", 1)[0],
                open={"kind": "profiles", "id": "workflows"}, key=f"pushed:{key}:{what}",
                action=tr("Review"), part="pr-toast")
    for key, was in before.items():
        if key not in now:
            out.resolves.add(f"pushed:{key}:{was.get('what')}")


# Returns: What there is to say of the workflows that run at set times
#   (harness.ui.workflow_schedules.signals), or None when not read.
def _schedules(state) -> dict | None:
    try:
        from harness.ui import workflow_schedules

        return workflow_schedules.signals(state)
    except Exception as exc:  # noqa: BLE001 - not read now
        print(f"notifications: schedules: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None


# Says a scheduled workflow that ran after its time or whose time was skipped, once each, and one that
#   could not start or did not finish: again only when the reason changes, and done with once a run of
#   it goes well or the schedule is deleted.
def _say_schedules(out: _Out, before: dict | None, now: dict) -> None:
    from harness.ui import clock

    for sid, s in now.items():
        was = (before or {}).get(sid) or {}
        key, name = f"schedule:{sid}", s["name"]
        common = {"open": {"kind": "profiles", "id": "workflows", "schedule": sid},
                  "part": "run-toast"}
        run = {"open": {"kind": "entryrun", "id": s["run_id"]}, "run": s["run_id"],
               "part": "run-toast"}
        if s["late"] and s["late"] != was.get("late"):
            out.add("done", tr("Runs now, after a missed time: {name}", name=name),
                    tr("It was due {when}, when Haskap was not running. {n} times were missed; it "
                       "runs once.", when=clock.text(s["due"]), n=s["times"]) if s["times"] > 1 else
                    tr("It was due {when}, when Haskap was not running.",
                       when=clock.text(s["due"])), tr("Schedule"), **run)
        if s["skipped"] and s["skipped"] != was.get("skipped"):
            out.add("done", tr("“{name}” was skipped this time", name=name),
                    tr("Its last run was still going at {when}.", when=clock.text(s["due"])),
                    tr("Schedule"), **run)
        t = s["trouble"]
        if t is None:
            if was.get("what"):
                out.resolves.add(key)
            continue
        if s["what"] == was.get("what"):
            continue
        out.resolves.add(key)       # (What was said of it before, for another reason.)
        if t["kind"] == "confirm":
            out.add("approval", tr("“{name}” needs your confirmation before it runs", name=name),
                    " ".join(c["text"] for c in t["confirm"]), tr("Schedule"), key=key,
                    action=tr("Review"), **common)
        elif t["kind"] == "blocked":
            out.add("failed", tr("“{name}” could not run at its time", name=name), t["why"],
                    tr("Schedule"), key=key, action=tr("Review"), **common)
        else:
            out.add("failed", tr("“{name}” did not finish", name=name), t["why"], tr("Schedule"),
                    key=key, action=tr("Open the run"), open={"kind": "entryrun", "id": t["run_id"]},
                    run=t["run_id"], part="run-toast")
    for sid, was in (before or {}).items():
        if sid not in now and was.get("what"):
            out.resolves.add(f"schedule:{sid}")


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
                return _decide(seen)

        def _decide(seen: dict):
            out = _Out()
            new = dict(seen)
            if "services_after" not in seen:
                got = _services(time.time())
                if got is not None:
                    new["services_after"] = got[1]
            else:
                got = _services(float(seen.get("services_after") or 0))
                if got is not None:
                    _say_services(out, got[0])
                    new["services_after"] = max([float(seen.get("services_after") or 0)]
                                                + [float(n.get("at") or 0) for n in got[0]])
            if planner is not None:
                _say_planner(out, seen.get("planner"), planner)
                new["planner"] = {k: {x: v[x] for x in ("speaking", "asking", "stop")}
                                  for k, v in planner.items()}
            if runs is not None:
                _say_runs(out, seen.get("runs"), runs, planner or {})
                new["runs"] = {k: {"state": v["state"], "reason": v["reason"],
                                   "question": bool(v["question"]), "browser": bool(v["browser"]),
                                   "pr": {"phase": (v["pr"] or {}).get("phase")} if v["pr"] else None}
                               for k, v in runs.items()}
            if invites is not None:
                _say_crew_invites(out, seen.get("crew_invites"), invites)
                new["crew_invites"] = {k: {} for k in invites}
            if pushed is not None:
                _say_pushed(out, seen.get("pushed"), pushed)
                new["pushed"] = {k: {"what": "confirm" if v["confirm"] else "blocked"}
                                 for k, v in pushed.items()}
            if timed is not None:
                _say_schedules(out, seen.get("schedules"), timed)
                new["schedules"] = {k: {x: v[x] for x in ("what", "late", "skipped")}
                                    for k, v in timed.items()}
            return new, out.adds, out.resolves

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
