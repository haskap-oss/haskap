# harness/entries/start_check.py
# Purpose: Seeing a skill pack's newly installed release start on this computer before any run is
#   given it (harness.entries.local_pins): installed is not yet working, as a release may move a
#   port, a file or a setting Haskap's adapter starts it by. The pack's programs are started as a
#   run starts them, in its host agent's real jail (harness.entries.broker) with the pack's tools,
#   settings and display, on an empty folder of its own, with no way out and none of the person's
#   accounts. An adapter says what "started" means in its upgrade.py: starts(entry).
# Used by: adapters/gstack_adapter/upgrade.py, adapters/godot_ai_adapter/upgrade.py,
#   tests/entries/test_start_check.py.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from harness.runtime import file_lock

# The longest a new release may take to start, in seconds.
START_S = 600

# In the jail: starts the MCP server argv[2:], does its handshake, asks its tools and calls the one
# named in argv[1] ("" for none). Prints one JSON line: {"tools": [...], "error", "text"}.
MCP_CLIENT = r'''
import json, subprocess, sys
p = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                     encoding="utf-8")
def send(m):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
    p.stdin.flush()
def rpc(i, method, params):
    send({"id": i, "method": method, "params": params})
    while True:
        line = p.stdout.readline()
        if not line:
            sys.exit("its MCP server ended before it answered")
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("id") == i:
            if "error" in m:
                sys.exit("its MCP server answered " + method + " with " + json.dumps(m["error"]))
            return m["result"]
rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "haskap", "version": "1"}})
send({"method": "notifications/initialized"})
tools, cursor = [], None
while True:
    got = rpc(2, "tools/list", {"cursor": cursor} if cursor else {})
    tools += [t["name"] for t in got["tools"]]
    cursor = got.get("nextCursor")
    if not cursor:
        break
out = {"tools": tools, "error": False, "text": ""}
if sys.argv[1]:
    r = rpc(3, "tools/call", {"name": sys.argv[1], "arguments": {}})
    out["error"] = bool(r.get("isError"))
    out["text"] = " ".join(c.get("text", "") for c in r.get("content", []))[:3000]
print(json.dumps(out))
p.stdin.close()
try:
    p.wait(60)
except subprocess.TimeoutExpired:
    p.kill()
'''


# Returns: The host agent the check's jail is of: the first of ``entry``'s hosts installed here.
# Errors: ValueError when none is.
def _host(entry) -> str:
    from harness.entries import install, registry

    for h in entry.manifest.pack.hosts:
        e = registry.get(h)
        if e is not None and install.installed(e) is not None:
            return h
    raise ValueError("none of the agents it runs on is installed here, so it could not be started")


# Runs ``argv`` in the jail a run of pack ``entry`` has, on an empty working folder, with
# ``env`` over the pack's own settings and ``files`` ({name: text}) put beside the working folder;
# "{files}" in ``argv`` is where they are.
# Returns: (its exit code, its output, the end of its errors and of each log it left there).
# Errors: ValueError when it cannot be started or did not end in time.
def jailed(entry, argv: list[str], *, env: dict[str, str] | None = None,
           files: dict[str, str] | None = None) -> tuple[int, str, str]:
    from harness.entries import broker
    from harness.runtime import winsock_unix
    from harness.runtime.run_env import subprocess_env

    host = _host(entry)
    with file_lock.temporary_folder(prefix="haskap-start-", ignore_cleanup_errors=True) as top:
        run, ptmp = Path(top) / "run", Path(top) / "ptmp"
        ws, scratch = run / "ws", run / "scratch"
        for d in (ws, scratch / "home", ptmp):
            d.mkdir(parents=True)
        for name, text in (files or {}).items():
            (scratch / name).write_text(text, encoding="utf-8")
        # A way out nothing answers.
        relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
        b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
        req = {"entry": host, "pack": entry.id, "proxy_socket": "/tmp/relay.sock",
               "plan": {"argv": [a.replace("{files}", str(scratch)) for a in argv],
                        "env": {"HOME": str(scratch / "home"), "TMPDIR": str(scratch),
                                "NO_PROXY": "127.0.0.1,localhost",
                                "no_proxy": "127.0.0.1,localhost", **(env or {})},
                        "chdir": str(ws), "ro": [], "rw": [str(ws), str(scratch)]}}
        screen = None
        try:
            screen = b.display_for(req)
            # (Its third token of the launch, the person's accounts, is left out.)
            cmd, jail_env, _tokens = b.command(req, display=screen)
            if screen is not None:
                screen.start()
            done = subprocess.run(cmd, env=subprocess_env(jail_env, harness_tools=False),
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=START_S, check=False)
        except broker.Refused as exc:
            raise ValueError(str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError(f"it had not started after {START_S // 60} minutes") from exc
        finally:
            if screen is not None:
                screen.close()
            relay.close()
            b.stop()
        said = done.stderr.strip()[-1200:]
        for log in sorted(scratch.glob("*.log")):
            said += f"\n{log.name}: " + log.read_text(encoding="utf-8",
                                                      errors="replace").strip()[-600:]
        return done.returncode, done.stdout, said.strip()


# Starts the MCP server ``name`` of pack ``entry`` as its hosts do and calls its tool ``call``.
# Returns: The tools it says it has.
# Errors: ValueError saying why, when it does not start, the call fails, or it lacks one of the
#   tools its manifest offers.
def mcp(entry, name: str, call: str = "") -> list[str]:
    from harness.entries import packs

    server = packs.mcp_servers(entry)[name]
    code, out, said = jailed(entry, ["/usr/bin/python3", "-I", "{files}/client.py", call,
                                     server["command"], *server["args"]],
                             env=server["env"], files={"client.py": MCP_CLIENT})
    lines = [line for line in out.splitlines() if line.startswith('{"tools"')]
    if code != 0 or not lines:
        raise ValueError(f"it was installed but did not start: {said or f'exit code {code}'}")
    got = json.loads(lines[-1])
    if got["error"]:
        raise ValueError(f"it started, but its {call} failed: {got['text'][:600]}")
    missing = [t for t in server["tools"] if t not in got["tools"]]
    if missing:
        raise ValueError(f"it started without its tools {', '.join(missing)}")
    return got["tools"]
