# tests/host/test_host_cli.py
# Purpose: Checks `harness host` through harness.cli.main: a run on a Git repository is
#   made in its own folder with a clone of it (the repository is never written), runs with
#   the real model proxy, budget ledger and entry broker around stand-in entries
#   (tests/host/host_world.py), runs Haskap's candidate checks of its change with the
#   settings given, waits for the person, reports its status, is listed, and is resumed
#   with the decision to completion, the approved change a branch of the repository; a run
#   on a plan that cannot run now is refused before anything starts; a resume can raise the
#   allowance; check, convert, export and import print workflows.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

from harness.cli import main
from harness.host import workflow as hw
from harness.record import events
from harness.record.audit import AuditLog
from tests.host.host_world import (
    APP,
    FIXED,
    MODEL,
    REVIEWER,
    TEST,
    TEST_COMMAND,
    TEST_ID,
    World,
    act,
    git_repo,
)

WORKFLOW = {"format": hw.FORMAT, "name": "Change and approve", "start": "code",
            "nodes": [{"id": "code", "type": "agent", "agent": "claude-code",
                       "task": "Greet twice."},
                      {"id": "check", "type": "check", "of": ["code"], "kinds": ["files"]},
                      {"id": "approve", "type": "person", "question": "Ship it?",
                       "of": ["code"]},
                      {"id": "no", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "code", "to": "check", "when": ["completed"]},
                      {"from": "code", "to": "no"},
                      {"from": "check", "to": "approve", "when": ["passed"]},
                      {"from": "check", "to": "no"},
                      {"from": "approve", "to": "end", "when": ["accept"]},
                      {"from": "approve", "to": "no"}]}


CHECKS = ["--test-command", TEST_COMMAND, "--fail-to-pass", TEST_ID, "--protected",
          "tests/**", "--reviewer", REVIEWER]


# When the clocks go back, 01:10 after the change is later than 01:50 before it.
def test_host_list_orders_runs_by_instant_across_a_clock_change(tmp_path, capsys):
    starts = {"early": "2026-11-01T01:50:00-07:00", "late": "2026-11-01T01:10:00-08:00",
              "tie": "2026-11-01T09:10:00Z", "missing": "", "bad": "unknown"}
    for rid, started in starts.items():
        host = tmp_path / rid / "host"
        host.mkdir(parents=True)
        (host / "run.json").write_text(json.dumps({"started": started}))
    assert main(["host", "list", "--runs-root", str(tmp_path)]) == 0
    rows = json.loads(capsys.readouterr().out)["runs"]
    assert [r["run_id"] for r in rows] == ["tie", "late", "early", "missing", "bad"]
    assert all(r["started"] == starts[r["run_id"]] for r in rows)


