# tests/machines/test_ssh_config.py
# Purpose: The computers the person's own SSH settings name (harness.machines.ssh_config): each with the
#   address, user and port ssh itself would use; patterns, places for code, this PC, those already added and
#   those Haskap could not reach by address alone are left out; a missing or broken file offers nothing; no
#   other option is ever kept; and only the person's own page is told them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every settings file here is made up, in a folder of the test's own.

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from harness.machines import registry, ssh_config
from tests.ui import test_catalog_and_results as results

SECRET = "/home/ada/.ssh/very_private_key"


# Returns: A function that writes the settings files {name: text} and gives what is offered then.
@pytest.fixture
def offered(tmp_path, monkeypatch):
    folder = tmp_path / ".ssh"
    folder.mkdir()
    monkeypatch.setattr(ssh_config, "file", lambda: folder / "config")
    monkeypatch.setattr(ssh_config, "_me", lambda: "ada")

    # Writes ``text`` as the settings and ``more`` beside it. Returns: ssh_config.found().
    def write(text: str, **more) -> list[dict]:
        (folder / "config").write_text(text, encoding="utf-8")
        for name, inner in more.items():
            (folder / name).write_text(inner, encoding="utf-8")
        return ssh_config.found()

    write.folder = folder
    return write


# Returns: What is offered, in short: {name: "user@host:port"}.
def _short(found) -> dict:
    return {m["name"]: f"{m['user']}@{m['host']}:{m['port']}" for m in found}


FULL = f"""
# My machines
Host nas
    HostName 192.168.1.20
    User root
    Port 2222
    IdentityFile {SECRET}

Host "lab-box" lab
  hostname=lab-box.example.org
  IdentityFile {SECRET}
  LocalForward 8080 127.0.0.1:80

Host pi?  *.example.org !lab-box.example.org
  User pi

HOST tower
  HostName %h.home
Host tower
  HostName elsewhere
  User eve
Host *
  User bob
  Port 22
"""


def test_each_computer_as_ssh_would_reach_it(offered):
    assert _short(offered(FULL)) == {"nas": "root@192.168.1.20:2222", "lab-box": "bob@lab-box.example.org:22",
                                     "tower": "eve@tower.home:22"}
    assert _short(offered("Host plain\n")) == {"plain": "ada@plain:22"}


# What ssh itself makes of the same made-up file (`ssh -G` contacts nobody).
@pytest.mark.skipif(shutil.which("ssh") is None, reason="no ssh here")
def test_ssh_reads_the_same(offered):
    text = FULL + "Match originalhost odd host other.example.org\n  Port 2022\nMatch host lab-box.example.org\n  Port 2023\n"
    text = text.replace("Host *\n  User bob\n  Port 22", "Host odd\n  HostName other.example.org\nHost *\n  User bob")
    found = _short(offered(text))
    assert found["odd"].endswith(":2022") and found["lab-box"].endswith(":2023")
    for name, at in found.items():
        said = subprocess.run(["ssh", "-G", "-F", str(offered.folder / "config"), name], capture_output=True, text=True, check=True).stdout
        got = dict(line.split(" ", 1) for line in said.splitlines() if " " in line)
        assert f"{got['user']}@{got['hostname']}:{got['port']}" == at


def test_nothing_else_of_the_file_is_kept(offered):
    found = offered(FULL)
    assert all(set(m) == {"name", "user", "host", "port"} for m in found)
    kept = json.dumps([found, ssh_config._lines(ssh_config.file())])
    assert "private_key" not in kept and "8080" not in kept
    assert "hop.example.org" not in json.dumps(ssh_config._lines(_wrote(offered, "Host a\n ProxyJump hop.example.org\n")))


# Writes ``text`` as the settings. Returns: Their path.
def _wrote(offered, text):
    offered(text)
    return ssh_config.file()


def test_included_files_are_read_where_they_stand(offered):
    found = offered("Include extra gone more*\nHost nas\n  HostName 10.0.0.2\nHost box\n  Include inner\n",
                    extra="User first\nHost one\n  HostName 10.0.0.3\n",
                    more1="Host two\n  HostName 10.0.0.4\n", inner="Port 2200\nHost never\n  HostName 10.0.0.5\n")
    # (A block an included file begins ends with that file; one inside another needs both to fit.)
    assert _short(found) == {"one": "first@10.0.0.3:22", "two": "first@10.0.0.4:22", "nas": "first@10.0.0.2:22",
                             "box": "first@box:2200"}


