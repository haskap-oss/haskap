#!/usr/bin/python3 -I
# adapters/kimi_cli_adapter/shim/haskap_kimi_server.py
# Purpose: Stands between Kimi CLI and a tool server it starts, passing on what each says: a server
#   that ends before it has answered (its program is not there, or Haskap's check refused it) leaves
#   the pinned Kimi CLI waiting for it for ever, so its run would never start. Then this answers in
#   its place as a server with no tools, and writes why in SAID ("<name>: <its last words>"), for
#   the run's outcome.
# Used by: adapters/kimi_cli_adapter/own_runs.py (servers). Standard library only, run with the
#   system python and -I.
#
#   python3 -I haskap_kimi_server.py SAID NAME PROGRAM ARGUMENT...

import json
import subprocess
import sys
import threading


def main(argv):
    said, name, command = argv[0], argv[1], argv[2:]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    waiting, lock, words = {}, threading.Lock(), []
    turn = threading.Lock()     # (Held where ``dead`` and ``waiting`` must agree.)
    dead = answered = False

    # Writes one message to Kimi CLI.
    def say(line):
        with lock:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()

    # Answers request ``m`` as a server with no tools.
    def stand_in(m):
        if m.get("method") == "initialize":
            out = {"protocolVersion": (m.get("params") or {}).get("protocolVersion"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": name, "version": "0"}}
        else:
            out = {"tools": []} if m.get("method") == "tools/list" else {}
        say(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": out}).encode() + b"\n")

    # Passes on the server's own words, the last ones kept.
    def errors():
        for line in proc.stderr:
            words[:] = [*words[-4:], line.decode("utf-8", "replace").strip()]
            sys.stderr.buffer.write(line)
            sys.stderr.buffer.flush()

    # Passes on its answers to its end; one that never answered is stood in for.
    def answers():
        nonlocal answered, dead
        for line in proc.stdout:
            answered = True
            say(line)
        proc.wait()
        listening.join(5)
        if answered:
            # (Kimi CLI sees its end as it would without this.)
            sys.stdout.buffer.close()
            return
        with open(said, "a", encoding="utf-8") as f:
            f.write(f"{name}: {(' '.join(w for w in words if w) or 'it ended')[:300]}\n")
        with turn:
            dead = True
        for m in list(waiting.values()):
            stand_in(m)

    listening = threading.Thread(target=errors, daemon=True)
    listening.start()
    threading.Thread(target=answers, daemon=True).start()
    for line in sys.stdin.buffer:
        try:
            m = json.loads(line)
        except ValueError:
            m = None
        asks = isinstance(m, dict) and "id" in m and "method" in m
        with turn:
            gone = dead
            if asks and not gone and not answered:
                waiting[str(m["id"])] = m
        if gone:
            if asks:
                stand_in(m)
            continue
        try:
            proc.stdin.write(line)
            proc.stdin.flush()
        except OSError:
            continue
    try:
        proc.stdin.close()
        proc.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
