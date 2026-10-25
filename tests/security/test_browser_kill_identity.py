# tests/security/test_browser_kill_identity.py
# Purpose: Checks that ending a browser session (the worker's steps and services, its _sweep,
#   and the host's end of the worker sandbox, browser._end) signals only the session's own
#   processes, never a process that took one of their pids, and leaves nothing of theirs behind.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process signalled here is one this test started. Inside a session's sandbox the worker
# shares a PID namespace with everything else there, so a process the test starts there and
# leaves to PID 1 (a bystander, with an environment of its own) is the "other process in the
# same sandbox". The kernel gives out pids on its own; a real reuse is arranged in a stand-in
# sandbox (a PID namespace whose PID 1 is named bwrap, made with unshare as the namespace's
# root) by writing ns_last_pid, so the next process takes the pid just reaped.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest

from harness.runtime import run_control, sandbox
from harness.runtime.run_env import subprocess_env
from harness.specialists import browser, launch

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()

# Runs as the browser worker would, inside a sandbox's PID namespace (its parent is PID 1):
# starts a bystander (see _bystander below), then a browser_worker.Session without Chrome for
# the services in args, stops it (Session._stop_app) and prints one JSON line: what stopped,
# the bystanders and whether they still run, and every other process left in the namespace.
# With args["reuse"], each process the session reaps is followed at once by a bystander that
# takes its pid (ns_last_pid), so a signal sent to that pid afterwards would reach it.
DRIVER = r'''
import json, os, signal, subprocess, sys, time
args = json.loads(sys.argv[1])
sys.path.insert(0, args["checkout"])
from harness.specialists import browser_worker as bw

def bystander(tag, pid=0):
    r, w = os.pipe()
    if pid:
        # Its parent's pid is taken far from the one the bystander is to take.
        with open("/proc/sys/kernel/ns_last_pid", "w") as f:
            f.write(str(pid + 5000))
    mid = os.fork()
    if mid == 0:
        os.close(r)
        for attempt in range(200):
            if pid:
                with open("/proc/sys/kernel/ns_last_pid", "w") as f:
                    f.write(str(pid - 1))
            kid = os.fork()
            if kid == 0:
                os.setsid()
                os.execve(sys.executable, [sys.executable, "-c", "import time; time.sleep(120)",
                                           tag], {})
            if not pid or kid == pid or attempt == 199:
                break
            # The number is still a process group's or session's: once more, a moment later.
            os.kill(kid, signal.SIGKILL)
            os.waitpid(kid, 0)
            time.sleep(0.01)
        os.write(w, str(kid).encode())
        os._exit(0)
    os.close(w)
    got = int(os.read(r, 32))
    os.close(r)
    os.waitpid(mid, 0)
    return got

others = {}
if args.get("reuse"):
    seen = set()
    real_wait = subprocess.Popen.wait
    def wait(self, timeout=None):
        was = self.returncode
        out = real_wait(self, timeout)
        if was is None and self.returncode is not None and self.pid not in seen:
            seen.add(self.pid)
            others[str(self.pid)] = bystander(args["marker"] + "-took", self.pid)
        return out
    real_poll = subprocess.Popen.poll
    def poll(self):
        was = self.returncode
        out = real_poll(self)
        if was is None and out is not None and self.pid not in seen:
            seen.add(self.pid)
            others[str(self.pid)] = bystander(args["marker"] + "-took", self.pid)
        return out
    subprocess.Popen.wait, subprocess.Popen.poll = wait, poll

first = bystander(args["marker"] + "-bystander")
cfg = {"services": args["services"], "open": {"service": args["services"][0]["name"], "path": "/"},
       "browser": False, "start_seconds": 20, "app_dir": args["app"], "artifacts": args["art"],
       "network": "none"}
s = bw.Session(cfg)
t0 = time.time()
why = s.start()
up = {}
if not why:
    deadline = time.time() + 10
    while time.time() < deadline:
        up = {a[-1]: p for p, a in ((p, open(f"/proc/{p}/cmdline").read().split("\0")[:-1])
                                    for p in os.listdir("/proc") if p.isdigit())
              if a and a[-1].startswith(args["marker"] + "-")}
        if all(k in up for k in args.get("expect", [])):
            break
        time.sleep(0.1)
t1 = time.time()
s._stop_app()
t2 = time.time()
time.sleep(0.5)                      # a signal sent takes a moment to end a process
by = {"first": first, **others}

def runs(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False

left = []
for p in os.listdir("/proc"):
    if p.isdigit() and int(p) not in (1, os.getpid(), *by.values()) and runs(int(p)):
        try:
            left.append(open(f"/proc/{p}/cmdline").read().replace("\0", " ")[:160])
        except OSError:
            pass
print(json.dumps({"why": why, "stopped": s.stopped, "up": sorted(up), "stop_seconds": t2 - t1,
                  "bystanders": by, "alive": {k: runs(v) for k, v in by.items()},
                  "left": left, "ppid": os.getppid()}), flush=True)
'''

