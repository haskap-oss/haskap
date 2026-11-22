# harness/voice/call_actions.py
# Purpose: Approvals and run changes said on a voice call ("approve it", "go on", "raise the limit to 7 dollars", "fix it", "merge it", "move tests to PC 2", "stop the run", "pause the run"): what the person said read as one of them (strictly: a whole short command, never a guess), what it means for the conversation's run now said back in one sentence that ends "Shall I?", their answer read as yes, no or unclear, and, only on a yes, the action taken through exactly the server path the card's button takes.
# Used by: harness.voice.call (Call.route, Call.confirm and the job that answers a pending
#   action), harness.voice.call_tools (Haskap's ask_to_do tool, for words the strict reading
#   does not catch), tests/voice/test_voice_call_run.py.
#
# The paths, each the one a button of the chat takes (so approval mode, R3 always asking, push
# always asking and the spending cap apply the same way):
#   approve (the Done card)         harness.ui.run_finish.act {"action": "approve"}
#   approve / go on (a decision)    harness.ui.host_runs.decide {"decision": "approve"}
#   approve (a browser's login)     harness.ui.host_runs.approve_action {"decision": "approve"}
#   approve (a call request)        harness.voice.call.Call.decide (the stage's Approve)
#   go on / raise the limit         harness.ui.host_runs.resume {"max_usd"}
#   go on at the plan's reset       harness.ui.run_finish.act {"action": "schedule"}
#   fix it                          harness.ui.run_finish.act {"action": "fix" | "rerun"}
#   merge it                        harness.ui.run_finish.act {"action": "merge"}
#   move a step to a machine        harness.ui.host_runs.propose, then answer_proposal (Apply)
#   stop / pause the run            harness.ui.host_runs.stop / pause
# Nothing here acts without the person's yes: plan() only says what would be done; execute() is
# called by the call only after answer() read a clear yes to that one sentence.

from __future__ import annotations

import re
import secrets
import time

# How long a sentence that waits for a yes stays open (seconds); after that it is dropped.
PENDING_SECONDS = 180.0
# An answer of at most this many words that is neither yes nor no is asked again; a longer one
#   is the person moving on (nothing is done).
UNCLEAR_WORDS = 8
ACTIONS = ("approve", "go_on", "raise_limit", "fix", "merge", "move_step", "stop_run",
           "pause_run")

_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
            "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
            "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
            "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100}
# Words before and after a command that change nothing ("okay Haskap, approve it please").
_HEAD = re.compile(r"^(?:(?:ok(?:ay)?|so|right|alright|all right|well|hey|yes|yeah|now|then|"
                   r"haskap|please|and|great|good|perfect|cool|nice|(?:that |it )?looks good|"
                   r"sounds good)[\s,.!]+)*"
                   r"(?:(?:can|could|would|will) you\s+|go ahead and\s+|let'?s\s+|"
                   r"i want you to\s+|i'?d like you to\s+|please\s+)*")
_TAIL = re.compile(r"(?:[\s,]+(?:please|now|then|for me|thanks|thank you|haskap|right now))*"
                   r"[\s.!?]*$")
_COMMANDS = [
    ("raise_limit", re.compile(
        r"(?:raise|increase|up|bump|lift|set|make|put)(?: up)? (?:the |its |it'?s |my |your )?"
        r"(?:spending |run'?s? |money )?(?:limit|cap|budget|maximum)(?: (?:up )?(?:to|at))? "
        r"(?P<amt>.+)|(?:raise|increase|bump) it(?: up)? to (?P<amt2>.+)")),
    ("move_step", re.compile(
        r"(?:move|put|send|shift|run) (?:the )?(?P<step>[\w .'’-]+?)(?: step)? "
        r"(?:to|on|onto|over to) (?:the )?(?P<machine>[\w .'’-]+)")),
    ("stop_run", re.compile(r"(?:stop|end|cancel|kill|halt|abort) (?:the |this |that )?run")),
    ("pause_run", re.compile(r"pause(?: (?:it|the run|this run|that run))?")),
    ("merge", re.compile(r"merge(?: (?:it|that|this|the (?:pull request|pr|change|branch)|"
                         r"(?:pull request |pr )?(?:number )?#?\d+))?")),
    ("fix", re.compile(r"(?:fix|repair) (?:it|that|this|the (?:check|checks|test|tests|failure|"
                       r"conflict|problem|pull request|pr))(?: and try again)?|"
                       r"try (?:it )?again")),
    ("approve", re.compile(r"(?:approve|accept)(?: (?:it|this|that|them|the "
                           r"(?:run|change|changes|step|plan|pull request|pr|result|work)))?")),
    ("go_on", re.compile(r"go on|carry on|continue|keep going|move on|resume(?: (?:it|the run))?|"
                         r"let it (?:go on|continue|carry on|run|keep going)|"
                         r"go on (?:with it|to the next step)")),
]
_YES = (r"(?:yes|yeah|yep|yup|yes please|sure|sure thing|of course|ok|okay|do it|go ahead|"
        r"go for it|please do|correct|that'?s right|right|absolutely|definitely|confirm|"
        r"confirmed|i do|you may|please)")
