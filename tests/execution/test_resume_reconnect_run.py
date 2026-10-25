# tests/execution/test_resume_reconnect_run.py
# Purpose: Checks end to end that a run whose only Builder connection was disconnected on the
#   page pauses with its work saved, and continues on the new key only when the person
#   resumes it (from the run page or `harness resume --continue-on-plan`).
# Used by: pytest (scripts/run_tests.py collects it).
# Uses `harness run` in the real sandbox, the real egress proxy, broker and ledger, the real
# UI server (Disconnect, the key endpoint, the run page's pause panel and Resume) and the
# Kimi Platform API against its stand-in (tests/support/recovery_run_world.py); the Task
# Planner test runs the real pinned Claude Code as the GLM Coding Plan against the stand-in
# Z.ai endpoint. Resume is not offered while the connection is gone; saving a new key
# offers it but by itself starts, sends and spends nothing. The resumed run uses only the new
# key, within the allowance left, with the chain as frozen and independent reviews, and does
# not run Builder's finished command again. Needs the pinned Claude Code and a sandbox
# (marked `toolchain`); screenshots the pause panel when HASKAP_TEST_SHOTS names a directory.

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path

import pytest

from harness.record import checkpoints
from harness.runtime import confine
from harness.subscription import continuation
from tests.support import glm_coding_fixture
from tests.support import recovery_run_world as rrw
from tests.support.model_recorder import FIX
from tests.support.shots import shots_dir

