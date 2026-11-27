# tests/compute/test_remote_execution.py
# Purpose: Verifies a measurement staged on a machine (an Incus instance there) with a fake
#   instance shell, the instance made with its limits and deleted after, and no credential
#   leakage.
# Used by: pytest targeted compute tests.

from __future__ import annotations

import io
import json
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

from harness.compute import Limits, execute, remote, request_journal
from harness.machines import incus, placement, registry


class FakeSSH:
    def __init__(self, root: Path):
        self.root = root
        self.commands = []
        self.input_names = []
        self.cleaned = False

    def _path(self, raw: str) -> Path:
        return self.root / raw.lstrip("/")

    def run(self, host: dict, command: str, *, input_bytes=None, timeout=None):
        self.commands.append((host, command, timeout))
        words = shlex.split(command)
        if words[0] == "mkdir":
            for raw in words[4:]:
                self._path(raw).mkdir(parents=True)
            return subprocess.CompletedProcess(command, 0, b"", b"")
        if words[:2] == ["tar", "-xf"]:
            workspace = self._path(words[words.index("-C") + 1])
            with tarfile.open(fileobj=io.BytesIO(input_bytes), mode="r:") as archive:
                self.input_names = archive.getnames()
                archive.extractall(workspace, filter="data")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        if words[0] == "ulimit":
            assert "env -i" in command and "timeout -k 5 1800" in command
            assert "ulimit -v 2097152" in command and "ulimit -t 1800" in command
            out = next(word.split("=", 1)[1] for word in words if word.startswith("HASKAP_OUT="))
            run_id = next(word.split("=", 1)[1] for word in words if word.startswith("HASKAP_RUN_ID="))
            workspace = self._path(words[words.index("cd") + 1])
            value = int((workspace / "data.txt").read_text()) + 1
            output = self._path(out)
            (output / "metrics.json").write_text(json.dumps({"value": value}))
            (output / "answer.json").write_text(json.dumps({"run_id": run_id, "value": value}))
            return subprocess.CompletedProcess(command, 0, b"remote ok", b"")
        if words[:2] == ["tar", "-cf"]:
            out = self._path(words[words.index("-C") + 1])
            names = words[words.index("--") + 1:]
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w") as archive:
                for name in names:
                    archive.add(out / name, arcname=name)
            return subprocess.CompletedProcess(command, 0, buffer.getvalue(), b"")
        if words[:2] == ["rm", "-rf"]:
            shutil.rmtree(self._path(words[-1]))
            self.cleaned = True
            return subprocess.CompletedProcess(command, 0, b"", b"")
        raise AssertionError(command)


def _host():
    return {"id": "m-vm1", "label": "VM1", "remote": "m-vm1", "project": "haskap",
            "port": 40001, "ssh": {"user": "runner", "host": "192.0.2.10", "port": 22},
            "state": "ready", "facts": {"cpus": 4}}


def test_saved_remote_execution_stages_fetches_binds_and_cleans(tmp_path):
    source = tmp_path / "data.txt"
    source.write_text("41")
    fake = FakeSSH(tmp_path / "fake-host")
    run_dir = tmp_path / "run-remote"
    result = execute(run_dir, {"command": ["measure", "-- declared"], "inputs": [source],
                               "outputs": ["metrics.json", "answer.json"]},
                     run_id="run-remote", resource="VM1", hosts=[_host()], transport=fake)
    assert result["exit_code"] == 0 and result["stdout"] == "remote ok"
    assert result["metrics"] == {"value": 42.0} and fake.input_names == ["data.txt"]
    answer = json.loads((run_dir / result["raw_ref"] / "outputs" / "answer.json").read_text())
    assert answer == {"run_id": "run-remote", "value": 42}
    assert fake.cleaned is True
    visible = json.dumps(result) + json.dumps(request_journal(run_dir))
    assert "192.0.2.10" not in visible and "runner" not in visible


def test_a_measurement_on_a_machine_gets_an_instance_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "get", lambda name: _host())
    monkeypatch.setattr(placement, "open_api", lambda t: None)
    asked = []

    def call(args, input=None):
        asked.append(args)
        # The machine's prepared image, made by its current setup (its pin).
        pin = placement.PREPARE_PIN if args[:2] == ["image", "get-property"] else ""
        return subprocess.CompletedProcess(args, 0, pin, "")

    with remote.on_machine("VM1", Limits.from_envelope(
            {"mem_mb": 1024, "cpu_s": 60, "timeout_s": 60}), call=call) as shell:
        assert shell.instance.ref.startswith("m-vm1:hx-")
    assert asked.pop(0)[:2] == ["image", "get-property"]
    create = asked[0]
    assert create[0] == "create" and "limits.memory=1280MiB" in create
    assert asked[-1][0] == "delete" and asked[-1][1] == shell.instance.ref


def test_a_measurement_shell_runs_each_command_as_the_instances_user(monkeypatch):
    t = placement.Target(remote="m-vm1", project="haskap", machine=_host())
    inst = placement.Instance(t, "hx-abc")
    captured = {}

    def run(argv, **kwargs):
        captured.update(argv=argv, env=kwargs["env"])
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(incus, "client", lambda: Path("/tc/incus"))
    monkeypatch.setattr(remote.subprocess, "run", run)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-never")
    remote.InstanceShell(inst).run({}, "true")
    argv = captured["argv"]
    assert argv[:3] == ["/tc/incus", "exec", "m-vm1:hx-abc"]
    assert argv[argv.index("--user") + 1] == "1000" and argv[-1] == "true"
    assert "OPENAI_API_KEY" not in captured["env"] and "INCUS_CONF" in captured["env"]
