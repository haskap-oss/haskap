# tests/native_runtime/test_windows_remedies.py
# Purpose: "Fix it and try again" on native Windows: each Windows-only failure is named with one
#   fix, Haskap applies only its own fixes, and other failures are left to the shared diagnosis.

from __future__ import annotations

import pytest

from harness.entries import needs, support
from harness.entries import windows_remedies as wr


def test_an_unverified_sandbox_is_rechecked_by_haskap():
    r = wr.diagnose("tool runs only behind the verified Windows sandbox, and its checks did "
                    "not pass: internet: a connection went out")
    assert r.cause == "sandbox_unverified" and r.kind == "auto"
    assert "internet: a connection went out" in r.reason


def test_a_switched_off_sandbox_points_to_the_container_backend():
    r = wr.diagnose("x runs only behind the verified Windows sandbox, and it is switched off "
                    "(HASKAP_NATIVE_WORKFLOWS=0)")
    assert r.action == "use_container_backend" and r.kind == "setting"


@pytest.mark.parametrize("why", [*needs.WINDOWS_REFUSALS.values(),
                                 *needs.WINDOWS_NETWORK.values(), support.WINDOWS_EXEC_CHECK])
def test_every_windows_refusal_has_the_container_backend_as_its_fix(why):
    r = wr.diagnose(f"browser-agent {why}")
    assert r.cause == "refused_on_windows" and r.action == "use_container_backend"


def test_a_batch_program_is_named_with_the_program_it_wraps_as_the_fix():
    r = wr.diagnose("a batch file cannot be the jail's program: C:\\n\\npm.cmd")
    assert r.cause == "batch_program" and "npm.cmd" in r.reason and r.kind == "change"


def test_a_failed_setup_is_swept_and_retried():
    assert wr.diagnose("", wr.SETUP_FAILED).action == "sweep_and_retry"
    r = wr.diagnose("haskap: the Windows sandbox could not be made: access denied", 1)
    assert r.cause == "setup_failed" and r.kind == "auto"


def test_the_jobs_limits_ask_for_a_setting_not_a_looser_sandbox():
    assert wr.diagnose("", -1073741801).action == "raise_memory"      # 0xC0000017 as signed
    assert wr.diagnose("", 0xC0000017).action == "raise_memory"
    assert wr.diagnose("OSError: [WinError 1816] Not enough quota", 1).action == \
        "raise_processes"


def test_other_failures_are_left_to_the_shared_diagnosis():
    assert wr.diagnose("AssertionError: 2 != 3", 1) is None
    assert wr.diagnose("", 0) is None
    assert wr.diagnose("", None) is None


def test_only_haskaps_own_fixes_are_applied(monkeypatch):
    with pytest.raises(ValueError):
        wr.apply(wr.diagnose("", 0xC0000017))
    monkeypatch.setattr(support, "_windows_available",
                        type("C", (), {"cache_clear": staticmethod(lambda: None),
                                       "__call__": lambda self: (True, "")})())
    monkeypatch.delenv("HASKAP_NATIVE_WORKFLOWS", raising=False)
    monkeypatch.delenv("HASKAP_NATIVE_DESKTOP", raising=False)
    r = wr.diagnose("x runs only behind the verified Windows sandbox, and its checks did not "
                    "pass: kill_tree")
    assert wr.apply(r) == "The sandbox checks pass now."
    assert wr.apply(wr.diagnose("", wr.SETUP_FAILED)).startswith("Cleaned up 0 earlier")


def test_every_action_has_a_kind():
    assert set(wr.ACTIONS.values()) == {"auto", "setting", "change"}
