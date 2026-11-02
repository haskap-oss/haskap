# tests/journeys/test_demo_walkthrough_lanes.py
# Purpose: Checks the walkthrough's lanes (scripts/demo_walkthrough.py,
#   tests/support/demo_scenarios.py, tests/support/demo_records.py) each for what it is
#   meant to show, without starting the demo.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# Covered: the careful setup saves every role it names across the seven
# connections, leaves Lead Researcher and Research helper unsaved, keeps a
# choice on a connection that is not signed in, and does not change what
# tests.support.standin.save_profiles (the base other tests use) saves; the
# simulated records are written by the real writers, read back as the state
# each stands for, and each has a Troubleshooting summary, the older and the
# damaged ones included; a scenario's process gets neither the demo's isolation
# nor a credential; the chain and picture scenarios (real Claude Code against
# the stand-ins, and the picture path on stand-ins) leave the records the page
# reads; a simulated record with a candidate and no working copy says why its files cannot be
# read; the revise startup line names Request changes and no removed action. The demo's own chain, GLM lead, picture and interruption lanes are real runs; what
# their pages show is checked in tests/journeys/test_demo_startup.py.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.record import heartbeat
from harness.runtime import agent_profiles as ap
from harness.ui import reader
from harness.ui import troubleshooting as ts
from tests.support import demo_records as rec
from tests.support import glm_coding_fixture, standin

ROOT = Path(__file__).resolve().parents[2]


# Function-scoped fixture: the scripts/demo_walkthrough.py module.
# Side effects: Adds scripts/ to sys.path.
@pytest.fixture
def demo():
    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    return demo_walkthrough


# The Kimi Code CLI stand-in the demo runs exists under tests/support.
def test_the_kimi_code_stand_in_the_demo_runs_is_there(demo):
    assert demo.KIMI_CLI_STANDIN.is_file(), demo.KIMI_CLI_STANDIN
    assert demo.KIMI_CLI_STANDIN.resolve().is_relative_to(ROOT / "tests" / "support")


# ------------------------------------------------------------------ the person's setup

# The demo's careful setup leaves the base setup unchanged, saves every role except the
# UNSAVED ones over the seven supported connections, keeps the not-signed-in Kimi Code
# choice, and gives picture-reading roles only models that read pictures.
def test_the_careful_setup_covers_the_seven_connections_and_keeps_what_is_not_signed_in(demo):
    standin.save_profiles()
    base = {p: (c.primary, c.backups) for p, c in ap.saved().items()}
    assert all(not b for _, b in base.values()), "the base setup saves one route, no backups"

    demo._save_careful()

    saved = ap.saved()
    assert set(saved) == {d.id for d in ap.PROFILES} - set(demo.UNSAVED)
    for profile in demo.UNSAVED:
        assert ap.get(profile) is None, "left unsaved on purpose: the page says Not configured"
    # The Attacker is one of Haskap's own built-in agents, saved like the CAD pair rather than left
    # unsaved; with no subscription of its own it rides the reviewer family's connections.
    assert "attacker" not in demo.UNSAVED
    assert saved["attacker"].chain()[0]["route"] == "openai"
    assert not any(e["route"] in ("glm", "glm-coding") for e in saved["attacker"].chain())
    used = {e["route"] for c in saved.values() for e in c.chain()}
    # Every supported connection; the GLM API, no longer supported, is never offered.
    assert used == {"glm-coding", "kimi-code", "kimi", "claude-code", "anthropic", "chatgpt", "openai"}
    from harness.runtime import provider_keys
    assert provider_keys.status("glm")["source"] == "none", "no GLM API key is saved by the demo"
    assert all(len(c.backups) <= ap.MAX_BACKUPS for c in saved.values())
    # The choice on a connection nobody signed in is kept in its place, not replaced.
    assert {"route": "kimi-code", "model": "kimi-code/kimi-for-coding"} in saved["escalation"].backups
    # The roles that read pictures never hold a model that cannot.
    for profile in ("browser-acceptance", "visual-inspector"):
        assert not any(e["route"] in ("glm", "glm-coding", "kimi", "kimi-code")
                       for e in saved[profile].chain()), profile
    # The Task Planner sees pictures itself: no GLM model is in its chain.
    assert not any(e["route"] in ("glm", "glm-coding") for e in saved["spec"].chain())