_NO = (r"(?:no|nope|nah|no thanks|no thank you|don'?t|do not|don'?t do it|cancel|cancel it|"
       r"stop|not now|not yet|wait|hold on|never mind|nevermind|forget it|leave it)")
_YES_ALL = re.compile(rf"^{_YES}(?:[\s,.!]+{_YES})*$")
_NO_ALL = re.compile(rf"^{_NO}(?:[\s,.!]+{_NO})*$")


def _norm(text: str) -> str:
    t = str(text or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return " ".join(t.split()).strip(" .!?,")


# Returns: Dollars said as words or digits ("7", "$7.50", "seven dollars", "twenty five"), or
#   None when it is not an amount.
def amount(text: str) -> float | None:
    t = _norm(text).replace("$", " ")
    t = re.sub(r"\b(?:us |u\.s\. )?(?:dollars?|bucks|usd)\b", " ", t).strip()
    m = re.fullmatch(r"(\d{1,4}(?:\.\d{1,2})?)", t)
    if m:
        return float(m.group(1))
    words = [w for w in re.split(r"[\s-]+", t) if w and w != "and"]
    if not words or any(w not in _NUMBERS for w in words):
        return None
    total, part = 0, 0
    for w in words:
        n = _NUMBERS[w]
        if n == 100:
            part = max(1, part) * 100
        else:
            part += n
    total += part
    return float(total) if total else None


# Returns: The action ``text`` says, read strictly as one whole short command, or None:
#   {"action", "usd"?, "step"?, "machine"?, "soft"? (words that are also everyday talk: "go on",
#   "try again"; when nothing can be done they are talk)}. Anything else (a question about
#   merging, a longer sentence) is None: it goes to Haskap's turn as words.
def parse(text: str) -> dict | None:
    t = _norm(text)
    if not t or len(t.split()) > 14:
        return None
    t = _TAIL.sub("", _HEAD.sub("", t)).strip(" ,.")
    for action, rx in _COMMANDS:
        m = rx.fullmatch(t)
        if not m:
            continue
        out: dict = {"action": action}
        if action == "go_on" or t.startswith("try"):
            # Also how a person asks someone to keep talking: an action only when the run has
            #   something to go on with (else it is talk, for Haskap's turn).
            out["soft"] = True
        if action == "raise_limit":
            out["usd"] = amount(m.group("amt") or m.group("amt2") or "")
        elif action == "move_step":
            step = m.group("step").strip(" '’")
            if step in ("it", "that", "this", "the run", "run"):
                return None
            out.update(step=step, machine=m.group("machine").strip(" '’"))
        return out
    return None


# Returns: "yes", "no", or "" (unclear) for the person's answer to a sentence ending
#   "Shall I?". Only a whole yes is a yes ("yes but wait" is unclear).
def answer(text: str) -> str:
    t = re.sub(r"\b(?:haskap)\b", " ", _norm(text))
    t = " ".join(t.split()).strip(" ,.!?")
    if _YES_ALL.match(t):
        return "yes"
    if _NO_ALL.match(t):
        return "no"
    return ""


def _money(usd: float) -> str:
    return f"${usd:.0f}" if float(usd).is_integer() else f"${usd:.2f}"


# Returns: The name the person knows run v by: the title of the plan it was started from (as its
#   start kept it), else the conversation's task (doc: its record), else its entry's name.
def _title(v: dict, doc: dict | None = None) -> str:
    from harness.ui import run_finish

    plan = str((v.get("plan") or {}).get("title") or "")
    task = str(((doc or {}).get("task") or {}).get("title") or "")
    return plan or task or run_finish._title(v) or "the run"


# Returns: What a run's browser wants to do, in words ("sign in to github.com"), as its card
#   says it (page/run_cards.js rcBrowserWhat).
def _browser_what(ba: dict) -> str:
    from urllib.parse import urlparse

    host = urlparse(str(ba.get("url") or "")).hostname or str(ba.get("url") or "")
    on = f" {host}" if host else ""
    return {"login": "sign in to" + (on or " a site"), "payment": "pay on" + (on or " a site"),
            "purchase": "buy something on" + (on or " a site")}.get(
        str(ba.get("action") or ""), str(ba.get("what") or "") or ("go on" + (f" on {host}"
                                                                          if host else "")))


# Returns: The latest run of the conversation the call belongs to (doc: its record; read when
#   not given), as {"run_id"}, or None.
def _latest(call, doc: dict | None) -> dict | None:
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    return runs[-1] if runs else None


def _no(say: str) -> dict:
    return {"ok": False, "say": say, "do": None}


# Returns: plan()'s answer for action do, said as say then "Shall I?" (ask: say is already the
#   question, as a decision before one step is: "Go on to “tests”?").
def _ask(say: str, do: dict, ask: bool = True) -> dict:
    return {"ok": True, "say": say + (" Shall I?" if ask else ""), "do": do}


# Returns: What intent ({"action", ...}: parse's) means for the call's conversation now:
#   {"ok": True, "say": the one sentence ending "Shall I?" (or the card's own question, "Go on to
#   “tests”?", for a decision before one step), "do": what execute() takes} or
#   {"ok": False, "say": why it cannot be done now (said to the person), "do": None}. Reads only.
def plan(call, intent: dict, doc: dict | None = None) -> dict:
    from harness.ui import host_runs, run_finish

    action = str((intent or {}).get("action") or "")
    if action not in ACTIONS:
        return _no("I can't do that by voice. Use the card in the chat.")
    if action == "approve":
        with call.mu:
            reqs = [r for r in call.requests.values() if r["state"] == "waiting"]
        if reqs:
            r = reqs[-1]
            m = call.member(r.get("member") or "")
            say = {"start_run": "I'll start the plan's run.",
                   "pause_run": "I'll pause the run.",
                   "remove_member": f"I'll remove {m.name if m else r.get('member')} from "
                                    "the call."}[r["action"]]
            return _ask(say, {"route": "request", "request": r["id"]})
    if call.state is None:
        return _no("I can't reach the run from this call. Use the run's card in the chat.")
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    run = _latest(call, doc)
    if run is None:
        return _no("There's no run in this conversation yet.")
    rid = str(run["run_id"])
    code, v = host_runs.view(call.state, rid)
    if code != 200:
        return _no("I can't read the run right now. Its card in the chat has what it needs.")
    t, can, f = _title(v, doc), v.get("can") or {}, v.get("finish") or {}
    stage = str(f.get("stage") or "")
    pr = f.get("pr") or {}
    n = f"#{pr.get('number')}" if pr.get("number") else "the pull request"
    dec = v.get("decision") or {}
    step_go = can.get("decide") and dec.get("kind") == "step"

    if action == "approve":
        if v.get("browser_approval"):
            ba = v["browser_approval"]
            who = (v.get("entry") or {}).get("name") or "its browser"
            return _ask(f"I'll let {who} {_browser_what(ba)}.",
                        {"route": "browser", "run_id": rid,
                         "body": {"id": ba.get("id"), "decision": "approve"}})
        if stage == "done":
            return _ask(f"I'll approve “{t}”"
                        + (" and open the pull request." if run_finish.opens_pr(call.state, rid)
                           else "."),
                        {"route": "finish", "run_id": rid, "body": {"action": "approve"},
                         "title": t})
        if can.get("decide"):
            # (A decision before one step names that step, as its card does; the end of the run
            #   names the run.)
            say = f"Go on to “{dec.get('next')}”?" if step_go else f"I'll approve “{t}”."
            return _ask(say, {"route": "decide", "run_id": rid,
                              "body": {"decision": "approve", "note": ""},
                              "next": dec.get("next") if step_go else "", "title": t},
                        ask=not step_go)
        return _no("There's nothing waiting for your approval right now.")

    if action == "go_on":
        if step_go:
            return _ask(f"Go on to “{dec.get('next')}”?",
                        {"route": "decide", "run_id": rid,
                         "body": {"decision": "approve", "note": ""}, "next": dec.get("next"),
                         "title": t}, ask=False)
        b = v.get("budget")
        if b and can.get("resume"):
            usd = float(b.get("raise_to") or 0)
            return _ask(f"I'll raise its limit to {_money(usd)} and let it go on.",
                        {"route": "resume", "run_id": rid, "body": {"max_usd": f"{usd:g}"},
                         "usd": usd})
        pl = v.get("plan_limit")
        if pl and pl.get("reset_at"):
            return _ask(f"I'll let it go on by itself at {pl.get('reset_words')}.",
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "schedule", "at": pl["reset_at"]},
                         "at": pl.get("reset_words")})
        if can.get("resume"):
            k = (v.get("progress") or {}).get("n") or 1
            return _ask(f"I'll resume “{t}” from step {k}.",
                        {"route": "resume", "run_id": rid, "body": {}})
        if can.get("decide"):
            return _no(f"“{t}” is done and waits for your approval. Say “approve it” to keep "
                       "it.")
        if v.get("state") in ("running", "starting"):
            return _no("It's already going.")
        return _no("There's nothing to go on with right now.")

    if action == "raise_limit":
        usd = intent.get("usd")
        if not isinstance(usd, int | float) or usd <= 0:
            return _no("How much should its limit be? Say a number of dollars.")
        if not can.get("resume"):
            if v.get("state") in ("running", "starting"):
                return _no("Its limit can change only while it's paused. It pauses by itself at "
                           "its limit, and then I can raise it.")
            return _no("There's no limit to raise right now.")
        limit = float(v.get("max_usd") or 0)
        if usd <= limit:
            return _no(f"That isn't more than its limit of {_money(limit)}. Say a bigger amount.")
        if usd > host_runs.MAX_USD:
            return _no(f"Its limit can be at most {_money(host_runs.MAX_USD)}.")
        return _ask(f"I'll raise its limit to {_money(float(usd))} and let it go on.",
                    {"route": "resume", "run_id": rid, "body": {"max_usd": f"{float(usd):g}"},
                     "usd": float(usd)})

    if action == "fix":
        if stage in ("failed", "changes", "conflict"):
            return _ask(f"I'll fix {n} in a small new round that pushes to the same pull "
                        "request.", {"route": "finish", "run_id": rid,
                                     "body": {"action": "fix"}, "pr": n})
        fl = v.get("failure")
        if fl:
            note = ("The last round stopped: " + (fl.get("reason") or fl.get("title") or "")
                    + " Fix that and finish the task.")
            return _ask("I'll fix it and try again in a new round.",
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "rerun", "node": fl.get("node") or "",
                                  "note": note}})
        return _no("There's nothing to fix right now.")

    if action == "merge":
        if stage == "ready":
            return _ask(f"I'll merge pull request {n}.",
                        {"route": "finish", "run_id": rid, "body": {"action": "merge"},
                         "pr": n})
        why = {"open": f"{n} can't be merged yet: GitHub's checks are still running.",
               "draft": f"{n} is a draft. Mark it ready for review on GitHub first.",
               "review": f"{n} needs an approving review on GitHub before it can be merged.",
               "failed": f"{n} failed a check, so it can't be merged. Say “fix it” to fix it.",
               "changes": f"A reviewer asked for changes on {n}. Say “fix it” to make them.",
               "conflict": f"{n} conflicts with its base. Say “fix it” to fix it.",
               "merged": f"{n} is merged already.", "fixing": f"{n} is being fixed now.",
               "done": f"“{t}” isn't approved yet. Say “approve it” first."}.get(stage)
        return _no(why or "There's no pull request to merge yet.")

    if action == "move_step":
        from harness.ui import run_changes

        folder = host_runs.run_dir(call.state, rid)
        wf = run_changes._workflow(folder) if folder is not None else {}
        node = run_changes.find_step(wf, str(intent.get("step") or ""))
        if node is None:
            return _no(f"This run has no step called “{intent.get('step')}”.")
        name = run_changes.step_name(node)
        m = run_changes.find_machine(str(intent.get("machine") or ""))
        if m is None:
            return _no(f"There's no machine called {intent.get('machine')}. The machines are in "
                       "Settings, Machines.")
        if folder is not None and node["id"] in run_changes.ran(folder):
            return _no(f"“{name}” has run already, so it can't move now. It can run again in a "
                       "second round.")
        if v.get("state") in ("running", "starting"):
            return _no(f"“{name}” can move only while the run is paused. Say “pause the run” "
                       "first.")
        return _ask(f"I'll move “{name}” to {m['label']}.",
                    {"route": "move", "run_id": rid,
                     "body": {"kind": "machine", "step": node["id"], "machine": m["id"]},
                     "step": name, "machine_name": m["label"]})

    if action == "stop_run":
        if not can.get("stop"):
            return _no("The run isn't running now, so there's nothing to stop.")
        return _ask(f"I'll stop “{t}” now, keeping what it made so far.",
                    {"route": "stop", "run_id": rid})
    if not can.get("pause"):
        return _no("The run isn't running now, so there's nothing to pause."
                   if not v.get("pause_asked") else "It already pauses when this step ends.")
    return _ask(f"I'll pause “{t}” when the step running now ends.",
                {"route": "pause", "run_id": rid})


