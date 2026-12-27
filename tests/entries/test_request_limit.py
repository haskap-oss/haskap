# tests/entries/test_request_limit.py
# Purpose: How many model requests one run of an entry may make (harness.runtime.request_limit),
#   as the person chose it: kept and read back, with the precedence step, then entry, then every
#   entry, then the manifest's recommended number; a damaged value never reads as no limit; No
#   limit is saved only when confirmed. Held: through a real
#   Proxy in a real jail (a number stops the entry and says where to raise it; a step's number
#   raises as well as lowers; No limit and Recommended do not cap), and by Haskap's meter, which
#   goes on counting with no limit. Each adapter gives its client the number the person chose.
# Used by: pytest (scripts/run_tests.py collects it). The jailed parts are skipped where the
#   entry is not installed or there is no sandbox.

from __future__ import annotations

import json
import shutil
import tempfile
import types
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, meter_service, registry
from harness.entries import run as entry_run
from harness.entries.contract import LaunchPlan, Outcome, RunContext, request_bound
from harness.host import modifiers
from harness.runtime import proxy, request_limit, risk_checker
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_steering import _Provider

RECOMMENDED = {"claude-code": (60, "run"), "goose": (60, "run"), "openhands": (60, "run"),
               "ralph-orchestrator": (40, "agent"), "browser-use": (25, "run"),
               "gascity": (250, "run"), "crewai": (100, "run"), "jcode": (120, "run")}


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    from harness.runtime import private_json

    folder = tmp_path / "config"
    folder.mkdir()
    monkeypatch.setattr(private_json, "config_dir", lambda: folder)
    monkeypatch.delenv(request_limit.ENV, raising=False)
    return folder


# ------------------------------------------------------------------ the choice

def test_a_steps_choice_wins_over_an_entrys_and_that_over_every_entrys():
    r = request_limit
    assert r.resolve(("goose",)) == r.Limit("recommended", "all")
    assert r.save(100)["ok"] and r.save(300, entry="goose")["ok"]
    assert r.resolve(("goose",)) == r.Limit(300, "entry", "goose")
    assert r.resolve(("codex",)) == r.Limit(100, "all")
    # A step's number raises as well as lowers, and may be none.
    for step in (5, 900, "none", "recommended"):
        assert r.resolve(("goose",), step) == r.Limit(step, "step")
    # A skill pack's own wins over its host agent's.
    assert r.save(7, entry="mlt")["ok"]
    assert r.resolve(("mlt", "goose")).value == 7
    assert r.resolve(("slidev", "goose")).value == 300
    # Back to the one for every entry.
    assert r.save(None, entry="goose")["ok"] and r.resolve(("goose",)).value == 100
    # An entry may stay at Recommended while every other has a number.
    assert r.save("recommended", entry="goose")["ok"]
    assert r.resolve(("goose",)).value == "recommended"


def test_no_limit_is_saved_only_when_confirmed_and_other_settings_stay(_config):
    f = _config / "run-requests.json"
    f.write_text(json.dumps({"version": 1, "tokens": {"task_limit": 9_000_000}, "x": 1}), encoding="utf-8")
    out = request_limit.save("none")
    assert not out["ok"] and out["confirm"] is True and "request_limit" not in json.loads(
        f.read_text(encoding="utf-8"))
    assert request_limit.save("none", entry="goose", confirmed=True)["ok"]
    doc = json.loads(f.read_text(encoding="utf-8"))
    assert doc["tokens"] == {"task_limit": 9_000_000} and doc["x"] == 1
    assert doc["request_limit"]["entries"] == {"goose": "none"}
    for bad in (0, -1, 1.5, True, "lots", None, 1_000_001, [], {}):
        assert not request_limit.save(bad)["ok"], bad
    assert not request_limit.save(5, entry="../x")["ok"]


@pytest.mark.parametrize("saved", [
    "none!", {"all": 0}, {"all": float("nan")}, {"all": None}, {"all": {"x": 1}}, [1],
    {"all": -3}])
def test_a_damaged_value_reads_as_recommended_never_as_no_limit(_config, saved):
    (_config / "run-requests.json").write_text(json.dumps({"request_limit": saved}), encoding="utf-8")
    s = request_limit.current()
    assert s.all == "recommended" and s.problems and "could not be used" in s.view()["notice"]
    (_config / "run-requests.json").write_text(json.dumps(
        {"request_limit": {"all": 50, "entries": {"goose": "unlimited", "codex": 9}}}), encoding="utf-8")
    s = request_limit.current()
    assert s.all == 50 and s.entries == {"goose": "recommended", "codex": 9} and s.problems