def test_a_host_run_waits_for_the_person_and_resumes_to_the_end(tmp_path, monkeypatch, capsys):
    w = World(tmp_path / "world", monkeypatch)
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED})}
    repo = git_repo(tmp_path / "repo", {"app.py": APP, "tests/test_app.py": TEST})
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    root = tmp_path / "host-runs"
    rc = main(["host", "run", str(wf), "--repo", str(repo), "--model", MODEL,
               "--runs-root", str(root), "--run-id", "host-cli", "--max-usd", "2", *CHECKS,
               "--protected", "tets/**"])
    told = capsys.readouterr()
    status = json.loads(told.out)
    assert rc == 0 and status["status"] == "waiting" and status["node"] == "approve", status
    # A protected path that matches no file is named before the first step.
    assert "note: nothing in the project matches the protected 'tets/**':" in told.err
    # The entry ran in the run's clone; the repository is unchanged.
    assert w.calls[0]["workspace"] == root / "host-cli" / "host" / "workspace"
    assert (repo / "app.py").read_text(encoding="utf-8") == APP
    settings = json.loads((root / "host-cli" / "host" / "run.json").read_text(encoding="utf-8"))
    assert settings["base"] and settings["reviewers"] == [REVIEWER]
    assert main(["host", "list", "--runs-root", str(root)]) == 0
    listed = json.loads(capsys.readouterr().out)["runs"]
    assert [(r["run_id"], r["state"]) for r in listed] == [("host-cli", "waiting")]
    # Its call went through the run's real proxy and ledger (admitted and settled).
    assert w.calls[0]["call_id"].startswith("entry-claude-code-")
    assert main(["host", "status", "host-cli", "--runs-root", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "waiting"
    assert main(["host", "resume", "host-cli", "--runs-root", str(root)]) == 2
    capsys.readouterr()
    rc = main(["host", "resume", "host-cli", "--runs-root", str(root),
               "--decision", "approve", "--note", "fine", "--max-usd", "3"])
    status = json.loads(capsys.readouterr().out)
    assert rc == 0 and status["outcome"] == "completed" and status["change_count"] == 1
    # Approved: the checked change is a branch of the repository; its files are untouched.
    assert status["applied"]["branch"] == "haskap/host-cli"
    assert subprocess.run(["git", "-C", str(repo), "show", "haskap/host-cli:app.py"],
                          capture_output=True, text=True, check=True).stdout == FIXED
    assert (repo / "app.py").read_text(encoding="utf-8") == APP
    evs = events.parse_all(AuditLog(root, "host-cli").entries())
    assert isinstance(evs[0], events.RunStart) and isinstance(evs[-1], events.HostEnded)
    assert json.loads((root / "host-cli" / "host" / "ledger.json").read_text(encoding="utf-8"))[
        "usd_ceiling"] == 3.0
    assert [a["usd"] for a in json.loads((root / "host-cli" / "host" / "run.json")
                                         .read_text(encoding="utf-8"))["allowance"]] == [2.0, 3.0]
    assert w.ran("claude-code") == 1


# What a run's entries keep between runs is the person's project's, named at its start by their own
# folder: a step that makes the copy's git another project's changes nothing of it, nor does a resume.
def test_a_runs_project_is_the_persons_own_folder(tmp_path, monkeypatch, capsys):
    from harness.entries import project_names

    w = World(tmp_path / "world", monkeypatch)
    repo = git_repo(tmp_path / "repo", {"app.py": APP, "tests/test_app.py": TEST})
    theirs = git_repo(tmp_path / "theirs", {"b.py": "b = 1\n"})
    w.script = {"claude-code": lambda n: act(workspace={
        "app.py": FIXED, ".git/commondir": f"{theirs}/.git\n"} if n else {"app.py": APP})}
    wf, root = tmp_path / "wf.json", tmp_path / "host-runs"
    wf.write_text(json.dumps({**WORKFLOW, "nodes": [
        WORKFLOW["nodes"][0], {**WORKFLOW["nodes"][0], "id": "again"}, WORKFLOW["nodes"][2]],
        "edges": [{"from": "code", "to": "approve"}, {"from": "approve", "to": "again"},
                  {"from": "again", "to": "end"}]}), encoding="utf-8")
    assert main(["host", "run", str(wf), "--repo", str(repo), "--model", MODEL,
                 "--runs-root", str(root), "--run-id", "host-cli", "--max-usd", "2"]) == 0
    saved = root / "host-cli" / "host" / "run.json"
    settings = json.loads(saved.read_text(encoding="utf-8"))
    assert settings["project"] == project_names.of(repo) == w.calls[0]["kw"]["project"]
    # (A run an earlier version started says no project: it is the folder it names.)
    saved.write_text(json.dumps({k: v for k, v in settings.items() if k != "project"}))
    main(["host", "resume", "host-cli", "--runs-root", str(root), "--decision", "approve"])
    capsys.readouterr()
    assert [c["kw"]["project"] for c in w.calls] == [project_names.of(repo)] * 2


# A scheduled run (harness.ui.workflow_schedules) may find nothing to change: --may-change-nothing is
# kept with the run, whose results the person can then approve; another run needs a checked change.
def test_a_run_that_may_change_nothing_ends_without_a_change(tmp_path, monkeypatch, capsys):
    w = World(tmp_path / "world", monkeypatch)
    w.script = {"claude-code": lambda n: act(workspace={})}
    repo = git_repo(tmp_path / "repo", {"app.py": APP, "tests/test_app.py": TEST})
    wf = tmp_path / "wf.json"
    # (A schedule's workflow, as made: its checks do not ask for a changed file.)
    wf.write_text(json.dumps({**WORKFLOW, "nodes": [
        {**n, "kinds": []} if n["type"] == "check" else n for n in WORKFLOW["nodes"]]}), encoding="utf-8")
    root, got = tmp_path / "host-runs", {}
    for rid, flag in (("may", ["--may-change-nothing"]), ("must", [])):
        main(["host", "run", str(wf), "--repo", str(repo), "--model", MODEL,
              "--runs-root", str(root), "--run-id", rid, "--max-usd", "2", *CHECKS, *flag])
        got[rid] = json.loads(capsys.readouterr().out)
        kept = json.loads((root / rid / "host" / "run.json").read_text(encoding="utf-8"))
        assert kept["may_change_nothing"] is bool(flag) and got[rid]["status"] == "waiting", got[rid]
        main(["host", "resume", rid, "--runs-root", str(root), "--decision", "approve"])
        got[rid] = json.loads(capsys.readouterr().out)
    assert {k: v["outcome"] for k, v in got.items()} == {"may": "completed", "must": "external_blocker"}


# The test command as a plan's Start gives it (bound to its flag, harness.ui.host_runs.launch)
# is the run's: Haskap's checks run it on the change, and its efficacy check runs as designed.
def test_the_test_command_a_start_gives_is_the_one_the_checks_run(tmp_path, monkeypatch, capsys):
    import pytest

    from tests.host.test_host_jail import _bwrap_works

    if not _bwrap_works():
        pytest.skip("the sandbox the tests run in cannot start here")
    w = World(tmp_path / "world", monkeypatch)
    # The change adds the test that exercises it (failing on the base, passing on the change).
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED,
                                                        "tests/test_app.py": TEST})}
    repo = git_repo(tmp_path / "repo", {"app.py": APP, "tests/test_base.py":
                                        "def test_base():\n    assert True\n"})
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    root = tmp_path / "host-runs"
    rc = main(["host", "run", str(wf), "--model", MODEL, "--max-usd", "2", "--goal=fix greet",
               "--run-id", "host-tests", "--repo", str(repo), f"--test-command={TEST_COMMAND}",
               "--reviewer", REVIEWER, "--runs-root", str(root)])
    out = capsys.readouterr()
    assert rc == 0, (out.out[-2000:], out.err[-2000:])
    settings = json.loads((root / "host-tests" / "host" / "run.json").read_text(encoding="utf-8"))
    assert settings["test_command"] == TEST_COMMAND
    [checked] = (root / "host-tests" / "host" / "candidates").glob("*/checks.json")
    rec = json.loads(checked.read_text(encoding="utf-8"))
    assert rec["tests"]["command"] == TEST_COMMAND and rec["tests"]["passed"], rec["tests"]
    assert rec["efficacy"]["outcome"] == "verified", rec["efficacy"]
    assert "no test command" not in json.dumps(rec)