# A scenario's environment keeps HASKAP_TOOLCHAINS and drops XDG directories, API keys,
# GitHub tokens, other HASKAP_ variables and any policy lift.
def test_a_scenario_is_not_handed_the_demos_isolation_or_a_credential(demo, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/demo/config")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-planted-for-the-test")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_planted")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", "/where/toolchains/are")
    env = demo._scenario_env()
    assert env["HASKAP_TOOLCHAINS"] == "/where/toolchains/are"
    # No acknowledgement lift: the GLM Coding Plan and Kimi Code sign-in need none.
    assert "HASKAP_POLICY_LIFT" not in env
    assert not [k for k in env if k.startswith(("XDG_", "LITELLM_")) or k.endswith("_API_KEY")
                or k in ("GITHUB_TOKEN", "GH_TOKEN")
                or (k.startswith("HASKAP_") and k not in ("HASKAP_TOOLCHAINS", "HASKAP_POLICY_LIFT",
                                                            "HASKAP_TEST_ISOLATED_TOOLCHAINS"))]


# The lane manifest saves each lane's kind and each skipped lane's reason.
def test_the_manifest_says_what_each_lane_is_and_what_was_left_out(demo, tmp_path):
    m = demo.Manifest(tmp_path / "demo-lanes.json")
    m.add("chain_fallback", run="run-1", kind=demo.REAL_RUNTIME, runtime="pinned Claude Code", note="n")
    m.add("running", run="run-2", kind=demo.SIMULATED)
    m.skip("glm_coding_lead", "the pinned Claude Code is not installed")
    m.save()
    got = json.loads((tmp_path / "demo-lanes.json").read_text())
    assert got["lanes"]["chain_fallback"]["kind"] == "real-runtime"
    assert got["lanes"]["running"]["kind"] == "simulated-record"
    assert "not installed" in got["skipped"]["glm_coding_lead"]


# The startup line of the revise lane names only actions the Approve tab has: Request changes,
# never Reject (removed from the product).
def test_the_revise_line_names_only_actions_the_approve_tab_has(demo):
    line = demo.revision_help({"ready": "run-1", "small": "run-2"})
    assert "run-1" in line and "Request changes" in line and "Submit changes" in line, line
    assert "Reject" not in line and "reject" not in line, line
    assert demo.revision_help({}) == ""


# ---------------------------------------------------------- the simulated records

