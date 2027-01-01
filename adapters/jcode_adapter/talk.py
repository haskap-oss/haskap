# adapters/jcode_adapter/talk.py
# Purpose: The run's side of jcode's desktop helpers (desktop.py): one of these for each of jcode's screens that
#   may hear the person, in the process of its run, outside its jail. It
#   * records while the person holds the talk key, has Nari Labs turn that into words on their account
#     (nari.py), and hands jcode's screen the words as `jcode companion` would: recorded here, so
#     nothing in the jail begins, hears or keeps it;
#   * says what the meter and the icon show: whether this computer's microphone is recording for that
#     run, and how loud, from Haskap's own recorder (voice.py), never from what the jail says; what
#     jcode says of itself (that it waits, or why it stopped) is beside it, as words from a fixed list;
#   * holds a pause: until the person goes on, this run's microphone gives silence, whatever jcode asks.
#   It records only on the person's yes of this run, at their computer, unlocked, with something of Haskap's
#   on the screen that says so (the other side shows it first), for at most two minutes at a time.
# Used by: adapters/jcode_adapter/voice.py (_Door, its way "talk"), which shim/haskap_jcode_screen.py opens;
#   adapters/jcode_adapter/desktop.py speaks to it through its socket; tests/entries/test_jcode_talk.py.
#
# Both ways are lines of JSON.
#   From desktop.py: {"do": "press", "shown": bool} | {"do": "release" | "cancel" | "tap" | "pause" | "on" | "retry"}
#   To it: {"run", "always"}, then {"state": {...}} at each change, {"level"} while it records, and {"said": code}
#     (SAID) for what came of a press.
#   To the screen in the jail: {"do": "voice", "activity"} | {"do": "words", "text"} | {"do": "wake" | "pause" | "on"}
#     | {"do": "retry", "token"}; from it: {"jarvis": {...}}, {"sessions": [...]}, {"took": bool}.

from __future__ import annotations

import array
import collections
import contextlib
import json
import math
import os
import queue
import re
import secrets
import selectors
import socket
import stat
import subprocess
import threading
import time
from pathlib import Path

FOLDER = "jcode-talk"
# The longest line taken from either side, the most seconds one recording lasts, how long the words may
# take to come once it ended, and to be taken by jcode, in seconds.
LINE, LONGEST_S, WORDS_S, TAKEN_S = 1 << 16, 120, 60, 6
# How often jcode's screen is told of the sound, and how much of it its meter shows.
TICK_S, SHOWN = 0.08, 96
# What came of a press. Not recorded: "paused", "locked", "nari" (no account of theirs), "asks" (the run
# asks them first whether it may), "refused" (they said no), "recorder" (this computer has none), "unseen"
# (nothing would say so on the screen), "other" (another jcode of theirs records now), "busy". Recorded: "records",
# "writes" (let go, the words come), "sent", "nothing" (nobody spoke), "cancelled", "long", "lost" (jcode did not
# take them), or why Nari Labs gave no words (nari.Failed: "nari-key", ...). Of a tap: "woken" or "hold".
SAID = ("paused", "locked", "nari", "asks", "refused", "recorder", "unseen", "other", "busy", "records", "writes",
        "sent", "nothing", "cancelled", "long", "lost", "woken", "hold", "nari-key", "nari-credits", "nari-busy",
        "nari-refused", "nari-network", "nari-late")
# What jcode says of its always-on listening (crates/jcode-tui/src/tui/app/jarvis_listen.rs, indicator_state).
STATES = ("starting", "listening", "hearing speech", "transcribing", "triggered", "speech suppressed", "paused",
          "push to talk", "error")


# Returns: How loud ``data`` (16-bit sound) is, 0 to 1, as jcode measures it.
def level(data: bytes) -> float:
    sound = array.array("h", data[:len(data) - len(data) % 2])
    return math.sqrt(sum(x * x for x in sound) / len(sound)) / 32768 if sound else 0.0


