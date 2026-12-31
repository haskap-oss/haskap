# harness/voice/call_actions.py
# Purpose: Approvals and run changes said on a voice call ("approve it", "go on", "raise the limit to 7 dollars", "fix it", "merge it", "move tests to PC 2", "stop the run", "pause the run"): what the person said read as one of them (strictly: a whole short command, never a guess; in English all of them, in the call's other languages the most common ones), what it means for the conversation's run now said back in one sentence that ends "Shall I?" (in the person's language, harness.ui.words), their answer read as yes, no or unclear (in English or any of the call's other languages: de, es, fr, pt, hi, ja, ko, zh), and, only on a yes, the action taken through exactly the server path the card's button takes.
# Used by: harness.voice.call (Call.route, Call.confirm and the job that answers a pending
#   action), harness.voice.call_tools (Haskap's ask_to_do tool, for words the strict reading
#   does not catch: a command in another language that is not one of the strict reading's, a limit or a
#   step said in another language), tests/voice/test_voice_call_run.py,
#   tests/voice/test_voice_call_words.py.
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

from harness.platform import native
from harness.ui.words import N_, known_saying, saying, saying_text, tr

# How long a sentence that waits for a yes stays open (seconds); after that it is dropped.
PENDING_SECONDS = 180.0
# An answer of at most this many words that is neither yes nor no is asked again; a longer one
#   is the person moving on (nothing is done).
UNCLEAR_WORDS = 8
ACTIONS = ("approve", "go_on", "raise_limit", "fix", "merge", "move_step", "stop_run",
           "pause_run")

# What is said, read as a command or as an answer: harness/platform/shared/native/src/voice/call_words.rs.
_RULES = native.part("call_words")


# Returns: The words of text, lower case: each run of letters, digits and apostrophes (a
#   Devanagari word with its marks), and each Han or kana character on its own (they are
#   written with no spaces).
def words(text: str) -> list[str]:
    return _RULES.words(str(text or ""))


# Returns: About how many words text says (two Han or kana characters count as one), for
#   UNCLEAR_WORDS.
def word_count(text: str) -> int:
    return _RULES.word_count(str(text or ""))


# Returns: The action ``text`` says, read strictly as one whole short command, or None:
#   {"action", "usd"?, "step"?, "machine"?, "soft"? (words that are also everyday talk: "go on",
#   "try again"; when nothing can be done they are talk)}. Anything else (a question about
#   merging, a longer sentence) is None: it goes to Haskap's turn as words. In English, all of
#   ACTIONS; in the other languages the call speaks, the most common ones, each a whole
#   phrase (a limit or a step to move said in them goes to Haskap's turn, its ask_to_do tool).
def parse(text: str) -> dict | None:
    return _RULES.parse(str(text or ""))


# Returns: "yes", "no", or "" (unclear) for the person's answer to a sentence ending
#   "Shall I?", in English or another language the call speaks. Only a whole yes is a yes
#   ("yes but wait", "ja, aber warte", "はい、でも" are unclear), never a guess: a yes asked back
#   ("Yes?", "はい？", "जी?": "pardon?") is unclear too.
def answer(text: str) -> str:
    return _RULES.answer(str(text or ""))


def _money(usd: float) -> str:
    return f"${usd:.0f}" if float(usd).is_integer() else f"${usd:.2f}"


# Returns: s (a saying, or plain text) as words in the language in force (english: as written).
def _said(s, english: bool = False) -> str:
    return saying_text(s, english) if isinstance(s, dict) else str(s or "")


# Returns: Two sentences said one after the other: with no space after a Chinese or Japanese
#   full stop or question mark, else with one.
def join(first: str, second: str) -> str:
    return first + ("" if first.endswith(("。", "？", "！")) else " ") + second


# Returns: text with its first letter a capital (a sentence that starts with a value: "the pull
#   request ...").
def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# Returns: The name the person knows run v by: the title of the plan it was started from (as its
#   start kept it), else the conversation's task (doc: its record), else its entry's name, else
#   "the run" (a saying, said in the person's language).
def _title(v: dict, doc: dict | None = None):
    from harness.ui import run_finish

    plan = str((v.get("plan") or {}).get("title") or "")
    task = str(((doc or {}).get("task") or {}).get("title") or "")
    return plan or task or run_finish._title(v) or known_saying(N_("the run{#a run with no name}"))


