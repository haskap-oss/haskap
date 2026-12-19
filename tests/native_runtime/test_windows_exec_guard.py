# tests/native_runtime/test_windows_exec_guard.py
# Purpose: The exec check on Windows (harness.runtime.windows_exec_guard): every program a
#   jail starts is held before it runs and decided on; a refused one never runs; one started out
#   of the check's sight ends the jail; a handle closed that is not one fails as it does
#   undebugged; and the commands are read as on Linux (a shell's script, else the program's
#   name and arguments). The real ones run Python in a real AppContainer.

from __future__ import annotations

import base64
import ctypes
import os
import platform
import shutil
import sys
import tempfile
import threading
import time

import pytest

from harness.runtime import execve_guard
from harness.runtime import windows_exec_guard as weg

windows = pytest.mark.skipif(sys.platform != "win32", reason="the Windows exec check")


def test_names_are_classified_without_exe_and_case():
    assert weg.plain_name(r"C:\Python\Python.EXE") == "python"
    assert weg.plain_name("git.com") == "git"
    assert weg.plain_name("/x/run.py") == "run.py"


def test_windows_shells_scripts_are_what_is_checked():
    assert weg.windows_script("cmd", ["cmd.exe", "/d", "/s", "/c", "del /q x & echo y"]) == \
        "del /q x & echo y"
    assert weg.windows_script("cmd", ["cmd.exe", "/K", "dir"]) == "dir"
    assert weg.windows_script("cmd", ["cmd.exe"]) is None
    # Its switches run together, or the command glued to /c, as cmd itself reads them.
    assert weg.windows_script("cmd", ["cmd.exe", "/cdel", "/q", "x"]) == "del /q x"
    assert weg.windows_script("cmd", ["cmd.exe", "/d/s/c", "curl http://x"]) == "curl http://x"
    assert weg.windows_script("cmd", ["cmd.exe", "/Q/Kdir"]) == "dir"
    assert weg.windows_script("cmd", ["cmd.exe", "/d", "/q"]) is None
    assert weg.windows_script("powershell", ["powershell.exe", "-NoProfile", "-Command",
                                             "Remove-Item", "-Recurse", "x"]) == \
        "Remove-Item -Recurse x"
    encoded = base64.b64encode("iwr http://x".encode("utf-16-le")).decode()
    assert weg.windows_script("pwsh", ["pwsh", "-ec", encoded]) == "iwr http://x"
    assert weg.windows_script("pwsh", ["pwsh", "-File", "a.ps1"]) is None
    assert weg.windows_script("python", ["python", "-c", "x"]) is None


def test_the_command_decided_on_is_a_hooks_command():
    g = weg.WindowsExecGuard(enforce=False)
    assert g._command_of("busybox", [r"C:\t\busybox.exe", "sh", "-c", "rm -rf x"]) == "rm -rf x"
    assert g._command_of("busybox", [r"C:\t\busybox.exe", "ls", "-la"]) == "ls -la"
    assert g._command_of("cmd", ["cmd.exe", "/c", "curl http://x"]) == "curl http://x"
    assert g._command_of("python", [r"C:\P\python.exe", "-c", "print(1)"]) == \
        "python -c 'print(1)'"
    prog = weg._Program(r"C:\P\Python.exe")
    prog.real = r"C:\P\python3.12.exe"
    assert g._names(prog, [r"C:\P\Python.exe", "-V"]) == ["python3.12", "python", "python"]


def test_a_decision_is_the_linux_guards_decision():
    asked = []

    def decide(command, cwd):
        asked.append((command, cwd))
        return "FORBIDDEN" not in command, "no" if "FORBIDDEN" in command else "fine"

    g = weg.WindowsExecGuard(decide=decide)
    prog = weg._Program(r"C:\P\python.exe")
    ok = g._decide(prog, [r"C:\P\python.exe", "-c", "1", "http://a"], r"C:\w", 7)
    no = g._decide(prog, [r"C:\P\python.exe", "-c", "1", "http://FORBIDDEN"], r"C:\w", 7)
    plain = g._decide(prog, [r"C:\P\python.exe", "-V"], r"C:\w", 7)
    assert ok[:3] == (True, "fine", "service") and no[:3] == (False, "no", "service")
    assert plain[0] and plain[2] == "classify"
    assert asked == [("python -c 1 http://a", r"C:\w"), ("python -c 1 http://FORBIDDEN", r"C:\w")]
    assert isinstance(g, execve_guard.Decisions)


# ---- In a real AppContainer ----

PARENT = r'''
import subprocess, sys, time
exe = sys.executable
mode = sys.argv[1]
if mode == "both":
    r = subprocess.run([exe, "-c", "print('ALLOWED RAN')", "http://fine"])
    print("allowed exit", r.returncode, flush=True)
    r = subprocess.run([exe, "-c", "print('REFUSED RAN')", "http://FORBIDDEN"])
    print("refused exit", r.returncode, flush=True)
elif mode == "badhandle":
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    try:
        print("closed", k.CloseHandle(0x1234), ctypes.get_last_error(), flush=True)
    except OSError as e:
        print("raised", e, flush=True)
    # (_winapi calls CloseHandle with no handler of its own around it, as cmd.exe does.)
    r = subprocess.run([exe, "-c", "import _winapi\ntry:\n    _winapi.CloseHandle(0x1234)\n"
                        "except OSError as e:\n    print('failed', e.winerror, flush=True)\n"
                        "    raise SystemExit(3)"])
    print("child exit", r.returncode, flush=True)
elif mode == "breakpoint":
    # (A program's own breakpoint, as a failed check raises one: int3.)
    r = subprocess.run([exe, "-c", "import ctypes\nctypes.windll.kernel32.DebugBreak()\n"
                        "print('past', flush=True)"])
    print("child exit", hex(r.returncode & 0xFFFFFFFF), flush=True)
elif mode == "plain":
    r = subprocess.run([exe, "-c", "print('PLAIN RAN')"])
    print("plain exit", r.returncode, flush=True)
    r = subprocess.run([exe, "-c", "print('ASKED RAN')", "http://needs-the-service"])
    print("asked exit", r.returncode, flush=True)
elif mode == "slow":
    t = time.time()
    a = subprocess.Popen([exe, "-c", "print('SLOW RAN')", "http://slow"])
    b = subprocess.Popen([exe, "-c", "print('QUICK RAN')", "http://quick"])
    b.wait()
    print("quick after", round(time.time() - t, 2), flush=True)
    a.wait()
    print("slow after", round(time.time() - t, 2), flush=True)
elif mode == "escape":
    import ctypes
    off = ctypes.c_ulong(0)
    ctypes.windll.ntdll.NtSetInformationProcess(ctypes.c_void_p(-1), 31, ctypes.byref(off), 4)
    r = subprocess.run([exe, "-c", "import time; time.sleep(2); print('ESCAPED RAN')"])
    print("escape exit", r.returncode, flush=True)
'''