def test_what_cannot_be_added_is_not_offered(offered):
    assert offered("""
Host github.com gitlab.com ssh.github.com
  User git
Host work-code
  HostName gitlab.example.org
  User git
Host hub
  HostName GitHub.com
  User ada
Host here
  HostName localhost
Host six
  HostName 2001:db8::1
Host upper
  User Ada.Lovelace
Host badport
  Port many
Host behind
  ProxyJump hop.example.org
Host tunnelled
  ProxyCommand nc -X 5 %h %p
Host renamed
  HostKeyAlias other
Host network
  HostName 10.1.0.1
Match exec "test -e /tmp/at-home" originalhost network
  ProxyJump hop.example.org
""") == []


def test_a_way_that_is_turned_off_and_a_block_that_says_nothing_are_no_hindrance(offered):
    assert _short(offered("""
Host direct
  ProxyJump none
Host vm
  HostName localhost
  Port 2222
Match user ada originalhost elsewhere
  Port 9
Match canonical
  IdentityFile x
Host *
  ProxyJump hop.example.org
""")) == {"direct": "ada@direct:22"}
    assert _short(offered("Host vm\n  HostName localhost\n  Port 2222\nMatch user ada originalhost elsewhere\n  Port 9\n"
                          "Match canonical\n  IdentityFile x\n")) == {"vm": "ada@localhost:2222"}


def test_a_computer_already_added_is_left_out(offered, monkeypatch):
    monkeypatch.setattr(registry, "load", lambda: [
        {"id": "m-1", "label": "Tower", "ssh": {"host": "10.0.0.9", "port": 22, "user": "a"}},
        {"id": "m-2", "label": "box", "ssh": {"host": "NAS.example.org", "port": 2222, "user": "b"}}, {"id": "m-3"}])
    assert _short(offered("Host tower\nHost nas\n  HostName nas.example.org\n  Port 2222\n"
                          "Host nas-22\n  HostName nas.example.org\nHost again\n  HostName nas.example.org\n")) == {
        "nas-22": "ada@nas.example.org:22"}


@pytest.mark.parametrize("text", ['Host "open\n', "Host a\n  HostName\t\nHost =\n  User ''x'\n", "\x00\xff\n", "Host a\nInclude config\n", ""])
def test_a_file_that_is_not_right_offers_nothing(offered, text):
    assert offered(text) == []


def test_a_missing_file_a_folder_and_one_that_cannot_be_read(offered, monkeypatch):
    assert ssh_config.found() == []
    ssh_config.file().mkdir()
    assert ssh_config.found() == []

    # A file that refuses to be read.
    def refuse(path, *a, **kw):
        raise PermissionError(path)

    ssh_config.file().rmdir()
    ssh_config.file().write_text("Host a\n")
    monkeypatch.setattr("pathlib.Path.read_text", refuse)
    assert ssh_config.found() == []


def test_only_the_persons_own_page_is_told(ui, offered, monkeypatch):
    import types

    from harness.haskap_agents import machines_view
    from harness.ui import server
    from tests.support.github_world import get

    offered("Host quiet-otter\n  HostName 10.0.0.77\n")
    assert [m["name"] for m in get(ui, "/api/machines/found")["found"]] == ["quiet-otter"]
    told = json.dumps([get(ui, "/api/machines"), machines_view.machines()], default=str)
    assert "quiet-otter" not in told and "10.0.0.77" not in told
    # Another device cannot add a machine, so it is offered none; a sandboxed process is refused.
    monkeypatch.setattr(server.Handler, "_is_local", lambda self: False)
    assert get(ui, "/api/machines/found") == {"found": []}
    monkeypatch.setattr(server.Handler, "_caller", lambda self: types.SimpleNamespace(sandboxed=True))
    status, _headers, body = results.raw(ui, "GET", "/api/machines/found")
    assert status == 403 and b"otter" not in body