# Returns: What a run's browser wants to do, as a saying ("sign in to github.com"), as its card
#   says it (page/run_cards.js rcBrowserWhat); a reason of the run's own is as it wrote it.
def _browser_what(ba: dict):
    from urllib.parse import urlparse

    host = urlparse(str(ba.get("url") or "")).hostname or str(ba.get("url") or "")
    action = str(ba.get("action") or "")
    if action == "login":
        return (saying("sign in to {site}{#what a run's browser asks to do}", site=host) if host
                else known_saying(N_("sign in to a site{#what a run's browser asks to do}")))
    if action == "payment":
        return (saying("pay on {site}{#what a run's browser asks to do}", site=host) if host
                else known_saying(N_("pay on a site{#what a run's browser asks to do}")))
    if action == "purchase":
        return (saying("buy something on {site}{#what a run's browser asks to do}", site=host)
                if host else
                known_saying(N_("buy something on a site{#what a run's browser asks to do}")))
    if ba.get("what"):
        return str(ba["what"])
    return (saying("go on on {site}{#what a run's browser asks to do}", site=host) if host
            else known_saying(N_("go on{#what a run's browser asks to do}")))


# Returns: The latest run of the conversation the call belongs to (doc: its record; read when
#   not given), as {"run_id"}, or None.
def _latest(call, doc: dict | None) -> dict | None:
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    return runs[-1] if runs else None


# Returns: plan()'s answer when it cannot be done now: why, said to the person (in their
#   language) and in English for Haskap's model.
def _no(say: dict) -> dict:
    return {"ok": False, "say": _cap(_said(say)), "en": _cap(_said(say, True)), "do": None}


# Returns: plan()'s answer for action do: the sentence say (a saying) then "Shall I?" (ask:
#   False when say is already the question, as a decision before one step is: "Go on to
#   “tests”?"), in the person's language and in English; what (a saying: a few words, "merge
#   pull request #12") with a capital first letter, for the call's tile and the Timeline; and
#   the line shown when it is dropped unanswered ("Nothing was done. Haskap didn't merge pull
#   request #12.").
def _ask(say: dict, what: dict, do: dict, ask: bool = True) -> dict:
    said, en = _cap(_said(say)), _cap(_said(say, True))
    undone = (tr("Nothing was done. Haskap didn't {what}.", what=_said(what)) if ask
              else tr("Nothing was done. Say it again when you want it."))
    return {"ok": True, "say": join(said, tr("Shall I?")) if ask else said,
            "en": en + (" Shall I?" if ask else ""), "what": _cap(_said(what)), "undone": undone,
            "do": do}