def _decide(command, cwd):
    if "http://slow" in command:
        time.sleep(2)
    return "FORBIDDEN" not in command, ("refused for the test" if "FORBIDDEN" in command
                                        else "fine")


# Runs PARENT ``mode`` in a real AppContainer under a guard (enforce, a record).
# Returns: (exit code, its output, the record's rows).
def _jailed(mode: str, *, enforce: bool = True, decide=_decide):
    from harness.runtime import windows_sandbox as ws

    base = tempfile.mkdtemp(prefix="hk-weg-", dir=os.environ.get("LOCALAPPDATA"))
    script = os.path.join(base, "s")
    os.mkdir(script)
    with open(os.path.join(script, "parent.py"), "w", encoding="utf-8") as f:
        f.write(PARENT)
    record = os.path.join(base, "record.jsonl")
    out_path = os.path.join(base, "out.txt")
    container = ws.new_container()
    grants = []
    result = {}
    try:
        exe = getattr(sys, "_base_executable", None) or sys.executable
        for d in dict.fromkeys([os.path.dirname(exe), sys.base_prefix]):
            try:
                ws.share_with_containers(d)
            except ws.WindowsSandboxError:
                pass
            if not ws.readable_by_every_container(d):
                grants.append(ws.grant(d, container.sid, "read"))
        grants.append(ws.grant(script, container.sid, "read"))
        env = {"LOCALAPPDATA": base, "SYSTEMROOT": os.environ["SYSTEMROOT"],
               "PATH": os.path.dirname(exe), "PYTHONIOENCODING": "utf-8",
               weg.NO_DEBUG_HEAP[0]: weg.NO_DEBUG_HEAP[1]}
        argv = [exe, "-I", os.path.join(script, "parent.py"), mode]

        # The debugger is the thread that starts the program, as in the launcher.
        def run() -> None:
            import msvcrt

            guard = weg.WindowsExecGuard(decide=decide, record=record, agent="test",
                                         enforce=enforce, trusted=[argv])
            with open(out_path, "wb") as out:
                h = msvcrt.get_osfhandle(out.fileno())
                started = ws.start(argv, container=container, cwd=script, env=env,
                                   limits=ws.Limits(), job_name=f"Local\\hk-weg-{os.getpid()}-{mode}",
                                   stdout=h, stderr=h, debug=True)
                try:
                    result["code"] = guard.run(started)
                finally:
                    started.close()
                    guard.close()

        t = threading.Thread(target=run)
        t.start()
        t.join(60)
        assert not t.is_alive(), "the guarded jail did not end"
        with open(out_path, encoding="utf-8", errors="replace") as f:
            out = f.read()
        return result.get("code"), out, execve_guard.read_record(record)
    finally:
        for g in grants:
            g.revoke()
        container.delete()
        shutil.rmtree(base, True)


@windows
def test_a_refused_program_never_runs_and_an_allowed_one_does():
    code, out, rows = _jailed("both")
    assert code == 0
    assert "ALLOWED RAN" in out and "allowed exit 0" in out
    assert "REFUSED RAN" not in out
    assert f"refused exit {weg.EXIT_REFUSED}" in out
    assert "was not run (refused by Haskap's exec check): refused for the test" in out
    by = {r["command"]: r for r in rows}
    assert by["python -c 'print('\"'\"'ALLOWED RAN'\"'\"')' http://fine"]["decision"] == "allow"
    refused = [r for r in rows if r["decision"] == "deny"]
    assert len(refused) == 1 and refused[0]["via"] == "service"
    assert refused[0]["program"].lower().endswith("python.exe")
    assert any(r["via"] == "launch" for r in rows)


@windows
def test_a_slow_decision_holds_only_its_own_program():
    code, out, _rows = _jailed("slow")
    assert code == 0 and "SLOW RAN" in out and "QUICK RAN" in out
    quick = float(out.split("quick after")[1].split()[0])
    slow = float(out.split("slow after")[1].split()[0])
    assert quick < 1.5 <= slow, out


@windows
def test_a_program_started_out_of_sight_ends_the_whole_jail():
    code, out, rows = _jailed("escape")
    assert code == weg.EXIT_ESCAPED
    assert "ESCAPED RAN" not in out and "escape exit" not in out
    assert any(r["via"] == "escaped" and r["decision"] == "deny" for r in rows)


# Windows raises an exception in a debugged program alone when it closes a handle that is not
# one: the guard has the call fail as it does undebugged, so a program that goes on (cmd.exe at
# its end) exits with its own code, not with the exception's (Claude Code read "Exit code 8").
@windows
def test_a_handle_closed_that_is_not_one_fails_as_it_does_undebugged():
    code, out, _rows = _jailed("badhandle")
    assert code == 0, out
    assert "closed 0 6" in out and "raised" not in out, out
    assert "failed 6" in out and "child exit 3" in out, out


