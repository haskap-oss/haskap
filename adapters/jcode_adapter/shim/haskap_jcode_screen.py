# adapters/jcode_adapter/shim/haskap_jcode_screen.py
# Purpose: Runs jcode's own screen and, once the person has closed it, leaves jcode's server the time
#   to read the conversation through and keep what is worth remembering (its memory extraction, one
#   request to the run's model). On a computer of its own that server goes on by itself; here the
#   run, and the server with it, would end with the screen. Before it, the tools of Haskap's servers are
#   written down for it (haskap_jcode_known.py). Beside it, the person's talk key and status bar reach it
#   (haskap_jcode_talk.py).
# Used by: adapters/jcode_adapter/runner.py (_screen), in the run's terminal. Standard library only.
#
#   python3 -I haskap_jcode_screen.py SAYS PATH PROGRAM [ARGS...]    SAYS: what the screen shows
#   meanwhile; PATH: where the screen finds programs (fenced.py), "" for where this one does

import glob
import json
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import haskap_jcode_known
import haskap_jcode_talk

# How long its server may take to see that the screen is closed, and then to be answered by the
# model, in seconds (its own requests to a model have no shorter end).
CLOSING, LEARNING = 5, 180


# Returns: How many times it began to read a conversation through, less those it has finished.
def learning(home):
    open_ = 0
    for path in glob.glob(os.path.join(glob.escape(os.environ["HOME"]), ".jcode/logs/memory-events-*.jsonl")):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line).get("event")
                except ValueError:
                    continue
                open_ += {"final_extraction_started": 1, "extraction_complete": -1}.get(event, 0)
    # (One that failed is told in its other log only.)
    for path in glob.glob(os.path.join(glob.escape(home), "logs/jcode-*.log")):
        with open(path, encoding="utf-8", errors="replace") as f:
            open_ -= sum("Optional memory extraction failed" in line for line in f)
    return open_


def main(says, path, *command):
    home = os.environ["JCODE_HOME"]
    haskap_jcode_known.write(home)
    child = subprocess.Popen(command, env={**os.environ, **({"PATH": path} if path else {})})
    haskap_jcode_talk.begin(home, child.pid)
    stopped = []

    def stop(sig, _frame):
        stopped.append(sig)
        if child.poll() is None:
            child.send_signal(sig)

    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, stop)
    # (A key pressed in the terminal is the program's own.)
    signal.signal(signal.SIGINT, lambda *_: None)
    code = child.wait()
    end = time.monotonic() + CLOSING
    active = os.path.join(home, "active_pids")
    while not stopped and time.monotonic() < end and os.path.isdir(active) and os.listdir(active):
        time.sleep(0.1)
    time.sleep(0 if stopped else 0.3)
    end, said = time.monotonic() + LEARNING, False
    while not stopped and time.monotonic() < end and learning(home) > 0:
        if not said:
            said = True
            print("\r\n" + says, flush=True)
        time.sleep(0.2)
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