# Returns: What intent ({"action", ...}: parse's) means for the call's conversation now:
#   {"ok": True, "say": the one sentence ending "Shall I?" (or the card's own question, "Go on to
#   “tests”?", for a decision before one step), "en": it in English (for Haskap's model),
#   "what": it in a few words, "undone": the line if it is dropped, "do": what execute() takes}
#   or {"ok": False, "say": why it cannot be done now (said to the person), "en", "do": None}.
#   What is said is in the person's language (harness.ui.words). Reads only.
def plan(call, intent: dict, doc: dict | None = None) -> dict:
    from harness.ui import host_runs, run_finish

    action = str((intent or {}).get("action") or "")
    if action not in ACTIONS:
        return _no(saying("I can't do that by voice. Use the card in the chat."))
    if action == "approve":
        with call.mu:
            reqs = [r for r in call.requests.values() if r["state"] == "waiting"]
        if reqs:
            r = reqs[-1]
            m = call.member(r.get("member") or "")
            name = m.name if m else str(r.get("member") or "")
            say, what = {
                "start_run": (saying("I'll start the plan's run."),
                              saying("start the plan's run{#what Haskap would do}")),
                "pause_run": (saying("I'll pause the run."),
                              saying("pause the run{#what Haskap would do}")),
                "remove_member": (saying("I'll remove {name} from the call.", name=name),
                                  saying("remove {name} from the call{#what Haskap would do}",
                                         name=name))}[r["action"]]
            return _ask(say, what, {"route": "request", "request": r["id"]})
    if call.state is None:
        return _no(saying("I can't reach the run from this call. Use the run's card in the "
                          "chat."))
    doc = doc if doc is not None else call.agents.conv(call.cid).doc
    run = _latest(call, doc)
    if run is None:
        return _no(saying("There's no run in this conversation yet."))
    rid = str(run["run_id"])
    code, v = host_runs.view(call.state, rid)
    if code != 200:
        return _no(saying("I can't read the run right now. Its card in the chat has what it "
                          "needs."))
    t, can, f = _title(v, doc), v.get("can") or {}, v.get("finish") or {}
    stage = str(f.get("stage") or "")
    pr = f.get("pr") or {}
    number = pr.get("number")
    n = f"#{number}" if number else known_saying(N_("the pull request{#in a sentence}"))
    dec = v.get("decision") or {}
    step_go = can.get("decide") and dec.get("kind") == "step"

    def go_to(step) -> dict:
        return _ask(saying("Go on to “{step}”?", step=step),
                    saying("go on to “{step}”{#what Haskap would do}", step=step),
                    {"route": "decide", "run_id": rid, "body": {"decision": "approve", "note": ""},
                     "next": step, "title": t}, ask=False)

    if action == "approve":
        if v.get("browser_approval"):
            ba = v["browser_approval"]
            who = (v.get("entry") or {}).get("name") or known_saying(N_("its browser"))
            doing = _browser_what(ba)
            return _ask(saying("I'll let {who} {doing}.", who=who, doing=doing),
                        saying("let {who} {doing}{#what Haskap would do}", who=who, doing=doing),
                        {"route": "browser", "run_id": rid,
                         "body": {"id": ba.get("id"), "decision": "approve"}})
        if stage == "done":
            do = {"route": "finish", "run_id": rid, "body": {"action": "approve"}, "title": t}
            if run_finish.opens_pr(call.state, rid):
                return _ask(saying("I'll approve “{title}” and open the pull request.", title=t),
                            saying("approve “{title}” and open the pull request{#what Haskap "
                                   "would do}", title=t), do)
            return _ask(saying("I'll approve “{title}”.", title=t),
                        saying("approve “{title}”{#what Haskap would do}", title=t), do)
        if can.get("decide"):
            # (A decision before one step names that step, as its card does; the end of the run
            #   names the run.)
            if step_go:
                return go_to(dec.get("next"))
            return _ask(saying("I'll approve “{title}”.", title=t),
                        saying("approve “{title}”{#what Haskap would do}", title=t),
                        {"route": "decide", "run_id": rid,
                         "body": {"decision": "approve", "note": ""}, "next": "", "title": t})
        return _no(saying("There's nothing waiting for your approval right now."))

    if action == "go_on":
        if step_go:
            return go_to(dec.get("next"))
        b = v.get("budget")
        if b and can.get("resume"):
            usd = float(b.get("raise_to") or 0)
            return _ask(saying("I'll raise its limit to {usd} and let it go on.", usd=_money(usd)),
                        saying("raise its limit to {usd} and let it go on{#what Haskap would "
                               "do}", usd=_money(usd)),
                        {"route": "resume", "run_id": rid, "body": {"max_usd": f"{usd:g}"},
                         "usd": usd})
        pl = v.get("plan_limit")
        if pl and pl.get("reset_at"):
            at = str(pl.get("reset_words") or "")
            return _ask(saying("I'll let it go on by itself at {time}.", time=at),
                        saying("let it go on by itself at {time}{#what Haskap would do}", time=at),
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "schedule", "at": pl["reset_at"]}, "at": at})
        if can.get("resume"):
            k = (v.get("progress") or {}).get("n") or 1
            return _ask(saying("I'll resume “{title}” from step {n}.", title=t, n=k),
                        saying("resume “{title}” from step {n}{#what Haskap would do}", title=t,
                               n=k),
                        {"route": "resume", "run_id": rid, "body": {}})
        if can.get("decide"):
            return _no(saying("“{title}” is done and waits for your approval. Say “approve it” "
                              "to keep it.", title=t))
        if v.get("state") in ("running", "starting"):
            return _no(saying("It's already going."))
        return _no(saying("There's nothing to go on with right now."))

    if action == "raise_limit":
        usd = intent.get("usd")
        if not isinstance(usd, int | float) or usd <= 0:
            return _no(saying("How much should its limit be? Say a number of dollars."))
        if not can.get("resume"):
            if v.get("state") in ("running", "starting"):
                return _no(saying("Its limit can change only while it's paused. It pauses by "
                                  "itself at its limit, and then I can raise it."))
            return _no(saying("There's no limit to raise right now."))
        limit = float(v.get("max_usd") or 0)
        if usd <= limit:
            return _no(saying("That isn't more than its limit of {usd}. Say a bigger amount.",
                              usd=_money(limit)))
        if usd > host_runs.MAX_USD:
            return _no(saying("Its limit can be at most {usd}.", usd=_money(host_runs.MAX_USD)))
        return _ask(saying("I'll raise its limit to {usd} and let it go on.",
                           usd=_money(float(usd))),
                    saying("raise its limit to {usd} and let it go on{#what Haskap would do}",
                           usd=_money(float(usd))),
                    {"route": "resume", "run_id": rid, "body": {"max_usd": f"{float(usd):g}"},
                     "usd": float(usd)})

    if action == "fix":
        if stage in ("failed", "changes", "conflict"):
            return _ask(saying("I'll fix {pr} in a small new round that pushes to the same pull "
                               "request.", pr=n),
                        saying("fix {pr} in a small new round that pushes to the same pull "
                               "request{#what Haskap would do}", pr=n),
                        {"route": "finish", "run_id": rid, "body": {"action": "fix"}, "pr": n})
        fl = v.get("failure")
        if fl:
            # (Haskap's note for the new round: English, for the model.)
            note = ("The last round stopped: " + (fl.get("reason") or fl.get("title") or "")
                    + " Fix that and finish the task.")
            return _ask(saying("I'll fix it and try again in a new round."),
                        saying("fix it and try again in a new round{#what Haskap would do}"),
                        {"route": "finish", "run_id": rid,
                         "body": {"action": "rerun", "node": fl.get("node") or "",
                                  "note": note}})
        return _no(saying("There's nothing to fix right now."))

    if action == "merge":
        if stage == "ready":
            do = {"route": "finish", "run_id": rid, "body": {"action": "merge"}, "pr": n}
            if number:
                return _ask(saying("I'll merge pull request #{number}.", number=number),
                            saying("merge pull request #{number}{#what Haskap would do}",
                                   number=number), do)
            return _ask(saying("I'll merge the pull request."),
                        saying("merge the pull request{#what Haskap would do}"), do)
        why = {"open": saying("{pr} can't be merged yet: GitHub's checks are still running.",
                              pr=n),
               "draft": saying("{pr} is a draft. Mark it ready for review on GitHub first.",
                               pr=n),
               "review": saying("{pr} needs an approving review on GitHub before it can be "
                                "merged.", pr=n),
               "failed": saying("{pr} failed a check, so it can't be merged. Say “fix it” to "
                                "fix it.", pr=n),
               "changes": saying("A reviewer asked for changes on {pr}. Say “fix it” to make "
                                 "them.", pr=n),
               "conflict": saying("{pr} conflicts with its base. Say “fix it” to fix it.", pr=n),
               "merged": saying("{pr} is merged already.", pr=n),
               "fixing": saying("{pr} is being fixed now.", pr=n),
               "done": saying("“{title}” isn't approved yet. Say “approve it” first.",
                              title=t)}.get(stage)
        return _no(why or saying("There's no pull request to merge yet."))

    if action == "move_step":
        from harness.ui import run_changes

        folder = host_runs.run_dir(call.state, rid)
        wf = run_changes._workflow(folder) if folder is not None else {}
        node = run_changes.find_step(wf, str(intent.get("step") or ""))
        if node is None:
            return _no(saying("This run has no step called “{step}”.",
                              step=str(intent.get("step") or "")))
        name = run_changes.step_name(node)
        m = run_changes.find_machine(str(intent.get("machine") or ""))
        if m is None:
            return _no(saying("There's no machine called {machine}. The machines are in "
                              "Settings, Machines.", machine=str(intent.get("machine") or "")))
        if folder is not None and node["id"] in run_changes.ran(folder):
            return _no(saying("“{step}” has run already, so it can't move now. It can run again "
                              "in a second round.", step=name))
        if v.get("state") in ("running", "starting"):
            return _no(saying("“{step}” can move only while the run is paused. Say “pause the "
                              "run” first.", step=name))
        return _ask(saying("I'll move “{step}” to {machine}.", step=name, machine=m["label"]),
                    saying("move “{step}” to {machine}{#what Haskap would do}", step=name,
                           machine=m["label"]),
                    {"route": "move", "run_id": rid,
                     "body": {"kind": "machine", "step": node["id"], "machine": m["id"]},
                     "step": name, "machine_name": m["label"]})

    if action == "stop_run":
        if not can.get("stop"):
            return _no(saying("The run isn't running now, so there's nothing to stop."))
        return _ask(saying("I'll stop “{title}” now, keeping what it made so far.", title=t),
                    saying("stop “{title}” now, keeping what it made so far{#what Haskap would "
                           "do}", title=t),
                    {"route": "stop", "run_id": rid})
    if not can.get("pause"):
        return _no(saying("The run isn't running now, so there's nothing to pause.")
                   if not v.get("pause_asked") else
                   saying("It already pauses when this step ends."))
    return _ask(saying("I'll pause “{title}” when the step running now ends.", title=t),
                saying("pause “{title}” when the step running now ends{#what Haskap would do}",
                       title=t),
                {"route": "pause", "run_id": rid})