# Function-scoped fixture: the simulated records from tests/support/demo_records.py
# under one runs root, with a heartbeat keeping the running one alive.
# Returns: (runs root, record ids by kind); the heartbeat stops afterwards.
@pytest.fixture
def records(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    ids = {name: getattr(rec, name)(root) for name in
           ("interrupted", "restarted", "running", "historical", "historical_old", "damaged")}
    beat = heartbeat.Heartbeat(root / ids["running"], ids["running"], every=0.2).start()
    yield root, ids
    beat.stop()


# Each simulated record reads as running, stopped, resumed and completed; the historical
# (schema 6) one is unsupported, and the older and damaged ones raise UnreadableRun with
# their reason.
def test_each_simulated_record_reads_as_the_state_it_stands_for(records):
    root, ids = records
    live = reader.live_view(root / ids["running"])
    assert live["running"] is True and live["state"] == "running"
    cut = reader.live_view(root / ids["interrupted"])
    assert cut["running"] is False and cut["state"] == "stopped"
    took_over = reader.live_view(root / ids["restarted"])
    assert took_over["resumed_from"] == ids["interrupted"] and took_over["state"] == "completed"
    # From an unsupported development version (schema 6): never opened, the record kept.
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.live_view(root / ids["historical"])
    definition = json.loads((root / ids["historical"] / "workflow.json").read_text())
    assert "agents" not in definition["parameters"], "a definition with the legacy fields only"
    # The earlier one and the damaged one cannot be opened as runs, and say why.
    for name, why in (("historical_old", "unsupported development version"), ("damaged", "not JSON")):
        with pytest.raises(reader.UnreadableRun) as err:
            reader.live_view(root / ids[name])
        assert why in str(err.value), name


# Every simulated record has a Troubleshooting summary for its own run id, and the
# damaged one's cut line is counted and named in the summary, not rewritten.
def test_every_simulated_record_has_a_troubleshooting_summary_bound_to_it(records):
    root, ids = records
    for name, run_id in ids.items():
        report = ts.build_run(root / run_id, source="live", with_events=True)
        assert report["run_id"] == run_id, name
        assert report["summary"], name
    damaged = ts.build_run(root / ids["damaged"], source="live")
    lines = (root / ids["damaged"] / "audit.jsonl").read_text().splitlines()
    cut = next(i for i, x in enumerate(lines, start=1) if x.startswith("{this line was cut"))
    # The cut line is counted as damaged, by its number, and said in the summary, not hidden.
    assert damaged["records"]["audit"]["damaged_lines"] == [cut], damaged["records"]["audit"]
    assert any("audit.jsonl" in g and str(cut) in g for g in damaged["summary"]["gaps"]), "said, not hidden"
    # Nothing was rewritten to make it readable: the cut line is still in the file.
    assert "{this line was cut and is not json" in (root / ids["damaged"] / "audit.jsonl").read_text()
    old = ts.build_run(root / ids["historical_old"], source="live")
    assert old["run_id"] == ids["historical_old"]


# The historical record keeps its original date and schema version 6.
def test_the_historical_run_is_dated_as_it_was(records):
    root, ids = records
    first = json.loads((root / ids["historical"] / "audit.jsonl").read_text().splitlines()[0])
    assert first["ts"].startswith("2026-03-14") and first["schema_version"] == 6


# ------------------------------------------------- the scenarios, on the stand-ins

# Runs `python -m tests.support.demo_scenarios` with argv in a clean environment (no XDG
# or HASKAP_ variables besides the layout, toolchains, isolated root and any policy lift).
# Returns: The completed process with captured text output.
def _scenario(*argv, timeout=300) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "HASKAP_"))}
    env["HASKAP_TOOLCHAINS"] = os.environ.get("HASKAP_TOOLCHAINS", "")
    env["HASKAP_LAYOUT"] = "xdg"           # never the checkout's own haskap-data (harness.paths)
    # A module's own lift of a restriction goes with it (local-only process).
    if os.environ.get("HASKAP_POLICY_LIFT"):
        env["HASKAP_POLICY_LIFT"] = os.environ["HASKAP_POLICY_LIFT"]
    if os.environ.get("HASKAP_TEST_ISOLATED_TOOLCHAINS"):
        env["HASKAP_TEST_ISOLATED_TOOLCHAINS"] = os.environ["HASKAP_TEST_ISOLATED_TOOLCHAINS"]
    from tests.support.claude_fixture import _ROOT

    env["HASKAP_TOOLCHAINS"] = str(_ROOT)
    return subprocess.run([sys.executable, "-m", "tests.support.demo_scenarios", *map(str, argv)], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=timeout, check=False)


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    return [r for r in rows if r.get("event") == name]


# The GLM delegation lane puts a Lead Builder on the GLM Coding Plan with one helper on
# the plan and one on the Kimi Platform, both done and integrated under the lead, and
# creates no GLM API lead.
@pytest.mark.toolchain
@pytest.mark.slow
@glm_coding_fixture.needs_claude()
def test_the_glm_scenario_shows_each_helper_under_its_coding_plan_lead(tmp_path):
    done = _scenario("glm", tmp_path / "glm", "both")
    assert done.returncode == 0, done.stdout[-1500:]
    assert not (tmp_path / "glm" / "glm-api-lead").exists()
    name = "glm-coding-lead"
    run_dir = tmp_path / "glm" / name / "runs" / f"run-{name}"
    view = reader.live_view(run_dir)
    helpers = view["delegation"]
    assert {h["route"] for h in helpers} == {"kimi", "glm-coding"}
    assert {h["billing"] for h in helpers} == {"api", "subscription"}
    assert all(h["status"] == "done" and h["integrated"] for h in helpers)
    saved = json.loads((run_dir / "workflow.json").read_text())["parameters"]["agents"]
    assert saved["builder-a"]["chain"][0]["route"] == "glm-coding"
    assert {a["parent"] for k, a in saved.items() if k.startswith("builder-a.")} == {"builder-a"}


