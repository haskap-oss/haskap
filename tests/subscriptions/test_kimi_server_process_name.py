# tests/subscriptions/test_kimi_server_process_name.py
# Purpose: Checks that Haskap's Kimi Code server is known by its process also when that program's name is no whole text:
#   Linux cuts a name at 15 bytes, also in the middle of a letter, and a server taken for gone would be started again.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
import subprocess
import sys

import pytest

from harness.subscription import kimi_server as ks

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="names are cut so by Linux only")


def test_a_program_whose_name_is_cut_inside_a_letter_is_still_seen(tmp_path):
    script = tmp_path / "серверпрограмма"
    script.write_text(f"#!{sys.executable}\nimport socket, time\ns = socket.create_server(('127.0.0.1', 0))\n"
                      "print(s.getsockname()[1], flush=True)\nc = s.accept()\ntime.sleep(60)\n", encoding="utf-8")
    script.chmod(0o700)
    proc = subprocess.Popen([str(script)], stdout=subprocess.PIPE)
    try:
        port = int(proc.stdout.readline())
        with open(f"/proc/{proc.pid}/stat", "rb") as f, pytest.raises(UnicodeDecodeError):
            f.read().decode()
        assert ks._start_time(proc.pid).isdigit() and ks._state_of(proc.pid) in ("S", "R")
        assert ks.listening_ports(proc.pid) == [port]
        with socket.create_connection(("127.0.0.1", port)) as c:
            assert ks._owned_by(c, proc.pid) == ""
    finally:
        proc.kill()
        proc.wait()
