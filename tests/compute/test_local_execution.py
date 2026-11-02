# tests/compute/test_local_execution.py
# Purpose: Verifies actual local result binding, isolated environments and OS limit enforcement.
# Used by: pytest targeted compute tests.

from __future__ import annotations

import json
import sys

from harness.compute import execute, raise_for_run, request_journal, save_for_run


def test_local_measurement_outputs_and_metrics_are_bound_to_the_run(tmp_path, monkeypatch):
    source = tmp_path / "data.txt"
    source.write_text("41")
    monkeypatch.setenv("SECRET_COMPUTE_TOKEN", "must-not-reach-the-command")
    code = """
import json, os
from pathlib import Path
value = int(Path('data.txt').read_text()) + 1
Path(os.environ['HASKAP_OUT'], 'metrics.json').write_text(json.dumps({'value': value}))
Path(os.environ['HASKAP_OUT'], 'answer.json').write_text(json.dumps({'run_id': os.environ['HASKAP_RUN_ID'], 'value': value}))
print('secret=' + os.environ.get('SECRET_COMPUTE_TOKEN', 'missing'))
"""
    run_dir = tmp_path / "run-local"
    result = execute(run_dir, {"command": [sys.executable, "-c", code], "inputs": [source],
                               "outputs": ["metrics.json", "answer.json"]}, run_id="run-local")
    assert result["exit_code"] == 0 and result["metrics"] == {"value": 42.0}
    assert result["stdout"].strip() == "secret=missing"
    answer = json.loads((run_dir / result["raw_ref"] / "outputs" / "answer.json").read_text())
    assert answer == {"run_id": "run-local", "value": 42}
    saved = json.loads((run_dir / result["result_ref"]).read_text())
    assert saved["run_id"] == "run-local" and saved["execution_id"] == result["execution_id"]
    events = request_journal(run_dir)
    assert [event["event"] for event in events] == ["execution_started", "execution_finished"]
    assert all(event["run_id"] == "run-local" for event in events)
    assert "must-not-reach-the-command" not in json.dumps(result) + json.dumps(events)


def test_memory_and_cpu_limits_are_applied_to_the_real_process(tmp_path):
    code = """
import json, os, resource
from pathlib import Path
memory = resource.getrlimit(resource.RLIMIT_AS)
cpu = resource.getrlimit(resource.RLIMIT_CPU)
limits = {'memory_soft': memory[0], 'memory_hard': memory[1], 'cpu_soft': cpu[0], 'cpu_hard': cpu[1]}
Path(os.environ['HASKAP_OUT'], 'metrics.json').write_text(json.dumps(limits))
try:
    bytearray(256 * 1024 * 1024)
except MemoryError:
    print('memory-limited')
"""
    result = execute(tmp_path, {"command": [sys.executable, "-c", code]}, run_id="run-limits",
                     limits={"mem_mb": 64, "cpu_s": 7, "timeout_s": 9})
    assert result["stdout"].strip() == "memory-limited"
    assert result["metrics"]["memory_soft"] == 64 * 1024 * 1024
    assert result["metrics"]["memory_hard"] == 64 * 1024 * 1024
    assert result["metrics"]["cpu_soft"] == 7 and result["metrics"]["cpu_hard"] == 7


def test_cpu_limit_stops_a_busy_process(tmp_path):
    result = execute(tmp_path, {"command": [sys.executable, "-c", "while True: pass"]},
                     run_id="run-cpu", limits={"cpu_s": 1, "timeout_s": 5})
    assert result["cpu_limit_exceeded"] is True and result["exit_code"] != 0
    assert result["timed_out"] is False


def test_wall_limit_stops_the_measurement_and_records_a_result(tmp_path):
    result = execute(tmp_path, {"command": [sys.executable, "-c", "import time; time.sleep(5)"]},
                     run_id="run-wall", limits={"timeout_s": 1})
    assert result["exit_code"] == 124 and result["timed_out"] is True
    assert "timed out after 1s" in result["stderr"]
    assert json.loads((tmp_path / result["result_ref"]).read_text())["run_id"] == "run-wall"


def test_saved_per_run_limits_drive_execution_and_can_be_raised(tmp_path):
    saved = save_for_run(tmp_path, {"mem_mb": 1024, "cpu_s": 900, "timeout_s": 800})
    assert saved.record() == {"mem_mb": 1024, "cpu_s": 900, "timeout_s": 800}
    first = execute(tmp_path, {"command": ["/bin/true"]}, run_id="run-editable")
    assert first["limits"] == saved.record()
    raised = raise_for_run(tmp_path, {"mem_mb": 4096, "timeout_s": 2400})
    assert raised.record() == {"mem_mb": 4096, "cpu_s": 900, "timeout_s": 2400}
    second = execute(tmp_path, {"command": ["/bin/true"]}, run_id="run-editable")
    assert second["limits"] == raised.record()