# A GLM Coding Plan call at its limit switches to the saved Kimi backup, which finishes
# and leaves the run waiting for approval.
@pytest.mark.toolchain
@pytest.mark.slow
@glm_coding_fixture.needs_claude()
def test_a_plan_at_its_limit_moves_to_the_saved_backup_and_finishes_there(tmp_path):
    done = _scenario("chain-fallback", tmp_path / "fallback")
    assert done.returncode == 0, done.stdout[-1500:]
    run_dir = tmp_path / "fallback" / "runs" / "run-demo-chain-fallback"
    [hop] = _events(run_dir, "chain_transition")
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("glm-coding", "kimi", "switched")
    assert hop["cause"]["class"] == "limit" and hop["allowance_admitted"] is True
    assert _events(run_dir, "ticket_outcome")[-1]["status"] == "awaiting_approval"
    # The plan's own call, then the backup's: the record says which connection each ran on.
    assert [e["route"] for e in _events(run_dir, "plan_call")] == ["glm-coding"]
    assert [e["route"] for e in _events(run_dir, "call_dispatched")] == ["kimi"]


# A chain that runs out pauses the run with a checkpoint on disk; the spending refusal
# is named only when the allowance blocked the paid backup, and then nothing was sent.
@pytest.mark.toolchain
@pytest.mark.slow
@glm_coding_fixture.needs_claude()
@pytest.mark.parametrize("kind,spending_failed", [("exhausted", False), ("blocked", True)])
def test_a_chain_that_runs_out_pauses_the_run_with_its_work_saved(tmp_path, kind, spending_failed):
    done = _scenario(f"chain-{kind}", tmp_path / kind)
    assert done.returncode == 0, done.stdout[-1500:]
    run_dir = tmp_path / kind / "runs" / f"run-demo-chain-{kind}"
    [out] = _events(run_dir, "chain_exhausted")
    assert out["action"] == "paused" and [e["route"] for e in out["entries"]] == ["glm-coding", "kimi"]
    refused = [e for e in out["entries"] if e.get("failed_checks") == ["spending"]]
    assert bool(refused) is spending_failed, "the allowance's refusal is named only where it happened"
    if not spending_failed:
        assert [e["outcome"] for e in out["entries"]] == ["failed", "failed"], "the backup was tried"
        assert _events(run_dir, "call_dispatched"), "and its call was made"
    else:
        assert not _events(run_dir, "call_dispatched"), "nothing was sent to the paid route"
    assert _events(run_dir, "ticket_outcome")[-1]["status"] == "paused_limit"
    [cp] = _events(run_dir, "budget_checkpoint")
    assert (run_dir / cp["path"]).is_file(), "the checkpoint the pause points to is on disk"
    assert reader.live_view(run_dir)["state"] == "stopped"


# In the vision scenario the Task Planner is sent the picture as an image, the run keeps it,
# and the builder's requests carry no image.
@pytest.mark.slow
def test_the_planner_is_sent_the_picture_and_the_builder_gets_text(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "paginate.py").write_text("def total_pages(items, per_page):\n    return len(items) // per_page\n")
    (repo / "test_paginate.py").write_text("def test_nothing():\n    pass\n")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    done = _scenario("vision", tmp_path / "scenario", "--tickets", tmp_path / "tickets", "--runs",
                     tmp_path / "runs", "--repo", repo)
    assert done.returncode == 0, done.stdout[-1500:]
    made = json.loads(done.stdout.strip().splitlines()[-1])
    task, run = tmp_path / "runs" / made["task_run"], tmp_path / "runs" / made["run"]
    assert list((run / "attachments").glob("att-*/original")), "the picture is kept with the run"
    # What each request carried, from the proxy's own record: images only to the planner.
    planner = [json.loads(x) for x in (task / "requests.jsonl").read_text().splitlines()]
    built = [json.loads(x) for x in (run / "requests.jsonl").read_text().splitlines()]
    assert planner and all(r["provider"] == "kimi" and r["images"] for r in planner)
    assert built and not any(r["images"] for r in built)
    assert reader.live_view(run)["state"] == "completed"