pytestmark = [pytest.mark.toolchain, pytest.mark.slow, glm_coding_fixture.needs_claude(),
              pytest.mark.skipif(not rrw.CAN, reason=f"no sandbox here: {rrw.WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

DONE = {"implemented": True, "what_changed": "ceiling division",
        "test_added": "test_a_partial_last_page_counts"}


# Returns: every record in the run's audit.jsonl.
def audit_of(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns: the run's audit records whose event is `name`.
def events(run: Path, name: str) -> list[dict]:
    return [e for e in audit_of(run) if e["event"] == name]


# Calls the UI server at `path`: a GET without `body`, else a POST. Returns: the JSON answer.
def api(ui, path: str, body: dict | None = None) -> dict:
    from tests.support import github_world as gw

    return gw.get(ui, path) if body is None else gw.post(ui, path, body)[1]


# Returns: one sha256 over the given files' bytes (a missing file counts as `-`).
def _digest(*paths: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.read_bytes() if p.exists() else b"-")
    return h.hexdigest()


# Builds the run's v4 definition with Builder's (and Documentation's) chain set to `chain`,
# the architecture reviewer on Claude and every other agent on OpenAI, the allowance approved, a
# $3 run budget and two rounds. With a single connection, losing it pauses the run.
# Returns: the canonical definition. Errors: AssertionError if the parameters do not check.
def definition(world: rrw.RunWorld, chain: list[dict]) -> dict:
    from harness.workflow import v4
    from tests.support.demo_scenarios import CLAUDE, OPENAI

    with contextlib.chdir(world.work):
        params = v4.build_parameters(world.cfg, builders=1)
        for slot, a in params["agents"].items():
            a["chain"] = [CLAUDE if slot == "design-reviewer" else OPENAI]
        params["agents"]["builder-a"]["chain"] = chain
        # Documentation builds the change with the builder, on its connection.
        params["agents"]["documentation"]["chain"] = list(chain)
        params["allowance_approved"] = True
        params["run_usd"] = 3.0
        params["max_rounds"] = 2
        problems = v4.check_parameters(params, world.cfg, world.config_path)
        assert not problems, [(p.path, p.message) for p in problems]
        return v4.canonical(params, world.cfg, world.config_path)


# A recovery RunWorld whose plan key is not revoked mid-turn and whose Kimi API accepts the
# saved (old) key; closed after the test.
@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=False, api_accepts="old")
    try:
        yield w
    finally:
        w.close()


# Starts the real UI server in this process and loads credentials as `harness ui` does at
# start; the server is never restarted in these tests. Returns: the server handle.
def _started_as_the_ui_is(world, monkeypatch) -> dict:
    from harness import cli

    ui = world.server(monkeypatch)
    cli.load_credentials()
    return ui


# Presses Disconnect for `route` through its UI endpoint, recording in `ack` the monotonic
# times before (`t0`) and after (`t1`) and the endpoint's answer (`out`).
def _disconnect_on_page(ui, route: str, ack: dict) -> None:
    from tests.providers.test_disconnect_race import ENDPOINT

    ack["t0"] = time.monotonic()
    ack["out"] = api(ui, ENDPOINT[route], {})
    ack["t1"] = time.monotonic()


# Asserts the run paused for credentials (not failed) on `route` alone with its build
# checkpointed. Returns: the chain_exhausted record.
def _paused(run: Path, out: str, route: str) -> dict:
    names = [e["event"] for e in audit_of(run)]
    assert "run_failed" not in names, out[-3000:]
    [outcome] = events(run, "ticket_outcome")
    assert outcome["status"] == "paused_limit", out[-3000:]
    [stop] = events(run, "chain_exhausted")
    assert stop["action"] == "paused" and stop["reason"] == "credentials"
    assert [(e["route"], e["problem"]) for e in stop["entries"]] == [(route, "not_connected")]
    builds = events(run, "build")
    assert builds and builds[-1]["snapshot"] == "checkpoint", "the builder's work is kept"
    return stop


# Saves `new_key` through `save_path` and asserts that nothing was resumed, sent, spent or
# recorded and that the scheduler would not resume the run.
# Returns: the same check as a function, to repeat at the moment Resume is pressed.
def _reconnect_alone_does_nothing(world, ui, run: Path, save_path: str, new_key: str,
                                  sent):
    # The count of requests sent so far and a digest of the run's billing, proxy and audit
    # records.
    def now():
        return sent(), _digest(run / "billing.jsonl", run / "proxy.jsonl", run / "audit.jsonl")

    before = now()
    saved = api(ui, save_path, {"key": new_key})
    assert saved["ok"] is True, saved

    # Asserts that nothing has moved since the new key was saved.
    def unchanged() -> None:
        started: list = []
        assert continuation.Scheduler(world.runs, lambda *a: started.append(a)).tick() == []
        assert now() == before, "connecting again sent nothing and changed none of the run's records"
        assert started == [] and not world.state.started and checkpoints.records(run) == []
        assert continuation.due(run, time.time() + 86400, "connected")[0] is False

    unchanged()
    return unchanged


# In headless Chrome (skipped without it), the run page shows Resume disabled and the route
# not connected, at desktop and phone widths, with screenshots when `shots` is set.
def _resume_not_offered_on_the_page(world, ui, run: Path, shots: Path | None, name: str) -> None:
    from tests.support.browser import CHROME

    if CHROME is None:
        return
    from tests.support import signin
    from tests.support.browser import Page

    for size, (w, h) in {"desktop": (1280, 900), "phone": (390, 844)}.items():
        page = Page(world.work / f"chrome-gone-{size}", width=w, height=h)
        try:
            signin.open_signed_in(page, ui, f"/#run/{run.name}")
            got = page.js("const b = await until(() => document.getElementById('cont-retry'), 60000);"
                          " document.getElementById('continuation').scrollIntoView();"
                          " return {disabled: b.disabled, routes: [...document.querySelectorAll("
                          "'#continuation li.pause-route')].map(l => l.dataset.state)}", timeout=90)
            assert got == {"disabled": True, "routes": ["not_connected"]}, got
            if shots:
                page.shot(Path(shots) / f"{name}-disconnected-{size}.png")
            assert page.errors == []
        finally:
            page.close()


# Presses the run page's Resume in a browser (screenshotting the panel first when `shots`
# is set), or calls its endpoint when there is no Chrome; `unchanged` is checked right before.
# Returns: the id of the run that continues the paused one.
def _press_resume(world, ui, run: Path, shots: Path | None, name: str, unchanged) -> str:
    from tests.support.browser import CHROME

    if CHROME is None:
        unchanged()
        done = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": f"{name}-1"})
        assert done["ok"] is True and done["resumed_from"] == run.name, done
        return done["run_id"]
    from tests.support import signin
    from tests.support.browser import Page

    ready = ("await until(() => { const b = document.getElementById('cont-retry');"
             " return b && !b.disabled && document.querySelector('#continuation li.pause-route'); },"
             " 60000); return 1")
    if shots:
        page = Page(world.work / "chrome-phone", width=390, height=844)
        try:
            signin.open_signed_in(page, ui, f"/#run/{run.name}")
            page.js(ready, timeout=90)
            page.js("document.getElementById('continuation').scrollIntoView(); return 1")
            page.shot(Path(shots) / f"{name}-resume-offered-phone.png")
            assert page.errors == []
        finally:
            page.close()
    page = Page(world.work / "chrome-desktop", width=1280, height=900)
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.name}")
        page.js(ready, timeout=90)
        state = page.js("const s = document.getElementById('continuation');"
                        " return {routes: [...s.querySelectorAll('li.pause-route')].map(l => l.dataset.state),"
                        " primary: document.getElementById('cont-retry').classList.contains('primary')}")
        assert state == {"routes": ["available"], "primary": True}, state
        if shots:
            page.js("document.getElementById('continuation').scrollIntoView(); return 1")
            page.shot(Path(shots) / f"{name}-resume-offered-desktop.png")
        unchanged()
        page.click("#cont-retry")
        # The page opens the run that continues this one (its own id).
        new_id = page.js(f"const id = () => (location.hash.split('/')[1] || '');"
                         f" await until(() => location.hash.startsWith('#run/')"
                         f" && id() && id() !== {run.name!r}, 60000); return id()", timeout=90)
        assert page.errors == []
    finally:
        page.close()
    assert new_id in world.state.started, (new_id, list(world.state.started))
    return new_id


# Waits for the resumed run's process and asserts it exited 0 at awaiting_approval with no
# post-run violations. Returns: the resumed run's audit records.
def _finished(world, new_id: str) -> list[dict]:
    child = world.state.started[new_id].process
    code = child.wait(timeout=600)
    resumed = world.runs / new_id
    later = audit_of(resumed) if (resumed / "audit.jsonl").exists() else []
    assert code == 0, (code, world.children_log.read_text()[-2500:],
                       [(e["event"], e.get("detail") or e.get("status")) for e in later][-14:])
    [final] = [e for e in later if e["event"] == "ticket_outcome"]
    assert final["status"] == "awaiting_approval", [e["event"] for e in later][-12:]
    failed = [v["invariant"] for e in later if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], failed
    return later


# Asserts one decision applied once with no new spending approved, the paused run's frozen
# definition, independent reviews, and spending carried on from the paused run, with the
# finished research call answered from the records rather than paid again.
def _kept_as_frozen(world, run: Path, new_id: str, later: list[dict]) -> None:
    approvals = checkpoints.records(run)
    assert [r["state"] for r in approvals] == ["approved", "applied"]
    assert approvals[-1]["new_run_id"] == new_id and approvals[0]["amount_usd"] == 0.0
    first = next(e for e in audit_of(run) if e["event"] == "run_start")
    again = next(e for e in later if e["event"] == "run_start")
    assert again["workflow_sha256"] == first["workflow_sha256"], "the chain as frozen"
    assert again.get("resumed_from") == run.name
    assert {r.role.value for r in world.recorder.requests if r.role} >= {
        "security_reviewer", "architecture_reviewer"}, "independent reviews ran on this resume"
    # The same allowance, its spending carried on from the paused run's, never reset.
    spent = next(e for e in audit_of(run) if e["event"] == "run_end")["spend"]
    total = next(e for e in later if e["event"] == "run_end")["spend"]
    assert total["usd_ceiling"] == spent["usd_ceiling"]
    assert total["usd"] == pytest.approx(spent["usd"] + sum(total["usd_by_role"].values()), abs=1e-6)
    assert total["usd"] <= total["usd_ceiling"]
    assert spent["usd_by_role"].get("rnd_compare") and "rnd_compare" not in total["usd_by_role"], \
        "the finished call was answered from the records, not paid again"


# ------------------------------------------------------------------ an API key


# A Kimi key disconnected while Builder's request is answered pauses the run; a new key
# offers Resume, and the resumed run and a later new run use only the new key.
def test_an_api_key_disconnected_mid_run_resumes_on_the_new_key_only_when_the_person_resumes(
        world, monkeypatch):
    from harness.runtime import credentials

    shots = shots_dir("resume-reconnect-run")
    ui = _started_as_the_ui_is(world, monkeypatch)
    assert credentials.secret_for(rrw.API_KEY_ENV) == rrw.API_OLD
    srv = world.api
    ack: dict = {}

    # Stand-in Kimi answers: the first turn disconnects the route on the page (once) and asks
    # for the fix command; a turn that carries a tool result finishes.
    def script(body: dict):
        if not any(m.get("role") == "tool" for m in body.get("messages") or []):
            srv.tool_calls += 1
            if not ack:
                # The person disconnects the Kimi Platform on the page while Builder's
                # request is being answered.
                _disconnect_on_page(ui, rrw.API_ROUTE, ack)
            return {"tool_call": ("terminal", {"command": FIX})}
        return {"tool_call": ("finish", {"message": "done", **DONE})}

    srv.script = script
    out, _code, run = world.run(definition(world, [rrw.API]))

    # ---- the pause: the next request was not sent, the work is saved
    assert ack["out"]["applied"]["unconfirmed"] == [], ack["out"]
    _paused(run, out, rrw.API_ROUTE)
    assert srv.tool_calls == 1 and len(srv.posts) == 1
    assert [p["key"] for p in srv.posts] == [rrw.API_OLD] and srv.posts[0]["at"] < ack["t1"]
    rows = [json.loads(x) for x in (run / "proxy.jsonl").read_text().splitlines()]
    refused = [r for r in rows if r["provider"] == rrw.API_ROUTE and r["status"] == 403]
    assert refused and all(r["sent_mono"] is None and "disconnected" in r["reason"] for r in refused)

    # ---- Resume is not offered while the connection is gone
    rec = api(ui, f"/api/run/{run.name}/live")["continuation"]["recovery"]
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        (rrw.API_CONNECTION, "not_connected")]
    assert rec["actions"]["retry"]["enabled"] is False
    no = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "e2e-0"})
    assert no["ok"] is False and not world.state.started and checkpoints.records(run) == []
    _resume_not_offered_on_the_page(world, ui, run, shots, "api-key")

    # ---- a NEW key, saved on the page: offered, and nothing more
    srv.key = rrw.API_NEW               # what the provider accepts now
    unchanged = _reconnect_alone_does_nothing(world, ui, run, f"/api/providers/{rrw.API_ROUTE}/key",
                                              rrw.API_NEW, lambda: len(srv.posts))
    # The running server itself resolves the key saved now, never the revoked one.
    assert credentials.secret_for(rrw.API_KEY_ENV) == rrw.API_NEW
    rec = api(ui, f"/api/run/{run.name}/live")["continuation"]["recovery"]
    [row] = rec["routes"]
    assert (row["connection"], row["state"], row["reconnected"]) == (
        rrw.API_CONNECTION, "available", True)
    assert rec["actions"]["retry"]["enabled"] is True
    assert rec["actions"]["retry"]["reconnected"] == [rrw.API_CONNECTION]

    # ---- the person's Resume
    t_resume = time.monotonic()
    new_id = _press_resume(world, ui, run, shots, "api-key", unchanged)
    later = _finished(world, new_id)

    # ---- the new key only, the finished command not run again
    after = [p for p in srv.posts if p["at"] >= t_resume]
    assert after and {p["key"] for p in after} == {rrw.API_NEW}, "the new key, and only it"
    assert [p for p in srv.posts if p["at"] >= ack["t1"] and p["key"] == rrw.API_OLD] == []
    assert srv.wrong_keys == [], "no request carried a key the provider no longer accepts"
    assert srv.tool_calls == 1, "Builder's command was not run again"
    assert any(m.get("role") == "tool" for m in after[0]["body"]["messages"]), \
        "it went on from its recorded tool result"
    _kept_as_frozen(world, run, new_id, later)
    resumed_rows = [json.loads(x) for x in (world.runs / new_id / "proxy.jsonl").read_text().splitlines()]
    assert {r["status"] for r in resumed_rows if r["provider"] == rrw.API_ROUTE} == {200}

    # ---- a new run started on the page, from the same server: the new key too
    n = len(srv.posts)
    body = {"ticket_path": world.ticket.name, "request_id": "e2e-new-run", "mode": "trial",
            "workflow": definition(world, [rrw.API])}
    started = api(ui, "/api/run", body)
    if started.get("kind") == "base_unchecked":
        # No GitHub here: the person starts on the base the page names, as offered.
        started = api(ui, "/api/run", {**body, "unchecked_base": started["base"]["sha"]})
    assert started.get("run_id"), started
    assert world.state.started[started["run_id"]].process.wait(timeout=600) == 0, \
        world.children_log.read_text()[-2500:]
    fresh = srv.posts[n:]
    assert fresh and {p["key"] for p in fresh} == {rrw.API_NEW} and srv.wrong_keys == []