# A program's own breakpoint ends it as it would undebugged (STATUS_BREAKPOINT), never stepped
# over: only the loader's, once per process at its start, is the debugger's.
@windows
def test_a_programs_own_breakpoint_ends_it_as_it_does_undebugged():
    code, out, _rows = _jailed("breakpoint")
    assert code == 0, out
    assert "past" not in out and "child exit 0x80000003" in out, out


# The loader's breakpoint (and WOW64's) is taken once per process, at its first chance; a second
# one of the same process, or one at its second chance, is the program's own.
@windows
def test_only_each_processs_first_loader_breakpoint_is_the_debuggers():
    def record(code):
        r = weg._ExcRecord()
        r.code, r.address = code, 0x1000
        return r

    seen: set = set()
    assert weg._loader_break(record(0x80000003), 1, 7, seen)
    assert not weg._loader_break(record(0x80000003), 1, 7, seen)
    assert weg._loader_break(record(0x4000001F), 1, 7, seen)
    assert not weg._loader_break(record(0x4000001F), 1, 7, seen)
    assert weg._loader_break(record(0x80000003), 1, 8, seen)
    assert not weg._loader_break(record(0x80000003), 0, 9, seen)
    assert not weg._loader_break(record(0xC0000005), 1, 10, seen)


# Only that exception, only at its first chance, and only as Windows raises it (from ntdll): one
# a program raises itself, or any other, is still passed back unhandled.
@windows
def test_only_the_exceptions_windows_raises_for_a_debugger_are_continued():
    low, high = weg._ntdll_span()
    k = ctypes.WinDLL("kernel32")
    k.GetModuleHandleW.restype = ctypes.c_void_p
    kernelbase = k.GetModuleHandleW("kernelbase.dll")
    assert low < high and not low <= kernelbase < high

    def record(code, address):
        r = weg._ExcRecord()
        r.code, r.address = code, address
        return r

    inside = low + 0x1000
    assert weg._debugger_only(record(0xC0000008, inside), 1)
    assert weg._debugger_only(record(0xC0000235, inside), 1)
    assert not weg._debugger_only(record(0xC0000008, inside), 0)
    assert not weg._debugger_only(record(0xC0000008, kernelbase + 0x1000), 1)
    assert not weg._debugger_only(record(0xC0000005, inside), 1)


@windows
def test_in_audit_mode_nothing_is_refused_and_everything_is_recorded():
    code, out, rows = _jailed("both", enforce=False)
    assert code == 0 and "ALLOWED RAN" in out and "REFUSED RAN" in out
    # As on Linux, audit mode asks no one: what the service would have been asked says so.
    would = {r["command"].split()[-1] for r in rows if r.get("would") == "ask"}
    assert would == {"http://fine", "http://FORBIDDEN"}
    assert all(r["decision"] == "allow" for r in rows)


@windows
def test_this_pc_can_run_it():
    assert weg.problem() == ""


