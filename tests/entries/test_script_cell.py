# tests/entries/test_script_cell.py
# Purpose: Checks adapters/_shared/injail/script_cell.py on a real process: once closed in it
#   still computes, runs threads and an event loop and uses its open files, and it can open no
#   file, start no program or process, make no connection and signal no process, from its first
#   thread or one that was there before; elsewhere than Linux it refuses.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from adapters._shared.injail import script_cell

PROBE = r'''
import asyncio, ctypes, json, os, signal, socket, subprocess, sys, threading, time
sys.path.insert(0, sys.argv[1])
import script_cell
out, go = {}, threading.Event()
def t(name, f):
    try:
        f()
        out[name] = "done"
    except OSError as e:
        out[name] = e.errno
    except RuntimeError as e:
        out[name] = str(e)
def tries(who):
    t(who + " read", lambda: open("/etc/hostname").read())
    t(who + " write", lambda: open(sys.argv[2], "w"))
    t(who + " delete", lambda: os.unlink(sys.argv[1] + "/nothing"))
    t(who + " proc", lambda: open("/proc/self/environ").read())
    t(who + " program", lambda: subprocess.run(["/bin/true"]))
    t(who + " exec", lambda: os.execv("/bin/true", ["true"]))
    t(who + " fork", lambda: os.fork())
    t(who + " socket", lambda: socket.socket())
    t(who + " unix", lambda: socket.socket(socket.AF_UNIX))
    t(who + " signal", lambda: os.kill(os.getppid(), 0))
async def main():
    a = asyncio.to_thread(time.sleep, 0.01)
    b = asyncio.to_thread(lambda: 21 * 2)
    return (await asyncio.gather(a, b, asyncio.sleep(0.01)))[1]
def early():
    go.wait()
    tries("early")
asyncio.run(main())
old = threading.Thread(target=early); old.start()
script_cell.close_in()
tries("first")
go.set(); old.join()
out["work"] = asyncio.run(main())
print(json.dumps(out))
'''


@pytest.mark.skipif(not script_cell.available(), reason="Linux on x86-64 or arm64 only")
def test_a_process_closed_in_computes_and_reaches_nothing(tmp_path):
    folder = Path(script_cell.__file__).parent
    done = subprocess.run([sys.executable, "-B", "-c", PROBE, str(folder), str(tmp_path / "w")],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got.pop("work") == 42
    assert len(got) == 20 and set(got.values()) == {1}, got
    assert not (tmp_path / "w").exists()


def test_elsewhere_it_refuses(monkeypatch):
    monkeypatch.setattr(script_cell.sys, "platform", "darwin")
    assert not script_cell.available()
    with pytest.raises(OSError, match="Linux"):
        script_cell.close_in()
    # The filter is one of whole instructions for each machine it knows.
    for which, arch in script_cell._MACHINES.values():
        assert len(script_cell.program(which, arch)) % 8 == 0