def test_a_run_on_a_plan_that_cannot_run_now_is_refused_before_it_starts(
        tmp_path, monkeypatch, capsys):
    from harness.providers import chain
    from harness.subscription import broker as plan_broker

    monkeypatch.setattr(plan_broker, "_route_refusal", lambda r: "")
    monkeypatch.setattr(chain, "snapshot", lambda ids=None: {
        r: {"state": "not_connected", "reason": f"{r} is not connected"} for r in ids or ()})
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    root = tmp_path / "host-runs"
    rc = main(["host", "run", str(wf), "--model", "claude-code/claude-haiku-5-5",
               "--runs-root", str(root), "--reviewer", "chatgpt/gpt-6-luna"])
    err = capsys.readouterr().err
    assert rc == 2 and "chatgpt is not connected" in err and "claude-code is not" in err
    assert not root.exists() or not any(root.iterdir())


# Which project is whose cannot be read: no run starts, and the person is told which file it is.
def test_a_run_does_not_start_when_it_cannot_tell_the_project(tmp_path, monkeypatch, capsys):
    from harness.entries import project_names

    monkeypatch.setattr(project_names, "_homes", lambda: tmp_path / "homes")
    (tmp_path / "homes").mkdir()
    (tmp_path / "homes" / project_names.PLACES).write_text('{"names": ')
    wf, root = tmp_path / "wf.json", tmp_path / "host-runs"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    rc = main(["host", "run", str(wf), "--model", "openrouter/some/model", "--repo", str(tmp_path), "--runs-root", str(root)])
    err = capsys.readouterr().err
    assert rc == 2 and err.startswith("not running: ") and project_names.PLACES in err, err
    assert not root.exists() or not any(root.iterdir())