@windows
def test_the_launcher_checks_every_program_when_its_plan_asks(tmp_path):
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "parent.py").write_text(PARENT, encoding="utf-8")
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, [exe, "-I", str(work / "parent.py"), "plain"], python=exe)
    record = tmp_path / "record.jsonl"
    # No risk service: what the deterministic step passes runs, anything else is refused.
    made.plan["exec_check"] = {"enforce": True, "record": str(record), "risk": "",
                               "agent": "test"}
    r, w = os.pipe()
    try:
        # The jail's own environment (its home, temporary folder, LOCALAPPDATA), as the broker
        # sends it.
        os.write(w, json.dumps(made.rewrite_env({"PYTHONIOENCODING": "utf-8"})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
    assert proc.returncode == 0, out
    assert "PLAIN RAN" in out and "plain exit 0" in out
    assert "ASKED RAN" not in out and f"asked exit {weg.EXIT_REFUSED}" in out
    assert "Haskap's safety check is not reachable for this entry" in out
    rows = execve_guard.read_record(record)
    assert [r["via"] for r in rows if r["decision"] == "deny"] == ["no-service"]
    assert {"launch", "classify"} <= {r["via"] for r in rows if r["decision"] == "allow"}


# A program that names its pipes as any Windows program does (not under LOCAL, as a program in
# an AppContainer must), and starts another that does the same and opens its parent's.
PIPES = r'''
import ctypes, subprocess, sys
from ctypes import wintypes as w
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateNamedPipeW.restype = k.CreateFileW.restype = w.HANDLE
BAD = w.HANDLE(-1).value

def make(name):
    h = k.CreateNamedPipeW(w.LPCWSTR(name), 3, 0, 4, 4096, 4096, 0, None)
    return "made" if h not in (None, BAD) else f"refused {ctypes.get_last_error()}"

def join(name):
    h = k.CreateFileW(w.LPCWSTR(name), 0xC0000000, 0, None, 3, 0, None)
    return "opened" if h not in (None, BAD) else f"not opened {ctypes.get_last_error()}"

# A pipe with an access list that names only its owner and SYSTEM, as some runtimes make theirs.
def make_private(name):
    sd = ctypes.c_void_p()
    ctypes.WinDLL("advapi32").ConvertStringSecurityDescriptorToSecurityDescriptorW(
        w.LPCWSTR("D:P(A;;FA;;;OW)(A;;FA;;;SY)"), 1, ctypes.byref(sd), None)
    sa = (ctypes.c_void_p * 3)(24, sd.value, 0)
    h = k.CreateNamedPipeW(w.LPCWSTR(name), 3, 0, 4, 4096, 4096, 0, sa)
    return "made" if h not in (None, BAD) else f"refused {ctypes.get_last_error()}"

# Opens the folder of all pipes as Rust's library does, to make nameless pipes in.
def folder(name="\\??\\PIPE\\"):
    text = ctypes.create_unicode_buffer(name)
    n = 2 * len(name)
    string = (ctypes.c_void_p * 2)(n | (n + 2) << 16, ctypes.addressof(text))
    attributes = (ctypes.c_void_p * 6)(48, None, ctypes.addressof(string), 0, None, None)
    h, io = w.HANDLE(), (ctypes.c_void_p * 2)()
    status = ctypes.WinDLL("ntdll").NtOpenFile(
        ctypes.byref(h), w.DWORD(0x80100000), attributes, io, w.DWORD(3), w.DWORD(0x20))
    return "opened" if status == 0 else f"not opened {status & 0xFFFFFFFF:x}"

own, outside = r"\\.\pipe\hx-own-" + sys.argv[2], sys.argv[3]
if sys.argv[1] == "parent":
    print("private", make_private(own + "-p"), join(own + "-p"), flush=True)
    print("folder", folder(), flush=True)
    print("parent", make(own), join(own), flush=True)
    print("long name", make("\\\\?\\pipe\\uv\\" + sys.argv[2]), flush=True)
    print("local", make(r"\\.\pipe\LOCAL\hx-" + sys.argv[2]), flush=True)
    make(own)
    sys.exit(subprocess.run([sys.executable, "-I", __file__, "child", *sys.argv[2:]]).returncode)
print("child", make(own + "-c"), join(own + "-c"), flush=True)
print("child to parent", join(own), flush=True)
print("outside", join(outside), flush=True)
with open("nul", "w") as f:
    print("nul", f.write("x"), flush=True)
'''


# With pipe names of its own (manifest sandbox.windows_pipes, plan "pipe_names") every program of the
#   launch makes and opens pipes by whatever name, with and without the exec check, one with an
#   access list of its own too, and opens the folder nameless ones are made in; none reaches a
#   pipe outside its container. Without, each name outside LOCAL is refused.
@windows
@pytest.mark.parametrize("given, checked", [(True, False), (True, True), (False, False)])
def test_a_launchs_programs_name_their_pipes_as_they_like(tmp_path, given, checked):
    import ctypes
    import json
    import subprocess
    from ctypes import wintypes
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "pipes.py").write_text(PIPES, encoding="utf-8")
    tag = f"{os.getpid()}-{tmp_path.name}"
    outside = rf"\\.\pipe\hx-outside-{tag}"
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateNamedPipeW.restype = wintypes.HANDLE
    theirs = k.CreateNamedPipeW(wintypes.LPCWSTR(outside), 3, 0, 4, 4096, 4096, 0, None)
    assert theirs not in (None, wintypes.HANDLE(-1).value)
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(
        layout, [exe, "-I", str(work / "pipes.py"), "parent", tag, outside], python=exe)
    if given:
        made.plan["pipe_names"] = True
    record = tmp_path / "record.jsonl"
    if checked:
        made.plan["exec_check"] = {"enforce": True, "record": str(record), "risk": "",
                                   "agent": "test"}
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({"PYTHONIOENCODING": "utf-8"})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
        k.CloseHandle(wintypes.HANDLE(theirs))
    assert proc.returncode == 0, out
    said = [line.strip() for line in out.splitlines()]
    assert "local made" in said and "nul 1" in said, out
    if given:
        assert {"parent made opened", "long name made", "child made opened",
                "child to parent opened", "private made opened", "folder opened"} <= set(said), out
    else:
        assert "parent refused 5 not opened 2" in said and "long name refused 5" in said, out
    assert any(line.startswith("outside not opened") for line in said), out
    if checked:
        rows = execve_guard.read_record(record)
        assert {"launch", "classify"} <= {r["via"] for r in rows if r["decision"] == "allow"}


ABOVE = r'''
import ctypes, os, subprocess, sys
from ctypes import wintypes as w

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.CreateFileW.restype = w.HANDLE

# Lists a folder as FindFirstFile does (NtOpenFile), and opens it as Go and Node do to read it
# (CreateFile: NtCreateFile).
def look(path):
    try:
        listed = "listed " + ",".join(sorted(os.listdir(path)))
    except OSError as exc:
        listed = f"refused {exc.winerror}"
    h = k.CreateFileW(path, 0x80000000, 7, None, 3, 0x02000000, None)
    if h in (None, w.HANDLE(-1).value):
        return f"{listed} open refused {ctypes.get_last_error()}"
    # Where Windows says the handle is (GetFinalPathNameByHandle), as a program that checks each
    # folder on the way to a place asks: its DOS name and its device's.
    named = []
    for flags in (0, 2):
        got = ctypes.create_unicode_buffer(1024)
        n = k.GetFinalPathNameByHandleW(w.HANDLE(h), got, 1024, flags)
        named.append(got.value if n else f"refused {ctypes.get_last_error()}")
    print(sys.argv[1], "named", path, "|", " | ".join(named), flush=True)
    k.CloseHandle(w.HANDLE(h))
    return f"{listed} opened"

for name, path in zip(("work", "above", "root", "beside", "file"), sys.argv[2:]):
    print(sys.argv[1], name, look(path), flush=True)
# The folder above's attributes, asked for by its name (NtQueryAttributesFile and
# NtQueryFullAttributesFile, as git's lstat asks).
k.GetFileAttributesW.restype = w.DWORD
a = k.GetFileAttributesW(sys.argv[3])
one = "directory" if a != 0xFFFFFFFF and a & 0x10 else f"refused {ctypes.get_last_error()}"
data = ctypes.create_string_buffer(36)
two = ("directory" if k.GetFileAttributesExW(sys.argv[3], 0, data) and data.raw[0] & 0x10
       else f"refused {ctypes.get_last_error()}")
print(sys.argv[1], "above attrs", one, two, flush=True)
# A folder's name as it is written, found by searching the folder above for it (FindFirstFile on
# the folder's own name, as LibreOffice and GetLongPathName do).
k.GetLongPathNameW.restype = w.DWORD
got = ctypes.create_unicode_buffer(1024)
n = k.GetLongPathNameW(sys.argv[2].upper(), got, 1024)
print(sys.argv[1], "long name", got.value if n else f"refused {ctypes.get_last_error()}", flush=True)
if sys.argv[1] == "parent":
    sys.exit(subprocess.run([sys.executable, "-I", __file__, "child", *sys.argv[2:]]).returncode)
'''


# With the folders above its places listed (manifest sandbox.windows_lists_above, WinJail
#   .lists_above) every program of the launch lists each folder on the way to them as holding
#   the way down alone, both ways Windows programs open a folder to list it, with and without
#   pipe names of its own (whose code shares NtOpenFile's place), and finds a folder's name as
#   it is written; a folder off the way and a file there are refused as before. Without, each
#   folder above is refused. ``stock``: the folder above is one whose access list its owner may
#   not change, so no container may even look at it, as a PC's own C:\ and C:\Users are.
@windows
@pytest.mark.parametrize("given, pipes, stock", [
    (True, False, False), (True, True, False), (False, False, False), (True, False, True),
    (False, False, True)])
def test_a_launchs_programs_list_the_folders_above_their_places(tmp_path, given, pipes, stock):
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    if stock:
        tmp_path = tmp_path / "stock"
        tmp_path.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "beside").mkdir()
    (tmp_path / "file.txt").write_text("not the jail's", encoding="utf-8")
    (work / "above.py").write_text(ABOVE, encoding="utf-8")
    if stock:
        _owner_may_only_read(tmp_path)
    root = os.path.splitdrive(str(work))[0] + "\\"
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, [exe, "-I", str(work / "above.py"), "parent", str(work),
                                       str(tmp_path), root, str(tmp_path / "beside"),
                                       str(tmp_path / "file.txt")], python=exe)
    if given:
        made.lists_above()
        # (Its tree lets in this user by name, as the folders above do, not OWNER RIGHTS.)
        from harness.runtime.windows_sandbox import dacl_sddl, user_sid

        listed = dacl_sddl(made.plan["way_down"])
        assert user_sid() in listed and ";;;OW)" not in listed, listed
    if pipes:
        made.plan["pipe_names"] = True
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({"PYTHONIOENCODING": "utf-8"})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
    assert proc.returncode == 0, out
    said = {line.strip() for line in out.splitlines()}
    first = Path(os.path.splitdrive(str(work))[1]).parts[1]
    # (Its name as it is written, as this process finds it.)
    import ctypes

    written = ctypes.create_unicode_buffer(1024)
    assert ctypes.windll.kernel32.GetLongPathNameW(str(work).upper(), written, 1024)
    # (Each folder's names, as Windows gives them outside the jail.)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p

    def names(path):
        h = k.CreateFileW(str(path), 0, 7, None, 3, 0x02000000, None)
        got = []
        for flags in (0, 2):
            buf = ctypes.create_unicode_buffer(1024)
            assert k.GetFinalPathNameByHandleW(ctypes.c_void_p(h), buf, 1024, flags)
            got.append(buf.value)
        k.CloseHandle(ctypes.c_void_p(h))
        return " | ".join(got).lower()

    for who in ("parent", "child"):
        assert f"{who} work listed above.py opened" in said, out
        if given:
            # Named where they are, though opened through the jail's tree of the way down.
            for path in (tmp_path, root):
                assert f"{who} named {path} | {names(path)}".lower() in {x.lower() for x in said}, out
            assert {f"{who} above listed work opened", f"{who} above attrs directory directory",
                    f"{who} long name {written.value}"} <= said, out
            assert any(line.startswith(f"{who} root listed ") and line.endswith(" opened")
                       and first in line.split()[3].split(",") for line in said), out
        else:
            assert {f"{who} above refused 5 open refused 5",
                    f"{who} root refused 5 open refused 5"} <= said, out
            assert any(line.startswith(f"{who} above attrs ") and ("refused" in line) == stock
                       for line in said), out
            assert f"{who} long name {written.value}" not in said, out
        assert f"{who} beside refused 5 open refused 5" in said, out
        assert any(line.startswith(f"{who} file refused") and line.endswith("open refused 5")
                   for line in said), out


