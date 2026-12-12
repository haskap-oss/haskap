# tests/voice/test_voice_call_run_ui.py
# Purpose: Checks a voice call while a run lives in its conversation, in the real page in headless Chrome (page/voice_call.js): the top bar says where the run is ("Running · step 1 of 3"); Haskap puts the run's live graph on the stage and it updates on the graph's next poll (the step that finished, the one working now), a click on a step shows its details there, and ink anchors on a step; a Markdown deliverable renders formatted and a code change as its diff, with ink anchors on a block and on lines; the pull request card changes in place from checks running to ready, and its buttons work there (Show me, Fix it, Merge, through the chat's own presses); a step's "Ask Haskap about it" asks Haskap on the call and "Watch its output" opens that step's Activity beside the chat; "approve it" is said back in one sentence ("I'll approve “Fix the login bug” and open the pull request. Shall I?", naming the run as the person knows it) with Yes and No on the stage, and "yes" approves it, starting what the card's Approve starts; a guest whose claimed topic it is raises a hand (its tile says so) and speaks once Haskap gives it the floor. Light and dark, 1280 and 390 wide.
# Used by: pytest (scripts/run_tests.py collects it). Run on its own (one browser file at a time).
#   HASKAP_TEST_SHOTS=<folder> keeps screenshots in <folder>/call-stage.
#
# Stand-ins only: tests/voice/test_voice_call_ui's speech engine (a tone per sentence; the test says
# what the person said) and fake host sessions on the real planner and groupchat; host-written run
# folders (tests/ui/test_step_details.stage, tests/ui/test_entry_start._waiting), one kept running
# by a stand-in driver process; GitHub's pull request is its watch file as Haskap last read it; a
# host_spawn that records each argv instead of starting it. No model is called and nothing runs.

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest

from harness.haskap_agents import floor, planner
from harness.voice import call
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK
from tests.support import browser, owner_auth_world, signin
from tests.support.shots import shots_folder
from tests.voice.test_voice_call_ui import _end_calls, _stand_ins, _until

auth = owner_auth_world.auth
SHOTS = shots_folder("call-stage")
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]
RUN_A = "host-20261121-130000-aaaaaa"      # running: the live graph
RUN_B = "host-20261121-130000-bbbbbb"      # done: a report and a code change; the card's Approve
RUN_C = "host-20261121-130000-cccccc"      # its pull request open, then ready
RUN_D = "host-20261121-130000-dddddd"      # done: approved by voice
PATCH = ("diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,3 +1,3 @@\n"
         " def greet():\n-    return 'hi'\n+    return 'hello'\n # the end\n")


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}.png")


def _jsonl(path, rows) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


