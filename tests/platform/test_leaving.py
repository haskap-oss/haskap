# tests/platform/test_leaving.py
# Purpose: Haskap's process ends as it was asked to while requests are still being answered: a request's
#   thread is Rust that has called Python, and Python ended it by a way that Rust cannot let through
#   (harness/platform/leaving.py), so the process died with SIGSEGV or SIGABRT in place of its own exit
#   code. And Ctrl+C ends the page server whichever thread the system gives it to, and though no new
#   connection can be made (harness/ui/server.py, harness/platform/shared/native/src/ui/front.rs).
# Used by: pytest.

from __future__ import annotations

import os
import signal
import subprocess
import sys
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


# Runs ``script`` in a Haskap of its own under ``home``. Returns: How it ended.
def _run(script: str, home: Path) -> subprocess.CompletedProcess:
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