# Makes ``folder`` one whose access list its owner may no longer change (OWNER RIGHTS: read and
#   list it alone), with no entry for any container, as C:\Users is to an ordinary user: what
#   is in it stays this user's to change.
def _owner_may_only_read(folder) -> None:
    import subprocess

    from harness.runtime.windows_sandbox import ALL_APP_PACKAGES, dacl_sddl

    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                         text=True, check=True).stdout.strip().rsplit(",", 1)[1].strip('"')
    # (Its own entries first taken off: a temporary folder Python makes has OWNER RIGHTS' full
    # control and the Administrators' written in it.)
    for change in (["/inheritance:r"], ["/remove", "*S-1-3-4", "*S-1-5-32-544"],
                   ["/grant", "*S-1-3-4:(RX)", f"*{sid}:(OI)(CI)(IO)(F)", "*S-1-5-18:(OI)(CI)(F)"]):
        subprocess.run(["icacls", str(folder), *change], capture_output=True, check=True)
    # As C:\Users: no container may look at it, and this user may not let one.
    assert ALL_APP_PACKAGES not in dacl_sddl(str(folder))
    let = subprocess.run(["icacls", str(folder), "/grant", f"*{ALL_APP_PACKAGES}:(RA)"],
                         check=False, capture_output=True)
    assert let.returncode != 0


