# tests/security/test_host_registry_changes.py
# Purpose: Checks that the execution-host registry cannot be turned against its own rules:
#   a host name changed by hand is validated again before ssh-keyscan reads it, a host
#   removed while another change runs stays removed, and a registry that is not a JSON
#   object reads as empty (harness.runtime.exec_hosts).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import exec_hosts


# Provides, per test, a settings folder of the test's own for the registry, a home folder
# holding a key file that passes the key checks, and a list of the argv of every
# subprocess exec_hosts starts (none is really started: each answers with one stand-in
# host key line, and ssh-keygen with its fingerprint).
@pytest.fixture
def registry(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    monkeypatch.setattr(exec_hosts, "config_dir", lambda: cfg)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / ".ssh").mkdir(parents=True)
    _key().write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nstand-in\n")
    _key().chmod(0o600)
    monkeypatch.setattr(exec_hosts, "_dies_with_parent", lambda argv: list(argv))
    started: list[list[str]] = []

    # Stands in for ssh-keyscan, ssh-keygen and ssh.
    def run(argv, **kw):
        started.append(list(argv))
        if argv[0] == "ssh-keyscan":
            return subprocess.CompletedProcess(argv, 0, "h ssh-ed25519 AAAAC3Nza\n", "")
        if argv[0] == "ssh-keygen":
            return subprocess.CompletedProcess(argv, 0, "256 SHA256:abc h (ED25519)\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(exec_hosts.subprocess, "run", run)
    monkeypatch.setattr(exec_hosts.shutil, "which", lambda name, **kw: None)
    return started


# Returns the path of the stand-in key file in the test's home folder.
def _key() -> Path:
    return Path.home() / ".ssh" / "id_stand_in"


# Writes a registry holding one host (id host-1) with the given host name.
def _one_host(name: str) -> None:
    exec_hosts._save([{"id": "host-1", "label": "x", "host": name, "port": 22, "user": "u",
                       "key_path": str(_key()), "pinned": [], "offered": [],
                       "added_at": 0, "last": None}])


# A host name changed by hand into an option is refused by rescan before ssh-keyscan
# runs, and a valid name is passed after "--".
def test_a_hand_edited_host_name_is_validated_before_it_is_scanned(registry):
    _one_host("-oProxyCommand=touch /tmp/x")
    with pytest.raises(exec_hosts.HostError):
        exec_hosts.rescan("host-1")
    assert not any(a[0] == "ssh-keyscan" for a in registry), registry
    _one_host("build.example.com")
    exec_hosts.rescan("host-1")
    scans = [a for a in registry if a[0] == "ssh-keyscan"]
    assert scans and scans[-1][-2:] == ["--", "build.example.com"]


# A host removed while a rescan of it is scanning stays removed: the rescan writes nothing
# back for it.
def test_a_host_removed_during_a_rescan_stays_removed(registry, monkeypatch):
    _one_host("build.example.com")
    scan = exec_hosts.scan

    # Scans, with the host forgotten while the scan runs.
    def scan_while_forgotten(host, port, **kw):
        exec_hosts.forget("host-1")
        return scan(host, port, **kw)

    monkeypatch.setattr(exec_hosts, "scan", scan_while_forgotten)
    with pytest.raises(exec_hosts.HostError):
        exec_hosts.rescan("host-1")
    assert exec_hosts.load() == [], "a forgotten host came back"


# A registry whose JSON is not an object (an array, a string) reads as no hosts.
@pytest.mark.parametrize("text", ["[]", '"hosts"', '{"hosts": 3}'])
def test_a_registry_that_is_not_an_object_reads_as_empty(registry, text):
    exec_hosts.registry_path().parent.mkdir(parents=True, exist_ok=True)
    exec_hosts.registry_path().write_text(text)
    assert exec_hosts.load() == []
