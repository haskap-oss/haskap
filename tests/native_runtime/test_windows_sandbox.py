# tests/native_runtime/test_windows_sandbox.py
# Purpose: The Win32 layer of the native Windows sandbox (harness.runtime.windows_sandbox) as
#   far as it can be checked off Windows: that it imports and refuses plainly here, the ACEs a
#   grant adds, the job limit block a Limits becomes (with 64-bit Windows structure sizes), the
#   command line and environment block a program is started with, and how the readiness probe
#   turns control results into one answer (the first failure named, never an exception).
# Used by: pytest (scripts/run_tests.py collects it). Runs on any platform; nothing here calls
#   Windows (the real controls run in available() on Windows itself).

from __future__ import annotations

import ctypes
import importlib
import subprocess
import sys

import pytest

from harness.runtime import windows_sandbox as ws

pytestmark = pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8,
                                reason="structure sizes are those of 64-bit Windows")


def test_imports_and_refuses_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ws, "_API", None)
    importlib.reload(ws)
    assert ws.problem() == "Windows sandboxing is only on Windows"
    assert ws.available() == (False, "Windows sandboxing is only on Windows")
    with pytest.raises(ws.WindowsSandboxError):
        ws._api()
    assert ws.process_alive(1) is False
    assert ws.sweep() == 0
    assert issubclass(ws.WindowsSandboxError, OSError)


def test_ace_plan_read_write_deny():
    read = ws.ace_plan("read", True)
    assert read.mode == ws.GRANT_ACCESS and read.ace_type == ws.ACCESS_ALLOWED_ACE_TYPE
    assert read.mask == 0x1200A9                      # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
    assert read.inheritance == 0x3                    # object + container inherit
    write = ws.ace_plan("write", True)
    assert write.mask & read.mask == read.mask
    assert write.mask & ws.FILE_GENERIC_WRITE == ws.FILE_GENERIC_WRITE
    assert write.mask & ws.DELETE and not write.mask & ws.FILE_DELETE_CHILD
    seal = ws.ace_plan("seal", True)
    assert seal.mode == ws.DENY_ACCESS and seal.mask & ws.DELETE and seal.mask & 0x2
    assert not seal.mask & 0x1                        # reading stays allowed
    use = ws.ace_plan("use", False)
    assert use.mode == ws.GRANT_ACCESS and use.inheritance == ws.NO_INHERITANCE
    assert use.mask & ws.FILE_GENERIC_WRITE == ws.FILE_GENERIC_WRITE
    assert not use.mask & (ws.DELETE | ws.FILE_DELETE_CHILD)
    pin = ws.ace_plan("pin", True)
    assert pin.mask == ws.DELETE and pin.inheritance == ws.NO_INHERITANCE
    deny = ws.ace_plan("deny", True)
    assert deny.mode == ws.DENY_ACCESS and deny.ace_type == ws.ACCESS_DENIED_ACE_TYPE
    assert deny.mask == ws.FILE_ALL_ACCESS and deny.inheritance == 0x3
    assert ws.ace_plan("read", False).inheritance == ws.NO_INHERITANCE
    for plan in (read, write, deny):                  # never unmapped GENERIC_* bits
        assert plan.mask & 0xF0000000 == 0
    with pytest.raises(ValueError):
        ws.ace_plan("execute", True)


def test_a_batch_file_is_never_started():
    for program in ("npm.cmd", "x.BAT", "y.cmd. ", "z.bat."):
        assert ws.is_batch(program)
        with pytest.raises(ValueError, match="batch file"):
            ws.command_line([program, "a & calc"])
    assert not ws.is_batch("node.exe") and not ws.is_batch("cmd.exe.bak")
    assert ws.command_line(["node.exe", "a b"]) == 'node.exe "a b"'


def test_limits_become_extended_limit_information():
    info = ws.limit_info(ws.Limits())
    flags = info.BasicLimitInformation.LimitFlags
    assert flags == (ws.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                     | ws.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION)
    assert info.JobMemoryLimit == 0 and info.BasicLimitInformation.ActiveProcessLimit == 0

    info = ws.limit_info(ws.Limits(memory_mb=512, max_processes=20))
    flags = info.BasicLimitInformation.LimitFlags
    assert flags & ws.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert flags & ws.JOB_OBJECT_LIMIT_JOB_MEMORY and flags & ws.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    assert info.JobMemoryLimit == 512 * 1024 * 1024
    assert info.ProcessMemoryLimit == 0
    assert info.BasicLimitInformation.ActiveProcessLimit == 20
    for bad in (ws.Limits(memory_mb=0), ws.Limits(max_processes=-1)):
        with pytest.raises(ValueError):
            ws.limit_info(bad)


def test_ui_restrictions_cover_the_contract():
    for flag in (ws.JOB_OBJECT_UILIMIT_DESKTOP, ws.JOB_OBJECT_UILIMIT_GLOBALATOMS,
                 ws.JOB_OBJECT_UILIMIT_READCLIPBOARD, ws.JOB_OBJECT_UILIMIT_WRITECLIPBOARD,
                 ws.JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS, ws.JOB_OBJECT_UILIMIT_EXITWINDOWS,
                 ws.JOB_OBJECT_UILIMIT_HANDLES):
        assert ws.UI_RESTRICTIONS & flag


