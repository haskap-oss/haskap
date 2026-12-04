# tests/compute/test_ssh_remote.py
# Purpose: A declared measurement on a machine reached by SSH alone, without Incus
#   (harness.compute.ssh_remote), offline with fakes: it runs as a launch in the step user's
#   bubblewrap jail (no network of its own, only its own workspace, outputs and logs writable),
#   held to the measurement's memory by the machine's memory scope and to its CPU and wall
#   seconds by the same ulimit and timeout as in an Incus instance, its outputs and logs
#   brought back, the scope's reading in the result; a machine that cannot hold the limits (no
#   sandbox, no scope, too little memory) is refused with why and nothing runs outside a
#   sandbox; harness.compute.execution sends such a machine's measurement there. One check runs
#   a real jail on this computer through the stand-in machine (skipped where bubblewrap cannot
#   start a sandbox).
# Used by: pytest targeted compute tests.

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

import pytest

from harness.compute import Limits, Measurement, execute, remote, ssh_remote
from harness.entries import remote as entries_remote
from harness.machines import incus, placement, registry, ssh_machine

LIMITS = Limits.from_envelope({"mem_mb": 512, "cpu_s": 30, "timeout_s": 60})


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    import harness.paths

    conf = tmp_path / "settings"
    conf.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    return conf


def _record(**kw) -> dict:
    return {"id": "m-55aa55aa55", "kind": "ssh", "label": "Bare box", "owner": "ray",
            "ssh": {"user": "haskap-steps", "host": "box.example.org", "port": 22},
            "state": "ready", "facts": {"cpus": 8, "memory_mb": 32000,
                                        "gpu": {"present": False, "name": "none"}}, **kw}


def _measurement(tmp_path: Path) -> Measurement:
    data = tmp_path / "data.txt"
    data.write_text("41")
    return Measurement.from_record({"command": ["python3", "measure.py", "--x"],
                                    "inputs": [data], "outputs": ["metrics.json", "gone.txt"]})


# Stands in for harness.entries.remote.run: the jail's command as the machine would run it is
# the launch's; ``behave`` writes what the measurement did into the launch's places.
def _stand_in(monkeypatch, behave, *, event=None, refuse=""):
    seen = {}

    def fake_run(m, launch, send, ops, on_start=None):
        seen.update(machine=m, launch=launch, ops=ops)
        if refuse:
            raise entries_remote.RemoteRefused(refuse)
        code = behave(launch)
        send({"event": "started", "memory": {"limit_mb": launch.memory_mb, "unit": "u"}})
        send({"event": "exited", "returncode": code, "output": "bwrap said nothing",
              **(event or {})})

    monkeypatch.setattr(entries_remote, "run", fake_run)
    return seen


def _places(launch):
    out = Path(launch.env["HASKAP_OUT"])
    return Path(launch.env["HASKAP_WORKSPACE"]), out, out.parent / "logs"


def test_a_measurement_runs_in_a_jail_with_no_network_and_its_own_places(tmp_path, monkeypatch):
    def behave(launch):
        workspace, out, logs = _places(launch)
        (out / "metrics.json").write_text(json.dumps({"value": int((workspace / "data.txt")
                                                                   .read_text()) + 1}))
        (logs / "stdout").write_text("remote ok")
        (logs / "stderr").write_text("warning")
        return 0

    seen = _stand_in(monkeypatch, behave, event={"memory": {"limit_mb": 512, "peak_mb": 77,
                                                            "oom": False, "unit": "u"}})
    out_dir = tmp_path / "out"
    result = ssh_remote.run_on(entries_remote.Machine(object()), _measurement(tmp_path), LIMITS,
                               output_dir=out_dir, run_id="r1", execution_id="e1")
    assert result["exit_code"] == 0 and result["stdout"] == "remote ok"
    assert result["stderr"] == "warning" and result["outputs"] == ["metrics.json"]
    assert json.loads((out_dir / "metrics.json").read_text()) == {"value": 42}
    assert result["memory"] == {"limit_mb": 512, "peak_mb": 77, "oom": False}
    launch = seen["launch"]
    # Held by the machine's memory scope (memory_mb), with no network of its own, and only
    # these places writable: the workspace, the outputs, the logs.
    assert launch.memory_mb == 512
    mounts = launch.spec.mounts
    assert ("--unshare-net",) in mounts
    assert {g[1] for g in mounts if g[0] == "--bind"} == {str(p) for p in _places(launch)}
    assert not [g for g in mounts if g[0] in ("--share-net", "--dev-bind", "--cap-add")]
    assert launch.spec.forward is None and launch.writable and launch.proxy is None
    # The same environment as in an instance, nothing of this PC's.
    assert launch.env["PATH"] == "/usr/local/bin:/usr/bin:/bin"
    assert launch.env["HASKAP_RUN_ID"] == "r1" and launch.env["HASKAP_EXECUTION_ID"] == "e1"
    assert set(launch.env) == {"PATH", "LANG", "HOME", "TMPDIR", "HASKAP_OUT", "HASKAP_RUN_ID",
                               "HASKAP_EXECUTION_ID", "HASKAP_WORKSPACE"}
    # The same limits as in an instance: ulimit -v, ulimit -t and timeout -k 5.
    assert launch.argv[:2] == ["/bin/sh", "-c"] and launch.argv[3] == "haskap-measure"
    script = launch.argv[2]
    assert "ulimit -v 524288" in script and "ulimit -t 30" in script
    assert "timeout -k 5 60" in script and launch.argv[4:] == ["python3", "measure.py", "--x"]
    assert shlex.quote(str(_places(launch)[2] / "stdout")) in script
    # The run is stopped from here if the machine does not end it in time.
    assert hasattr(seen["ops"], "__next__")


