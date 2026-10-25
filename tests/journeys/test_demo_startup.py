# tests/journeys/test_demo_startup.py
# Purpose: Checks that the walkthrough demo starts with every scenario it prepares.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Two tests. Always: the demo's own configuration lanes (a person's profiles,
# with the recommended setup really applied over them, then the saved teams) on
# the stand-ins, each made and none skipped. With HASKAP_DEMO_TESTS=1 (about
# fifteen minutes): scripts/demo_walkthrough.py itself, on a free port with its
# own data, reaches serving with every lane prepared; a lane may be left out only
# when its pinned runtime is not installed, and not even then when
# HASKAP_CLAUDE_TESTS or HASKAP_CODEX_TESTS is "required". Then, signed in the
# way its startup lines say, every run lane's page (and its Files tab) is opened
# in headless Chrome and must show the state its record holds. Nothing is sent to
# any provider: the demo's stand-ins only.

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# Function-scoped fixture: the scripts/demo_walkthrough.py module.
# Side effects: Adds scripts/ to sys.path.
@pytest.fixture
def demo():
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    return demo_walkthrough


# The demo's profiles lane really applies the recommended setup over the person's careful one,
# through the page's preview and Apply, on the subscriptions alone: every profile it ticks then
# holds a recommendation (the connected subscription among it) with no paid API entry, so a
# run's setup on them asks for no API spending limit, while a run given a paid route explicitly
# asks for one. The scripted conversations' profiles keep their API choice, Restore previous
# profiles puts the careful setup back, and the manifest says how many changed and which were
# kept. The saved-team lane is made with none skipped.
def test_the_demos_profiles_and_saved_teams_are_all_made(journey, demo, tmp_path, monkeypatch):
    from harness.runtime import agent_profiles as ap
    from harness.runtime import profile_defaults, provider_keys, saved_teams
    from tests.support import limit_world as lw
    from tests.support.zai_coding_world import KEY

    state = journey["state"]
    # The subscriptions the demo signs in where their runtimes are installed.
    provider_keys.save("glm-coding", KEY)
    for route in ("claude-code", "chatgpt"):
        lw.connect(monkeypatch, route)
    manifest = demo.Manifest(tmp_path / "demo-lanes.json")
    demo._profiles(state, manifest)
    careful = {p: [{"route": r, "model": m} for r, m in (primary, *backups)]
               for p, primary, backups in demo._careful_profiles()}
    now = {p: c.chain() for p, c in ap.saved().items()}
    changed = [p for p in careful if p not in demo.KEEP_SCRIPTED and now[p] != careful[p]]
    assert changed, "the recommended setup was applied, not only previewed"
    assert any(now[p][0]["route"] == "glm-coding" for p in changed), "the subscription is used"
    for p in demo.KEEP_SCRIPTED:
        if p in careful:
            assert now[p] == careful[p], f"{p} keeps the person's API choice"
    from harness.agents import chain as chain_mod

    paid = {p: c for p, c in now.items() if p not in demo.KEEP_SCRIPTED
            and any(chain_mod.kind_of(e["route"]) == "api" for e in c)}
    assert paid == {}, ("no hidden paid backup in the default setup", manifest.notes)
    # A plan on the default setup asks for no API spending limit; a run that chooses a paid
    # route for its builder does.
    params = state.setup("", builders=1, stack=list(demo.CHANGE))["parameters"]
    assert demo._limit_if_paid(state, params)["allowance_approved"] is False
    demo._connect_more()
    demo.chain(params, "builder-a", demo.GLM_PLAN, demo.KIMI)
    assert demo._limit_if_paid(state, params)["allowance_approved"] is True
    note = manifest.lanes["profiles"]["note"]
    assert int(re.search(r"\((\d+) profiles changed;", note).group(1)) >= len(changed), note
    assert "kept as saved: " in note and "spec" in note, note
    assert f"paid API entry: {', '.join(sorted(demo.KEEP_SCRIPTED))})" in note, note
    # Restore previous profiles puts the careful setup back.
    [backup] = [b for b in profile_defaults.backups() if b["reason"] == "apply-defaults"]
    profile_defaults.restore(backup["name"], by="test")
    assert {p: c.chain() for p, c in ap.saved().items() if p in careful} == {
        p: careful[p] for p in careful if p not in demo.UNSAVED}
    demo._saved_teams(state, manifest)
    assert manifest.skipped == {}, manifest.skipped
    names = {t["name"] for t in saved_teams.list_teams()}
    assert {"Mixed: GLM builds, Claude and GPT read pictures and review",
            "Subscriptions first, API keys as backup",
            "GLM lead on the Coding Plan, helpers on the Kimi Platform"} <= names, names


