# tests/desktop_tools/test_desktop_setup_wording.py
# Purpose: Checks that setup and repair messages name the desktop app's menu actions behind a
#   desktop app (harness.desktop_host) and stay exactly as before on a Linux installation.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each case runs twice where it matters: with no desktop variable (a ./setup.sh checkout,
# whose text must not change) and with the variable a desktop launcher sets
# (HASKAP_DESKTOP_CONTAINER=1 in the desktop image; HASKAP_NATIVE_DESKTOP=1 on darwin for the
# no-VM Mac API). Nothing here starts a VM, an app or a provider runtime.

from __future__ import annotations

import argparse
import sys

import pytest

from harness import desktop_host

DESKTOP_VARS = ("HASKAP_DESKTOP_CONTAINER", "HASKAP_NATIVE_DESKTOP", "HASKAP_NATIVE_WORKFLOWS")
COMMANDS = ("./setup.sh", "sudo apt")


@pytest.fixture
def linux(monkeypatch):
    for name in DESKTOP_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def container(monkeypatch):
    for name in DESKTOP_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")


@pytest.fixture
def native_mac(monkeypatch):
    for name in DESKTOP_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    monkeypatch.setenv("HASKAP_NATIVE_WORKFLOWS", "0")
    monkeypatch.setattr(desktop_host.sys, "platform", "darwin")


def _no_command(text: str) -> None:
    for command in COMMANDS:
        assert command not in text, text


# ---------------------------------------------------------------- detection


def test_kind_reads_the_launchers_variables():
    assert desktop_host.kind({}, "linux") is None
    assert desktop_host.kind({"HASKAP_DESKTOP_CONTAINER": "0"}, "linux") is None
    assert desktop_host.kind({"HASKAP_DESKTOP_CONTAINER": "1"}, "linux") == "container"
    assert desktop_host.kind({"HASKAP_NATIVE_DESKTOP": "1"}, "darwin") == "native-macos"
    # The native Mac API's variable means nothing off a Mac.
    assert desktop_host.kind({"HASKAP_NATIVE_DESKTOP": "1"}, "linux") is None