# Returns: What an English sentence said back would do, in a few words ("I'll merge pull request
#   #12. Shall I?" -> "Merge pull request #12"; "Go on to “tests”?" -> "Go on to “tests”"), for a
#   planned answer that does not give its own (plan() gives "what" in the person's language).
def what(say: str) -> str:
    s = re.sub(r"\s*Shall I\?\s*$", "", str(say or "").strip())
    s = re.sub(r"^I'll\s+", "", s).rstrip(".?! ")
    return s[:1].upper() + s[1:]


# Returns: A pending action for the call: {"id", "say", "en", "what", "undone", "do", "at",
#   "asked"} (plan()'s words, kept as they were said).
def pending(planned: dict) -> dict:
    return {"id": secrets.token_hex(5), "say": planned["say"],
            "en": planned.get("en") or planned["say"],
            "what": planned.get("what") or what(planned["say"]),
            "undone": planned.get("undone", ""), "do": planned["do"], "at": time.time(),
            "asked": 0}


# Returns: Why a route refused (its error, already in the person's language, or "it was
#   refused"), as a sentence.
def _err(out: dict) -> str:
    why = str((out or {}).get("error") or tr("it was refused")).strip()
    return _cap(why) + ("" if why.endswith((".", "!", "?", "。", "！", "？", "।")) else ".")