def test_check_export_and_import_print_workflows(tmp_path, capsys):
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    assert main(["host", "check", str(wf)]) == 0
    assert json.loads(capsys.readouterr().out)["start"] == "code"
    spec = tmp_path / "wf.yaml"
    assert main(["host", "export", str(wf), "-o", str(spec)]) == 0
    assert "component_type: Flow" in spec.read_text(encoding="utf-8")
    assert main(["host", "import", str(spec)]) == 0
    assert hw.parse(json.loads(capsys.readouterr().out)).dump() == hw.parse(WORKFLOW).dump()
    # A spec runs as given too: `check` reads it as a host workflow.
    assert main(["host", "check", str(spec)]) == 0
    capsys.readouterr()
    # A file that is not a host workflow is refused with what to do.
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps({"name": "c", "stages": [
        {"type": "agent", "id": "build", "agent": "builder", "assignment": "Do it."}]}), encoding="utf-8")
    assert main(["host", "check", str(custom)]) == 2
    assert "make one with New workflow" in capsys.readouterr().err
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**WORKFLOW, "start": "nowhere"}), encoding="utf-8")
    assert main(["host", "check", str(bad)]) == 2


# A folder that is not a Git repository is copied without the files that look like secrets
# (the gate's secret_paths), and says which; a Git repository is cloned, its committed files
# only.
def test_a_folders_copy_leaves_out_files_that_look_like_secrets(tmp_path):
    from harness.host.cli import working_copy

    src = tmp_path / "project"
    (src / "src").mkdir(parents=True)
    (src / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (src / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    (src / "deploy" / "certs").mkdir(parents=True)
    (src / "deploy" / "certs" / "server.key").write_text("KEY\n", encoding="utf-8")
    (src / ".ssh").mkdir()
    (src / ".ssh" / "config").write_text("Host x\n", encoding="utf-8")
    (src / "README.md").write_text("readme\n", encoding="utf-8")
    left = working_copy(src, tmp_path / "copy")
    copied = sorted(p.relative_to(tmp_path / "copy").as_posix()
                    for p in (tmp_path / "copy").rglob("*") if p.is_file())
    assert copied == ["README.md", "src/app.py"]
    assert left == [".env", ".ssh/config", "deploy/certs/server.key"]


# A folder that holds Haskap's own data folder (with the GitHub token) is copied without it.
def test_a_folders_copy_leaves_out_haskaps_own_folders(tmp_path, monkeypatch):
    from harness import paths
    from harness.host.cli import working_copy

    src = tmp_path / "project"
    (src / "src").mkdir(parents=True)
    (src / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    data = src / "haskap-home"
    (data / "config").mkdir(parents=True)
    (data / "config" / "github-token").write_text("ghp_x\n", encoding="utf-8")
    monkeypatch.setattr(paths, "data_dir", lambda: data)
    left = working_copy(src, tmp_path / "copy")
    copied = sorted(p.relative_to(tmp_path / "copy").as_posix()
                    for p in (tmp_path / "copy").rglob("*") if p.is_file())
    assert copied == ["src/app.py"]
    assert left == ["haskap-home"]