# Returns: ``value`` as one plain line of at most 180 characters; "" for anything but text.
def line(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value[:180]).split())


# Returns: The folder jcode keeps its status and its locks in on this computer, made when missing; None where
#   it is not this person's alone, or there is none.
def status_folder(make: bool = False) -> Path | None:
    at = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not os.path.isabs(at):
        return None
    folder = Path(at) / "jcode-jarvis"
    with contextlib.suppress(OSError):
        if make:
            with contextlib.suppress(FileExistsError):
                folder.mkdir(mode=0o700)
        s = os.lstat(folder)
        if stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077:
            return folder
    return None


# Opens the lock every jcode of the person's knows its push-to-talk by: who listens all the time hears nothing
# while it is held (crates/jcode-companion/src/jarvis_target.rs).
# Returns: Its file, or None.
def _dictation(make: bool = False):
    folder = status_folder(make)
    if folder is None:
        return None
    try:
        return os.open(folder / "dictation.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
                       | (os.O_CREAT if make else 0), 0o600)
    except OSError:
        return None


# Returns: Whether a push-to-talk records now, of any jcode of the person's on this computer.
def dictating() -> bool:
    import fcntl

    fd = _dictation()
    if fd is None:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


# Returns: A listening socket at ``at`` that this person alone can reach, however long its path is.
def listening(at: Path, waiting: int = 4) -> socket.socket:
    from harness.runtime import sock_compat

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    # (By its folder's descriptor: a Unix socket's path is capped at 108 bytes.)
    folder = os.open(at.parent, os.O_PATH | os.O_DIRECTORY)
    try:
        s.bind(f"/proc/self/fd/{folder}/{at.name}")
    finally:
        os.close(folder)
    at.chmod(0o600)
    sock_compat.no_files(s)
    s.listen(waiting)
    return s


# Returns: The next message of ``f``, None at its end or for a line that is none.
def message(f) -> dict | None:
    got = f.readline(LINE)
    if not got.endswith(b"\n"):
        return None
    try:
        doc = json.loads(got)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


# Sends ``doc`` over ``conn``. Returns: Whether it went.
def tell(conn: socket.socket, doc: dict) -> bool:
    try:
        conn.sendall(json.dumps(doc).encode() + b"\n")
    except OSError:
        return False
    return True