def test_the_code_put_in_ntdlls_place_fits_its_page():
    from harness.runtime import windows_ntdll_calls as nc

    longest = min(nc._SD_AT - nc._TREE_AT, nc._BUF_LEN // 2)
    opened = nc.pipe_folder_code(nc._NAME_AT - nc._OPEN_AT)
    opened += nc.listing_code(1, 0, longest)
    assert len(opened) <= nc._FILE_AT - nc._OPEN_AT
    assert nc._FILE_AT + len(nc.listing_code(1, 0, longest)) <= nc._NAME_AT
    query = nc.listing_code(1, 0, longest, named=1, stack=0)
    assert nc._QUERY_AT + len(query) <= nc._FULL_AT and nc._FULL_AT + len(query) <= nc._INFO_AT
    assert nc._CREATE_AT + len(nc.create_code(1, 0, 0)) <= nc._OPEN_AT
    assert nc._INFO_AT + len(nc.file_name_code(1, 0, 2)) <= nc._OBJECT_AT
    assert nc._OBJECT_AT + len(nc.object_name_code(1, 0, 2, 2)) <= nc._ON_VOLUME_AT


# Calls, in this process, the code put in NtQueryInformationFile's and NtQueryObject's places in a
#   jail's program, as each is called, on handles to the folders of a tree of the way down: each
#   folder in its drive folder is named as the folder it stands for (on its volume, and with its
#   device), its drive folder as the drive itself, in whatever case it was opened; the tree itself,
#   a folder beside its drive folder, and every other answer, are left as they were.
@windows
@pytest.mark.skipif(platform.machine().lower() not in ("amd64", "x86_64"), reason="x64 code")
def test_a_folder_of_the_way_down_is_named_as_the_folder_it_stands_for(tmp_path):
    import ctypes
    import struct
    from ctypes import wintypes as w

    from harness.runtime import windows_ntdll_calls as nc

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.VirtualAlloc.restype = ctypes.c_void_p
    k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, w.DWORD, w.DWORD]
    k.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, w.DWORD]
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD,
                              w.HANDLE]
    k.CloseHandle.argtypes = [w.HANDLE]
    tree = tmp_path / "above"
    (tree / "C" / "Users" / "me").mkdir(parents=True)
    (tree / "Cx").mkdir()
    dos, on_volume, with_device = nc._tree_names(str(tree))
    device = with_device[:len(with_device) - len(on_volume)]
    assert device.startswith("\\Device\\") and on_volume.endswith("\\above\\C")
    (_, info_n), (_, obj_n) = nc._system_calls(k.GetCurrentProcess(), b"NtQueryInformationFile",
                                               b"NtQueryObject")
    page = k.VirtualAlloc(None, 0x2000, 0x3000, 0x40)            # PAGE_EXECUTE_READWRITE
    try:
        ov, wd = on_volume.encode("utf-16-le"), with_device.encode("utf-16-le")
        for at, data in ((0, nc.file_name_code(info_n, 0x1000, len(ov))),
                         (0x800, nc.object_name_code(obj_n, 0xC00, len(wd), len(wd) - len(ov))),
                         (0x1000, ov), (0x1400, wd)):
            ctypes.memmove(page + at, data, len(data))
        info = ctypes.WINFUNCTYPE(ctypes.c_long, w.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                  w.ULONG, ctypes.c_int)(page)
        obj = ctypes.WINFUNCTYPE(ctypes.c_long, w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.ULONG,
                                 ctypes.c_void_p)(page + 0x800)

        def named(path):
            h = k.CreateFileW(str(path), 0, 7, None, 3, 0x02000000, None)
            assert h not in (None, w.HANDLE(-1).value), ctypes.get_last_error()
            try:
                got = []
                for cls in (9, 48):                     # its name, as opened and normalized
                    buf = ctypes.create_string_buffer(4096)
                    assert info(h, ctypes.create_string_buffer(16), buf, 4096, cls) == 0
                    size = struct.unpack_from("<I", buf.raw)[0]
                    got.append(buf.raw[4:4 + size].decode("utf-16-le"))
                buf = ctypes.create_string_buffer(4096)
                assert obj(h, 1, buf, 4096, None) == 0
                size, where = struct.unpack_from("<H6xQ", buf.raw)
                got.append(ctypes.wstring_at(where, size // 2))
                # (Any other answer as it was: its type's.)
                assert obj(h, 2, ctypes.create_string_buffer(4096), 4096, None) == 0
                return got
            finally:
                k.CloseHandle(h)

        assert named(tree / "C") == ["\\", "\\", device + "\\"]
        assert [n.lower() for n in named(tree / "c" / "USERS")] == \
            ["\\users", "\\users", (device + "\\users").lower()]
        assert named(tree / "C" / "Users" / "me") == \
            ["\\Users\\me", "\\Users\\me", device + "\\Users\\me"]
        real = dos[2:]
        assert named(tree) == [real, real, device + real]
        assert named(tree / "Cx") == [real + "\\Cx", real + "\\Cx", device + real + "\\Cx"]
    finally:
        k.VirtualFree(page, 0, 0x8000)


def test_a_taskkill_command_is_read_as_taskkill_reads_it():
    from harness.runtime import windows_taskkill as tk

    got = tk.asked(["taskkill", "/pid", "12", "/T", "/F"])
    assert (got.pids, got.names, got.tree, got.force) == ([12], [], True, True)
    got = tk.asked(["taskkill.exe", "//F", "-im", "node*", "/fi", "PID ne 7"])
    assert (got.names, got.filters, got.force) == (["node*"], [("PID", "ne", "7")], True)
    assert "Invalid syntax" in tk.asked(["taskkill", "/F"])
    assert "not available" in tk.asked(["taskkill", "/fi", "USERNAME eq me"])
    assert tk._passes(8, "node.exe", [("PID", "ne", "7"), ("IMAGENAME", "eq", "NODE.exe")])
    assert not tk._passes(7, "node.exe", [("PID", "ne", "7")])
    # A process that is not the jail's is not there, whatever runs under that id.
    assert tk.answer(["taskkill", "/pid", str(os.getpid()), "/F"], {}) == \
        (128, "", f'ERROR: The process "{os.getpid()}" not found.\r\n')
    root = os.environ.get("SystemRoot", r"C:\Windows")
    assert tk.is_taskkill(rf"{root}\System32\taskkill.exe")
    assert not tk.is_taskkill(r"C:\work\taskkill.exe")


KILLS = r'''
import ctypes, os, subprocess, sys
full = os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
TREE = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(120)']); print(p.pid, flush=True); time.sleep(120)")

# Runs a taskkill whose input is a pipe nothing is ever written to, as Node gives one.
def kill(*args):
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    out = p.stdout.read(), p.stderr.read()
    return p.wait(), out

def alive(pid):
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x00100000, False, pid)
    return bool(h) and k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 258

for how in ("taskkill", full):
    p = subprocess.Popen([sys.executable, "-c", TREE], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    assert alive(child)
    code, (out, err) = kill(how, "/pid", str(p.pid), "/T", "/F")
    print("tree", code, out.count("SUCCESS"), err, p.wait(), alive(child), flush=True)
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
code, (out, err) = kill("cmd", "/d", "/s", "/c", f"taskkill /pid {p.pid} /F")
print("one", code, "SUCCESS" in out, p.wait(), flush=True)
code, (out, err) = kill("taskkill", "/pid", sys.argv[1], "/T", "/F")
print("outside", code, "not found" in err, flush=True)
'''


# Windows' taskkill finds nothing in an AppContainer and waits for a password for ever: the
#   launcher does what it asks, by name or by its full path, with and without the exec check,
#   and only to the jail's own processes.
@windows
@pytest.mark.parametrize("checked", [True, False])
def test_a_jails_taskkill_ends_its_own_processes_and_no_other(tmp_path, checked):
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    work = tmp_path / "work"
    work.mkdir()
    (work / "kills.py").write_text(KILLS, encoding="utf-8")
    outside = subprocess.Popen([exe, "-c", "import time; time.sleep(120)"])
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, [exe, "-I", str(work / "kills.py"), str(outside.pid)],
                              python=exe)
    if checked:
        made.plan["exec_check"] = {"enforce": True, "record": str(tmp_path / "record.jsonl"),
                                   "risk": "", "agent": "test"}
    else:
        made.plan["pipe_names"] = True
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({
            "PYTHONIOENCODING": "utf-8",
            "PATH": os.path.join(os.environ["SYSTEMROOT"], "System32")})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=120)[0].decode("utf-8", "replace")
        assert outside.poll() is None, out
    finally:
        os.close(r)
        made.close()
        outside.kill()
    said = [line.strip() for line in out.splitlines()]
    assert proc.returncode == 0, out
    # (A virtual environment's python.exe would add one to each tree; this is the base one.)
    assert said.count("tree 0 2  1 False") == 2, out
    assert "one 0 True 1" in said and "outside 128 True" in said, out


