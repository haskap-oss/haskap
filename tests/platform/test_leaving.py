# tests/platform/test_leaving.py
# Purpose: Haskap's process ends as it was asked to while requests are still being answered: a request's
#   thread is Rust that has called Python, and Python ended it by a way that Rust cannot let through
#   (harness/platform/leaving.py), so the process died with SIGSEGV or SIGABRT in place of its own exit
#   code. And Ctrl+C ends the page server whichever thread the system gives it to, and though no new
#   connection can be made (harness/ui/server.py, harness/platform/shared/native/src/ui/front.rs).
#   It ends in every way as Python itself ends one: the same code, words and order.
# Used by: pytest.

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# What both servers' processes begin with. ``held`` stands for a request's work: the first waits in the
# system for a word, the others run Python without a pause. The word comes only while Python takes itself
# apart, when nothing may run it any more, and the process then stays long enough for each to try.
BEGIN = """
import json, os, socket, sys, threading, time
from pathlib import Path

HOME = Path(os.environ["HASKAP_HOME"])
hears, says = os.pipe()
begun, turn = threading.Semaphore(0), threading.Lock()

def held(*_, **__):
    first = turn.acquire(blocking=False)
    begun.release()
    if first:
        os.read(hears, 1)
    while True:
        pass

class Last:
    def __del__(self, write=os.write, sleep=time.sleep, says=says):
        write(says, b".")
        sleep(0.3)

last = Last()

def ask(port, request, n=3):
    asked = [socket.create_connection(("127.0.0.1", port)) for _ in range(n)]
    for one in asked:
        one.sendall(request)
    for _ in asked:
        begun.acquire()
    return asked
"""

PROXY = BEGIN + """
from harness.runtime import proxy

proxy._Handler._forward = held
one = proxy.Proxy({"OPENAI_API_KEY": "sk-none"}).start()
token, _ = one.state.mint(role="r", adapter="openai", entry_id="e")
body = json.dumps({"model": "gpt-5.6-terra", "messages": [{"role": "user", "content": "x"}]}).encode()
head = f"POST /chat/completions HTTP/1.1\\r\\nAuthorization: Bearer {token}\\r\\nContent-Length: {len(body)}\\r\\n\\r\\n"
asked = ask(int(one.base_url.rsplit(":", 1)[1]), head.encode() + body)
"""

PAGE_SERVER = """
from harness.config import load_config
from harness.ui import server

ROOT = Path(sys.argv[1])
page = server.serve(config=load_config(ROOT / "config/pipeline.yaml"),
                    config_path=ROOT / "config/pipeline.yaml", tickets_root=HOME / "tickets", port=0)
"""

PAGE = BEGIN + PAGE_SERVER + """
server.Handler.do_GET = held
threading.Thread(target=page.serve_forever, daemon=True).start()
asked = ask(page.server_address[1], b"GET /healthz HTTP/1.1\\r\\nHost: localhost\\r\\n\\r\\n")
"""

# (Not flushed: Python writes it as it ends.)
SAID = "print('the last words', end='')\n"


# Returns: ``script`` as one of Haskap's programs is run.
def program(script: str) -> str:
    return "from harness.platform import leaving\nwith leaving.process():\n" + textwrap.indent(script, "    ")


# Runs ``script`` in a Haskap of its own under ``home``, as one of its programs. Returns: How it ended.
def _run(script: str, home: Path) -> subprocess.CompletedProcess:
    script = program(script)
    (home / "tickets").mkdir(parents=True)
    env = {**os.environ, "HASKAP_HOME": str(home), "HOME": str(home), "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-c", script, str(ROOT)], cwd=ROOT, env=env, check=False, timeout=60,
                          capture_output=True, text=True)


@pytest.mark.parametrize("requests", [PROXY, PAGE], ids=["proxy", "page"])
@pytest.mark.parametrize(("end", "code"), [("", 0), ("sys.exit(7)", 7), ("raise ValueError('its own')", 1)],
                         ids=["ends", "exits", "fails"])
def test_a_process_ends_as_it_was_asked_to_while_it_answers(requests, end, code, tmp_path):
    ended = _run(requests + SAID + end, tmp_path / "home")
    assert ended.returncode == code, ended.stderr[-2000:]
    assert ended.stdout.endswith("the last words")
    assert ("ValueError: its own" in ended.stderr) == (code == 1)


