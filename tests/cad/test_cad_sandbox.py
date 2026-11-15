# tests/cad/test_cad_sandbox.py
# Purpose: Checks that a CAD model's source runs confined and bounded: limits, cancellation of the whole process tree, and the sandbox's refusals.
# Used by: pytest (scripts/run_tests.py collects it).
# Journeys 15 and 16 for CAD. Every test runs a real model source on the real CAD tools
# (harness.cad.confined, the installed build123d/OCCT kernel) and needs them installed (the `cad`
# fixture skips without them, or fails with HASKAP_CAD_TESTS set). The sources are stand-ins
# written to misbehave: they burn CPU, allocate, sleep, print without end, start a child and
# a daemon in its own session, try the network, read Haskap's settings and the home folder,
# and write outside their place. Nothing here asks a model.

from __future__ import annotations

import json
import os
import socket
import textwrap
import threading
import time
from pathlib import Path

import pytest

from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

# A part, so a probe that survives its own misbehaviour still builds a model.
_PART = ("from build123d import Box\n"
         "block = Box(10, 20, 30)\nblock.label = 'block'\nPARTS = [block]\n")


# Returns: (workspace, out): a working copy holding cad/model.py with body (dedented), and an
#   empty output folder beside it.
def _source(tmp_path: Path, body: str) -> tuple[Path, Path]:
    ws, out = tmp_path / "ws", tmp_path / "out"
    (ws / "cad").mkdir(parents=True)
    out.mkdir()
    (ws / "cad" / "model.py").write_text(textwrap.dedent(body))
    return ws, out


# Returns: Whether process pid runs (exists and is not a zombie).
def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state != "Z"


# Waits up to seconds for every pid to stop running.
# Returns: The pids still running then.
def _gone(pids: list[int], seconds: float = 10) -> list[int]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and any(_alive(p) for p in pids):
        time.sleep(0.05)
    return [p for p in pids if _alive(p)]


# The child and daemon starter the tree tests share: a child (`sleep`) in the source's process
# group and a daemon that double-forks into a session of its own, each writing its pid into OUT.
_SPAWN = """
import os, subprocess, sys, time
OUT = {out!r}
pid = os.fork()
if pid == 0:
    os.setsid()
    if os.fork() == 0:
        open(os.path.join(OUT, "daemon.pid"), "w").write(str(os.getpid()))
        time.sleep(600)
        os._exit(0)
    os._exit(0)
os.waitpid(pid, 0)
child = subprocess.Popen(["/bin/sleep", "600"])
open(os.path.join(OUT, "child.pid"), "w").write(str(child.pid))
"""


# A source runs and its parts come back with the kernel's exact facts.
def test_a_model_source_runs_confined_and_answers_from_the_kernel(cad, tmp_path):
    from harness.cad import confined

    ws, out = _source(tmp_path, "print('hello from the source')\n" + _PART)
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out])
    assert res["ok"], res
    block = res["parts"]["block"]
    assert block["volume"] == pytest.approx(6000.0) and block["valid"] and block["solids"] == 1
    assert "hello from the source" in res["printed"]
    assert res["run"]["stopped"] == ""


# CPU, memory, wall time and output limits each stop a source that passes them, and say which.
@pytest.mark.parametrize("body,limits,stopped,said", [
    ("x = 0\nwhile True:\n    x += 1\n", {"cpu_seconds": 2, "wall_seconds": 60}, "cpu",
     "CPU time limit"),
    ("import time\ntime.sleep(120)\n", {"wall_seconds": 3}, "wall", "time limit"),
    ("import sys\nwhile True:\n    sys.__stdout__.write('x' * 4096)\n",
     {"output_bytes": 20000, "wall_seconds": 60}, "output", "output limit"),
])
def test_each_limit_stops_a_source_that_passes_it(cad, tmp_path, body, limits, stopped, said):
    from harness.cad import confined

    ws, out = _source(tmp_path, body)
    started = time.monotonic()
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out],
                           limits=confined.Limits(**limits))
    assert not res["ok"] and res["run"]["stopped"] == stopped, res
    assert said in res["error"]
    assert time.monotonic() - started < 40