# A saved agent's own limit only ever lowers: below the recommended number, a person's number
# and no limit alike.
@pytest.mark.parametrize("limit,recommended,n,want", [
    ("recommended", 60, 500, "recommended"), ("recommended", 60, 20, 20),
    ("recommended", None, 20, 20), (100, 60, 20, 20), (10, 60, 20, 10), ("none", 60, 20, 20),
    ("none", 60, None, "none")])
def test_a_saved_agents_own_limit_only_lowers(limit, recommended, n, want):
    got = request_limit.lowered(request_limit.Limit(limit, "entry", "x"), n, recommended)
    assert got.value == want


def test_the_adapters_recommended_numbers_are_in_their_manifests_alone():
    got = {i: (e.manifest.limits.requests, e.manifest.limits.per)
           for i, e in registry.entries().items() if e.manifest.limits is not None}
    assert got == RECOMMENDED
    for bad in (0, -1, 2.5, "60"):
        with pytest.raises(ValueError):
            manifest.Limits(requests=bad)


def test_a_steps_spending_cap_takes_a_number_or_none():
    words = modifiers.KINDS["spending_cap"].words
    cap = modifiers.SpendingCap
    assert words(cap(max_requests=500).model_dump()) == "At most 500 model requests for this step"
    assert words(cap(max_requests="none").model_dump()) == (
        "No request limit for this step; its time limit still applies")
    assert "at most $2" in words(cap(max_requests="none", max_usd=2.0).model_dump())
    why = modifiers._settings_problem
    assert why("spending_cap", cap(max_requests="none").model_dump(), None, "") == ""
    assert "more than nothing" in why("spending_cap", cap(max_requests=0).model_dump(), None, "")
    assert "at most 1,000,000" in why("spending_cap", cap(max_requests=2_000_000).model_dump(),
                                      None, "")
    for bad in ("lots", "unlimited", True):
        with pytest.raises(ValueError):
            cap(max_requests=bad)


# ------------------------------------------------------------------ what each client is given

