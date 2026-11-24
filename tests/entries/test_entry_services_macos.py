# tests/entries/test_entry_services_macos.py
# Purpose: Checks the services an entry's jail talks to on macOS, run on Linux by setting
#   sys.platform: each refuses, before it makes anything, a socket path longer than macOS's
#   103 bytes, saying so in words (harness.runtime.socket_path), while a path Linux takes is
#   bound there as before; a vendor's sign-in is refused on macOS, never run outside a
#   sandbox. The darwin-marked test binds the services' sockets on a real Mac.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import (
    agent_jails,
    ask_person,
    meter_service,
    rendered_skills,
    risk_service,
    signin_hold,
    vendor_signin_session,
)
from harness.runtime import proxy_socket, socket_path


# A folder whose own path is exactly ``n`` bytes long (under ``tmp_path``).
def _deep(tmp_path: Path, n: int) -> Path:
    d = tmp_path
    while len(str(d)) < n:
        d = d / ("d" * max(1, min(20, n - len(str(d)) - 1)))
    assert len(str(d)) == n
    d.mkdir(parents=True, exist_ok=True)
    return d


def _starts(tmp_path: Path) -> dict:
    return {
        "risk": lambda p: risk_service.serve(SimpleNamespace(), agent="x", parent=p),
        "meter": lambda p: meter_service.serve(bound=1, parent=p),
        "ask": lambda p: ask_person.serve(tmp_path, parent=p),
        "skills": lambda p: rendered_skills.serve(roots=(), offered=None,
                                                  record=tmp_path / "r.json", parent=p),
        "relay": lambda p: proxy_socket.serve(1, parent=p),
    }


@pytest.mark.parametrize("name", ["risk", "meter", "ask", "skills", "relay"])
def test_a_socket_too_long_for_macos_is_refused_in_words_before_anything_is_made(
        tmp_path, monkeypatch, name):
    parent = _deep(tmp_path, 95)
    monkeypatch.setattr(sys, "platform", "darwin")
    before = sorted(parent.iterdir())
    with pytest.raises(ValueError, match="macOS takes at most 103"), \
            _starts(tmp_path)[name](parent):
        pass
    assert sorted(parent.iterdir()) == before


def test_the_other_services_refuse_too(tmp_path, monkeypatch):
    parent = _deep(tmp_path, 95)
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(ValueError, match="macOS takes at most 103"):
        agent_jails.Launcher({}, {}, "", parent=parent)
    with pytest.raises(ValueError, match="macOS takes at most 103"):
        signin_hold.Service(parent)
    assert list(parent.iterdir()) == []


def test_linux_limits_are_as_before(tmp_path):
    assert socket_path.max_path() == (103 if sys.platform == "darwin" else 107)
    # On Linux a path between 104 and 107 bytes still binds (no macOS check there).
    if sys.platform != "darwin":
        parent = _deep(tmp_path, 82)                   # meter.sock: 105 bytes
        socket_path.check_mac_in(parent, "hr-", "risk.sock")       # nothing to refuse
        with meter_service.serve(bound=1, parent=parent) as svc:
            assert len(str(svc.path)) == 105
            c = socket.socket(socket.AF_UNIX)
            c.connect(str(svc.path))
            c.close()


def test_a_vendor_signin_is_refused_on_macos(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    from harness.entries import vendor_signins

    monkeypatch.setattr(vendor_signins, "vendor_of", lambda account: "Vendor")
    monkeypatch.setattr(vendor_signins, "launch",
                        lambda *a: pytest.fail("the sign-in must not be prepared"))
    entry = SimpleNamespace(manifest=SimpleNamespace(pack=SimpleNamespace(account=None)))
    with pytest.raises(ValueError, match="Vendor from Haskap is not available on macOS"):
        vendor_signin_session.jailed(entry)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only: real socket limits")
def test_on_a_real_mac_services_bind_in_the_temporary_folder():
    with meter_service.serve(bound=1) as svc:
        assert len(str(svc.path)) <= 103
        c = socket.socket(socket.AF_UNIX)
        c.connect(str(svc.path))
        c.close()
    with proxy_socket.serve(1) as path:
        assert path.exists()