# The lanes whose record is not opened as a run (unsupported development versions, a damaged
# log line): their pages say so, which is what they show.
RECORD_ONLY = {"historical", "historical_old", "damaged"}
# What no prepared lane's page says: a version or working-copy refusal, a candidate the page
# cannot find, checks that do not match, or a resume that would not start.
NEVER = ("would not run on this version", "Working copy not found", "recorded no candidate",
         "Checks don't match this candidate", "A resume would not start", "pruned")
# The run page's controls that continue a paused run (a resume in place, a new run from where it
# stopped, or more spending approved).
RESUME = ("Resume", "Retry now", "Approve and continue")
# Waits for the run page's header (and, on the Files tab, the change or its absence) and reads it.
READ = """const files = location.hash.endsWith('/files');
  return await until(() => { const h = document.querySelector('[data-part=run-headline]');
    const t = document.getElementById('thread'); if (!h || !h.innerText.trim() || !t) return null;
    if (files && (t.innerText.includes('Loading the change') || !(t.querySelector('[data-part=change-files]')
        || /produced no candidate|changed no code|No candidate yet/.test(t.innerText)))) return null;
    if (!files && document.querySelector('[data-part=resume-preview-pending]')) return null;
    return {head: h.innerText.trim(), text: t.innerText,
            buttons: [...t.querySelectorAll('button')].filter(b => b.offsetParent).map(b => b.innerText.trim())}; }, 30000);"""


# Signs in to the running demo the way its startup lines say: the owner's email address and
# demo password printed in log, then the code read from the simulated mailbox page.
# Returns: (base address, session).
def _sign_in(log: str) -> tuple[str, str]:
    from tests.support import signin

    m = re.search(r"sign in\s+(\S+) with the demo password '([^']*)', then the code from the "
                  r"simulated mailbox: (\S+)", log)
    assert m, log[-2000:]
    base = re.search(r"Haskap walkthrough \(simulated\) on (\S+)", log).group(1)
    st, pending = signin.password_step(base, email=m.group(1), password=m.group(2))
    assert st == 200, pending
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    box = opener.open(m.group(3), timeout=30).read().decode()
    code = re.search(r"Your Haskap code is (\d{6})\.", box)
    assert code, box[-1000:]
    st, done = signin.code_step(base, pending, code.group(1))
    assert st == 200, done
    return base, done["session"]


# Returns: The last ticket outcome status in run_dir's audit log ("" for none) and whether a
#   build was recorded.
def _outcome(run_dir: Path) -> tuple[str, bool]:
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]
    status = [r["status"] for r in rows if r.get("event") == "ticket_outcome"]
    return (status[-1] if status else ""), any(r.get("event") == "build" for r in rows)


# Opens every prepared run lane's page (and its Files tab when it built something) in headless
# Chrome on the running demo and reads what it shows.
# Returns: {lane: [what is wrong with its page]} for the lanes whose page contradicts its record:
#   a NEVER sentence anywhere; a run awaiting approval whose header is not "Ready for review"
#   (publish_failed: whose header says approval is unavailable); a paused run with no RESUME
#   control.
def _rendered(base: str, session: str, data: Path, lanes: dict, profile: Path) -> dict:
    from harness.ui import reader
    from tests.support import signin
    from tests.support.browser import Page

    page = Page(profile, 1280, 900)
    bad: dict[str, list[str]] = {}
    try:
        signin.keep_session(page, base, session=session)
        for lane, row in sorted(lanes.items()):
            if not row.get("run") or lane in RECORD_ONLY:
                continue
            status, built = _outcome(data / "runs" / row["run"])
            for tab in ("", "/files") if built else ("",):
                page.goto(f"{base}/?lane={lane}{tab.strip('/')}#run/{row['run']}{tab}")
                got = page.js(READ)
                wrong = [f"{tab or 'page'} says {w!r}" for w in NEVER if w in got["text"]]
                if not tab and status == "awaiting_approval" and lane != "publish_failed" \
                        and got["head"] != reader.ELIGIBILITY_LABEL["eligible"]:
                    wrong.append(f"awaiting approval, header {got['head']!r}")
                if not tab and lane == "publish_failed" and "unavailable" in got["head"]:
                    wrong.append(f"header {got['head']!r}")
                if not tab and status.startswith("paused") and not set(RESUME) & set(got["buttons"]):
                    wrong.append(f"paused ({status}) with no Resume: {got['head']!r}")
                if wrong:
                    bad.setdefault(lane, []).extend(wrong)
    finally:
        page.quit()
    return bad