# Ends the page server by Ctrl+C, once it has answered a request, as ``way`` gives it one.
CTRL_C = BEGIN + PAGE_SERVER + """
import resource, signal

soft, most = resource.getrlimit(resource.RLIMIT_NOFILE)

def ctrl_c():
    with socket.create_connection(("127.0.0.1", page.server_address[1])) as one:
        one.sendall(b"GET /healthz HTTP/1.1\\r\\nHost: localhost\\r\\n\\r\\n")
        while one.recv(4096):
            pass
    time.sleep(0.3)
    way()

threading.Thread(target=ctrl_c, daemon=True).start()
try:
    page.serve_forever()
except KeyboardInterrupt:
    resource.setrlimit(resource.RLIMIT_NOFILE, (soft, most))
    print("ended by Ctrl+C")
finally:
    page.server_close()
"""

# (Linux gives a process's signal to any of its threads; Python acts on it in the main one.)
TO_ANOTHER_THREAD = """
def way():
    signal.pthread_kill(threading.get_ident(), signal.SIGINT)
"""

# (No file can be opened, so for a connection neither.)
NO_CONNECTION = """
def way():
    resource.setrlimit(resource.RLIMIT_NOFILE, (0, most))
    signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere the page server looks for Ctrl+C itself")
@pytest.mark.parametrize("way", [TO_ANOTHER_THREAD, NO_CONNECTION], ids=["another-thread", "no-connection"])
def test_ctrl_c_ends_the_page_server(way, tmp_path):
    before = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        ended = _run(way + CTRL_C, tmp_path / "home")
    finally:
        signal.signal(signal.SIGINT, before)
    assert (ended.returncode, ended.stdout) == (0, "ended by Ctrl+C\n"), ended.stderr[-2000:]


# How a program may end: what is run last, and whether its output can be written.
ENDS = {
    "end": "",
    "code": "sys.exit(300)",
    "less": "sys.exit(-1)",
    "far": "sys.exit(10 ** 30)",
    "words": "sys.exit('its last words')",
    "list": "sys.exit([1, 'two'])",
    "error": "raise ValueError('its own')",
    "hook": "sys.excepthook = lambda *what: print('told', what[0], file=sys.stderr); raise ValueError",
    "interrupt": "raise KeyboardInterrupt",
    "ctrl-c": "import signal; signal.raise_signal(signal.SIGINT)",
    "atexit-error": "atexit.register(lambda: 1 / 0); sys.exit(3)",
    "ctrl-c-at-exit": "import signal; atexit.register(signal.raise_signal, signal.SIGINT); sys.exit(3)",
    "full": "sys.exit(3)",
    "full-error": "raise ValueError('its own')",
}

# What it leaves behind: threads that are given data all the time, one that is not a daemon, a log, and what
# is to be done at exit, in the order it is.
LEAVES = """
import atexit, logging, os, random, socket, sys, threading, time
from harness.platform import native

native._module()
atexit.register(print, "asked for first")
logging.basicConfig(stream=sys.stdout, format="%(message)s")

def given():
    mine, theirs = socket.socketpair()
    def feed():
        while True:
            time.sleep(random.uniform(0.008, 0.03))
            theirs.sendall(b"x")
    threading.Thread(target=feed, daemon=True).start()
    while True:
        mine.recv(9)

for _ in range(20):
    threading.Thread(target=given, daemon=True).start()

def last():
    threading.main_thread().join()      # (which has told its own error by then, if it ends by one)
    print("a thread that is waited for")
    logging.error("logged")