# The Design a CAD part lane on the walkthrough's own scripted harness (its CAD answers scripted,
# tests/support/cad_standin.py) and the real CAD tools: the conversation proposes Design a CAD part, its
# run reaches approval through Haskap's CAD check (passed, bound to the candidate) and the CAD
# Reviewer's 3D tool (its capture kept), the Model view offers the exports, and the manifest says
# what was real and what simulated.
@pytest.mark.slow
def test_the_cad_lane_runs_the_real_cad_integration_on_simulated_answers(demo, tmp_path,
                                                                         monkeypatch):
    from harness.cad import check
    from harness.github import auth
    from harness.github import client as gh_client
    from harness.ui import cad_model
    from tests.journeys.test_cad_journeys import _stop
    from tests.support import cad_world

    root = cad_world.runtime_root()
    if root is None:
        if cad_world.REQUIRED:
            pytest.fail(f"HASKAP_CAD_TESTS={cad_world.REQUIRED}: the CAD tools are not installed")
        pytest.skip("the CAD tools are not installed (./setup.sh)")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    # start_ui puts the stand-in GitHub transport in place; it is put back afterwards.
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("cad-lane", tmp_path.name)
    ui = {**standin.start_ui(tmp_path, switches, scenario="walkthrough"), "tmp": tmp_path}
    try:
        state = ui["state"]
        auth.save_token(standin.TOKEN)
        assert state.github_select(standin.FULL)["ok"]
        manifest = demo.Manifest(tmp_path / "demo-lanes.json")
        made = demo._cad_lane(state, manifest)
    finally:
        _stop(ui)
    assert manifest.skipped == {}, manifest.skipped
    lane = manifest.lanes["cad_design"]
    assert lane["kind"] == demo.REAL and "SIMULATED: every model answer" in lane["note"], lane
    assert "simulated by scripted stand-ins" in lane["runtime"], lane
    run_dir = state.runs_root / made["cad_design"]
    assert reader.live_view(run_dir)["state"] in ("completed", "awaiting_approval")
    assert [e["status"] for e in _events(run_dir, "ticket_outcome")] == ["awaiting_approval"]
    [found] = cad_model.records(run_dir)[0]
    cand = found["record"]["candidate"]
    rec = check.bound(run_dir, cand["commit"])
    assert rec is not None and rec["state"] == "passed", rec and rec["checks"]
    view = cad_model.view(run_dir, cand["id"], cand["commit"])
    assert view["state"] == "current", view
    assert {d["name"] for d in view["model"]["downloads"]} >= {"assembly.step", "assembly.json"}
    assert view["captures"], view
    assert all(c["candidate"] for c in view["captures"])


# Without the CAD tools the lane is left out with the product's own repair sentence, and nothing
# is started.
def test_the_cad_lane_is_skipped_with_the_repair_sentence_without_the_cad_tools(demo, tmp_path,
                                                                               monkeypatch):
    from harness.cad import runtime

    monkeypatch.setattr(runtime, "find", lambda: None)
    manifest = demo.Manifest(tmp_path / "demo-lanes.json")
    assert demo._cad_lane(None, manifest) == {}
    why = manifest.skipped["cad_design"]
    assert why.startswith("CAD tools: not installed. Run ./setup.sh") and "repair" in why, why
    assert manifest.lanes == {}


# The Graph view's simulated run records a candidate and no working copy: reading the candidate
# says the record names no working copy, not that the run recorded no candidate; a branch the run
# never built is still "no candidate".
def test_a_candidate_of_a_record_without_a_working_copy_says_why_it_cannot_be_read(tmp_path):
    from harness.github import publish
    from tests.support import graph_world

    root = tmp_path / "runs"
    root.mkdir()
    origin = graph_world.origin_run(root, "run-demo-graph-origin")
    busy = graph_world.busy_run(root, "run-demo-graph-busy", origin=origin.name)
    [branch] = {e["branch"] for e in _events(busy, "build")}
    with pytest.raises(publish.PublishRefused, match="names no working copy"):
        publish.any_candidate(busy, branch, None)
    with pytest.raises(publish.PublishRefused, match="recorded no candidate"):
        publish.any_candidate(busy, "harness/run-demo-graph-busy/ffffffffff", None)