# One screen's, as long as its voice is there: ``door`` (voice._Door). Its helper in the jail comes and may go
# (``run``): what records, and that it is paused, is known and shown without it.
class Talk:

    def __init__(self, door) -> None:
        from harness import paths

        self.door, self.conn = door, None
        self.lock, self.sending = threading.RLock(), threading.Lock()
        self.held = False                 # paused here, until the person goes on
        self.jarvis: dict = {}            # what jcode says of its listening
        self.sessions: list = []          # its sessions: whether each answers now
        self.agents = 0                   # the agents it started itself
        self.loud, self.sounded = 0.0, 0.0
        self.capture: _Capture | None = None
        self.asking: threading.Thread | None = None     # the question whether it may use the microphone
        self.took: queue.SimpleQueue = queue.SimpleQueue()
        self.near: dict[socket.socket, threading.Lock] = {}
        self.was: dict = {}
        folder = paths.state_dir() / FOLDER
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        folder.chmod(0o700)
        self.at = folder / f"{os.getpid()}-{secrets.token_hex(4)}.sock"
        self.listener = listening(self.at)
        threading.Thread(target=self._accept, daemon=True, name="jcode-talk").start()

    # Takes what the screen's helper at ``conn`` says (``f``) until it ends. (One screen has one: another that asks is
    # nobody's.)
    def run(self, conn: socket.socket, f) -> None:
        with self.lock:
            if self.conn is not None:
                return
            self.conn = conn
        if self.held:
            self.say({"do": "pause"})
        try:
            while (got := message(f)) is not None:
                if isinstance(got.get("jarvis"), dict):
                    self.jarvis = _jarvis(got["jarvis"])
                    # (Paused here, it stays so, whatever in the jail takes jcode's own mark away.)
                    if self.held and self.jarvis and self.jarvis["word"] != "paused":
                        self.say({"do": "pause"})
                if isinstance(got.get("sessions"), list):
                    self.sessions = [bool(x) for x in got["sessions"][:200]]
                    self.agents = max(0, int(got["agents"])) if type(got.get("agents")) is int else 0
                if "took" in got:
                    self.took.put(got["took"] is True)
                self.changed()
        finally:
            self.conn, self.jarvis, self.sessions, self.agents = None, {}, [], 0
            self.changed()

    def close(self) -> None:
        with self.lock:
            capture, near, self.near = self.capture, list(self.near), {}
        if capture is not None:
            capture.leave("cancelled")
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()
        self.at.unlink(missing_ok=True)
        for c in near:
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)

    # Says ``doc`` to the screen's helper. Returns: Whether it went.
    def say(self, doc: dict) -> bool:
        with self.sending:
            conn = self.conn
            return conn is not None and tell(conn, doc)

    # Says ``doc`` to whoever shows it. (One that reads nothing any more is left, never waited for: what is said
    # comes from what records.)
    def show(self, doc: dict) -> None:
        with self.lock:
            near = list(self.near.items())
        data = json.dumps(doc).encode() + b"\n"
        for conn, one in near:
            with one, contextlib.suppress(OSError):
                try:
                    whole = conn.send(data, socket.MSG_DONTWAIT) == len(data)
                except BlockingIOError:
                    whole = False
                if not whole:
                    conn.shutdown(socket.SHUT_RDWR)

    # Returns: What the icon and the meter show of it.
    def state(self) -> dict:
        now = time.monotonic()
        word = self.jarvis.get("word", "")
        records = now - self.sounded < 0.5
        return {"records": records, "held": self.held,
                # (jcode's word that it waits or stopped counts only while nothing is recorded.)
                "word": "push to talk" if self.capture is not None and records else "paused" if self.held
                else word if word and not (records and word in ("paused", "error", "starting")) else
                "listening" if records else "off",
                "reason": self.jarvis.get("reason", ""), "hint": self.jarvis.get("hint", ""),
                "retry": bool(self.jarvis.get("token")),
                "counters": self.jarvis.get("counters", {}), "sessions": self.sessions, "agents": self.agents}

    # Says what changed, if anything did.
    def changed(self) -> None:
        state = self.state()
        with self.lock:
            if state == self.was:
                return
            self.was = state
        self.show({"state": state})

    # Takes note of sound the microphone gave for this run; None once it stopped.
    def sound(self, data: bytes | None) -> None:
        began = time.monotonic() - self.sounded >= 0.5
        self.sounded, self.loud = (time.monotonic(), level(data)) if data is not None else (0.0, 0.0)
        if began or data is None:
            self.changed()
        if data is not None and self.near:
            self.show({"level": round(self.loud, 4)})

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True, name="jcode-talk").start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5)
            one = threading.Lock()
            # (Told first who it is and how it stands; its changes come after.)
            with one:
                with self.lock:
                    self.near[conn] = one
                    state = self.was = self.state()
                tell(conn, {"run": str(self.door.ctx.folder), "always": self.door.always})
                tell(conn, {"state": state})
            f = conn.makefile("rb")
            try:
                while True:
                    conn.settimeout(None)
                    got = message(f)
                    if got is None:
                        break
                    what = self.DOES.get(got.get("do"))
                    if what is not None:
                        what(self, got)
            finally:
                with self.lock:
                    self.near.pop(conn, None)
                    capture = self.capture if not self.near else None
                # (Haskap's window on it is gone: nobody would see that it goes on, or let it go.)
                if capture is not None:
                    capture.leave("cancelled")

    # Returns: Why it may not record now (SAID), or "".
    def refusal(self, shown: bool) -> str:
        from adapters.jcode_adapter import voice

        if self.held:
            return "paused"
        if not shown:
            return "unseen"
        if self.conn is None:
            return "lost"
        if not voice.at_the_computer():
            return "locked"
        if voice.NARI not in voice.offered():
            return "nari"
        if voice._first(voice.RECORDERS) is None:
            return "recorder"
        may = voice.allowed(self.door.ctx, "microphone")
        if may is None:
            with self.lock:
                if self.asking is None or not self.asking.is_alive():
                    self.asking = threading.Thread(target=voice._may, daemon=True, args=(
                        self.door.ctx, "microphone", self.door.always, True))
                    self.asking.start()
            return "asks"
        return "" if may else "refused"

    def _press(self, got: dict) -> None:
        with self.lock:
            if self.capture is not None:
                why = "busy"
            else:
                why = self.refusal(got.get("shown") is True) or ("other" if dictating() else "")
                if not why:
                    self.capture = _Capture(self)
        if why:
            self.show({"said": why})

    def _release(self, _got: dict) -> None:
        if self.capture is not None:
            self.capture.let_go.set()

    def _cancel(self, _got: dict) -> None:
        if self.capture is not None:
            self.capture.leave("cancelled")

    # A short press: what it heard just now was meant for it (its always-on listening alone knows that).
    def _tap(self, _got: dict) -> None:
        heard = self.door.always and not self.held and self.jarvis.get("word") not in (None, "paused", "error")
        self.show({"said": "woken" if heard and self.say({"do": "wake"}) else "paused" if self.held else "hold"})

    def _pause(self, _got: dict) -> None:
        self.held = True
        if self.capture is not None:
            self.capture.leave("cancelled")
        self.say({"do": "pause"})
        self.sound(None)
        self.changed()

    def _on(self, _got: dict) -> None:
        self.held = False
        self.say({"do": "on"})
        self.changed()

    def _retry(self, _got: dict) -> None:
        token = self.jarvis.get("token")
        if token:
            self.say({"do": "retry", "token": token})

    DOES = {"press": _press, "release": _release, "cancel": _cancel, "tap": _tap,  # noqa: RUF012
            "pause": _pause, "on": _on, "retry": _retry}