# ------------------------------------------------------------------ the GLM Coding Plan


# The GLM Coding Plan's key removed mid-turn and a new key saved: the call resumes on it
# alone in a new thread (tests/execution/test_resume_reconnect_runtimes.py, glm-coding);
# the page and the command around such a resume are the API key run's above.


# ------------------------------------------------------------------ the Task Planner


# `harness resume --continue-on-plan` is refused with nothing recorded while the connection
# is gone; after reconnecting it records the decision as the command line's, approves no paid
# allowance, resumes once, and a further resume or preview is refused.
def test_a_run_paused_at_its_connections_continues_from_the_terminal_on_its_chain(
        world, monkeypatch):
    from harness.runtime import credentials

    ui = _started_as_the_ui_is(world, monkeypatch)
    srv = world.api
    ack: dict = {}

    # Stand-in Kimi answers: the first turn disconnects the route on the page (once) and asks
    # for the fix command; a turn that carries a tool result finishes.
    def script(body: dict):
        if not any(m.get("role") == "tool" for m in body.get("messages") or []):
            srv.tool_calls += 1
            if not ack:
                _disconnect_on_page(ui, rrw.API_ROUTE, ack)
            return {"tool_call": ("terminal", {"command": FIX})}
        return {"tool_call": ("finish", {"message": "done", **DONE})}

    srv.script = script
    out, _code, run = world.run(definition(world, [rrw.API]))
    _paused(run, out, rrw.API_ROUTE)

    resume = [*world.base(), "resume", "--continue-on-plan", "--", run.name]
    refused = world.exec_any(resume)
    assert refused[1] != 0 and "not resuming" in refused[0], refused[0][-1500:]
    assert checkpoints.records(run) == [], "nothing decided while the connection is gone"

    srv.key = rrw.API_NEW
    _reconnect_alone_does_nothing(world, ui, run, f"/api/providers/{rrw.API_ROUTE}/key",
                                  rrw.API_NEW, lambda: len(srv.posts))
    assert credentials.secret_for(rrw.API_KEY_ENV) == rrw.API_NEW
    # The person's terminal resolves the saved key; the world's environment
    # still carries the revoked one, which a shell would not.
    monkeypatch.delenv(rrw.API_KEY_ENV, raising=False)
    t_resume = time.monotonic()
    out2, code2, new_run = world.exec(resume)
    assert code2 == 0, out2[-3000:]
    decided = [r for r in checkpoints.records(run) if r.get("state") in ("approved", "applied")]
    assert decided and all(r.get("by") == "the command line" for r in decided), decided
    assert all(float(r.get("fallback_usd") or 0) == 0 for r in decided), "no paid allowance"
    assert any(r.get("state") == "applied" and r.get("new_run_id") == new_run.name
               for r in checkpoints.records(run))
    after = [p for p in srv.posts if p["at"] >= t_resume]
    assert after and {p["key"] for p in after} == {rrw.API_NEW}
    assert srv.tool_calls == 1, "Builder's finished command was not run again"

    # Resumed once, as its page says ("Resumed as a later run"): neither a
    # second resume of it nor its preview offers another, and nothing more
    # is decided on its pause.
    decisions = checkpoints.records(run)
    said = f"already resumed as {new_run.name}"
    for again in (resume, [*world.base(), "resume", "--", run.name]):
        out3, code3 = world.exec_any(again)[:2]
        assert code3 != 0 and said in out3, out3[-1500:]
    out4, _code4 = world.exec_any([*world.base(), "resume-preview", "--", run.name])[:2]
    assert "WOULD NOT START" in out4 and said in out4, out4[-1500:]
    assert checkpoints.records(run) == decisions