# Runs ``argv`` in a jail whose one writable folder is ``tmp_path``/work, ``env`` in its environment,
#   its programs checked at exec when ``checked``. Returns: what it wrote, errors among it.
def _in_jail(tmp_path, argv: list[str], env: dict[str, str], *, checked: bool) -> str:
    import json
    import subprocess
    from pathlib import Path

    from harness.runtime import jail, windows_jail

    exe, work = getattr(sys, "_base_executable", None) or sys.executable, tmp_path / "work"
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work), jail.ro(Path(sys.base_prefix)),
                                               jail.ro(Path(exe).parent)))
    made = windows_jail.build(layout, argv, python=exe)
    if checked:
        made.plan["exec_check"] = {"enforce": True, "record": str(tmp_path / "record.jsonl"),
                                   "risk": "", "agent": "test"}
    r, w = os.pipe()
    try:
        os.write(w, json.dumps(made.rewrite_env({
            "PYTHONIOENCODING": "utf-8",
            "PATH": os.path.join(os.environ["SYSTEMROOT"], "System32"), **env})).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return proc.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()


HOLDS = r'''
import ctypes, os, subprocess, sys, time
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = ctypes.c_void_p
READ, DUPLICATE, WRITE, END, ASK, QUERY = 0x0010, 0x0040, 0x0020, 0x0001, 0x1000, 0x0400

def may(pid, access):
    return bool(k.OpenProcess(access, False, pid))

# (A program that waits, and is no Python: Windows' own cmd.)
def waits(env):
    return subprocess.Popen([os.path.join(os.environ["SYSTEMROOT"], "System32", "cmd.exe"),
                             "/d", "/q", "/k"], env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL)

plain = {n: v for n, v in os.environ.items() if n != "THE_KEY"}
for name, env in (("holder", os.environ), ("command", plain)):
    p = waits(env)
    time.sleep(0.3)
    print(name, *(may(p.pid, a) for a in (READ, DUPLICATE, WRITE, END, ASK, QUERY)), flush=True)
    got = subprocess.run(["taskkill", "/pid", str(p.pid), "/T", "/F"], capture_output=True)
    print(name, "ended", got.returncode, p.wait(), flush=True)
'''


# A process given the run's grant cannot be opened to be read, written or copied from by the
#   jail's other programs, which may still end it by its id and ask about it; one without the
#   grant is as Windows makes it. PowerShell (.NET, which opens its own process to ask about it)
#   given one runs.
@windows
@pytest.mark.parametrize("checked", [True, False])
def test_a_process_that_holds_the_grant_is_closed_to_the_jails_commands(tmp_path, checked):
    from harness.runtime import windows_jail

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "holds.py").write_text(HOLDS, encoding="utf-8")
    out = _in_jail(tmp_path, [exe, "-I", str(tmp_path / "work" / "holds.py")],
                   {"THE_KEY": "hx-" + "a" * 32}, checked=checked)
    said = [line.strip() for line in out.splitlines()]
    assert said == ["holder False False False True True True", "holder ended 0 1",
                    "command True True True True True True", "command ended 0 1"], out
    ps = os.path.join(os.environ["SYSTEMROOT"], "System32", "WindowsPowerShell", "v1.0",
                      "powershell.exe")
    out = _in_jail(tmp_path, [ps, "-NoProfile", "-NonInteractive", "-Command", "'ps-ok'"],
                   {"THE_KEY": "hx-" + "a" * 32}, checked=checked)
    assert out.strip() == "ps-ok", out


