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
import os
import subprocess
import sys

import pytest

from harness.runtime import windows_sandbox as ws

pytestmark = pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8,
                                reason="structure sizes are those of 64-bit Windows")


def test_imports_and_refuses_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    importlib.reload(ws)
    try:
        assert ws.problem() == "Windows sandboxing is only on Windows"
        assert ws.available() == (False, "Windows sandboxing is only on Windows")
        with pytest.raises(ws.WindowsSandboxError):
            ws._api()
        assert ws.process_alive(1) is False
        assert ws.sweep() == 0
        assert issubclass(ws.WindowsSandboxError, OSError)
    finally:
        # This platform's module again: its structures and the bindings made from them are
        # one set (putting back only the old bindings would leave them expecting the
        # structures from before the reload, and every later call on Windows would fail).
        monkeypatch.undo()
        importlib.reload(ws)


def test_ace_plan_read_write_use():
    read = ws.ace_plan("read", True)
    assert read.mode == ws.GRANT_ACCESS and read.ace_type == ws.ACCESS_ALLOWED_ACE_TYPE
    assert read.mask == 0x1200A9                      # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
    assert read.inheritance == 0x3                    # object + container inherit
    write = ws.ace_plan("write", True)
    assert write.mask & read.mask == read.mask
    assert write.mask & ws.FILE_GENERIC_WRITE == ws.FILE_GENERIC_WRITE
    assert write.mask & ws.DELETE and not write.mask & ws.FILE_DELETE_CHILD
    use = ws.ace_plan("use", False)
    assert use.mode == ws.GRANT_ACCESS and use.inheritance == ws.NO_INHERITANCE
    assert use.mask & ws.FILE_GENERIC_WRITE == ws.FILE_GENERIC_WRITE
    assert not use.mask & (ws.DELETE | ws.FILE_DELETE_CHILD)
    assert ws.ace_plan("read", False).inheritance == ws.NO_INHERITANCE
    # A listing-only folder: its names and attributes, nothing it holds, this folder alone.
    listed = ws.ace_plan("list", True)
    assert listed.mask == ws.FILE_LIST_DIRECTORY | ws.FILE_READ_ATTRIBUTES | ws.SYNCHRONIZE
    assert listed.inheritance == ws.NO_INHERITANCE
    for plan in (read, write, use):                   # never unmapped GENERIC_* bits
        assert plan.mask & 0xF0000000 == 0
    # Taking access away is never a deny entry: Windows does not apply one naming an
    # AppContainer (seen on a real Windows 11 PC), so those accesses have no single ACE.
    for access in ("execute", *ws.PROTECTING):
        with pytest.raises(ValueError):
            ws.ace_plan(access, True)


# What the container held on a folder inside a writable grant: the write ACE, inherited.
WRITE_HELD = [(ws.ace_plan("write", True).mask, 0x3 | ws.INHERITED_ACE)]
READ = ws.FILE_GENERIC_READ | ws.FILE_GENERIC_EXECUTE


def test_protected_aces_hide_seal_and_pin():
    assert ws.protected_aces("deny", WRITE_HELD) == []
    # Sealed: reading only, still inherited below, as its own entry.
    assert ws.protected_aces("seal", WRITE_HELD) == [(READ, 0x3)]
    # Pinned: this folder keeps writing but not DELETE; what is inside keeps all of it.
    here, inside = ws.protected_aces("pin", WRITE_HELD)
    assert here[1] == ws.NO_INHERITANCE
    assert not here[0] & (ws.DELETE | ws.FILE_DELETE_CHILD)
    assert here[0] & ws.FILE_GENERIC_WRITE == ws.FILE_GENERIC_WRITE
    assert inside == (WRITE_HELD[0][0], 0x3 | ws.INHERIT_ONLY_ACE)
    # Nothing held, nothing given; an inherit-only entry does not reach the folder itself.
    for access in ws.PROTECTING:
        assert ws.protected_aces(access, []) == []
    only_below = [(WRITE_HELD[0][0], 0x3 | ws.INHERIT_ONLY_ACE)]
    assert ws.protected_aces("pin", only_below) == only_below
    with pytest.raises(ValueError):
        ws.protected_aces("read", WRITE_HELD)
    for access in ws.PROTECTING:                       # only ever allow entries, all mapped
        for mask, flags in ws.protected_aces(access, WRITE_HELD):
            assert mask & 0xF0000000 == 0 and not flags & ws.INHERITED_ACE


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_a_protecting_grant_needs_what_it_restores(tmp_path):
    g = ws.Grant(path=str(tmp_path), sid="S-1-15-2-1", access="seal")
    with pytest.raises(ValueError, match="restore"):
        g.revoke()
    ws.Grant(path=str(tmp_path / "gone"), sid="S-1-15-2-1", access="deny").revoke()
    assert ws.restore_point(str(tmp_path), "read") == ""
    assert ws.restore_point(str(tmp_path / "gone"), "deny") == ""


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
    # A person's command for cmd.exe reaches it as written, quoted whole (untrusted.shell_argv).
    cmd = r"C:\Windows\System32\cmd.exe"
    assert ws.command_line([cmd, "/d", "/s", "/c", 'pytest -k "a or b"']) == (
        cmd + ' /d /s /c "pytest -k "a or b""')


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
    assert len(ws.CONTROLS) == 11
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