# A done run with a report (Markdown) and a code change (its diff) among its deliverables.
def _done(root, rid):
    from tests.ui.test_entry_start import _waiting

    d = _waiting(root, rid)
    cand = d / "host" / "cand"
    cand.mkdir()
    (cand / "change.patch").write_text(PATCH, encoding="utf-8")
    (d / "host" / "candidate.json").write_text(json.dumps({"folder": str(cand), "base": "abc"}), encoding="utf-8")
    (d / "host" / "nodes" / "run-1" / "outputs" / "report.md").write_text(
        "# Report\n\nNo secrets were found.\n\n- 12 files scanned\n- 0 findings\n", encoding="utf-8")
    rows = [json.loads(x) for x in (d / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        if r.get("event") == "adapter_finished":
            r["outputs"][0]["sha256"] = ""
            r["outputs"].append({"name": "change", "kind": "candidate", "sha256": "",
                                 "path": "host/changes.json"})
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


# A run whose pull request #12 is open, with GitHub's checks at done of 3 (phase as last read).
def _pr(root, rid, phase="pending", done=1):
    d = _done(root, rid)
    (d / "host" / "status.json").write_text(json.dumps({"status": "ended", "outcome": "completed"}), encoding="utf-8")
    (d / "host" / "applied.json").write_text(json.dumps({"ok": True, "branch": "haskap/fix",
                                                         "commit": "abc", "repo": ""}), encoding="utf-8")
    (d / "host" / "publish").mkdir(exist_ok=True)
    (d / "host" / "publish" / "journal.jsonl").write_text(json.dumps(
        {"event": "pr_opened", "number": 12, "url": "https://github.com/o/r/pull/12"}) + "\n", encoding="utf-8")
    _watch(d, phase, done)
    return d


def _watch(d, phase, done, failed=(), **more):
    (d / "host" / "publish" / "watch.json").write_text(json.dumps(
        {"phase": phase, "checks": {"total": 3, "done": done, "failed": list(failed)},
         "read_at": time.time(), **more}), encoding="utf-8")


@pytest.fixture
def world(auth, monkeypatch, tmp_path):
    from harness.host import publish
    from harness.runtime import child_reaper
    from harness.ui import run_finish

    got = _stand_ins(
        monkeypatch,
        [[("call", "propose_task", TASK), ("text", "Proposed.")]],
        # Haskap on the call, one turn for each thing the person says.
        [[("call", "share_on_stage", {"what": "graph", "run_id": RUN_A}),
          ("text", "Here is the run.")],
         [("text", "Gitleaks reads the files now.")],
         [("call", "share_on_stage", {"what": "deliverable", "run_id": RUN_B,
                                      "deliverable": "report"}),
          ("text", "Here is the report.")],
         [("call", "share_on_stage", {"what": "deliverable", "run_id": RUN_B,
                                      "deliverable": "Code change"}),
          ("text", "Here is the change.")],
         [("call", "share_on_stage", {"what": "pr", "run_id": RUN_C}),
          ("text", "Here is the pull request.")],
         [("text", "Streaming could drop a chunk.")]],
        # The Critic, given the floor after its hand went up: it only speaks.
        [[("call", "give_verdict", {"verdict": "agree", "summary": "One more."}),
          ("text", "A retry would cover a dropped chunk.")]])
    state = auth.srv.RequestHandlerClass.state
    root = tmp_path / "host-runs"
    state.host_runs_root = root
    started: list[list[str]] = []

    class _Proc:
        pid = 999999

        def poll(self):
            return 0

    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc())[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(run_finish, "AUTO", False)
    # The project is on GitHub: approving opens its pull request (nothing reaches GitHub).
    monkeypatch.setattr(publish, "has_github_origin", lambda repo, git_base=None: True)
    # GitHub's side of Fix it and Merge (what run_finish.act calls for the card's presses, in the
    # chat and on the stage alike): recorded, and the watch moves on as GitHub would say.
    pressed: list[tuple[str, str]] = []

    def fix(st, rid):
        pressed.append(("fix", rid))
        _watch(root / rid, "fixing", 3, fix_run="host-fix-1")
        return 202, {"run_id": "host-fix-1"}

    def merge(st, rid, body=None):
        # (The Ready card sends how to merge it: the stand-in repository allows all three.)
        assert (body or {}).get("method") == "merge", body
        pressed.append(("merge", rid))
        _watch(root / rid, "merged", 3, merged_by="you")
        return 200, {"ok": True, "words": "Merged #12."}

    monkeypatch.setattr(run_finish, "fix", fix)
    monkeypatch.setattr(run_finish, "merge", merge)
    v = planner.start("Fix my login bug", CLAUDE, opener=got["opener"])
    cid = v["id"]
    from tests.ui.test_step_details import SCAN, WRITE, stage

    begun = (datetime.now(UTC) - timedelta(seconds=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
    a = stage(root, monkeypatch, rid=RUN_A, start=begun, cid=cid)
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               RUN_A], start_new_session=True)
    (a / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
    _done(root, RUN_B)
    c = _pr(root, RUN_C)
    for rid in (RUN_C, RUN_B, RUN_A):
        planner.record_run(cid, {"run_id": rid, "at": time.time(), "task_version": 1,
                                 "folder": str(root / rid)})
    yield {**got, "cid": cid, "state": state, "root": root, "started": started, "a": a, "c": c,
           "write": WRITE, "scan": SCAN, "pressed": pressed}
    driver.kill()
    driver.wait(10)
    _end_calls()


def _say(world, words: str) -> None:
    world["engine"].segments.put(words.encode())


def _phone_fits(page) -> None:
    page.size(390, 844)
    fit = page.js("await new Promise(r => setTimeout(r, 400)); return [document.documentElement"
                  ".scrollWidth, Math.max(...[...document.querySelectorAll('.vc-ctrl button')]"
                  ".map(b => b.getBoundingClientRect().right)), document.querySelector('.vc-share')"
                  ".getBoundingClientRect().right]")
    assert fit[0] <= 390 and fit[1] <= 390 and fit[2] <= 390, fit


def test_a_call_with_a_run_on_the_stage(auth, world, tmp_path):
    cid, started = world["cid"], world["started"]
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1280, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector("
                "'[data-part=agent-conversation]'), 30000); window.HaskapCall.start("
                f"'{cid}'); return 1", timeout=60)
        _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")
        # The top bar says where the conversation's run is, in the strip's words.
        status = _until(page, "(document.querySelector('[data-part=vc-run-status]:not([hidden])') "
                              "|| {}).textContent || ''", 20000)
        assert status.startswith("Running · step 1 of "), status
        assert page.js("return [...document.querySelectorAll('.vc-ctrl button')].map(b => "
                       "b.getAttribute('aria-label') || b.textContent)") == [
            "Mute", "Captions", "Shared", "People", "Chat", "Invite", "Leave"]

        # The run's live graph on the stage: the working step pulses; a step's card is an anchor.
        _say(world, "How is the run going?")
        _until(page, "!!document.querySelector('.vc-share[data-kind=graph] [data-part=vc-run-graph] .g-node')", 30000)
        _until(page, "!!document.querySelector('[data-part=vc-run-graph] .g-node.s-working')", 20000)
        assert page.js("return document.querySelector('.vc-shown').inert") is False
        box = _until(page, "window.HaskapCall.anchor('node:1')", 20000)
        assert box["on"] == "graph" and box["w"] > 4, box
        _shot(page, "graph-light-1280")

        # The run moves on: the graph shows it on its next poll, in place.
        w, s = world["write"], world["scan"]
        state_of = ("(id => { const e = document.querySelector('[data-part=vc-run-graph] "
                    "[data-node=\"wf:' + id + '\"], [data-part=vc-run-graph] [data-node=\"grp:' + id + "
                    "'\"], [data-part=vc-run-graph] [data-group=\"grp:' + id + '\"]'); "
                    "return e ? e.dataset.state : ''; })")
        assert page.js(f"return {state_of}('{w}')") == "working"
        key = page.js("return window.HaskapCall.current().contentKey")
        _jsonl(world["a"] / "audit.jsonl", [
            {"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": "adapter_finished",
             "entry_id": "claude-code", "entry_point": "change", "state": w,
             "status": "completed", "outputs": []},
            {"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "event": "adapter_started",
             "entry_id": "gitleaks", "entry_point": "scan", "state": s, "grant_id": "g2"}])
        _until(page, f"{state_of}('{w}') === 'completed' && {state_of}('{s}') === 'working'", 20000)
        assert page.js("return window.HaskapCall.current().contentKey") == key
        status = _until(page, "/step 2 of/.test(document.querySelector('[data-part=vc-run-status]')"
                              ".textContent) && document.querySelector('[data-part=vc-run-status]')"
                              ".textContent", 20000)
        assert status.startswith("Running · step 2 of "), status
        # A click on a step shows its details on the stage (the call stays as it is).
        page.js(f"""const g = '[data-part=vc-run-graph] ', sel = g + '.g-node[data-node^="{s}/"]';
          if (!document.querySelector(sel)) {{
            document.querySelector(g + '.g-node[data-node="grp:{s}"]').dispatchEvent(new MouseEvent('click', {{bubbles: true}}));
            await until(() => document.querySelector(sel), 10000); }}
          document.querySelector(sel).dispatchEvent(new MouseEvent('click', {{bubbles: true}}));
          await until(() => {{ const p = document.querySelector('.vcall [data-part=graph-details]'); return p && !p.hidden; }}, 10000);
          return 1""")
        details = page.js("return document.querySelector('.vcall [data-part=graph-details]').innerText")
        assert "gitleaks" in details.lower(), details
        assert not page.js("return document.querySelector('.vcall').hidden")
        _shot(page, "graph-details-light-1280")
        # Its buttons work on a call: Ask Haskap about it asks Haskap on the call (answered aloud)...
        page.click(".vcall [data-part=graph-step-ask]")
        _until(page, "/Asked Haskap: Tell me about the/.test(document.querySelector('[data-part=vc-pill] span').textContent)", 10000)
        end = time.monotonic() + 30
        while time.monotonic() < end and "Gitleaks reads the files now." not in [
                m["text"] for m in planner.get(cid)["messages"] if m["who"] == "planner"]:
            time.sleep(0.1)
        msgs = planner.get(cid)["messages"]
        asked = next(m for m in reversed(msgs) if m["who"] == "person")
        assert asked["text"].startswith("Tell me about the ") and asked["text"].endswith(" step"), asked
        reply = next(m for m in reversed(msgs) if m["who"] == "planner")
        assert reply["text"] == "Gitleaks reads the files now." and reply.get("spoken"), reply
        # ... and Watch its output opens the run's Activity beside the chat, that step only, the
        # call small in the corner.
        page.click(".vcall [data-part=graph-step-watch]")
        _until(page, "document.querySelector('.vcall').hidden && !!document.querySelector('[data-part=vc-mini]')"
                     " && !!document.querySelector('[data-part=run-side]:not([hidden]) [data-part=entry-run-activity]:not([hidden])')", 15000)
        _shot(page, "watch-output-light-1280")
        page.click("[data-part=vc-mini] [data-vc=back]")
        _until(page, "!document.querySelector('.vcall').hidden")
        # Back is back: nothing from that press shows the call small again a moment later.
        assert page.js("await new Promise(r => setTimeout(r, 600)); return document.querySelector('.vcall').hidden") is False

        # A deliverable rendered as its kind: the report formatted; ink anchors on its blocks.
        _say(world, "Show me the report.")
        _until(page, "/No secrets were found/.test((document.querySelector('[data-part=vc-deliverable] "
                     "[data-part=run-shown-body]') || {}).innerText || '')", 30000)
        assert page.js("return !!document.querySelector('[data-part=vc-deliverable] h1, "
                       "[data-part=vc-deliverable] li')")
        b1 = _until(page, "window.HaskapCall.anchor('block:1')", 10000)
        b3 = page.js("return window.HaskapCall.anchor('block:3')")
        assert b1["w"] > 4 and b3 and b3["y"] > b1["y"], (b1, b3)
        _shot(page, "deliverable-report-light-1280")
        # The code change as its diff, ink anchoring on its lines.
        _say(world, "And the code change.")
        _until(page, "!!document.querySelector('[data-part=vc-deliverable] [data-part=entry-run-diff-file][data-path=\"app.py\"]')", 30000)
        assert page.js("return window.HaskapCall.anchor('lines:app.py:2')")
        _shot(page, "deliverable-diff-light-1280")

        # The pull request card: checks running, then ready, changed in place.
        _say(world, "What about the pull request?")
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=open]')", 30000)
        text = page.js("return document.querySelector('[data-part=vc-pr]').innerText")
        assert "Pull request #12 is open. GitHub’s checks are running." in text, text
        assert "1 of 3 checks done" in text
        key = page.js("return window.HaskapCall.current().contentKey")
        _shot(page, "pr-open-light-1280")
        _watch(world["c"], "ready", 3)
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=ready]')", 20000)
        assert "#12 is ready to merge." in page.js(
            "return document.querySelector('[data-part=vc-pr]').innerText")
        assert page.js("return window.HaskapCall.current().contentKey") == key
        _shot(page, "pr-ready-light-1280")
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        _shot(page, "pr-ready-dark-1280")
        _phone_fits(page)
        _shot(page, "pr-ready-dark-390")
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        _shot(page, "pr-ready-light-390")
        page.size(1280, 900)

        # The card's buttons work on the stage, through the chat's own presses (run_finish.act):
        # a failed check's Show me opens the check on GitHub and Fix it starts the round 2...
        _watch(world["c"], "failed", 3, failed=[{"name": "tests", "url": "https://github.com/o/r/runs/7",
                                                 "summary": "2 tests failed"}])
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=failed] [data-part=rc-fix]')", 20000)
        page.js("window.__opened = []; window.nativeOpen = (u) => { window.__opened.push(u); return null; }; return 1")
        page.click("[data-part=vc-pr] [data-part=rc-show-me]")
        assert page.js("return window.__opened") == ["https://github.com/o/r/runs/7"]
        assert not page.js("return document.querySelector('.vcall').hidden")
        _shot(page, "pr-failed-light-1280")
        page.click("[data-part=vc-pr] [data-part=rc-fix]")
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=fixing]')", 20000)
        assert world["pressed"] == [("fix", RUN_C)]
        # ... and Ready's Merge merges it; the card says so in place.
        _watch(world["c"], "ready", 3)
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=ready] [data-part=rc-merge]')", 20000)
        page.click("[data-part=vc-pr] [data-part=rc-merge]")
        _until(page, "!!document.querySelector('[data-part=vc-pr][data-stage=merged]')", 20000)
        assert world["pressed"] == [("fix", RUN_C), ("merge", RUN_C)]
        text = page.js("return document.querySelector('[data-part=vc-pr]').innerText")
        assert "Merged #12." in text, text
        _shot(page, "pr-merged-light-1280")

        # "Approve it": said back in one sentence with Yes and No; only "yes" approves it, and it
        # starts what the Done card's Approve starts.
        _done(world["root"], RUN_D)
        planner.record_run(cid, {"run_id": RUN_D, "at": time.time(), "task_version": 1,
                                 "folder": str(world["root"] / RUN_D)})
        _say(world, "Approve it.")
        ask = "I'll approve “Fix the login bug” and open the pull request. Shall I?"
        got = _until(page, "(document.querySelector('[data-part=vc-confirm] p') || {}).firstChild"
                           " && document.querySelector('[data-part=vc-confirm] p').firstChild.textContent", 20000)
        assert got == ask, got
        assert page.js("return [...document.querySelectorAll('[data-part=vc-confirm] button')].map(b => b.textContent)") == ["Yes", "No"]
        assert started == []
        _shot(page, "approve-ask-light-1280")
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        _phone_fits(page)
        _shot(page, "approve-ask-dark-390")
        page.size(1280, 900)
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        _say(world, "Yes.")
        _until(page, "!document.querySelector('[data-part=vc-confirm]')", 20000)
        end = time.monotonic() + 10
        while not started and time.monotonic() < end:
            time.sleep(0.05)
        assert len(started) == 1
        # The card's Approve on the other done run: the same press, the same argv.
        out = page.js(f"return await post('/api/entry-runs/{RUN_B}/finish', {{action: 'approve'}})")
        assert out.get("ok") and out.get("open_pr") is True, out
        assert [x.replace(RUN_D, "<run>") for x in started[0]] == \
            [x.replace(RUN_B, "<run>") for x in started[1]]
        page.click("[data-vc=chat]")
        _until(page, "/Done. I approved “Fix the login bug”/.test(document.querySelector('[data-part=vc-chat]').innerText)", 20000)
        text = page.js("return document.querySelector('[data-part=vc-chat]').innerText")
        assert "Approve it." in text and ask in text, text
        page.click("[data-vc=chat]")

        # A raised hand: the Critic's topic is in what the person says; its tile says so while
        # Haskap answers, then it speaks once Haskap gives it the floor.
        page.click("[data-vc=stop-share]")
        _until(page, "!!document.querySelector('[data-part=vc-board]')", 10000)
        page.click("[data-vc=shared]")                       # back to the gallery
        c = call.get(cid)
        assert c.invite("critic")
        conv = c.agents.conv(cid)
        assert not floor.claim(conv, "critic", "Critic", "failure modes")[1]
        _say(world, "What failure modes could streaming have?")
        _until(page, "!!document.querySelector('.vc-grid .vc-tile.hand[data-member=critic] [data-part=vc-hand]')", 30000)
        assert page.js("return document.querySelector('.vc-tile[data-member=critic] .vc-state')"
                       ".textContent") == "Hand raised"
        _shot(page, "hand-light-1280")
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        _shot(page, "hand-dark-1280")
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        _until(page, "!!document.querySelector('.vc-tile.speaking[data-member=critic]')", 30000)
        assert page.js("return document.querySelector('.vc-cap b').textContent") == "Critic"
        assert not page.js("return !!document.querySelector('.vc-tile.hand[data-member=critic]')")
        clips = [e["member"] for e in c.events if e["type"] == "clip"]
        assert clips.index("critic") > max(i for i, m in enumerate(clips) if m == "haskap"
                                           and i < clips.index("critic"))
        assert not page.errors, page.errors
    finally:
        page.close()