# Reads /proc (which reaps nothing) for the children of pid that ended and were never
# waited for.
# Returns: Their pids.
def _zombie_children(pid: int) -> list[int]:
    out = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if fields[0] == "Z" and int(fields[1]) == pid:
            out.append(int(entry.name))
    return out


# The whole walkthrough, started as a subprocess without API keys, serves its page,
# leaves no zombie child, skips only lanes whose pinned runtime is not installed, and leaves
# a setup with no paid API entry for any agent of a run.
# Side effects: Starts the demo in its own process group and kills that group
#   afterwards.
@pytest.mark.slow
@pytest.mark.skipif(os.environ.get("HASKAP_DEMO_TESTS") != "1",
                    reason="slow (the whole walkthrough, about ten minutes), run on its own at release: "
                           "set HASKAP_DEMO_TESTS=1")
def test_the_walkthrough_starts_with_every_scenario_prepared(tmp_path):
    from harness.runtime import toolchains

    data = tmp_path / "demo-data"
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.setdefault("HASKAP_TOOLCHAINS", str(toolchains.root()))
    log = tmp_path / "demo.log"
    with open(log, "w") as out:
        # Port 0: the demo's server takes the port the kernel gives it and
        # prints it.
        proc = subprocess.Popen([sys.executable, "scripts/demo_walkthrough.py", "--port", "0",
                                 "--data", str(data)], cwd=ROOT, env=env, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
    from tests.support import testroot

    testroot.track(proc, "demo", group=True)          # its group stays reachable after it is reaped
    try:
        deadline = time.monotonic() + 1800
        started = re.compile(r"Haskap walkthrough \(simulated\) on http://127\.0\.0\.1:(\d+)")
        while not (seen := started.search(log.read_text(errors="replace"))):
            assert proc.poll() is None, log.read_text(errors="replace")[-4000:]
            assert time.monotonic() < deadline, "the demo did not start within 30 minutes"
            time.sleep(2)
        port = int(seen.group(1))
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=30) as r:
            assert r.status == 200
        # Every run and publisher it started for the lanes has ended and was
        # reaped: none is left a zombie under the serving demo.
        deadline = time.monotonic() + 15
        while (zombies := _zombie_children(proc.pid)) and time.monotonic() < deadline:
            time.sleep(0.5)
        assert not zombies, zombies
        lanes = json.loads((data / "demo-lanes.json").read_text())
        # What each lane's page shows, read in Chrome while the demo serves.
        from tests.support.browser import CHROME

        rendered = (None if CHROME is None else
                    _rendered(*_sign_in(log.read_text(errors="replace")), data, lanes["lanes"],
                              tmp_path / "chrome"))
    finally:
        # The demo and whatever it started (its own process group).
        testroot.signal_child(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass
        testroot.signal_child(proc, signal.SIGKILL)
        proc.wait()
    required = {"HASKAP_CLAUDE_TESTS", "HASKAP_CODEX_TESTS"} & {
        k for k, v in os.environ.items() if v == "required"}
    allowed = {lane: why for lane, why in lanes["skipped"].items()
               if not required and "not installed" in why}
    assert lanes["skipped"] == allowed, lanes["skipped"]
    # The setup it leaves: no agent of a run has a paid API entry (only the scripted
    # conversations' profiles), so a run's setup asks for no API spending limit.
    note = lanes["lanes"]["profiles"]["note"]
    assert "with a paid API entry: designer, planner, spec)" in note, note
    assert "asks for no API spending limit" in log.read_text(errors="replace")
    assert "Traceback" not in log.read_text(errors="replace")
    assert rendered == {}, rendered
