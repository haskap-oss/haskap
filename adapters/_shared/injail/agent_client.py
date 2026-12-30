# adapters/_shared/injail/agent_client.py
# Purpose: Inside an orchestrator's jail, the "claude" or "codex" its adapter put on PATH
#   when that agent runs in a jail of its own (a run with two connections): it holds no
#   grant and has no way out. It asks Haskap, over the one socket bound into this jail
#   (harness.entries.agent_jails), to start the agent with the orchestrator's arguments in
#   the current folder, then relays its stdin, stdout and stderr and exits with its exit
#   code. A refusal is printed on stderr with exit code 64, as the wrapper of an agent in the
#   same jail refuses. SIGTERM, SIGINT or SIGHUP stop the agent.
#   With --terminal first, the agent is one that works in a terminal (Gas City's, in a tmux
#   pane): this pane is passed on as it is, its keys and its size in the frames of
#   agent_terminal.py, which gives the agent its terminal there; the variables named after it
#   (NAME, or NAME* for all that start so) go with the request.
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


# This terminal as an agent in another jail has it: its settings put back as this ends.
class Pane:

    def __init__(self) -> None:
        import termios
        import tty

        self.settings = termios.tcgetattr(0)
        tty.setraw(0)

    # Returns: its size as a frame.
    @staticmethod
    def size() -> bytes:
        cols, rows = os.get_terminal_size(0)
        return frame(b"s", b"%d %d" % (rows, cols))

    def close(self) -> None:
        import termios

        termios.tcsetattr(0, termios.TCSADRAIN, self.settings)


# Returns: ``data`` as a frame of ``kind`` (agent_terminal.py).
def frame(kind: bytes, data: bytes) -> bytes:
    return kind + len(data).to_bytes(4, "big") + data


# Returns: The variables of this process ``names`` name (NAME, or NAME* for all that start so).
def passed(names: list[str]) -> dict[str, str]:
    return {k: v for k, v in os.environ.items()
            if any(k == n or (n.endswith("*") and k.startswith(n[:-1])) for n in names)}


def main() -> int:
    words, more = sys.argv[1:], {}
    if words[0] == "--terminal":
        if not (os.isatty(0) and os.isatty(1)):
            print("this agent works in a terminal here", file=sys.stderr)
            return 64
        cols, rows = os.get_terminal_size(0)
        more = {"size": [rows, cols], "env": passed(words[1].split(","))}
        words = words[2:]
    command, args = words[0], words[1:]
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

    send({"command": command, "argv": args, "cwd": os.getcwd(), **more})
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

    pane = Pane() if more else None
    if pane is not None:
        def resized(*_):
            send({"op": "stdin", "data": base64.b64encode(pane.size()).decode("ascii")})

        signal.signal(signal.SIGWINCH, resized)

    def pump():
        try:
            while True:
                chunk = os.read(0, 1 << 16)
                if not chunk:
                    break
                if pane is not None:
                    chunk = frame(b"d", chunk)
                send({"op": "stdin", "data": base64.b64encode(chunk).decode("ascii")})
        except OSError:
            pass
        send({"op": "stdin_eof"})

    threading.Thread(target=pump, daemon=True).start()
    try:
        return relay(f)
    finally:
        if pane is not None:
            pane.close()


# Shows what the agent on ``f`` says until it ends. Returns: its exit code.
def relay(f) -> int:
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