# Takes action ``do`` (plan()'s) for the call, through the button's own path, once the person
#   said yes. Returns: (done, what Haskap says about it, in the person's language).
def execute(call, do: dict) -> tuple[bool, str]:
    from harness.ui import host_runs, run_finish

    route, rid, body = do.get("route"), str(do.get("run_id") or ""), do.get("body") or {}
    state = call.state
    try:
        if route == "request":
            code, out = call.decide(str(do.get("request") or ""), True)
            req = out.get("request") or {}
            return (code < 300 and req.get("state") == "done",
                    tr("Done.") if code < 300 and req.get("state") == "done"
                    else tr("I couldn't do that: {why}", why=_err(out)))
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
                    return False, tr("I couldn't move it: {why}",
                                     why=_err({"error": rec.get("why")}))
        else:
            return False, tr("I can't do that by voice. Use the card in the chat.")
    except Exception as exc:  # noqa: BLE001 - said on the call, never lost
        return False, tr("I couldn't do that: {why}", why=_err({"error": str(exc)[:300]}))
    if code >= 300:
        return False, tr("I couldn't do that: {why}", why=_err(out))
    return True, _done_words(route, do, body, out)


# Returns: What Haskap says once action ``do`` (route, its body and the route's answer out) is
#   done, in one or two short sentences, in the person's language.
def _done_words(route: str, do: dict, body: dict, out: dict) -> str:
    title = _said(do.get("title"))
    if route == "finish":
        a = body.get("action")
        if a == "approve":
            return (tr("Done. I approved “{title}”. I'll open the pull request once the change "
                       "is on its branch.", title=title) if out.get("open_pr")
                    else tr("Done. I approved “{title}”.", title=title))
        if a == "merge":
            return tr("Done. {words}", words=str(out.get("words") or "")
                      or tr("I merged {pr}.", pr=_said(do.get("pr"))))
        if a == "fix":
            return tr("Done. A small new round is fixing it now, and it pushes to the same pull "
                      "request.")
        if a == "rerun":
            return tr("Done. A new round is fixing it now.")
        if a == "schedule":
            return tr("Done. It goes on by itself at {time}.", time=str(do.get("at") or ""))
    if route == "decide":
        return (tr("Done. It goes on to “{step}”.", step=str(do.get("next")))
                if do.get("next") else tr("Done. I approved “{title}”.", title=title))
    if route == "resume":
        return (tr("Done. Its limit is {usd} now, and it goes on.", usd=_money(do["usd"]))
                if do.get("usd") else tr("Done. It goes on."))
    if route == "move":
        return tr("Done. “{step}” runs on {machine} now.", step=str(do.get("step")),
                  machine=str(do.get("machine_name")))
    if route == "stop":
        return (tr("It's already stopping.") if out.get("already_stopping")
                else tr("Done. I stopped the run. What it made so far is kept."))
    if route == "pause":
        return tr("Done. {words}", words=str(out.get("words") or "")
                  or tr("It pauses when the step running now ends."))
    return tr("Done. {words}", words=str(out.get("words") or ""))


__all__ = ("ACTIONS", "PENDING_SECONDS", "UNCLEAR_WORDS", "answer", "execute",
           "join", "parse", "pending", "plan", "word_count", "words")
