# tests/entries/test_vhs_publish.py
# Purpose: Checks `vhs publish` in Haskap: the `vhs` its host runs (adapters/vhs_adapter/shim/
#   vhs.py) gives VHS every other command unchanged and only asks Haskap to publish (its publish
#   command, a tape's --publish, VHS_PUBLISH); its sender (adapters/vhs_adapter/sender.py) takes
#   a GIF of the run's own folders alone (harness.entries.senders Context.file), asks the person
#   with its name and size, sends nothing on their no, and on their yes runs VHS's own `vhs
#   publish` on the copy they were asked about; its jail may reach only the ports the manifest
#   names; and, where VHS is installed, that jail's VHS reaches ghost.charm.sh's SSH port (a
#   stand-in here, which hears an SSH client and hangs up) and no upload is claimed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from harness.entries import broker, homes, install, registry, senders

GIF = b"GIF89a" + b"\0" * 40


def _entry() -> registry.Entry:
    e = registry.get("vhs")
    assert e is not None
    return e


# Returns: The module at ``name`` in VHS's adapter folder.
def _module(name: str):
    spec = importlib.util.spec_from_file_location("haskap_test_vhs_" + Path(name).stem,
                                                  _entry().adapter_dir / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_tapes_gif_is_the_last_one_it_or_its_options_name():
    v = _module("shim/vhs.py")
    tape = 'Output "/out/a b.gif"\nOutput demo.mp4\n  Output \'c.gif\'\nType "Output x.gif"\n'
    assert v.its_gif([], tape) == "c.gif"
    assert v.its_gif(["-o", "z.gif"], tape) == v.its_gif(["--output=z.gif"], tape) == "z.gif"
    assert v.its_gif([], "Output demo.mp4\n") == ""
    assert v.without_publish(["demo.tape", "-p", "-o", "z.gif"]) == (["demo.tape", "-o", "z.gif"], True)
    assert v.without_publish(["-qp", "demo.tape"]) == (["-q", "demo.tape"], True)
    assert v.without_publish(["-q", "demo.tape"]) == (["-q", "demo.tape"], False)


# The command in the jail, with a stand-in for VHS (it writes down its arguments) and for
# Haskap's ask socket (it answers with a link).
@pytest.mark.skipif(sys.platform == "win32", reason="a Unix socket and a shell script")
def test_the_command_hands_only_publishing_to_haskap(tmp_path):
    program = tmp_path / "real-vhs"
    program.write_text(f'#!/bin/sh\necho "$@" "[$VHS_PUBLISH]" >> {tmp_path}/ran\ncat > /dev/null\n')
    program.chmod(0o755)
    (tmp_path / "demo.gif").write_bytes(GIF)
    (tmp_path / "demo.tape").write_text("Output demo.gif\n")
    short = Path(tempfile.mkdtemp(prefix="hv-", dir="/tmp"))
    asked: list[dict] = []
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(str(short / "a.sock"))
    srv.listen(4)

    # Answers each request with a link.
    def answer() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                asked.append(json.loads(conn.makefile("rb").readline()))
                conn.sendall(b'{"sent": true, "text": "https://vhs.charm.sh/vhs-1.gif"}\n')

    threading.Thread(target=answer, daemon=True).start()

    # Runs the command with ``args``. Returns: its result.
    def run(*args, given="", **env):
        return subprocess.run(
            [sys.executable, "-B", str(_entry().adapter_dir / "shim" / "vhs.py"), *args],
            cwd=tmp_path, input=given, capture_output=True, text=True, timeout=30, check=False,
            env={"PATH": os.environ["PATH"], "VHS_PROGRAM": str(program),
                 "HASKAP_ASK_SOCKET": str(short / "a.sock"), **env})

    try:
        assert run("validate", "demo.tape").returncode == 0
        assert run("demo.tape", "--output", "x.gif").returncode == 0
        assert asked == []
        want = {"op": "send", "sender": "vhs-publish", "file": str((tmp_path / "demo.gif").resolve())}
        got = run("publish", "demo.gif")
        assert got.returncode == 0 and got.stdout.strip() == "https://vhs.charm.sh/vhs-1.gif"
        assert run("demo.tape", "--publish").stdout.strip().endswith("vhs-1.gif")
        assert run(given="Output demo.gif\n", VHS_PUBLISH="true").stdout.strip().endswith("vhs-1.gif")
        assert asked == [want] * 3
        for bad in (("publish", "demo.tape"), ("publish", "none.gif"), ("publish",)):
            assert run(*bad).returncode == 1, bad
        assert asked == [want] * 3
        # VHS itself was never told to publish.
        assert (tmp_path / "ran").read_text().splitlines() == [
            "validate demo.tape []", "demo.tape --output x.gif []", "demo.tape []", "[]"]
    finally:
        srv.close()
        shutil.rmtree(short, ignore_errors=True)


# Returns: A sender's context for VHS whose run's folders are ``ws`` and ``out`` in
#   ``tmp_path``, the person answering ``choice``, and what they were asked.
def _context(tmp_path: Path, choice, **more):
    questions: list[tuple] = []

    def ask(question: str, choices: list) -> dict:
        questions.append((question, choices))
        return {"answered": False, "why": "no answer"} if choice is None else \
            {"answered": True, "choice": choice}

    for name in ("ws", "out"):
        (tmp_path / name).mkdir(exist_ok=True)
    more = {"broker_path": "", "tmp": tmp_path, **more}
    return senders.Context(_entry(), ask=ask, folder=tmp_path / "senders",
                           places=(tmp_path / "ws", tmp_path / "out"), **more), questions


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a privilege there")
def test_a_sender_is_given_a_file_of_the_run_alone(tmp_path):
    ctx, _ = _context(tmp_path, 0)
    (tmp_path / "own.gif").write_bytes(GIF)
    (tmp_path / "out" / "demo.gif").write_bytes(GIF)
    (tmp_path / "out" / "away.gif").symlink_to(tmp_path / "own.gif")
    (tmp_path / "ws" / "in.gif").symlink_to(tmp_path / "out" / "demo.gif")
    (tmp_path / "ws" / "up").symlink_to(tmp_path)
    os.mkfifo(tmp_path / "ws" / "pipe.gif")
    for n, ok in enumerate((tmp_path / "out" / "demo.gif", tmp_path / "ws" / "in.gif")):
        assert ctx.file(str(ok), tmp_path / f"copy{n}").read_bytes() == GIF
    for bad in ("", str(tmp_path / "own.gif"), str(tmp_path / "out" / "away.gif"),
                str(tmp_path / "ws" / "up" / "own.gif"), str(tmp_path / "ws" / ".." / "own.gif"),
                str(tmp_path / "ws" / "pipe.gif"), str(tmp_path / "ws"), str(tmp_path / "ws" / "no.gif")):
        with pytest.raises(ValueError):
            ctx.file(bad, tmp_path / "bad")
        assert not (tmp_path / "bad").exists(), bad


def test_nothing_is_sent_without_the_persons_yes_and_the_copy_they_saw_is_sent(tmp_path, monkeypatch):
    mod = _module("sender.py")
    (tmp_path / "it").mkdir()
    monkeypatch.setattr(install, "installed", lambda _e: tmp_path / "it")
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    sent: list[tuple] = []

    # Its jail's stand-in: keeps what it was started with, and answers as upstream does.
    def jailed(argv, **kw):
        sent.append((argv[1], Path(argv[2]).read_bytes(), kw["ports"], kw.get("hosts", ())))
        return {"event": "exited", "returncode": 0, "output": "https://vhs.charm.sh/vhs-1.gif"}, []

    gif = tmp_path / "out" / "demo.gif"
    for choice, said in ((1, "chose not to"), (None, "did not answer")):
        ctx, questions = _context(tmp_path, choice)
        gif.write_bytes(GIF)
        ctx.jailed = jailed
        got = mod.publish({"file": str(gif)}, ctx)
        assert got["sent"] is False and said in got["text"], got
        (question, choices), = questions
        assert "demo.gif" in question and "vhs.charm.sh" in question and "anyone with its link" in question
        assert choices == ["Publish it", "Don't publish it"]
    assert sent == []
    ctx, _ = _context(tmp_path, 0)

    # The run rewrites its GIF while the person reads the question.
    def ask(question, choices):
        gif.write_bytes(b"GIF89a other")
        return {"answered": True, "choice": 0}

    ctx.jailed, ctx._ask = jailed, ask
    assert mod.publish({"file": str(gif)}, ctx) == {"sent": True, "text": "https://vhs.charm.sh/vhs-1.gif"}
    assert sent == [("publish", GIF, {"ghost.charm.sh": (22,)}, ())]
    # Not a GIF: the person is not even asked.
    (tmp_path / "out" / "notes.gif").write_bytes(b"my notes")
    ctx, questions = _context(tmp_path, 0)
    assert mod.publish({"file": str(tmp_path / "out" / "notes.gif")}, ctx)["sent"] is False
    assert questions == []
    rows = [json.loads(x) for x in (tmp_path / "senders" / "publish.jsonl").read_text().splitlines()]
    assert [r.get("decision") for r in rows] == ["declined", "unanswered", "yes", None]


# Returns: Whether VHS is installed here and its jail can run.
def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return sys.platform == "linux" and install.installed(_entry()) is not None and _bwrap_works()


# VHS's own `vhs publish`, in the sender's jail through the real broker: it finds
# ghost.charm.sh and reaches it on port 22 through the jail's one way out, as an SSH client
# (its first line); the stand-in there hangs up, so nothing is said to be published. The same
# jail may ask for no other port.
@pytest.mark.skipif(not _ready(), reason="VHS is not installed here, or no sandbox")
def test_vhs_publishes_over_ssh_from_a_jail_of_its_own(tmp_path, monkeypatch):
    from harness.entries import way_out
    from harness.runtime import browser_gate

    srv = socket.create_server(("127.0.0.1", 0))
    first: list[bytes] = []

    # Keeps the first line of each connection and hangs up.
    def answer() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.sendall(b"SSH-2.0-standin\r\n")
                first.append(conn.makefile("rb").readline())

    threading.Thread(target=answer, daemon=True).start()
    address, real = "203.0.113.7", socket.create_connection
    monkeypatch.setattr(browser_gate, "vetted", lambda host, port, local: (
        ((socket.AF_INET, (address, port)),), "") if host == "ghost.charm.sh" else ((), "no such host"))
    monkeypatch.setattr(way_out.socket, "create_connection", lambda addr, timeout=None: real(
        srv.getsockname() if addr == (address, 22) else ("127.0.0.1", 1), timeout=timeout))
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    short = Path(tempfile.mkdtemp(prefix="hv-", dir="/tmp"))
    b = broker.Broker(short / broker.SOCKET_NAME, private_tmp=short, writable=[tmp_path]).start()
    try:
        ctx, _ = _context(tmp_path, 0, broker_path=str(short / broker.SOCKET_NAME), tmp=short)
        (tmp_path / "out" / "demo.gif").write_bytes(GIF)
        got = _module("sender.py").publish({"file": str(tmp_path / "out" / "demo.gif")}, ctx)
        assert got["sent"] is False and "could not publish it" in got["text"], got
        assert first and first[0].startswith(b"SSH-2.0-"), (first, got)
        assert (tmp_path / "home" / "publish").is_dir()
        last, _reached = ctx.jailed(["/bin/true"], env={}, ro=[], rw=[tmp_path / "out"],
                                    chdir=tmp_path / "out", ports={"ghost.charm.sh": (25,)})
        assert last["event"] == "refused" and "names no such ports" in last["reason"], last
    finally:
        b.stop()
        srv.close()
        shutil.rmtree(short, ignore_errors=True)