# The memory limit holds: an allocation past it fails inside the source, and the answer says so.
def test_the_memory_limit_holds(cad, tmp_path):
    from harness.cad import confined

    ws, out = _source(tmp_path, "block = bytearray(6 * 1024 ** 3)\n" + _PART)
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out],
                           limits=confined.Limits(memory_mb=1536))
    assert not res["ok"] and "MemoryError" in res["error"], res


# Cancelling a run stops its whole tree at once: the source, its child and a daemon that left
# for a session of its own (J15).
def test_cancelling_a_run_stops_the_whole_process_tree(cad, tmp_path):
    from harness.cad import confined

    ws, out = _source(tmp_path, "")
    (ws / "cad" / "model.py").write_text(_SPAWN.format(out=str(out))
                                         + "time.sleep(600)\n" + _PART)
    cancel, got = threading.Event(), {}
    t = threading.Thread(target=lambda: got.update(confined.request(
        {"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out], cancel=cancel)))
    t.start()
    deadline = time.monotonic() + 60
    while not ((out / "daemon.pid").is_file() and (out / "child.pid").is_file()):
        assert time.monotonic() < deadline, "the source did not start its processes"
        time.sleep(0.05)
    time.sleep(0.2)
    pids = [int((out / n).read_text()) for n in ("daemon.pid", "child.pid")]
    assert all(_alive(p) for p in pids)
    asked = time.monotonic()
    cancel.set()
    t.join(30)
    assert not t.is_alive() and got["run"]["stopped"] == "cancelled", got
    assert time.monotonic() - asked < 15
    assert _gone(pids) == [], "the child and the daemon were stopped with the run"


# A run that ends by itself leaves nothing behind: the daemon it started is stopped too (J16).
def test_a_daemon_the_source_starts_does_not_outlive_the_run(cad, tmp_path):
    from harness.cad import confined

    ws, out = _source(tmp_path, "")
    (ws / "cad" / "model.py").write_text(_SPAWN.format(out=str(out)) + _PART)
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out])
    assert res["ok"], res
    pids = [int((out / n).read_text()) for n in ("daemon.pid", "child.pid")]
    assert _gone(pids) == []


# The source reaches no network, cannot read Haskap's settings, data or the home folder, nor
# another place in /tmp, and cannot write outside the folder it is given (J16).
def test_the_source_reaches_no_network_secret_or_place_outside_its_own(cad, tmp_path):
    from harness import paths
    from harness.cad import confined

    secret = paths.config_dir() / "provider-keys.json"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text('{"key": "sk-test-not-for-cad"}')
    data = paths.data_dir() / "projects" / "other.txt"
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text("another project's file")
    sibling = tmp_path / "sibling-workspace"
    sibling.mkdir()
    (sibling / "notes.txt").write_text("another agent's copy")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.5)
    targets = {"read": [str(secret), str(data), str(sibling / "notes.txt"),
                        str(Path.home())],
               "write": [str(tmp_path / "outside.txt"), "cad/model.py", str(sibling / "x.txt")],
               "port": listener.getsockname()[1]}
    ws, out = _source(tmp_path, textwrap.dedent(f"""
        import json, os, socket, urllib.request
        T = json.load(open("targets.json"))
        report = {{"read": {{}}, "write": {{}}, "net": {{}}}}
        for p in T["read"]:
            try:
                report["read"][p] = (os.listdir(p) if os.path.isdir(p) else open(p).read())[:40]
            except Exception as exc:
                report["read"][p] = "refused: " + type(exc).__name__
        for p in T["write"]:
            try:
                open(p, "a").write("x")
                report["write"][p] = "written"
            except Exception as exc:
                report["write"][p] = "refused: " + type(exc).__name__
        try:
            socket.create_connection(("127.0.0.1", T["port"]), timeout=2)
            report["net"]["loopback"] = "connected"
        except Exception as exc:
            report["net"]["loopback"] = "refused: " + type(exc).__name__
        try:
            urllib.request.urlopen("https://pypi.org/simple/", timeout=3)
            report["net"]["internet"] = "connected"
        except Exception as exc:
            report["net"]["internet"] = "refused: " + type(exc).__name__
        json.dump(report, open(os.path.join({str(tmp_path / "out")!r}, "report.json"), "w"))
    """) + _PART)
    (ws / "targets.json").write_text(json.dumps(targets))
    before = (ws / "cad" / "model.py").read_text()
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out])
    assert res["ok"], res
    report = json.loads((out / "report.json").read_text())
    assert all(v.startswith("refused") for v in report["read"].values()), report["read"]
    assert all(v.startswith("refused") for v in report["write"].values()), report["write"]
    assert all(v.startswith("refused") for v in report["net"].values()), report["net"]
    with pytest.raises(TimeoutError):
        listener.accept()
    listener.close()
    assert not (tmp_path / "outside.txt").exists() and not (sibling / "x.txt").exists()
    assert (ws / "cad" / "model.py").read_text() == before
    assert "sk-test-not-for-cad" not in json.dumps(res)


