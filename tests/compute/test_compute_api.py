# tests/compute/test_compute_api.py
# Purpose: Checks Settings and typed compute approvals with a real local measurement bound to its run.
# Used by: pytest focused compute runs; no SSH host or provider is contacted.

from __future__ import annotations

import sys

from harness.compute import settings
from harness.record import interruptions
from tests.planning.test_team_tree_ui import world  # noqa: F401


def _request(run_dir, command):
    return interruptions.request(
        run_dir,
        agent="research",
        conversation_id="step:measure",
        question="Run this measurement with 4096 MB?",
        kind="approval",
        approval_kind="compute",
        details={"memory_mb": 4096, "minutes": 1, "reason": "The measured arrays need more room.",
                 "command": command, "outputs": ["metrics.json"]},
        request_id="request-local-compute",
    )


def test_settings_and_raise_local_limits_execute_and_bind_result(world, monkeypatch):  # noqa: F811
    state = world["state"]
    local = next(row for row in state.compute_answer()["resources"] if row["id"] == "local")
    assert local["default"] is True and local["limits"] == {"mem_mb": 2048, "cpu_s": 1800, "timeout_s": 1800}
    assert state.compute_action("local", "save", {"mem_mb": 2048, "cpu_s": 1800, "timeout_s": 1800})["ok"] is True

    code = "import json,os; json.dump({'accuracy': 0.75}, open(os.path.join(os.environ['HASKAP_OUT'], 'metrics.json'), 'w'))"
    run_dir = state.runs_root / "run-compute-local"
    run_dir.mkdir(parents=True)
    (run_dir / "audit.jsonl").write_text("")
    made = _request(run_dir, [sys.executable, "-c", code])
    options = state.interruptions_answer(run_dir.name)["requests"][0]["compute_options"]
    assert any(row["action"] == "raise-local-limits" and row["fits"] for row in options)
    monkeypatch.setattr(state, "resume_run", lambda *args, **kwargs: {"started": False})
    result = state.interruption_action(run_dir.name, {
        "action": "raise-local-limits", "request_id": made["request_id"], "key": "person-compute-local",
        "limits": {"mem_mb": 4096, "cpu_s": 1800, "timeout_s": 1800},
    })
    assert result["ok"] is True, result
    execution = result["compute_result"]
    assert execution["run_id"] == run_dir.name and execution["metrics"] == {"accuracy": 0.75}
    assert execution["resource_kind"] == "local" and execution["exit_code"] == 0
    assert settings.for_run(run_dir).mem_mb == 4096
    assert (run_dir / "compute" / "resource-requests.jsonl").is_file()
    assert interruptions.pending(run_dir) == []


def test_declining_compute_records_no_execution(world, monkeypatch):  # noqa: F811
    run_dir = world["state"].runs_root / "run-compute-declined"
    run_dir.mkdir(parents=True)
    (run_dir / "audit.jsonl").write_text("")
    made = _request(run_dir, [sys.executable, "-c", "raise SystemExit(1)"])
    monkeypatch.setattr(world["state"], "resume_run", lambda *args, **kwargs: {"started": False})
    result = world["state"].interruption_action(
        run_dir.name, {"action": "decline", "request_id": made["request_id"], "key": "person-compute-decline"})
    assert result["ok"] is True and "compute_result" not in result
    assert not list((run_dir / "compute" / "executions").glob("execution-*"))
    assert interruptions.pending(run_dir) == []


def test_saved_machine_probe_exposes_hardware_for_generic_fitting():
    from harness.runtime import exec_hosts

    result = exec_hosts._readiness("os=Linux\ncpus=16\nmemory_mb=32768\ngpu=NVIDIA A100\n", [])
    assert result["cpus"] == 16 and result["memory_mb"] == 32768 and result["gpu"] == "NVIDIA A100"
    from harness.compute import resources

    public = resources.saved_resource({
        "id": "host-vm1", "label": "VM1", "host": "vm1.example", "port": 22, "user": "tester",
        "key_path": "", "last": result,
    })
    assert public["name"] == "VM1" and public["gpu_present"] is True
    assert public["memory_mb"] == 32768 and "key_path" not in public