# Returns: What a sentence said back (plan()'s "say") would do, in a few words, for the call's
#   tile and the Timeline's step that waits for the person's yes ("I'll merge pull request #12.
#   Shall I?" -> "Merge pull request #12"; "Go on to “tests”?" -> "Go on to “tests”").
def what(say: str) -> str:
    s = re.sub(r"\s*Shall I\?\s*$", "", str(say or "").strip())
    s = re.sub(r"^I'll\s+", "", s).rstrip(".?! ")
    return s[:1].upper() + s[1:]


# Returns: A pending action for the call: {"id", "say", "do", "at", "asked"}.
def pending(planned: dict) -> dict:
    return {"id": secrets.token_hex(5), "say": planned["say"], "do": planned["do"],
            "at": time.time(), "asked": 0}


def _err(out: dict) -> str:
    why = str((out or {}).get("error") or "it was refused").strip()
    return why[:1].upper() + why[1:] + ("" if why.endswith((".", "!", "?")) else ".")


# Takes action ``do`` (plan()'s) for the call, through the button's own path, once the person
#   said yes. Returns: (done, what Haskap says about it).
def execute(call, do: dict) -> tuple[bool, str]:
    from harness.ui import host_runs, run_finish

    route, rid, body = do.get("route"), str(do.get("run_id") or ""), do.get("body") or {}
    state = call.state
    try:
        if route == "request":
            code, out = call.decide(str(do.get("request") or ""), True)
            req = out.get("request") or {}
            return (code < 300 and req.get("state") == "done",
                    "Done." if code < 300 and req.get("state") == "done"
                    else "I couldn't do that: " + _err(out))
        if route == "finish":
            code, out = run_finish.act(state, rid, body)
        elif route == "decide":
            code, out = host_runs.decide(state, rid, body)
        elif route == "resume":
            code, out = host_runs.resume(state, rid, body)
        elif route == "browser":
            code, out = host_runs.approve_action(state, rid, body)
        elif route == "stop":
            code, out = host_runs.stop(state, rid)
        elif route == "pause":
            code, out = host_runs.pause(state, rid)
        elif route == "move":
            code, out = host_runs.propose(state, rid, body)
            if code < 300:
                pid = (out.get("proposal") or {}).get("id")
                code, out = host_runs.answer_proposal(state, rid,
                                                      {"id": pid, "decision": "approve"})
                rec = out.get("proposal") or {}
                if code >= 300:
                    # (Not applied: the card is closed, so nothing waits half done.)
                    host_runs.answer_proposal(state, rid, {"id": pid, "decision": "not_now"})
                elif rec.get("status") != "approved":
                    return False, "I couldn't move it: " + _err({"error": rec.get("why")})
        else:
            return False, "I can't do that by voice. Use the card in the chat."
    except Exception as exc:  # noqa: BLE001 - said on the call, never lost
        return False, "I couldn't do that: " + _err({"error": str(exc)[:300]})
    if code >= 300:
        return False, "I couldn't do that: " + _err(out)
    return True, _done_words(route, do, body, out)