def _ctx(tmp_path, entry_id: str, limit, *, connection="api_key", model="anthropic/claude-x",
         point: str = "") -> RunContext:
    e = registry.get(entry_id)
    ep = next((p for p in e.manifest.entry_points if p.id == point), e.manifest.entry_points[0])
    for d in ("ws", "out", "scratch", "inst"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Make one small change.\n", encoding="utf-8")
    return RunContext(entry=e, entry_point=ep, install_dir=install.installed(e)
                      or tmp_path / "inst", workspace=tmp_path / "ws",
                      outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs={"task": task}, connection=connection, model=model,
                      proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32,
                      risk_socket=broker.RISK_INSIDE, request_limit=limit)


def _after(argv, flag):
    argv = [str(a) for a in argv]
    return argv[argv.index(flag) + 1] if flag in argv else None


def _needs(*ids):
    for i in ids:
        e = registry.get(i)
        if e is None or install.installed(e) is None:
            pytest.skip(f"{i} is not installed here")


CHOICES = ["recommended", 7, 500, "none"]


def test_the_bound_a_runner_reads(tmp_path):
    assert [request_bound(_ctx(tmp_path, "goose", v)) for v in CHOICES] == [60, 7, 500, None]
    assert request_bound(_ctx(tmp_path, "codex", "recommended")) is None


@pytest.mark.parametrize("limit,want", list(zip(CHOICES, ["60", "7", "500", None], strict=True)))
def test_claude_code_is_given_it_and_the_meter_too(tmp_path, limit, want):
    _needs("claude-code")
    plan = entry_run.load_runner(registry.get("claude-code")).prepare(
        _ctx(tmp_path, "claude-code", limit))
    assert _after(plan.argv, "--max-turns") == want
    assert plan.meter_bound == (int(want) if want else request_limit.NO_LIMIT)


@pytest.mark.parametrize("limit,want", list(zip(CHOICES, ["60", "7", "500", "1000000"], strict=True)))
def test_goose_and_openhands_are_given_it(tmp_path, limit, want):
    for entry_id in ("goose", "openhands"):
        plan = entry_run.load_runner(registry.get(entry_id)).prepare(
            _ctx(tmp_path / entry_id, entry_id, limit))
        got = (_after(plan.argv, "--max-turns") if entry_id == "goose"
               else plan.env["HASKAP_OH_MAX_ITERATIONS"])
        assert got == want, entry_id


@pytest.mark.parametrize("limit,want", list(zip(CHOICES, ["25", "7", "500", "1000000"], strict=True)))
def test_browser_use_is_given_it_and_a_tasks_own_steps_stay_within_it(tmp_path, limit, want):
    runner = entry_run.load_runner(registry.get("browser-use"))
    ctx = _ctx(tmp_path, "browser-use", limit)
    assert _after(runner.prepare(ctx).argv, "--max-steps") == want
    ctx.inputs["task"].write_text("steps: 5\nRead the heading\n", encoding="utf-8")
    assert _after(runner.prepare(ctx).argv, "--max-steps") == "5"
    ctx.inputs["task"].write_text("steps: 999\nRead the heading\n", encoding="utf-8")
    assert _after(runner.prepare(ctx).argv, "--max-steps") == {
        "recommended": "100", 7: "7", 500: "500", "none": "999"}[limit]


@pytest.mark.parametrize("point", ["review", "build"])
@pytest.mark.parametrize("limit,want", list(zip(CHOICES, ["40", "7", "500", None], strict=True)))
def test_ralphs_claude_code_turns_are_given_it(tmp_path, limit, want, point):
    _needs("ralph-orchestrator", "claude-code")
    ctx = _ctx(tmp_path, "ralph-orchestrator", limit, point=point)
    entry_run.load_runner(registry.get("ralph-orchestrator")).prepare(ctx)
    given = [json.loads(p.read_text(encoding="utf-8")) for p in (
        *ctx.scratch.rglob("ralph*.yml"), *ctx.scratch.glob("ralph/settings.json"))]
    assert given
    found = []

    def walk(x):
        if isinstance(x, dict):
            # (The review's configuration has its agents' arguments, the build's settings each
            # agent's own.)
            args = [x.get("args"), *(x["agents"].values() if isinstance(x.get("agents"), dict) else ())]
            found.extend(_after(a, "--max-turns") for a in args if isinstance(a, list))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(given)
    assert found and set(found) == {want}, given


@pytest.mark.parametrize("town,recommended", [("gascity", 250)])
@pytest.mark.parametrize("limit", CHOICES)
def test_a_towns_program_and_meter_are_given_it(tmp_path, monkeypatch, town, recommended, limit):
    _needs(town, "claude-code")
    plan = entry_run.load_runner(registry.get(town)).prepare(_ctx(tmp_path, town, limit))
    n = {"recommended": recommended, "none": request_limit.NO_LIMIT}.get(limit, limit)
    assert plan.meter_bound == n and _after(plan.argv, "--min-bound") == str(n)
    # A bead adds nothing to a number the person chose; the beads a run may file are unchanged.
    assert (_after(plan.argv, "--per-bead") == "0") is (limit != "recommended")
    assert _after(plan.argv, "--max-beads") == "2"


def test_the_choice_reaches_an_entry_prepared_in_the_macs_linux_vm(tmp_path, monkeypatch):
    from harness.machines import vm_guest

    for limit in CHOICES:
        ctx = _ctx(tmp_path, "goose", limit)
        data = json.loads(json.dumps(vm_guest.context_data(ctx)))
        monkeypatch.setattr(install, "installed", lambda e: tmp_path / "inst")
        assert vm_guest.context_from(data).request_limit == limit


# ------------------------------------------------------------------ held: the proxy

# An entry's program: asks the proxy ``n`` times with the run's grant, and says how many of
# its requests were answered and what the first refusal said.
ASKS = r'''
import json, sys, urllib.error, urllib.request
port, token, out, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
ok, said = 0, ""
for i in range(n):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/chat/completions", data=json.dumps(
        {"model": "gpt-4.1-mini", "messages": [{"role": "user", "content": "go"}]}).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            ok += r.status == 200
    except urllib.error.HTTPError as e:
        said = said or e.read().decode()
open(out + "/asked.json", "w").write(json.dumps({"ok": ok, "said": said}))
sys.exit(int(sys.argv[5]))
'''


class _Checker:
    run_dir = None

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Runs goose's adapter's entry in its jail with ASKS in goose's place: ``n`` requests, then
# exit ``status``. Returns: (its Outcome, what ASKS wrote, requests the provider got, events).
def _asked(tmp_path, monkeypatch, n: int, *, cap=None, status: int = 0):
    from harness.runtime import dispatch_gate

    _needs("goose")
    if not _bwrap_works():
        pytest.skip("no sandbox here")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: types.SimpleNamespace(ok=True, billing="api"))
    up = _Provider()
    monkeypatch.setitem(proxy.UPSTREAM, "openai", up.base)
    script = tmp_path / "asks.py"
    script.write_text(ASKS, encoding="utf-8")
    seen = {}

    class Asks:
        def prepare(self, ctx):
            seen["ctx"] = ctx
            return LaunchPlan(argv=("/usr/bin/python3", "-I", str(script), str(ctx.proxy_port),
                                    ctx.proxy_token, str(ctx.outputs_dir), str(n), str(status)),
                              env={"PATH": "/usr/bin:/bin"}, chdir=ctx.workspace, ro=(script,),
                              rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

        def interpret(self, ctx, returncode, outputs, problems):
            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    ptmp = Path(tempfile.mkdtemp(prefix="hxrl-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Ask.\n", encoding="utf-8")
    events: list[dict] = []
    try:
        with proxy.Proxy({"OPENAI_API_KEY": "sk-test"}, generations={}) as p:
            outcome = entry_run.run_entry(
                "goose", "solve", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="openai",
                workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
                model="openai/gpt-4.1-mini", checker=_Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Asks(), cap=cap,
                on_event=events.append)
    finally:
        b.stop()
        up.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    f = tmp_path / "out" / "asked.json"
    asked = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    return outcome, asked, len(up.seen), events, seen["ctx"]


@pytest.mark.parametrize("every,own,step,sent,where", [
    # The one for every entry; its own, higher; a step's, lower and higher than both.
    (2, None, None, 2, "Settings > Models"),
    (2, 4, None, 4, "Catalog > goose > View workflow"),
    (None, 4, 1, 1, "this step's spending cap"),
    (2, 3, 5, 5, "this step's spending cap"),
])
def test_a_number_is_held_at_the_proxy_and_says_where_to_raise_it(tmp_path, monkeypatch, every,
                                                                  own, step, sent, where):
    if every:
        request_limit.save(every)
    if own:
        request_limit.save(own, entry="goose")
    outcome, asked, got, _events, ctx = _asked(tmp_path, monkeypatch, 40,
                                              cap={"max_requests": step} if step else None)
    assert got == sent, (got, asked, outcome)
    assert ctx.request_limit == sent
    # Stopped by Haskap (or, if it ended first, failed or completed with every other request
    # refused): either way the words name the limit and where to raise it.
    said = outcome.detail + asked.get("said", "")
    assert f"of {sent} model requests is reached" in said and where in said, (outcome, asked)


@pytest.mark.parametrize("value,step", [("recommended", None), ("none", None), (3, "none"),
                                        (3, "recommended")])
def test_no_limit_and_recommended_do_not_cap_at_the_proxy(tmp_path, monkeypatch, value, step):
    request_limit.save(value, entry="goose", confirmed=True)
    outcome, asked, got, _events, ctx = _asked(
        tmp_path, monkeypatch, 8, cap={"max_requests": step} if step else None)
    assert (outcome.status, got, asked["ok"]) == ("completed", 8, 8), (outcome, asked)
    assert ctx.request_limit == (step or value)


# A saved agent's own limit lowers even no limit; a step's dollar cap holds beside it.
def test_a_saved_agents_limit_lowers_no_limit(tmp_path, monkeypatch):
    request_limit.save("none", confirmed=True)
    _o, _a, got, _e, ctx = _asked(tmp_path, monkeypatch, 40, cap={"at_most": 3})
    assert got == 3 and ctx.request_limit == 3


def test_a_steps_dollar_cap_stays_with_no_limit_of_requests(tmp_path, monkeypatch):
    request_limit.save("none", confirmed=True)
    outcome, asked, got, _e, _c = _asked(tmp_path, monkeypatch, 40, cap={"max_usd": 1e-9})
    assert got == 1, (got, outcome)
    assert "spending cap of $1e-09 is reached" in outcome.detail + asked.get("said", "")


# Its own client ended at its recommended limit, in words of its own: Haskap counted as many,
# so the person is told which limit it was and where to raise it. Not said of one that
# finished, or one that failed before.
@pytest.mark.parametrize("n,status,said", [(60, 1, True), (60, 0, False), (12, 1, False)])
def test_a_client_that_ended_at_its_own_limit_says_where_to_raise_it(tmp_path, monkeypatch, n,
                                                                     status, said):
    outcome, _a, got, _e, _c = _asked(tmp_path, monkeypatch, n, status=status)
    assert got == n
    assert ("It made 60 model requests, its recommended limit. Raise it, or choose No limit, in "
            "Catalog > goose > View workflow" in outcome.detail) is said, outcome


# ------------------------------------------------------------------ held: the meter

TOWN = r'''
import json, os, subprocess, sys, time
hook, sock, scratch, n, wait = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
t = os.path.join(scratch, "s1.jsonl")
with open(t, "w") as f:
    for i in range(n):
        f.write(json.dumps({"type": "assistant", "message": {"id": f"m{i}", "model": "claude-x"}}) + "\n")
subprocess.run(["/usr/bin/python3", "-I", hook, sock], input=json.dumps(
    {"session_id": "s1", "transcript_path": t, "hook_event_name": "Stop"}),
    text=True, timeout=30, check=False)
time.sleep(float(wait))
'''


@pytest.mark.parametrize("choice,step,n,stopped", [
    ("recommended", None, 300, 250), (20, None, 30, 20), (20, 400, 300, 0), (20, 40, 60, 40),
    ("none", None, 2000, 0), (20, "none", 2000, 0)])
def test_the_meter_holds_the_persons_number_and_counts_with_none(tmp_path, monkeypatch, choice,
                                                                 step, n, stopped):
    from adapters.gascity_adapter import runner as gascity

    _needs("gascity", "claude-code")
    if not _bwrap_works():
        pytest.skip("no sandbox here")
    request_limit.save(choice, entry="gascity", confirmed=True)
    real = entry_run.load_runner(registry.get("gascity"))
    town = tmp_path / "town.py"
    town.write_text(TOWN, encoding="utf-8")

    class Reports:
        def prepare(self, ctx):
            import dataclasses

            p = real.prepare(ctx)
            argv = ("/usr/bin/python3", "-I", str(town), str(gascity.METER),
                    meter_service.SOCKET_INSIDE, str(ctx.scratch), str(n),
                    "60" if stopped else "0")
            return dataclasses.replace(p, argv=argv, ro=(*p.ro, town))

        def interpret(self, ctx, returncode, outputs, problems):
            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    ptmp = Path(tempfile.mkdtemp(prefix="hxrm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    for d in ("ws", "rec"):
        (tmp_path / d).mkdir()
    task = tmp_path / "task.md"
    task.write_text("Make one small change.\n", encoding="utf-8")
    events: list[dict] = []
    checker = _Checker()
    checker.run_dir = tmp_path / "rec"
    try:
        outcome = entry_run.run_entry(
            "gascity", "collaborate", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="anthropic", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-x", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Reports(),
            cap={"max_requests": step} if step else None, on_event=events.append)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    counted = next(e for e in events if e.get("control") == "requests_counted")
    assert counted["requests"] == n, counted
    if stopped:
        assert outcome.status == "stopped", outcome
        assert f"more than the {stopped} model requests" in outcome.detail
        assert ("this step's spending cap" if step else
                "Catalog > Gas City > View workflow") in outcome.detail, outcome
    else:
        assert outcome.status == "completed", outcome
        assert counted["reason"] == (f"{n} of any number" if "none" in (choice, step)
                                     else f"{n} of at most {step}")


# ------------------------------------------------------------------ the plan and the pages

def test_a_plan_says_which_of_its_entries_has_no_limit(monkeypatch):
    from harness.haskap_agents import planner

    doc = {"plan": [{"n": 1, "entry": "goose"}, {"n": 2, "entry": "codex"},
                    {"n": 3, "entry": "mermaid-cli"}]}
    assert planner.no_request_limit(doc) == []
    request_limit.save(50)
    assert planner.no_request_limit(doc) == []
    request_limit.save("none", entry="goose", confirmed=True)
    assert planner.no_request_limit(doc) == ["No request limit for goose"]
    assert "No request limit for goose" in planner.chips_of(doc)
    request_limit.save("none", confirmed=True)
    # (An entry that calls no model has none to say.)
    assert planner.no_request_limit(doc) == ["No request limit"]
    request_limit.save(9, entry="goose")
    assert planner.no_request_limit(doc) == [
        f"No request limit for {registry.get('codex').manifest.name}"]
    # A skill pack runs on a host agent: its host's choice is its own unless it has one.
    request_limit.save("recommended")
    request_limit.save("none", entry="claude-code", confirmed=True)
    pack = {"plan": [{"n": 1, "entry": "mlt"}, {"n": 2, "entry": "goose"}]}
    assert planner.no_request_limit(pack) == [
        f"No request limit for {registry.get('mlt').manifest.name}"]
    request_limit.save(20, entry="mlt")
    assert planner.no_request_limit(pack) == []


def test_an_entrys_page_says_what_recommended_is_and_every_run_is_counted():
    from harness.ui import entries_routes as er

    def of(i):
        return er.request_limit_of(registry.get(i).manifest)

    assert of("mermaid-cli") is None
    assert of("goose") == {"own": None, "all": "recommended", "recommended": "60",
                           "min": 1, "max": 1_000_000}
    assert of("codex")["recommended"] == "no limit of requests"
    ralph = of("ralph-orchestrator")
    assert ralph["recommended"] == "40 for each of its agents' turns"
    # Nowhere is a run left uncounted: each project whose requests pass no proxy on a connection
    # is counted by Haskap's meter there.
    for e in registry.entries().values():
        for c in getattr(e.manifest.models, "connections", {}) or {}:
            if modifiers._gated(e.manifest, c):
                assert modifiers._metered(e.manifest), (e.manifest.id, c)
    pack = of("mlt")["recommended"]
    assert pack.startswith("its host agent's own (") and "60" in pack


def test_the_routes_save_for_a_person_and_never_for_a_sandboxed_process():
    from harness.ui import entries_routes as er

    class Handler:
        def __init__(self, sandboxed=False):
            self.sandboxed, self.sent = sandboxed, None

        def _caller(self):
            return types.SimpleNamespace(sandboxed=self.sandboxed)

    def save(body, sandboxed=False):
        return er._save_request_limit(Handler(sandboxed), body)

    assert save({"value": 5}, sandboxed=True)[0] == 403
    assert save([])[0] == 400 and save({"entry": "goose"})[0] == 400
    assert save({"entry": "nope", "value": 5})[0] == 404
    assert save({"entry": "mermaid-cli", "value": 5})[0] == 422
    assert save({"entry": ["goose"], "value": 5})[0] == 404
    status, out = save({"entry": "goose", "value": "none"})
    assert status == 409 and out["confirm"] and request_limit.current().entries == {}
    status, out = save({"entry": "goose", "value": "none", "confirm": True})
    assert status == 200 and out["request_limit"]["own"] == "none"
    status, out = save({"entry": "goose", "value": None})
    assert status == 200 and out["request_limit"]["own"] is None
    assert save({"value": 0})[0] == 422
    status, out = save({"value": 120})
    assert status == 200 and out["settings"]["all"] == 120


# An orchestrator's hosted Claude Code reports to the meter after every tool call, one that
# failed too, as Claude Code's own entry does: an agent whose calls fail is counted as it goes,
# so the run stops at its bound, not when the agent stops.
def test_a_hosted_claude_code_is_metered_after_a_failed_tool_call_too():
    from adapters._shared import host_agents
    from adapters.claude_code_adapter import runner as cc

    got = host_agents.metered("claude-code", 30)
    assert got["keep_sessions"] is True
    assert set(got["hooks"]) == {"PostToolUse", "PostToolUseFailure", "Stop", "SubagentStop",
                                 "SessionEnd"}
    injail = Path(host_agents.__file__).resolve().parent / "injail"
    assert got["hooks"] == cc._meter_hooks(injail)
    assert host_agents.metered("claude-code", 0) == {} == host_agents.metered("codex", 30)
    # (An orchestrator's adapter may add these: none of them can allow a tool or a command.)
    assert set(got["hooks"]) <= host_agents.EXTRA_HOOK_EVENTS
    assert not {"PreToolUse", "PermissionRequest"} & host_agents.EXTRA_HOOK_EVENTS