# PID 1 of the stand-in sandbox, run under the name bwrap: starts argv[1:], reaps every process
# left to it, and ends (taking the namespace with it) when that one ends.
INIT = r'''
import os, sys
pid = os.fork()
if pid == 0:
    os.execv(sys.argv[1], sys.argv[1:])
code = 1
while True:
    try:
        got, status = os.wait()
    except ChildProcessError:
        break
    if got == pid:
        code = os.waitstatus_to_exitcode(status)
        break
sys.exit(code)
'''

# A service that ignores SIGTERM, with a child in its process group, a child that left it for a
# session of its own, and a grandchild left to PID 1 (its parent ended), then serves HTTP.
STUBBORN = r'''
import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
m = sys.argv[1]
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", m + "-child"])
subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(120)", m + "-daemon"])
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.execv(sys.executable, [sys.executable, "-c", "import time; time.sleep(120)", m + "-orphan"])
    os._exit(0)
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''

# A service that ends on SIGTERM, writing the file argv[1] first.
POLITE = r'''
import os, signal, sys
def term(*_):
    open(sys.argv[1], "w").write("term")
    os._exit(0)
signal.signal(signal.SIGTERM, term)
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''

# A service that crashes at once, leaving a child in its process group and one in a session of
# its own.
CRASH = r'''
import os, subprocess, sys, time
m = sys.argv[1]
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", m + "-cchild"])
subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(120)", m + "-cdaemon"])
time.sleep(0.5)
sys.exit(1)
'''

# A build step that leaves a child in its process group and ends; QUICK, one that just ends.
BUILD = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
         "'import time; time.sleep(120)', sys.argv[1] + '-built'])")
QUICK = "pass"
# A build step that starts a child in a session of its own and does not end.
SLOW_BUILD = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', "
              "'import os, time; os.setsid(); time.sleep(120)', sys.argv[1] + '-bdaemon']); "
              "time.sleep(120)")


# Skips (fails with HASKAP_SANDBOX_TESTS=required) when the sandbox is not available.
def _need_sandbox() -> None:
    if not CAN:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(f"no sandbox here: {WHY}")
        pytest.skip(f"no sandbox here: {WHY}")


# Returns: a new marker for one test's processes.
def _marker() -> str:
    return f"hxb-{uuid.uuid4().hex[:10]}"


# Writes the services' scripts into a new application folder under tmp.
# Returns: (the folder, the artifacts folder).
def _app(tmp: Path) -> tuple[Path, Path]:
    app, art = tmp / "app", tmp / "art"
    app.mkdir(parents=True)
    art.mkdir()
    for name, text in (("stubborn.py", STUBBORN), ("polite.py", POLITE), ("crash.py", CRASH),
                       ("driver.py", DRIVER), ("init.py", INIT)):
        (app / name).write_text(text)
    return app, art


# Returns: one service of the launch the driver starts.
def _svc(name: str, script: str, *argv: str, **more) -> dict:
    return {"name": name, "runtime": "python", "cwd": ".", "ready_path": "/",
            "argv": [sys.executable, script, *argv], **more}


# Runs DRIVER in a sandbox made by the code a browser session's is (worker_binds, worker_argv).
# Returns: its JSON line.
def _in_sandbox(tmp: Path, args: dict) -> dict:
    app, art = Path(args["app"]), Path(args["art"])
    work = Path(tempfile.mkdtemp(prefix="hxw-", dir=tmp))
    argv = browser.worker_argv([sys.executable, "-I", str(app / "driver.py"), json.dumps(args)],
                               browser.worker_binds(app, art), app, work)
    env = subprocess_env(base={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                               "HOME": str(work), "LANG": "C.UTF-8"})
    got = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=120,
                         start_new_session=True, check=False)
    line = next((x for x in got.stdout.splitlines() if x.startswith("{")), "")
    assert line, got.stderr[-2000:]
    return json.loads(line)