@pytest.mark.parametrize("code, field", [(124, "timed_out"), (152, "cpu_limit_exceeded")])
def test_a_wall_or_cpu_limit_is_reported_as_in_an_instance(tmp_path, monkeypatch, code, field):
    _stand_in(monkeypatch, lambda launch: code)
    result = ssh_remote.run_on(entries_remote.Machine(object()), _measurement(tmp_path), LIMITS,
                               output_dir=tmp_path / "o", run_id="r", execution_id="e")
    assert result["exit_code"] == code and result[field] is True
    # No log was written (it never reached its command): what the jail said is its stderr.
    assert result["stderr"] == "bwrap said nothing" and result["stdout"] == ""
    assert result["outputs"] == []


def test_a_machine_that_cannot_hold_the_limits_refuses_with_why_and_nothing_runs(
        tmp_path, monkeypatch):
    _stand_in(monkeypatch, lambda launch: 0,
              refuse="the measurement: a memory limit cannot be set on the machine")
    with pytest.raises(remote.RemoteExecutionError, match="memory limit cannot be set"):
        ssh_remote.run_on(entries_remote.Machine(object()), _measurement(tmp_path), LIMITS,
                          output_dir=tmp_path / "o", run_id="r", execution_id="e")
    # The real machine's check (remote.Machine.problem) refuses a launch it has no scope for.
    machine = entries_remote.Machine(object())
    from harness.entries import install

    machine.facts = {"bwrap": "/usr/bin/bwrap", "bwrap_works": True, "scope": False,
                     "scope_problem": "no user bus", "system_python": True, "tar_filter": True,
                     "platform": install.platform_key()}
    launch = ssh_remote._launch(_measurement(tmp_path), LIMITS, tmp_path / "root", "r", "e")
    assert "memory and process limit" in machine.problem(launch)
    assert "no user bus" in machine.problem(launch)
    machine.facts["bwrap_works"] = False
    assert "bubblewrap" in machine.problem(launch)


def test_too_little_memory_there_is_refused_before_anything_is_sent(tmp_path, monkeypatch):
    ran = []
    _stand_in(monkeypatch, lambda launch: ran.append(1) or 0)
    with pytest.raises(remote.RemoteExecutionError, match="memory"):
        ssh_remote.run_on(entries_remote.Machine(object()), _measurement(tmp_path),
                          Limits.from_envelope({"mem_mb": 64000, "cpu_s": 30, "timeout_s": 60}),
                          output_dir=tmp_path / "o", run_id="r", execution_id="e",
                          refit=lambda launch: placement.misfit(
                              placement.Target(remote="", project=None, machine=_record()),
                              launch))
    assert ran == []


def test_an_input_holding_a_link_is_refused_before_anything_runs(tmp_path, monkeypatch):
    folder = tmp_path / "inputs"
    folder.mkdir()
    (folder / "real.txt").write_text("x")
    (folder / "link.txt").symlink_to(folder / "real.txt")
    ran = []
    _stand_in(monkeypatch, lambda launch: ran.append(1) or 0)
    m = Measurement.from_record({"command": ["true"], "inputs": [folder], "outputs": []})
    with pytest.raises(remote.RemoteExecutionError, match="plain file"):
        ssh_remote.run_on(entries_remote.Machine(object()), m, LIMITS,
                          output_dir=tmp_path / "o", run_id="r", execution_id="e")
    assert ran == []


