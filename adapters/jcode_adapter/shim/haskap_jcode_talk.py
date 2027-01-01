# adapters/jcode_adapter/shim/haskap_jcode_talk.py
# Purpose: The jail's half of jcode's desktop helpers: what `jcode companion` and a status bar's script do
#   beside jcode's screen on a computer of its own. It gives the screen the words the person said while
#   they held the talk key, and shows it how loud they were (jcode's own requests, over its server's debug
#   socket), passes on a press of the key, a pause and a retry (the files jcode looks for), and says
#   what jcode says of its listening and how many sessions it has. It hears and begins nothing: the
#   recording is Haskap's, outside (adapters/jcode_adapter/talk.py, which names the messages).
# Used by: haskap_jcode_screen.py, for a screen that may hear the person. Standard library only.

import contextlib
import json
import os
import select
import socket
import threading
import time

import haskap_jcode_sound

# How often it looks at what jcode says of itself, in seconds; how long jcode may take to answer.
LOOK, ANSWER = 0.5, 5.0
# The longest message taken from Haskap, in bytes.
LONGEST = 1 << 24


# Returns: The text of file ``path``, at most ``most`` characters; "" when it cannot be read.
def text(path, most=8192):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(most)
    except OSError:
        return ""


# Returns: The names in folder ``path`` whose file names a process that lives.
def living(path):
    try:
        names = os.listdir(path)
    except OSError:
        return set()
    return {n for n in names if (pid := text(os.path.join(path, n), 32).strip()).isdigit() and os.path.exists(f"/proc/{pid}")}


# Asks jcode's server for ``request``. Returns: Whether it did it.
def ask(request):
    at = os.environ.get("JCODE_RUNTIME_DIR") or os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    with contextlib.suppress(OSError, ValueError), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(ANSWER)
        s.connect(os.path.join(at, "jcode-debug.sock"))
        s.sendall(json.dumps({"id": 1, **request}).encode() + b"\n")
        for line in s.makefile("rb"):
            got = json.loads(line)
            if got.get("type") in ("done", "error"):
                return got["type"] == "done"
    return False


class Helper:

    # ``home``: jcode's; ``pid``: its screen's process.
    def __init__(self, conn, home, pid):
        self.conn, self.home, self.pid = conn, home, pid
        self.jarvis = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "", "jcode-jarvis", str(pid))
        self.was = {}
        self.words, self.more = [], threading.Condition()

    def say(self, doc):
        self.conn.sendall(json.dumps(doc).encode() + b"\n")

    # Returns: The session the screen shows.
    def session(self):
        return text(os.path.join(self.home, "client_sessions", str(self.pid)), 200).strip()

    # Says what jcode says of itself, when it changed.
    def look(self):
        here = os.path.join(self.home, "internal_pids")
        open_ = living(os.path.join(self.home, "active_pids"))
        busy = living(os.path.join(self.home, "streaming_pids"))
        mine = sorted(n for n in open_ if not os.path.exists(os.path.join(here, n)))
        now = {"sessions": {"sessions": [n in busy for n in mine], "agents": len(open_) - len(mine)}}
        with contextlib.suppress(ValueError):
            got = json.loads(text(self.jarvis + ".json") or "{}")
            now["jarvis"] = {"jarvis": {k: got[k] for k in ("state", "error_reason", "error_hint", "retry_token", "counters")
                                        if k in got}}
        for k, doc in now.items():
            if self.was.get(k) != doc:
                self.was[k] = doc
                self.say(doc)

    # Makes or takes away the file jcode looks for beside its status.
    def mark(self, ending, there=True):
        with contextlib.suppress(OSError):
            if there:
                os.close(os.open(self.jarvis + ending, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))
            else:
                os.unlink(self.jarvis + ending)

    def do(self, got):
        what = got.get("do")
        if what in ("voice", "words"):
            # (How loud it is now alone counts, and the words wait for nothing of it.)
            with self.more:
                if what == "voice" and self.words and self.words[-1]["do"] == "voice":
                    self.words.pop()
                self.words.append(got)
                self.more.notify()
        elif what == "wake":
            self.mark(".wake")
        elif what in ("pause", "on"):
            self.mark(".paused", what == "pause")
        elif what == "retry":
            self.mark(".retry-" + got["token"])

    # Hands jcode what is for it, one after the other, so that Haskap is never waited for.
    def hand(self):
        while True:
            with self.more:
                while not self.words:
                    self.more.wait()
                got = self.words.pop(0)
            sid = self.session()
            if got["do"] == "voice":
                ask({"type": "voice_activity", "session_id": sid, "activity": got["activity"]})
                continue
            took = ask({"type": "transcript", "text": got["text"], "mode": "send", "session_id": sid})
            with contextlib.suppress(OSError):
                self.say({"took": took})

    def run(self):
        threading.Thread(target=self.hand, daemon=True).start()
        held, looked = b"", 0.0
        while True:
            if time.monotonic() - looked >= LOOK:
                looked = time.monotonic()
                self.look()
            if not select.select([self.conn], [], [], LOOK)[0]:
                continue
            data = self.conn.recv(65536)
            if not data or len(held) > LONGEST:
                return
            *lines, held = (held + data).split(b"\n")
            for line in lines:
                self.do(json.loads(line))


# Begins it beside the screen ``pid``, whose jcode has the folder ``home``; it ends with the screen.
def begin(home, pid):
    def run():
        # (Nothing of this may end the screen, or write into it.)
        with contextlib.suppress(OSError, ValueError, KeyError, SystemExit):
            Helper(haskap_jcode_sound.door("talk"), home, pid).run()

    if os.environ.get(haskap_jcode_sound.WORD_ENV):
        threading.Thread(target=run, daemon=True, name="haskap-talk").start()
