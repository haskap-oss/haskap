# tests/entries/test_grant_relay.py
# Purpose: Haskap's relay that keeps the run's grant out of a program and everything it starts
#   (adapters/_shared/grant_relay.py, injail/grant_relay.py), run for real: the program's own
#   requests reach the proxy with the grant, as they come and streamed back; another program it
#   starts is refused, and finds the grant in no environment or memory it can read; one of
#   Haskap's tool servers may use its own token alone; the program's status is the relay's; and
#   the exec check trusts exactly the program it starts.
# Used by: pytest (scripts/run_tests.py collects it). Linux only.

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from adapters._shared import grant_relay, terminal
from adapters._shared.injail import confine
from harness.runtime import execve_guard

GRANT, TOKEN = "hx-" + "a" * 32, "hs-" + "b" * 32
linux = pytest.mark.skipif(not sys.platform.startswith("linux")
                           or not os.path.exists("/usr/bin/python3"), reason="Linux only")


# Haskap's proxy, standing in: keeps what it was asked and answers in two parts.
class Proxy(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        Proxy.seen.append({"auth": self.headers.get("Authorization"), "path": self.path,
                           "body": body})
        self.send_response(200)
        self.end_headers()
        for part in (b"one ", b"two"):
            self.wfile.write(part)
            self.wfile.flush()
            time.sleep(0.05)

    def log_message(self, *a):
        pass


# The program: asks with its own key, has another program ask and look for the grant, and
# starts one of Haskap's tool servers.
PROGRAM = r'''
import json, os, subprocess, sys, urllib.request
def ask(key):
    r = urllib.request.Request(os.environ["BASE"] + "/v1/x", data=b"hello",
                               headers={"Authorization": "Bearer " + key})
    try:
        return urllib.request.urlopen(r).read().decode()
    except urllib.error.HTTPError as exc:
        return str(exc.code)
if len(sys.argv) > 2:
    print(ask(os.environ["TOOL"]), ask(os.environ["KEY"]), sep="|"); raise SystemExit
other = subprocess.run([sys.argv[1], "-c", """
port=${BASE##*:}
exec 3<>/dev/tcp/127.0.0.1/$port
printf 'POST /v1/x HTTP/1.1\\r\\nAuthorization: Bearer %s\\r\\nContent-Length: 0\\r\\n\\r\\n' "$KEY" >&3
head -1 <&3
cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' | grep -c -e hx-aaaa -e hs-bbbb
"""], capture_output=True, text=True).stdout
print(json.dumps({"own": ask(os.environ["KEY"]), "key": os.environ["KEY"],
                  "tool_env": os.environ["TOOL"], "again": os.environ["AGAIN"],
                  "other": other, "tty": os.environ["HTTPS_PROXY"],
                  **{name: subprocess.run([*by, "/usr/bin/python3", "-I", os.environ["SCRIPT"], "x", "y"],
                                          capture_output=True, text=True).stdout for name, by in {
                      "tool": [], "behind": ["/bin/bash", os.environ["FRONT"], os.environ["SCRIPT"]],
                      "other_tool": ["/bin/bash", os.environ["FRONT"], "x"]}.items()}}))
raise SystemExit(7)
'''


def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@linux
def test_only_the_program_itself_asks_with_the_grant(tmp_path):
    if confine.abi() < confine.MIN_ABI:
        pytest.skip("this kernel has no Landlock")
    Proxy.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    to, port = srv.server_address[1], _free()
    program, script = tmp_path / "program.py", tmp_path / "tool.py"
    program.write_text(PROGRAM, encoding="utf-8")
    script.write_text(PROGRAM, encoding="utf-8")
    # (What waits in a tool server's place, as haskap-helper does, and starts it behind itself.)
    (tmp_path / "front.sh").write_text('shift; "$@"; exit 0\n', encoding="utf-8")
    # (The tool server's own interpreter is another file than the program's: a copy.)
    own = tmp_path / "own"
    shutil.copy(os.path.realpath("/usr/bin/python3"), own)
    argv = list(grant_relay.command([own, program, "/bin/bash"], to, ["KEY"], ["TOOL"], [script]))
    argv[argv.index("--port") + 1] = str(port)
    env = {"PATH": "/usr/bin:/bin", "KEY": GRANT, "AGAIN": GRANT, "TOOL": TOKEN,
           "BASE": f"http://127.0.0.1:{to}", "HTTPS_PROXY": f"http://127.0.0.1:{to}",
           "SCRIPT": str(script), "FRONT": str(tmp_path / "front.sh"), "PYTHONHOME": "/usr"}
    try:
        got = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60,
                             check=False)
    finally:
        srv.shutdown()
    assert got.returncode == 7, got.stderr
    said = json.loads(got.stdout)
    assert said["own"] == "one two"
    assert said["key"].startswith("haskap-held-") and said["again"] == said["key"]
    assert said["tty"].endswith(f":{to}")
    assert "403" in said["other"].splitlines()[0] and said["other"].splitlines()[1] == "0", said
    # The tool server's own token is used for it; the grant's stand-in stays a stand-in.
    assert said["tool"].strip() == said["behind"].strip() == "one two|one two"
    assert said["other_tool"].strip() == "403|403"
    auths = [s["auth"].removeprefix("Bearer ") for s in Proxy.seen]
    assert sorted(auths) == sorted([GRANT, *[TOKEN, said["key"]] * 2])
    assert all(s["body"] == "hello" and s["path"] == "/v1/x" for s in Proxy.seen)


def test_the_exec_check_trusts_exactly_what_haskaps_starters_start():
    program = ("/opt/goose", "session", "--name", "x -- y")
    relay = ("/usr/bin/python3", "-I", str(grant_relay.SCRIPT), "--to", "1", "--", *program)
    window = ("/usr/bin/python3", "-I", str(terminal.SCRIPT), "--port", "2", "--", *relay)
    assert execve_guard.launched_by(window) == [window, relay, program]
    # Another program of the same name is not one of them.
    other = ("/usr/bin/python3", "-I", "/w/grant_relay.py", "--", "sh")
    assert execve_guard.launched_by(other) == [other]