# Returns: why the stand-in sandbox cannot be made here, or "".
def _standin_missing() -> str:
    if not shutil.which("unshare"):
        return "no unshare here"
    got = subprocess.run(["unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc",
                          sys.executable, "-I", "-c",
                          "open('/proc/sys/kernel/ns_last_pid', 'w').write('300')"],
                         capture_output=True, text=True, check=False, timeout=30)
    return "" if got.returncode == 0 else f"no PID namespace of its own here: {got.stderr[-300:]}"


# Runs DRIVER in the stand-in sandbox: a new user and PID namespace whose PID 1 (INIT) is named
# bwrap, where this user may write ns_last_pid.
# Returns: its JSON line.
def _in_standin(tmp: Path, args: dict) -> dict:
    app = Path(args["app"])
    named = tmp / "init" / "bwrap"
    named.parent.mkdir()
    named.symlink_to(sys.executable)
    got = subprocess.run(["unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc",
                          str(named), "-I", "-S", str(app / "init.py"), sys.executable, "-I",
                          str(app / "driver.py"), json.dumps(args)],
                         capture_output=True, text=True, timeout=120, check=False,
                         start_new_session=True)
    line = next((x for x in got.stdout.splitlines() if x.startswith("{")), "")
    assert line, got.stderr[-2000:]
    return json.loads(line)


# Returns: the pids of running processes on the host whose last argument starts with marker.
def _host_procs(marker: str) -> list[int]:
    from tests.support import procs

    out = []
    for pid, argv in procs.commands().items():
        st = run_control.proc_stat(pid)
        if argv and argv[-1].startswith(marker) and st and st["state"] not in ("Z", "X"):
            out.append(pid)
    return out


# Waits up to seconds for no host process to carry marker.
# Returns: the pids still carrying it.
def _gone(marker: str, seconds: float = 5) -> list[int]:
    end = time.monotonic() + seconds
    while _host_procs(marker) and time.monotonic() < end:
        time.sleep(0.1)
    return _host_procs(marker)


# Inside a session's own sandbox, another process (a bystander the test left to PID 1, with an
# environment of its own) is never signalled when the session stops, while everything the
# session started ends: a service ignoring SIGTERM after the grace (SIGKILL), its group, a child
# that left the group, a grandchild left to PID 1, and what a build step left behind; a service
# that ends on SIGTERM ends within the grace and is not counted as killed.
def test_another_process_in_the_session_s_sandbox_is_not_signalled(tmp_path):
    _need_sandbox()
    m = _marker()
    app, art = _app(tmp_path)
    termed = app / "polite.term"
    got = _in_sandbox(tmp_path, {
        "checkout": str(ROOT), "app": str(app), "art": str(art), "marker": m,
        "services": [_svc("web", "stubborn.py", m, build=[sys.executable, "-c", BUILD, m]),
                     _svc("polite", "polite.py", str(termed), m + "-polite")],
        "expect": [m + s for s in ("-child", "-daemon", "-orphan", "-polite")]})
    assert got["why"] == "" and got["ppid"] == 1, got
    assert {m + s for s in ("-child", "-daemon", "-orphan", "-polite")} <= set(got["up"]), got
    assert got["alive"] == {"first": True}, "the bystander in the sandbox still runs"
    assert got["left"] == [], "nothing of the session's is left running"
    stopped = got["stopped"]
    assert stopped["killed_after_grace"] == ["web"], "SIGTERM was ignored, so it was killed"
    assert termed.read_text() == "term", "the other service had its SIGTERM and ended"
    assert stopped["left_their_group"] >= 2, "the daemon and the orphan, outside its group"
    assert got["stop_seconds"] >= 4, "the grace was given before SIGKILL"


# In a sandbox's PID namespace a process that takes the pid of a step or service the session
# reaped (here at once, through ns_last_pid) and leads its own process group and session under
# that number is never signalled: not by the step's end, not by the stop, not by the sweep.
# A crashed service's children (in its group, in a session of their own) still end.
def test_a_reaped_pid_taken_by_another_process_is_never_signalled(tmp_path):
    missing = _standin_missing()
    if missing:
        if os.environ.get("HASKAP_SANDBOX_TESTS") == "required":
            pytest.fail(missing)
        pytest.skip(missing)
    m = _marker()
    app, art = _app(tmp_path)
    got = _in_standin(tmp_path, {
        "checkout": str(ROOT), "app": str(app), "art": str(art), "marker": m, "reuse": True,
        "services": [_svc("crash", "crash.py", m, build=[sys.executable, "-c", QUICK, m]),
                     _svc("web", "stubborn.py", m)]})
    assert got["ppid"] == 1 and "exited with code 1 before it was ready" in got["why"], got
    took = {k: v for k, v in got["bystanders"].items() if k != "first"}
    assert len(took) >= 3, "the build step and both services were reaped"
    assert all(got["alive"].values()), "no bystander was signalled"
    assert all(int(k) == v for k, v in took.items()), "each took the pid just reaped"
    assert got["left"] == [], "nothing of the session's is left running"