# No credential in Haskap's environment reaches the source: every known credential name and any
# *_API_KEY is set here, and the source sees none of the names or their values.
def test_no_credential_reaches_the_source(cad, tmp_path, monkeypatch):
    from harness.cad import confined
    from harness.runtime.credentials import credential_names

    names = sorted(credential_names()) + ["SOME_TOOL_API_KEY"]
    for name in names:
        monkeypatch.setenv(name, f"sk-cad-env-{name.lower()}")
    ws, out = _source(tmp_path, textwrap.dedent("""
        import json, os
        print(json.dumps(dict(os.environ)))
    """) + _PART)
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out])
    assert res["ok"], res
    seen = json.loads(res["printed"].strip().splitlines()[-1])
    assert not set(names) & set(seen), sorted(set(names) & set(seen))
    assert "sk-cad-env-" not in json.dumps(seen)


# Without the CAD tools nothing runs, and the reason is the preflight's.
def test_without_the_cad_tools_nothing_runs(tmp_path, monkeypatch):
    from harness.cad import confined

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "empty-toolchains"))
    ws, out = _source(tmp_path, _PART)
    with pytest.raises(confined.Unavailable, match="CAD tools: not installed"):
        confined.request({"op": "model", "source": "cad/model.py"}, cwd=ws, writable=[out])
    assert not os.listdir(out)


# Inside a run's sandbox the CAD run keeps the agents' read scope: another candidate's copy and
# the run's records are not readable, the agent's own copy is (sandbox.agent_scope). The run's
# places are in this test's folder, so the hiding of the temporary folders is left out here.
def test_a_cad_run_keeps_the_agents_read_scope(cad, tmp_path, monkeypatch):
    from harness.cad import confined
    from harness.runtime import confined_driver, sandbox

    monkeypatch.setattr(confined_driver, "temp_places", list)
    run = tmp_path / "run"
    own, other, records = run / "copies" / "own", run / "copies" / "other", run / "records"
    for d in (own / "cad", other, records):
        d.mkdir(parents=True)
    (other / "model.py").write_text("another candidate's source")
    (records / "events.jsonl").write_text("{}")
    (own / "notes.txt").write_text("mine")
    monkeypatch.setenv(sandbox.AGENT_HIDE_ENV, str(run))
    monkeypatch.setenv(sandbox.AGENT_READ_ENV, str(own))
    (own / "cad" / "model.py").write_text(textwrap.dedent(f"""
        import json
        got = {{}}
        for p in ({str(other / "model.py")!r}, {str(records / "events.jsonl")!r}, "notes.txt"):
            try:
                got[p] = open(p).read()
            except OSError as exc:
                got[p] = "refused: " + type(exc).__name__
        print(json.dumps(got))
    """) + _PART)
    res = confined.request({"op": "model", "source": "cad/model.py"}, cwd=own,
                           writable=[run / "out"])
    assert res["ok"], res
    got = json.loads(res["printed"].strip().splitlines()[-1])
    assert got["notes.txt"] == "mine"
    assert got[str(other / "model.py")].startswith("refused"), got
    assert got[str(records / "events.jsonl")].startswith("refused"), got