def test_ledger_undo_restores_what_a_protecting_grant_replaced(tmp_path, monkeypatch):
    # A launcher killed mid-run leaves its ledger; undoing it must put back the access list a
    # "deny", "seal" or "pin" replaced, which the ledger recorded before the change was made.
    from harness.runtime import windows_launch
    ledger = windows_launch.Ledger(tmp_path / "ledger.json")
    ledger.container("haskap.jail.00")
    ledger.grant(r"C:\work", "S-1-15-2-1", "write")
    ledger.grant(r"C:\work\hooks", "S-1-15-2-1", "seal", "D:AI(A;OICIID;FA;;;SY)")
    undone = []
    monkeypatch.setattr(ws.Grant, "revoke", lambda self: undone.append(self))
    monkeypatch.setattr(ws.Container, "delete", lambda self: None)
    assert windows_launch.undo_ledger(tmp_path / "ledger.json")
    assert [(g.path, g.access, g.before) for g in undone] == [
        (r"C:\work\hooks", "seal", "D:AI(A;OICIID;FA;;;SY)"), (r"C:\work", "write", "")]
    assert not (tmp_path / "ledger.json").exists()


def test_rebuilt_records_need_only_their_fields():
    # The launcher's ledger rebuilds these from plain values (windows_launch.undo_ledger).
    g = ws.Grant(path=r"C:\x", sid="S-1-15-2-1", access="read")
    c = ws.Container(name="haskap.jail.00", sid="")
    assert (g.path, c.name) == (r"C:\x", "haskap.jail.00")
    assert ws.job_name_for(c) == "Local\\haskap.jail.00"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_grants_and_revokes_at_once_on_one_folder_keep_every_entry(tmp_path):
    import threading

    # Jails starting and ending together are given the same folders (Haskap's own, the
    # interpreter's): each change reads the folder's list and writes it back, so without one
    # change at a time an entry written meanwhile was lost (seen as a jail's "Permission
    # denied" on Haskap's own forwarder while other jails ran).
    sids = [f"S-1-15-2-1-2-3-4-5-6-{n}" for n in range(8)]
    gate = threading.Barrier(len(sids))
    made: list = []

    def give(sid):
        gate.wait()
        made.append(ws.grant(str(tmp_path), sid, "read"))

    def take(g):
        gate.wait()
        g.revoke()

    for work, items in ((give, sids), (take, None)):
        threads = [threading.Thread(target=work, args=(x,)) for x in (items or list(made))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        listed = ws.dacl_sddl(str(tmp_path))
        assert [s for s in sids if s in listed] == (sids if work is give else [])
    with ws.one_change(), ws.one_change():
        pass


# A run's display on Windows is a desktop of its launch's own: its access list lets in this
# user, SYSTEM and the launch's container alone, nothing inherited.
def test_a_desktop_lets_in_only_the_user_system_and_its_container():
    sddl = ws.desktop_sddl("S-1-15-2-1-2-3", "S-1-5-21-9")
    assert sddl == "D:P(A;;GA;;;S-1-5-21-9)(A;;GA;;;SY)(A;;GA;;;S-1-15-2-1-2-3)"


# What a program with a window does on its desktop: says which desktop it is on, makes a window
# with an OpenGL context (as Blender and Godot do), names the renderer, then keeps the window
# for a few seconds while the test looks for it from this desktop.
_DESKTOP_PROBE = r'''
import ctypes, ctypes.wintypes as W, json, sys, time
u, g, gl, k = (ctypes.WinDLL(n, use_last_error=True) for n in ("user32", "gdi32", "opengl32",
                                                                "kernel32"))
P = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
u.DefWindowProcW.restype, u.DefWindowProcW.argtypes = ctypes.c_ssize_t, [W.HWND, W.UINT,
                                                                        W.WPARAM, W.LPARAM]
class C(ctypes.Structure):
    _fields_ = [("s", W.UINT), ("p", P), ("a", ctypes.c_int), ("b", ctypes.c_int),
                ("i", W.HINSTANCE), ("ic", W.HICON), ("cu", W.HANDLE), ("br", W.HBRUSH),
                ("m", W.LPCWSTR), ("n", W.LPCWSTR)]
class F(ctypes.Structure):
    _fields_ = ([("size", W.WORD), ("ver", W.WORD), ("flags", W.DWORD), ("type", ctypes.c_ubyte),
                 ("color", ctypes.c_ubyte)] + [(f"r{i}", ctypes.c_ubyte) for i in range(13)]
                + [("depth", ctypes.c_ubyte), ("x", ctypes.c_ubyte * 5),
                   ("y", W.DWORD * 3)])
proc = P(lambda h, m, w, l: u.DefWindowProcW(h, m, w, l))
inst = k.GetModuleHandleW(None)
u.RegisterClassW(ctypes.byref(C(p=proc, i=inst, n=sys.argv[1])))
u.CreateWindowExW.restype = W.HWND
u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD] + [ctypes.c_int] * 4 + [
    W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
hwnd = u.CreateWindowExW(0, sys.argv[1], sys.argv[1], 0x10CF0000, 0, 0, 320, 240, None, None,
                         inst, None)
u.GetDC.restype, u.GetDC.argtypes = W.HDC, [W.HWND]
dc = u.GetDC(hwnd)
f = F(size=ctypes.sizeof(F), ver=1, flags=0x25, color=32, depth=24)
g.ChoosePixelFormat.argtypes = [W.HDC, ctypes.c_void_p]
g.SetPixelFormat.argtypes = [W.HDC, ctypes.c_int, ctypes.c_void_p]
g.SetPixelFormat(dc, g.ChoosePixelFormat(dc, ctypes.byref(f)), ctypes.byref(f))
gl.wglCreateContext.restype, gl.wglCreateContext.argtypes = ctypes.c_void_p, [W.HDC]
gl.wglMakeCurrent.argtypes = [W.HDC, ctypes.c_void_p]
made = gl.wglMakeCurrent(dc, gl.wglCreateContext(dc))
gl.glGetString.restype = ctypes.c_char_p
renderer = (gl.glGetString(0x1F01) or b"").decode()
name = ctypes.create_unicode_buffer(256)
u.GetUserObjectInformationW(u.GetThreadDesktop(k.GetCurrentThreadId()), 2, name, 512, None)
print(json.dumps({"desktop": name.value, "window": bool(hwnd), "gl": bool(made),
                  "renderer": renderer}), flush=True)
time.sleep(8)
'''


# The real thing: a program in an AppContainer started on a desktop of its own runs there,
# makes its window with an OpenGL context, and that window is not on this (the person's)
# desktop; the desktop goes with its last handle.
@pytest.mark.skipif(sys.platform != "win32" or bool(ws.problem()), reason="Windows' sandbox")
def test_a_program_with_a_window_runs_on_a_desktop_of_its_own(tmp_path):
    import json
    import msvcrt
    import secrets
    import time

    py = os.path.realpath(sys._base_executable)
    ws.share_with_containers(os.path.dirname(py))
    work = tmp_path / "work"
    work.mkdir()
    (work / "probe.py").write_text(_DESKTOP_PROBE, encoding="utf-8")
    name = "haskap.jail.test" + secrets.token_hex(6)
    container = ws.new_container(name)
    grant = ws.grant(str(work), container.sid, "write")
    desktop = ws.new_desktop(name, container.sid)
    out_path = work / "out.txt"
    cls = "HaskapProbe" + secrets.token_hex(4)
    try:
        assert desktop.path == f"{ws.window_station()}\\{name}"
        with open(out_path, "wb") as out:
            started = ws.start([py, "-I", str(work / "probe.py"), cls], container=container,
                               cwd=str(work), env={"LOCALAPPDATA": str(work),
                                                   "SystemRoot": os.environ["SystemRoot"]},
                               limits=ws.Limits(), job_name="Local\\" + name,
                               stdout=msvcrt.get_osfhandle(out.fileno()),
                               stderr=msvcrt.get_osfhandle(out.fileno()), desktop=desktop.path)
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and b"desktop" not in out_path.read_bytes():
                time.sleep(0.25)
            said = json.loads(out_path.read_text(encoding="utf-8").splitlines()[-1])
            # Its window exists, but not on this desktop: nothing here can find it.
            user32 = ctypes.WinDLL("user32")
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            assert not user32.FindWindowW(cls, None)
            assert started.wait(60) == 0
        finally:
            started.close()
        assert said["desktop"] == name and said["window"] and said["gl"], said
        assert said["renderer"], said
    finally:
        desktop.close()
        grant.revoke()
        container.delete()
