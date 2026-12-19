#!/usr/bin/python3 -I
# adapters/_shared/injail/container_tool.py
# Purpose: A skill pack's program that runs on a pinned container image (MLT's
#   melt), on its host agent's PATH: run by its command name (a link in the host's tools
#   folder, harness.entries.packs.TOOLS_INSIDE), it asks Haskap's container engine for a
#   container of that program's pinned image, runs the program in it with the arguments it
#   was given, in the folder it was run from, prints what the program prints and exits with
#   its exit code; the container is removed after.
# Used by: harness.entries.broker (links each of a pack's container tools, manifest
#   pack.container_tools, to this file in its host's jail). Standard library only; imports
#   nothing from Haskap.
#
# Every control is the engine's (harness.runtime.container_engine), outside the host's jail:
# only the pack's pinned images run, the container sees only the host's own writable places
# (with the same folders hidden or read-only as in the host's jail) and the pack's read-only
# files the manifest names, it has no network, the command is checked by Haskap's command
# check before it runs, and it is held to the pack's memory limit. This file only asks.
#
#   HASKAP_CONTAINER_SOCKET  the engine's socket in the host's jail
#   HASKAP_CONTAINER_TOOLS   JSON: {command: {"image": ref, "argv": [...], "env": {...}}}

from __future__ import annotations

import json
import os
import signal
import socket
import struct
import sys

SOCKET_ENV = "HASKAP_CONTAINER_SOCKET"
TOOLS_ENV = "HASKAP_CONTAINER_TOOLS"
# The API version prefix the engine accepts (it strips any /v1.xx).
_API = "/v1.44"


class ToolError(RuntimeError):
    pass


# One HTTP request to the engine over its Unix socket.
# Returns: (the connected socket, its reader positioned after the response's headers, the
#   status, the Content-Length or None).
def _request(path: str, method: str, route: str, obj=None):
    body = json.dumps(obj).encode() if obj is not None else b""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
    except OSError as exc:
        s.close()
        raise ToolError(f"Haskap's container engine is not reachable ({exc})") from exc
    head = f"{method} {_API}{route} HTTP/1.1\r\nHost: haskap\r\n"
    if body:
        head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
    s.sendall((head + "\r\n").encode() + body)
    rf = s.makefile("rb")
    line = rf.readline().split()
    if len(line) < 2:
        s.close()
        raise ToolError("Haskap's container engine gave no answer")
    status, length = int(line[1]), None
    while True:
        h = rf.readline()
        if h in (b"\r\n", b"\n", b""):
            break
        name, _, value = h.decode("latin-1").partition(":")
        if name.strip().lower() == "content-length":
            length = int(value.strip() or 0)
    return s, rf, status, length


# Returns: (status, the JSON answer or {}) of one call.
def _call(path: str, method: str, route: str, obj=None) -> tuple[int, dict]:
    s, rf, status, length = _request(path, method, route, obj)
    with s:
        data = rf.read(length) if length else b""
    try:
        got = json.loads(data) if data else {}
    except ValueError:
        got = {"message": data.decode("utf-8", "replace")}
    return status, got if isinstance(got, dict) else {}


def _ok(status: int, got: dict, what: str) -> dict:
    if status >= 300:
        raise ToolError(f"{what}: {got.get('message') or status}")
    return got


# Runs ``argv`` in a new container of ``image`` in ``cwd`` with ``env``, its output
# written to this process's stdout and stderr as it comes.
# Returns: Its exit code.
def run(path: str, image: str, argv: list[str], cwd: str, env: dict[str, str]) -> int:
    cid = _ok(*_call(path, "POST", "/containers/create", {"Image": image}),
              "the container could not be made")["Id"]
    done = {"removed": False}

    def remove(*_a) -> None:
        if not done["removed"]:
            done["removed"] = True
            try:
                _call(path, "DELETE", f"/containers/{cid}?force=1")
            except (OSError, ToolError):
                pass

    def stop(signum, _frame) -> None:
        remove()
        sys.exit(128 + signum)

    # (Windows has no SIGHUP; its console's Ctrl+Break is SIGBREAK there.)
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    try:
        _ok(*_call(path, "POST", f"/containers/{cid}/start"), "the container could not start")
        ex = _ok(*_call(path, "POST", f"/containers/{cid}/exec", {
            "Cmd": argv, "WorkingDir": cwd, "AttachStdout": True, "AttachStderr": True,
            "Env": [f"{k}={v}" for k, v in env.items()]}), "the command could not be given")
        s, rf, status, _length = _request(path, "POST", f"/exec/{ex['Id']}/start",
                                          {"Detach": False, "Tty": False})
        with s:
            if status >= 300:
                raise ToolError(f"the command could not start ({status})")
            outs = {1: sys.stdout.buffer, 2: sys.stderr.buffer}
            while True:
                head = rf.read(8)
                if len(head) < 8:
                    break
                stream, size = struct.unpack(">BxxxL", head)
                data = rf.read(size)
                out = outs.get(stream, sys.stderr.buffer)
                out.write(data)
                out.flush()
        info = _ok(*_call(path, "GET", f"/exec/{ex['Id']}/json"), "its exit code is unknown")
        return int(info.get("ExitCode") or 0)
    finally:
        remove()


def main(argv: list[str]) -> int:
    name = os.path.basename(argv[0])
    try:
        tools = json.loads(os.environ.get(TOOLS_ENV) or "{}")
    except ValueError:
        tools = {}
    tool = tools.get(name) if isinstance(tools, dict) else None
    path = os.environ.get(SOCKET_ENV, "")
    if not isinstance(tool, dict) or not path:
        print(f"{name}: not a container tool of this run", file=sys.stderr)
        return 127
    try:
        return run(path, str(tool["image"]), [*map(str, tool["argv"]), *argv[1:]],
                   os.getcwd(), {str(k): str(v) for k, v in (tool.get("env") or {}).items()})
    except ToolError as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 125


if __name__ == "__main__":
    sys.exit(main(sys.argv))