def test_describe_carries_the_native_capability_decision():
    assert desktop_host.describe({}, "linux") is None
    on = desktop_host.describe({"HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "1"},
                               "darwin")
    off = desktop_host.describe({"HASKAP_NATIVE_DESKTOP": "1", "HASKAP_NATIVE_WORKFLOWS": "0"},
                                "darwin")
    assert on["agent_execution"] is True and off["agent_execution"] is False
    box = desktop_host.describe({"HASKAP_DESKTOP_CONTAINER": "1"}, "linux")
    assert box["kind"] == "container" and "agent_execution" not in box
    for d in (on, box):
        assert set(d["actions"]) == set(d["names"]) == {
            "install", "rebuild", "link", "recover", "status", "stop"}
        for text in (*d["actions"].values(), *d["names"].values()):
            _no_command(text)
    assert "Rebuild backend…" in box["actions"]["rebuild"]
    assert "Start / Reconnect" in box["actions"]["link"]
    assert "Owner recovery" in box["actions"]["recover"]


def test_say_and_replace_keep_linux_text():
    text = "Not installed yet: ./setup.sh installs it (a run that failed is kept)."
    assert desktop_host.say(text, "install", "x", env={}, platform="linux") is text
    assert desktop_host.replace(text, "install", env={}, platform="linux") is text


def test_replace_keeps_what_is_wrong_and_names_the_menu():
    env = {"HASKAP_DESKTOP_CONTAINER": "1"}
    cases = {
        "Not installed yet: ./setup.sh installs it (a run that failed is kept).":
            "Not installed yet; ",
        "Document readers: broken (no step). ./setup.sh install documents installs them again.":
            "Document readers: broken (no step); ",
        "In the Haskap checkout: ./setup.sh install node (Node from nodejs.org).":
            "This is not ready; ",
        "Install bubblewrap (Ubuntu: sudo apt install bubblewrap).": "Install bubblewrap; ",
    }
    for text, start in cases.items():
        out = desktop_host.replace(text, "install", env=env, platform="linux")
        assert out.startswith(start), out
        assert "Rebuild backend…" in out and out.endswith(".")
        _no_command(out)
    assert desktop_host.replace("Ready.", "install", env=env, platform="linux") == "Ready."


# ---------------------------------------------------------------- providers


def _claude_route(monkeypatch):
    from harness import providers
    from harness.providers import accounts
    from harness.subscription import claude_code, claude_signin, native_claude

    monkeypatch.setattr(claude_signin, "account", lambda: {"state": "ok"})
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    monkeypatch.setattr(native_claude, "enabled", lambda: False)
    return accounts._claude_code_route(providers.adapter("claude-code"), {})


def test_missing_claude_code_linux(linux, monkeypatch):
    route = _claude_route(monkeypatch)
    assert route.state == "not_installed"
    assert route.reason == ("The Claude subscription needs Claude Code on this computer; run "
                            "./setup.sh install claude-code.")


def test_missing_claude_code_desktop(container, monkeypatch):
    route = _claude_route(monkeypatch)
    assert route.state == "not_installed"
    assert route.reason.startswith("The Claude subscription needs Claude Code; ")
    assert "Rebuild backend…" in route.reason
    _no_command(route.reason)


def test_missing_claude_code_native_mac(native_mac, monkeypatch):
    route = _claude_route(monkeypatch)
    # The native Mac app's own route reason (harness.ui.platform_text) takes precedence
    # over the desktop-container wording; either way no command is shown.
    assert "Mac app" in route.reason and "not enabled yet" in route.reason
    _no_command(route.reason)


# ---------------------------------------------------------------- setup link refusals


def test_setup_refusals_linux(linux):
    from harness.ui import setup_routes

    assert setup_routes.refused("no_link")[1]["error"] == setup_routes.REFUSED["no_link"]
    assert setup_routes.refused("setup_closed")[1]["error"] == setup_routes.REFUSED["setup_closed"]
    assert setup_routes.refused("other")[1] == {"error": setup_routes.REFUSED["setup_closed"],
                                                "reason": "other"}


def test_setup_refusals_desktop(container):
    from harness.ui import setup_routes

    for reason in ("no_link", "setup_closed", "other"):
        status, body = setup_routes.refused(reason)
        assert status == 403 and body["reason"] == reason
        assert "Start / Reconnect" in body["error"]
        _no_command(body["error"])
    # A browser that is not on the computer is refused as before: nothing to run there.
    assert setup_routes.refused("remote")[1]["error"] == setup_routes.REFUSED["remote"]


# ---------------------------------------------------------------- runtime and install


def test_execution_computer_hints(linux, monkeypatch):
    import sys

    from harness.machines import capabilities

    # The backend container is Linux, whatever computer runs these tests (a Windows one says
    # Git for Windows: tests/ui/test_platform_text.py).
    monkeypatch.setattr(sys, "platform", "linux")
    assert capabilities.setup_hint("bubblewrap") == capabilities.SETUP["bubblewrap"]
    assert capabilities.setup_hint("python3") == capabilities.SETUP["python3"]
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    for need in ("bubblewrap", "git", "node", "documents"):
        hint = capabilities.setup_hint(need)
        assert hint.startswith(f"{need} is missing from the backend; ")
        _no_command(hint)
    # A hint with no command in it is kept.
    assert capabilities.setup_hint("python3") == capabilities.SETUP["python3"]


def test_install_component_view(linux, monkeypatch):
    from harness.install import Component

    c = Component("codex", "Codex", False, "ChatGPT sign-in", "missing",
                  "Not installed yet: ./setup.sh installs it.", installable=True)
    assert c.view()["detail"] == "Not installed yet: ./setup.sh installs it."
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    view = c.view()
    assert view["detail"].startswith("Not installed yet; ")
    _no_command(view["detail"])
    assert c.detail == "Not installed yet: ./setup.sh installs it."   # the record is unchanged


def test_snap_refusal(linux, monkeypatch):
    from harness.runtime import confine_check

    monkeypatch.setattr(confine_check, "is_snap", lambda path: True)
    linux_text = confine_check.snap_refusal("node", "/snap/bin/node")
    assert linux_text.endswith("(./setup.sh install)")
    monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    desktop_text = confine_check.snap_refusal("node", "/snap/bin/node")
    assert desktop_text.startswith("node is a snap (/snap/bin/node); snaps cannot run")
    assert "Rebuild backend…" in desktop_text
    _no_command(desktop_text)


# ---------------------------------------------------------------- setup_cli output


@pytest.mark.parametrize("mode", ["linux", "container"])
def test_link_when_not_running(mode, monkeypatch, capsys):
    from harness import install, setup_cli

    for name in DESKTOP_VARS:
        monkeypatch.delenv(name, raising=False)
    if mode == "container":
        monkeypatch.setenv("HASKAP_DESKTOP_CONTAINER", "1")
    monkeypatch.setattr(install, "running", lambda port: None)
    assert setup_cli.cmd_link(argparse.Namespace(port=8799, recover=False)) == 1
    out = capsys.readouterr().out.strip()
    if mode == "linux":
        # A checkout on Windows is run again with setup.ps1 (setup_cli._say).
        setup = ".\\setup.ps1" if sys.platform == "win32" else "./setup.sh"
        assert out == f"Haskap is not running for this checkout on port 8799. Run {setup}."
    else:
        assert out.startswith("Haskap is not running on port 8799; choose Start / Reconnect")
        _no_command(out)
