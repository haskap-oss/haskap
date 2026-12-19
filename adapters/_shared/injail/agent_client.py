# adapters/_shared/injail/agent_client.py
# Purpose: Inside an orchestrator's jail, the "claude" or "codex" its adapter put on PATH
#   when that agent runs in a jail of its own (a run with two connections): it holds no
#   grant and has no way out. It asks Haskap, over the one socket bound into this jail
#   (harness.entries.agent_jails), to start the agent with the orchestrator's arguments in
#   the current folder, then relays its stdin, stdout and stderr and exits with its exit
#   code. A refusal is printed on stderr with exit code 64, as the wrapper of an agent in the
#   same jail refuses. SIGTERM, SIGINT or SIGHUP stop the agent.
# Used by: the relay wrappers adapters/_shared/host_agents.py writes (own_jail).
#   Standard library only, run with the system python and -I.

import base64
import json
import os
import signal
import sys
import threading

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client

SOCKET = os.environ.get("HASKAP_AGENT_SOCKET") or "/run/haskap-agents.sock"


def main() -> int:
    command, args = sys.argv[1], sys.argv[2:]
    try:
        s = unix_client.connect(SOCKET)
    except OSError as exc:
        print(f"{command}: Haskap's agent launcher is not reachable ({exc})", file=sys.stderr)
        return 64
    f = s.makefile("rwb", buffering=0)
    lock = threading.Lock()

    def send(obj):
        with lock:
            try:
                f.write(json.dumps(obj).encode() + b"\n")
            except OSError:
                pass

    send({"command": command, "argv": args, "cwd": os.getcwd()})
    first = json.loads(f.readline() or b"{}")
    if first.get("event") != "started":
        print(f"{first.get('reason') or 'not started'}", file=sys.stderr)
        return 64

    def stop(*_):
        send({"op": "stop"})

    # (Windows has no SIGHUP; its console's Ctrl+Break is SIGBREAK there.)
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)

    def pump():
        try:
            while True:
                chunk = os.read(0, 1 << 16)
                if not chunk:
                    break
                send({"op": "stdin", "data": base64.b64encode(chunk).decode("ascii")})
        except OSError:
            pass
        send({"op": "stdin_eof"})

    threading.Thread(target=pump, daemon=True).start()
    code = 1
    for line in iter(f.readline, b""):
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("event") == "out":
            fd = 2 if msg.get("fd") == 2 else 1
            data = base64.b64decode(msg.get("data") or "")
            try:
                while data:
                    data = data[os.write(fd, data):]
            except OSError:
                pass
        elif msg.get("event") == "exited":
            code = int(msg.get("returncode", 1))
            break
    # A signalled agent's code is negative here: as a shell reports it.
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main())