# Returns: What Haskap says once action ``do`` (route, its body and the route's answer out) is
#   done, in one or two short sentences.
def _done_words(route: str, do: dict, body: dict, out: dict) -> str:
    if route == "finish":
        a = body.get("action")
        if a == "approve":
            return (f"Done. I approved “{do.get('title')}”."
                    + (" I'll open the pull request once the change is on its branch."
                       if out.get("open_pr") else ""))
        if a == "merge":
            return "Done. " + str(out.get("words") or f"I merged {do.get('pr')}.")
        if a == "fix":
            return "Done. A small new round is fixing it now, and it pushes to the same pull request."
        if a == "rerun":
            return "Done. A new round is fixing it now."
        if a == "schedule":
            return f"Done. It goes on by itself at {do.get('at')}."
    if route == "decide":
        return (f"Done. It goes on to “{do.get('next')}”." if do.get("next")
                else f"Done. I approved “{do.get('title')}”.")
    if route == "resume":
        return (f"Done. Its limit is {_money(do['usd'])} now, and it goes on."
                if do.get("usd") else "Done. It goes on.")
    if route == "move":
        return f"Done. “{do.get('step')}” runs on {do.get('machine_name')} now."
    if route == "stop":
        return ("It's already stopping." if out.get("already_stopping")
                else "Done. I stopped the run. What it made so far is kept.")
    if route == "pause":
        return "Done. " + str(out.get("words") or "It pauses when the step running now ends.")
    return "Done. " + str(out.get("words") or "")


__all__ = ("ACTIONS", "PENDING_SECONDS", "UNCLEAR_WORDS", "amount", "answer", "execute",
           "parse", "pending", "plan")