# The grants only an agent may hold are the ones of the variables it names and of its MCP servers'
#   values: a server's own, filled in from one of those, is not.
def test_the_grants_only_an_agent_may_hold_are_told_from_the_others():
    from harness.runtime import windows_private as private

    key, search, other = ("hx-" + c * 32 for c in "abc")
    text = "\0".join(["=C:=C:\\w", f"The_Key=Bearer {key}", "HASKAP_CLIENT_ONLY=A, THE_KEY",
                      f"HASKAP_MCP_0_1={search}", f"HASKAP_SEARCH_TOKEN={search}",
                      f"OTHER={other}", "", ""])
    assert [text[a:b] for a, b in private._clients(text)] == [key, search]


# A skill pack's tool routes, which an agent holds with Haskap's prefix, are given to what it starts
#   under their own names, in the place of its own: the environment never longer, and sorted.
def test_an_agents_tool_routes_are_given_to_what_it_starts_by_their_own_names():
    from harness.runtime import windows_private as private

    route = "hx-" + "r" * 32
    text = "\0".join(["=C:=C:\\w", "ANTHROPIC_BASE_URL=http://own", "PATH=C:\\p",
                      f"HASKAP_TOOL__ANTHROPIC_API_KEY={route}",
                      "haskap_tool__Anthropic_Base_Url=http://127.0.0.1:1", "HASKAP_TOOL__=x",
                      "", "", "junk"])
    routed = private._routed(text)
    assert routed.split("\0") == ["=C:=C:\\w", f"ANTHROPIC_API_KEY={route}",
                                  "Anthropic_Base_Url=http://127.0.0.1:1", "PATH=C:\\p", "", ""]
    assert len(routed.encode("utf-16-le")) <= len(text.encode("utf-16-le"))
    # None to give, or an environment whose end was not read: left as it is.
    assert private._routed("A=1\0\0") is None
    assert private._routed(f"HASKAP_TOOL__A={route}") is None


AGENT = r'''
import os, subprocess, sys
env = dict(os.environ, SERVERS_OWN=os.environ["HASKAP_MCP_0_1"])
show = "echo %THE_KEY% %HASKAP_MCP_0_1% %SERVERS_OWN% %ROUTE_KEY% %HASKAP_TOOL__ROUTE_KEY%"
print(subprocess.run(["cmd.exe", "/d", "/c", show], env=env, capture_output=True,
                     text=True).stdout.strip(), flush=True)
del env["SERVERS_OWN"]
ps = os.path.join(os.environ["SYSTEMROOT"], "System32", "WindowsPowerShell", "v1.0",
                  "powershell.exe")
got = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command",
                      "'ran'; $env:THE_KEY; $env:ROUTE_KEY"],
                     env=env, capture_output=True, text=True)
print(got.returncode, *got.stdout.split(), flush=True)
'''


# What an agent starts is given none of the grants only it may hold, whatever environment the agent
#   passes on, and runs as it would: Windows PowerShell among them, which cannot run closed. It is
#   given a skill pack's tool route by its own name, in the place of the agent's own.
@windows
def test_what_an_agent_starts_is_given_none_of_its_own_grants(tmp_path):
    from pathlib import Path

    from harness.runtime import windows_jail, windows_private

    if windows_jail.problem():
        pytest.skip(windows_jail.problem())
    exe = getattr(sys, "_base_executable", None) or sys.executable
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "agent.py").write_text(AGENT, encoding="utf-8")
    key, search, route = ("hx-" + c * 32 for c in "abc")
    out = _in_jail(tmp_path, [exe, "-I", str(tmp_path / "work" / "agent.py")], {
        "THE_KEY": key, "HASKAP_MCP_0_1": search, "HASKAP_CLIENT_ONLY": "THE_KEY",
        "ROUTE_KEY": "own", "HASKAP_TOOL__ROUTE_KEY": route,
        windows_private.CLIENT_ENV: str(Path(exe))}, checked=False)
    blank = "x" * 35
    assert [line.strip() for line in out.splitlines()] == \
        [f"{blank} {blank} {search} {route} %HASKAP_TOOL__ROUTE_KEY%",
         f"0 ran {blank} {route}"], out


def test_a_virtual_environments_python_is_no_interpreter_of_its_own(tmp_path):
    from harness.runtime import windows_private as private

    (tmp_path / "env" / "Scripts").mkdir(parents=True)
    (tmp_path / "env" / "pyvenv.cfg").touch()
    assert not private._is_python(str(tmp_path / "env" / "Scripts" / "python.exe"))
    assert private._is_python(str(tmp_path / "base" / "python.exe"))
    assert private._is_python(str(tmp_path / "base" / "python3.12.exe"))
    assert not private._is_python(str(tmp_path / "base" / "node.exe"))
    assert private.holds_grant({"A": "Bearer hx-" + "b" * 32})
    assert not private.holds_grant({"A": "hx-short"})