def test_structures_have_64_bit_windows_sizes():
    sizes = {ws.JOBOBJECT_BASIC_LIMIT_INFORMATION: 64,
             ws.JOBOBJECT_EXTENDED_LIMIT_INFORMATION: 144, ws.STARTUPINFOW: 104,
             ws.STARTUPINFOEXW: 112, ws.PROCESS_INFORMATION: 24, ws.SECURITY_CAPABILITIES: 24,
             ws.TRUSTEE_W: 32, ws.EXPLICIT_ACCESS_W: 48, ws.SOCKADDR_UN: 110}
    for struct, size in sizes.items():
        assert ctypes.sizeof(struct) == size, struct.__name__
    assert ws.JOBOBJECT_EXTENDED_LIMIT_INFORMATION.JobMemoryLimit.offset == 120
    assert ws.STARTUPINFOEXW.lpAttributeList.offset == 104


def test_command_line_quoting():
    argv = [r"C:\Program Files\Python\python.exe", "-c", 'print("hi")', "", r"a\b\\", "x y\\"]
    line = ws.command_line(argv)
    assert line == subprocess.list2cmdline(argv)
    assert line.startswith('"C:\\Program Files\\Python\\python.exe" -c ')
    assert '""' in line                                # the empty argument survives
    assert line.endswith('"x y\\\\"')                  # trailing backslash before the quote
    with pytest.raises(ValueError):
        ws.command_line([])
    with pytest.raises(ValueError):
        ws.command_line(["a\0b"])


def test_env_block():
    assert ws.env_block({}) == "\0"
    block = ws.env_block({"b": "2", "A": "1", "SystemRoot": r"C:\Windows"})
    assert block == "A=1\0b=2\0SystemRoot=C:\\Windows\0\0"
    for bad in ({"": "x"}, {"A=B": "x"}, {"A": "x\0y"}):
        with pytest.raises(ValueError):
            ws.env_block(bad)


def test_start_needs_localappdata():
    # Windows refuses an AppContainer start without it (ERROR_ENVVAR_NOT_FOUND, seen on a real
    # Windows 11 PC); start says so before it touches Windows, on any platform.
    c = ws.Container(name="haskap.jail.00", sid="S-1-15-2-1")
    for env in ({}, {"SystemRoot": r"C:\Windows", "TEMP": r"C:\t"}):
        with pytest.raises(ValueError, match="LOCALAPPDATA"):
            ws.start(["python.exe"], container=c, cwd=r"C:\t", env=env, limits=ws.Limits(),
                     job_name="Local\\haskap.jail.00")


def _all_pass():
    return {key: {"ok": True, "detail": ""} for key, _ in ws.CONTROLS}


def test_verdict_names_the_first_failure():
    assert ws.verdict(_all_pass()) == (True, "")
    assert len(ws.CONTROLS) == 10
    results = _all_pass()
    results["internet"] = {"ok": False, "detail": "connected to 1.1.1.1:443"}
    results["unix_socket"] = {"ok": False, "detail": "connect failed"}
    ok, reason = ws.verdict(results)
    assert not ok
    assert "internet" in reason and "1.1.1.1" in reason and "Unix socket" not in reason
    results = _all_pass()
    del results["kill_tree"]
    ok, reason = ws.verdict(results)
    assert not ok and "did not end a program" in reason and "not reported" in reason
    results = _all_pass()
    results["secret"] = {"ok": "yes"}                  # anything but True fails
    assert ws.verdict(results)[0] is False
    assert ws.verdict({})[1].startswith("the Windows sandbox is not safe here: a sandboxed "
                                        "program could read a file of yours")


def test_available_never_raises(monkeypatch):
    monkeypatch.setattr(ws, "problem", lambda: "")

    def broken():
        raise RuntimeError("CreateAppContainerProfile failed: not implemented")

    monkeypatch.setattr(ws, "_probe", broken)
    ok, reason = ws.available()
    assert not ok and "could not run" in reason and "CreateAppContainerProfile" in reason

    def stopped():
        raise ws._ProbeFailed("the check program did not report (exit code 1)")

    monkeypatch.setattr(ws, "_probe", stopped)
    assert ws.available() == (False, ("the Windows sandbox check could not run: the check "
                                     "program did not report (exit code 1)"))

    results = _all_pass()
    results["own_loopback"] = {"ok": False, "detail": "WinError 10013"}
    monkeypatch.setattr(ws, "_probe", lambda: results)
    ok, reason = ws.available()
    assert not ok and "connect to itself" in reason and "10013" in reason
    monkeypatch.setattr(ws, "_probe", _all_pass)
    assert ws.available() == (True, "")
    monkeypatch.setattr(ws, "problem", lambda: "Windows sandboxing needs Windows 10")
    monkeypatch.setattr(ws, "_probe", broken)
    assert ws.available() == (False, "Windows sandboxing needs Windows 10")


def test_probe_script_compiles_and_reports_every_control():
    compile(ws.PROBE_SCRIPT, "probe.py", "exec")
    for key, _ in ws.CONTROLS:
        assert f'run("{key}"' in ws.PROBE_SCRIPT


def test_rebuilt_records_need_only_their_fields():
    # The launcher's ledger rebuilds these from plain values (windows_launch.undo_ledger).
    g = ws.Grant(path=r"C:\x", sid="S-1-15-2-1", access="read")
    c = ws.Container(name="haskap.jail.00", sid="")
    assert (g.path, c.name) == (r"C:\x", "haskap.jail.00")
    assert ws.job_name_for(c) == "Local\\haskap.jail.00"