# A stale pid: a worker's Popen whose pid names another process now (one the test started, the
# leader of its own process group, not a worker this process pinned) is not signalled by _end,
# even when it does not exit in time.
def test_end_never_signals_a_worker_it_did_not_pin(tmp_path):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                             start_new_session=True)
    try:
        # Waits like Popen.wait: times out while a timeout is given.
        def wait(timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("worker", timeout)
            return 0
        stale = type("Stale", (), {"pid": other.pid, "returncode": None,
                                   "wait": staticmethod(wait), "stdin": None,
                                   "stdout": None})()
        browser._end(stale, wait=0.1)
        time.sleep(0.2)
        assert other.poll() is None, "the process holding the pid still runs"
    finally:
        other.kill()
        other.wait()


# Returns: a launch for app with one service `web` (STUBBORN, carrying marker).
def _stubborn_launch(app: Path, marker: str) -> dict:
    (app / "server.py").write_text(STUBBORN)
    return launch.resolve(app, {"services": [{"name": "web", "runtime": "python",
                                              "argv": ["python", "server.py", marker],
                                              "readiness_path": "/"}]})


# Waits until the session's service, child, daemon and orphan run.
def _all_up(marker: str) -> None:
    end = time.monotonic() + 15
    while len(_host_procs(marker)) < 4 and time.monotonic() < end:
        time.sleep(0.1)
    assert len(_host_procs(marker)) == 4, "the service, its child, daemon and orphan run"


# Three sessions at once: two closed at the same moment end their own trees (a service that
# ignores SIGTERM and what it started), while the third and a bystander of the test's keep
# running; the third then closes too.
def test_two_sessions_closed_at_once_end_only_their_own_trees(tmp_path, monkeypatch):
    _need_sandbox()
    own = Path(tempfile.mkdtemp(prefix="hx-"))
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setattr(tempfile, "tempdir", None)
    marks = [_marker() for _ in range(3)]
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "hxb-other"],
                             start_new_session=True)
    sessions = []
    try:
        for i, m in enumerate(marks):
            app = tmp_path / f"app{i}"
            app.mkdir()
            sessions.append(browser.open_session(app, tmp_path / f"art{i}",
                                                 _stubborn_launch(app, m), browser=False))
        for m in marks:
            _all_up(m)
        closed = [None, None]
        threads = [threading.Thread(target=lambda i=i: closed.__setitem__(i, sessions[i].close()))
                   for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert [c["stopped"]["killed_after_grace"] for c in closed] == [["web"], ["web"]]
        assert _gone(marks[0]) == [] and _gone(marks[1]) == []
        assert len(_host_procs(marks[2])) == 4, "the third session's tree is untouched"
        assert other.poll() is None, "the test's own process still runs"
        sessions[2].close()
        assert _gone(marks[2]) == []
    finally:
        for s in sessions:
            s.close()
        other.kill()
        other.wait()
        shutil.rmtree(own, ignore_errors=True)


# Starts a session from a helper process, as a run does, and prints "up" when the session is
# open (and "closing" just before it closes it, when args say close). With args["unpinned"] no
# pin can be taken of the worker sandbox (run_control.pin_child fails).
HOST = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
from harness.specialists import browser
args = json.loads(sys.argv[2])
if args.get("unpinned"):
    browser.run_control.pin_child = lambda proc: None
s = browser.open_session(args["app"], args["art"], args["launch"], browser=False,
                         start_seconds=60)
print("up", flush=True)
if args["close"]:
    print("closing", flush=True)
    s.close()
'''


# Cancelled while it starts (an interrupt in the process that opened it), the session's worker
# sandbox is ended and reaped and nothing it started keeps running; the error goes on up.
def test_a_session_cancelled_while_it_starts_leaves_nothing(tmp_path, monkeypatch):
    _need_sandbox()
    own = Path(tempfile.mkdtemp(prefix="hx-"))
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setattr(tempfile, "tempdir", None)
    m = _marker()
    app = tmp_path / "app"
    app.mkdir()
    rec = _stubborn_launch(app, m)
    started = []
    real = subprocess.Popen

    # Records each Popen browser starts.
    class Recording(real):
        # Starts the process as Popen does and records it.
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            started.append(self)
    monkeypatch.setattr(browser.subprocess, "Popen", Recording)
    real_line = browser.Session._line

    # The worker's first answer is read once its services run, then the wait is interrupted.
    def line(self):
        _all_up(m)
        raise KeyboardInterrupt
    monkeypatch.setattr(browser.Session, "_line", line)
    try:
        with pytest.raises(KeyboardInterrupt):
            browser.open_session(app, tmp_path / "art", rec, browser=False)
        [worker] = [p for p in started if str(browser.WORKER) in " ".join(map(str, p.args))]
        assert worker.returncode is not None, "the worker sandbox was ended and reaped"
        assert _gone(m) == [], "nothing the session started is still running"
        assert not list(own.glob("haskap-app-*")), "the session's copy is gone"
    finally:
        monkeypatch.setattr(browser.Session, "_line", real_line)
        for p in started:
            if p.returncode is None:
                p.kill()
                p.wait()
        shutil.rmtree(own, ignore_errors=True)


# The process that opened a session is killed outright (a cancelled run), once while the
# session starts and once while it closes (during the grace a service ignoring SIGTERM gets),
# also with a worker sandbox it could not pin: each time nothing the session started keeps
# running (bwrap's --die-with-parent).
@pytest.mark.parametrize("when", ["starting", "closing", "unpinned"])
def test_a_forced_kill_of_the_opener_leaves_nothing(tmp_path, when):
    _need_sandbox()
    m = _marker()
    app = tmp_path / "app"
    app.mkdir()
    rec = _stubborn_launch(app, m)
    if when == "starting":
        # Its build step runs (with a child and a daemon) when the opener is killed.
        rec["services"][0]["build"] = ["python", "-c", SLOW_BUILD, m + "-build"]
    args = {"app": str(app), "art": str(tmp_path / "art"), "launch": rec,
            "close": when != "starting", "unpinned": when == "unpinned"}
    helper = subprocess.Popen([sys.executable, "-I", "-c", HOST, str(ROOT), json.dumps(args)],
                              stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        if when == "starting":
            end = time.monotonic() + 30
            while len(_host_procs(m)) < 2 and time.monotonic() < end:
                time.sleep(0.1)
            assert len(_host_procs(m)) == 2, "the build step and its daemon run"
        else:
            assert helper.stdout.readline().strip() == "up"
            _all_up(m)
            assert helper.stdout.readline().strip() == "closing"
            time.sleep(1)                # within the grace
            assert len(_host_procs(m)) >= 1
        helper.kill()
        helper.wait()
        assert _gone(m) == [], "nothing the session started is still running"
    finally:
        if helper.poll() is None:
            helper.kill()
            helper.wait()
        helper.stdout.close()


# A worker sandbox no pin could be taken of (run_control.pin_child fails) is never signalled:
# _end returns False within its deadline with the sandbox still running and its pipes closed;
# at the end of its input the worker then ends its session by itself and nothing is left.
def test_an_unpinned_worker_is_waited_for_within_the_deadline_and_never_signalled(
        tmp_path, monkeypatch):
    _need_sandbox()
    own = Path(tempfile.mkdtemp(prefix="hx-"))
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(browser.run_control, "pin_child", lambda proc: None)
    monkeypatch.setattr(browser, "UNPINNED_WAIT", 1.0, raising=False)
    m = _marker()
    app = tmp_path / "app"
    app.mkdir()
    s = browser.open_session(app, tmp_path / "art", _stubborn_launch(app, m), browser=False)
    try:
        _all_up(m)
        sent = []
        monkeypatch.setattr(browser.run_control, "signal_group", lambda *a: sent.append(a))
        monkeypatch.setattr(os, "killpg", lambda *a: sent.append(a))
        monkeypatch.setattr(os, "kill", lambda *a: sent.append(a))
        done = []
        t0 = time.monotonic()
        t = threading.Thread(target=lambda: done.append(browser._end(s.proc, wait=1)),
                             daemon=True)
        t.start()
        t.join(10)
        assert done == [False] and time.monotonic() - t0 < 5, "it returned within the deadline"
        assert sent == [] and s.proc.poll() is None, "the sandbox was not signalled"
        assert s.proc.stdin.closed and s.proc.stdout.closed
        monkeypatch.undo()
        s.proc.wait(timeout=60)
        assert _gone(m) == [], "the worker ended its session at the end of its input"
    finally:
        monkeypatch.undo()
        if s.proc.poll() is None:
            with contextlib.suppress(OSError):
                s.proc.stdin.close()
            s.proc.wait(timeout=60)
        s._cleanup()
        shutil.rmtree(own, ignore_errors=True)