# Returns: What the jail says of jcode's listening, read field by field: {"word", "reason", "hint", "counters",
#   "token"}; {} for nothing.
def _jarvis(got: dict) -> dict:
    word, token = got.get("state"), got.get("retry_token")
    if word not in STATES:
        return {}
    bad = word == "error"
    counted = got.get("counters") if isinstance(got.get("counters"), dict) else {}
    return {"word": word, "reason": line(got.get("error_reason")) if bad else "",
            "hint": line(got.get("error_hint")) if bad else "",
            "counters": {k: v for k, v in counted.items() if type(v) is int and 0 <= v < 1 << 53
                         and re.fullmatch("[a-z_]{1,40}", k)} if len(counted) <= 32 else {},
            "token": token if bad and isinstance(token, str) and len(token) == 16
            and all(c in "0123456789abcdef" for c in token) else ""}


# One holding of the key, from its press to the words' arrival in jcode.
class _Capture:

    def __init__(self, talk: Talk) -> None:
        self.talk = talk
        self.let_go, self.left = threading.Event(), ""
        self.pcm: queue.SimpleQueue = queue.SimpleQueue()
        self.levels: collections.deque = collections.deque(maxlen=SHOWN)
        self.live, self.began = "", time.monotonic()
        self.went: queue.SimpleQueue = queue.SimpleQueue()
        threading.Thread(target=self._run, daemon=True, name="jcode-talk").start()

    # Ends it without words, for the reason ``why``.
    def leave(self, why: str) -> None:
        self.left = self.left or why
        self.let_go.set()

    def _run(self) -> None:
        from adapters.jcode_adapter import asking, voice

        talk, held, went = self.talk, _dictation(make=True), "lost"
        try:
            if held is not None:
                import fcntl

                with contextlib.suppress(OSError):
                    fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)
            threading.Thread(target=self._words, daemon=True, name="jcode-nari").start()
            try:
                seconds = self._record(voice)
            finally:
                self.pcm.put(None)
                talk.sound(None)
                if held is not None:
                    os.close(held)
                    held = None
            went = self._deliver(voice)
            asking.keep(talk.door.ctx, voice.RECORD, {"talk key": went, "seconds": round(seconds, 1)})
        except (OSError, ValueError, subprocess.SubprocessError):
            went = "recorder"
        finally:
            if held is not None:
                os.close(held)
            self.leave(went)
            self._activity({"phase": "idle"})
            with talk.lock:
                talk.capture = None
            talk.show({"said": went})
            talk.changed()

    # Records until the key is let go, or it has to end. Returns: How long, in seconds.
    def _record(self, voice) -> float:
        talk, shown, looked = self.talk, 0.0, time.monotonic()
        with voice._started(voice._first(voice.RECORDERS), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as p, \
                selectors.DefaultSelector() as ready:
            ready.register(p.stdout, selectors.EVENT_READ)
            talk.show({"said": "records"})
            while not self.let_go.is_set():
                now = time.monotonic()
                if now - self.began > LONGEST_S:
                    self.leave("long")
                if now - looked > 1:
                    looked = now
                    if not voice.at_the_computer():
                        self.leave("locked")
                if ready.select(0.05):
                    data = os.read(p.stdout.fileno(), 65536)
                    if not data:
                        raise ValueError("the recorder ended")
                    self._take(data)
                if now - shown > TICK_S:
                    shown = now
                    self._activity({"phase": "recording", "elapsed_ms": int((now - self.began) * 1000),
                                    "levels": list(self.levels), "live": self.live})
            # (The end of a word is on its way still.)
            while not self.left and ready.select(0.06) and time.monotonic() - now < 0.3:
                data = os.read(p.stdout.fileno(), 65536)
                if not data:
                    break
                self._take(data)
        return time.monotonic() - self.began

    def _take(self, data: bytes) -> None:
        self.pcm.put(data)
        self.talk.sound(data)
        self.levels.append(round(self.talk.loud, 4))

    # Shows jcode's screen how it goes, as `jcode companion` does.
    def _activity(self, activity: dict) -> None:
        self.talk.say({"do": "voice", "activity": activity})

    # Has Nari Labs turn the sound into words, which ``went`` is given, or why there are none.
    def _words(self) -> None:
        from adapters.jcode_adapter import nari, voice

        try:
            key = voice.key(self.talk.door.ctx.entry)
            self.went.put((nari.words(key, self.pcm, live=self._said, stopped=lambda: bool(self.left)), ""))
            voice._reached(self.talk.door.ctx, voice.NARI_HOST)
        except nari.Failed as exc:
            self.went.put(("", f"nari-{exc.code}"))
            self.leave(f"nari-{exc.code}")
        except Exception:  # noqa: BLE001 - no words, whatever it was
            self.went.put(("", "nari-network"))
            self.leave("nari-network")

    def _said(self, text: str) -> None:
        self.live = text

    # Gives jcode the words. Returns: What came of it (SAID).
    def _deliver(self, voice) -> str:
        if self.left:
            return self.left
        self._activity({"phase": "transcribing", "live": self.live})
        self.talk.show({"said": "writes"})
        try:
            text, why = self.went.get(timeout=WORDS_S)
        except queue.Empty:
            return "nari-late"
        if self.left or why:
            return self.left or why
        if not text.strip():
            return "nothing"
        if not voice.at_the_computer():
            return "locked"
        took = self.talk.took
        while not took.empty():
            took.get()
        if not self.talk.say({"do": "words", "text": text.strip()}):
            return "lost"
        try:
            return "sent" if took.get(timeout=TAKEN_S) else "lost"
        except queue.Empty:
            return "lost"