threading.Thread(target=last).start()
atexit.register(print, "asked for last")
print("not flushed", end=" ")
"""


# Runs LEAVES and ``end`` as ``around`` runs a program. Returns: (its code, its output, its errors).
def _ended(end: str, around: str, home: Path) -> tuple[int, str, str]:
    script = around + textwrap.indent(LEAVES + ENDS[end], "    ")
    home.mkdir()
    env = {**os.environ, "HASKAP_HOME": str(home), "HOME": str(home), "PYTHONPATH": str(ROOT)}
    with open("/dev/full" if end.startswith("full") else home / "out", "w") as out:
        done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env, check=False, timeout=60, stdout=out,
                              stderr=subprocess.PIPE, text=True, preexec_fn=_hears_ctrl_c)
    # (Where a lambda is in memory is another place each time. And an error told at exit names leaving.py's line too.)
    said = "" if end.startswith("full") else (home / "out").read_text(encoding="utf-8")
    errors = re.sub(r"0x[0-9a-f]+", "", done.stderr)
    # (Nor is a thread's number the same, where others start at the same moment.)
    errors = re.sub(r"Thread-\d+", "Thread", errors)
    return done.returncode, said, re.sub(r'Traceback .*\n  File ".*leaving.py", line .*\n    atexit._run_exitfuncs.*\n', "", errors)


# (A test run may be one that Ctrl+C does not reach.)
def _hears_ctrl_c() -> None:
    signal.signal(signal.SIGINT, signal.default_int_handler)


@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere Python ends it itself")
@pytest.mark.parametrize("end", ENDS)
def test_it_ends_as_python_ends_it(end, tmp_path):
    haskaps = "from harness.platform import leaving\nwith leaving.process():\n"
    pythons = "import contextlib\nwith contextlib.nullcontext():\n"
    mine, its = (_ended(end, around, tmp_path / name) for name, around in (("mine", haskaps), ("its", pythons)))
    assert mine == its
    if not end.startswith("full"):
        assert mine[1].split("\n") == ["not flushed a thread that is waited for", "logged", "asked for last",
                                       "asked for first", ""]


# Python never begins to take a program apart while threads are left, and does as always when none is.
@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere Python ends it itself")
@pytest.mark.parametrize("left", [True, False])
def test_only_a_program_with_threads_left_is_cut_short(left, tmp_path):
    ended = _run(f"""
import os, sys, threading, time
from harness.platform import native

class Last:
    def __del__(self, write=os.write):
        write(1, b"taken apart")

native._module()
last = Last()
if {left}:
    threading.Thread(target=time.sleep, args=(60,), daemon=True).start()
sys.exit(7)
""", tmp_path / "home")
    assert (ended.returncode, ended.stdout, ended.stderr) == (7, "" if left else "taken apart", "")


# Threads that are given data as fast as a stream's (what stopped each of them hung about one exit in 600).
@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere Python ends it itself")
def test_no_exit_hangs_while_threads_are_given_data(tmp_path):
    env = {**os.environ, "HASKAP_HOME": str(tmp_path), "HOME": str(tmp_path), "PYTHONPATH": str(ROOT)}
    script = program(LEAVES.replace("range(20)", "range(40)") + "sys.exit(7)")
    for _ in range(5):
        running = [subprocess.Popen([sys.executable, "-c", script], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
                   for _ in range(4)]
        try:
            assert [one.wait(30) for one in running] == [7] * 4
        finally:
            for one in running:
                one.kill()


# What is run by its own name and needs no leaving.process(), and why.
NO_NEED = {
    "harness/desktop_icons.py": "draws pictures and ends",
    "harness/documents/attach_worker.py": "a worker in its jail: it answers nobody",
    "harness/documents/deck_preview.py": "a worker in its jail: it answers nobody",
    "harness/entries/remote_agent.py": "run by another machine's own Python, with no Rust library",
    "harness/host/extracted_injail.py": "run in a jail: it answers nobody",
    "harness/platform/macos/macos_seatbelt.py": "macOS alone",
    "harness/platform/native_build.py": "builds the library, so runs without it",
    "harness/platform/windows/windows_launch.py": "Windows alone",
    "harness/runtime/confine.py": "becomes the program it confines",
    "harness/runtime/execve_guard.py": "run with Python's own library alone",
    "harness/subscription/kimi_server.py": "a person's check: it prints and ends",
}


# Every program of Haskap's that may hold its library ends so, or is named above.
def test_every_program_of_haskaps_ends_so():
    without = set()
    for f in sorted((ROOT / "harness").rglob("*.py")):
        text = f.read_text(encoding="utf-8")
        _, main, body = text.rpartition('\nif __name__ == "__main__":')
        if main and re.search(r"^\s*(from|import) harness\b", text, re.MULTILINE) \
                and not re.search(r"leaving\.process\(\)|^    command\(\)", body, re.MULTILINE):
            without.add(f.relative_to(ROOT).as_posix())
    assert without == set(NO_NEED)
    assert 'harness = "harness.cli:command"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for launcher in ("desktop/macos/runtime/launcher.py", "desktop/windows/backend/entrypoint.py"):
        assert "with _Program():\n        raise SystemExit(main())" in (ROOT / launcher).read_text(encoding="utf-8")