def test_a_measurement_on_a_machine_without_incus_goes_to_its_sandbox_not_an_instance(
        tmp_path, monkeypatch):
    registry.add(_record())
    got = {}

    def fake_run(name, measurement, limits, *, output_dir, run_id, execution_id, **kw):
        got.update(name=name)
        return {"exit_code": 0, "stdout": "ok", "stderr": "", "seconds": 0.5, "timed_out": False,
                "cpu_limit_exceeded": False, "outputs": [],
                "memory": {"limit_mb": 512, "peak_mb": 9, "oom": False}}

    monkeypatch.setattr(ssh_remote, "run", fake_run)
    monkeypatch.setattr(remote, "on_machine", lambda *a, **k: pytest.fail("no Incus instance"))
    result = execute(tmp_path / "run", {"command": ["true"], "outputs": []}, run_id="run-1",
                     resource="m-55aa55aa55", limits=LIMITS)
    assert got["name"] == "m-55aa55aa55" and result["stdout"] == "ok"
    assert result["memory"] == {"limit_mb": 512, "peak_mb": 9, "oom": False}
    saved = json.loads((tmp_path / "run" / result["result_ref"]).read_text())
    assert saved["memory"]["peak_mb"] == 9
    assert ssh_remote.is_ssh_only("m-55aa55aa55") and not ssh_remote.is_ssh_only("nope")


def test_the_machine_for_a_measurement_is_its_ssh_user_and_a_vm_is_started_first(
        tmp_path, monkeypatch):
    registry.add(_record())
    got = {}

    def fake_run_on(machine, measurement, limits, **kw):
        got.update(transport=machine.t, refit=kw["refit"])
        return {}

    monkeypatch.setattr(ssh_remote, "run_on", fake_run_on)
    ssh_remote.run("m-55aa55aa55", _measurement(tmp_path), LIMITS, output_dir=tmp_path,
                   run_id="r", execution_id="e")
    assert isinstance(got["transport"], ssh_machine.SSHTransport)
    assert got["transport"].m["ssh"]["user"] == "haskap-steps"
    # An Incus machine is not this path's.
    registry.add({"id": "m-1", "remote": "m-1", "label": "Inc", "project": "haskap",
                  "port": 40001, "ssh": {"user": "u", "host": "h2.example.org", "port": 22},
                  "state": "ready", "facts": {}})
    with pytest.raises(remote.RemoteExecutionError, match="Incus instance"):
        ssh_remote.run("m-1", _measurement(tmp_path), LIMITS, output_dir=tmp_path,
                       run_id="r", execution_id="e")


def test_the_old_refusal_points_to_the_sandbox_path():
    registry.add(_record())
    with pytest.raises(remote.RemoteExecutionError, match="bubblewrap sandbox"), \
            remote.on_machine("m-55aa55aa55", LIMITS):
        pass


def _bwrap_works() -> bool:
    from tests.entries.test_run_entry import _bwrap_works as works

    return works()


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_a_real_jail_runs_it_with_no_network_and_its_outputs_come_back(tmp_path):
    # This computer is the "machine" (LocalTransport); its memory scope is held by nothing here
    # (no systemd user manager in a test container), as an instance's limits are held by the
    # instance.
    class Held(entries_remote.Machine):
        limits_held_by_instance = True

    script = tmp_path / "measure.py"
    script.write_text(
        "import json, os, socket, sys\n"
        "try:\n"
        "    socket.create_connection(('192.0.2.1', 80), timeout=2)\n"
        "    net = 'reachable'\n"
        "except OSError:\n"
        "    net = 'none'\n"
        "ws = os.environ['HASKAP_WORKSPACE']\n"
        "v = int(open(os.path.join(ws, 'data.txt')).read()) + 1\n"
        "json.dump({'value': v, 'net': net, 'home': os.environ['HOME']},\n"
        "          open(os.path.join(os.environ['HASKAP_OUT'], 'metrics.json'), 'w'))\n"
        "print('hello'); print('oops', file=sys.stderr)\n")
    data = tmp_path / "data.txt"
    data.write_text("41")
    # (The script is an input, so it is shipped into the workspace: run it from there.)
    m = Measurement.from_record({"command": ["/usr/bin/python3", "-I", "measure.py"],
                                 "inputs": [data, script], "outputs": ["metrics.json"]})
    result = ssh_remote.run_on(Held(entries_remote.LocalTransport()), m, LIMITS,
                               output_dir=tmp_path / "back", run_id="r", execution_id="e")
    assert result["exit_code"] == 0, result
    assert result["stdout"].strip() == "hello" and result["stderr"].strip() == "oops"
    got = json.loads((tmp_path / "back" / "metrics.json").read_text())
    assert got["value"] == 42 and got["net"] == "none" and got["home"] == "/tmp/home"
