# tests/compute/test_remote_execution.py
# Purpose: Verifies staged pinned-SSH execution with a fake host and no credential leakage.
# Used by: pytest targeted compute tests.

from __future__ import annotations

import io
import json
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

from harness.compute import execute, remote, request_journal
from harness.runtime import exec_hosts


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
    return {"id": "host-vm1", "label": "VM1", "host": "192.0.2.10", "port": 22,
            "user": "runner", "key_path": "/home/private/secret-id",
            "pinned": [{"type": "ED25519", "fingerprint": "SHA256:pinned", "line": "secret-line"}],
            "last": {"state": "ready", "capabilities": ["python3"]}}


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
    assert all(call[0]["key_path"] == "/home/private/secret-id" for call in fake.commands)
    visible = json.dumps(result) + json.dumps(request_journal(run_dir))
    assert "secret-id" not in visible and "secret-line" not in visible
    assert "key_path" not in visible and "pinned" not in visible


def test_prepare_host_requires_a_pinned_key_and_rechecks_the_private_key(monkeypatch):
    host = _host()
    monkeypatch.setattr(exec_hosts, "get", lambda name: host)
    monkeypatch.setattr(exec_hosts, "_key_now", lambda current, roots: (None, Path("/resolved/private-key")))
    prepared = remote.prepare_host("host-vm1")
    assert prepared["key_path"] == "/resolved/private-key"
    host["pinned"] = []
    try:
        remote.prepare_host("host-vm1")
    except remote.RemoteExecutionError as exc:
        assert "pinned host key" in str(exc)
    else:
        raise AssertionError("an unpinned host was accepted")


def test_pinned_transport_delegates_to_the_exec_hosts_ssh_argv(monkeypatch):
    captured = {}
    monkeypatch.setattr(exec_hosts, "_dies_with_parent", lambda argv: argv)
    monkeypatch.setattr(exec_hosts, "_base_env", lambda: {"PATH": "/usr/bin"})

    def run(argv, **kwargs):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(remote.subprocess, "run", run)
    remote.PinnedSSH().run(_host(), "true")
    argv = captured["argv"]
    assert argv[0] == "ssh" and "StrictHostKeyChecking=yes" in argv
    assert "IdentitiesOnly=yes" in argv and argv[-1] == "true"
