# adapters/jcode_adapter/voice.py
# Purpose: jcode's voice, from its own terminal screen: what the person says, turned into words by
#   Nari Labs, its spoken replies (its Jarvis mode), and its always-on listening. The screen's
#   jail has no microphone and no speakers. There jcode records with `pw-record` and plays with
#   `pw-play` as anywhere, but those are Haskap's (shim/haskap_jcode_sound.py), and the services it
#   speaks to stand on the jail's own loopback (shim/haskap_jcode_door.mjs). Both come here, on this
#   computer, where:
#   * the microphone and the speakers are used only once the person said yes to that in this run,
#     and only while jcode's screen uses them (its recorder and player prove themselves with a word of
#     this run's that no command of its model's, and no tool of it, can read); what is heard goes
#     nowhere but to jcode;
#   * the person's keys (their speech service, TypeSafe's Jev) are added;
#   * always-on listening records nothing while the computer is locked, and goes on afterwards;
#   * the talk key, the icon and the status bar meter reach the screen that is open (talk.py).
#   Nari Labs is not among them: jcode connects to the address written into it and checks its
#   certificate itself, so the run's one way out passes that connection on as it is (LaunchPlan.direct)
#   and jcode adds the person's key itself, which only the screen's own process holds (fenced.py).
#   Its Jev decisions (TypeSafe) also choose which of its memories a run is given and work its
#   browser hand-off, in every run of jcode's.
# Used by: adapters/jcode_adapter/sender.py (ask_voice), adapters/jcode_adapter/runner.py
#   (offered, begin, close), tests/entries/test_jcode_voice.py.

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import selectors
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

from adapters.jcode_adapter import asking, talk

NARI, SPEECH, JEV = "jcode-nari", "jcode-speech", "jcode-typesafe"
RECORD = "voice.jsonl"
# What each word of the run's (its digest) opens, in the sealed folder of its tools, and the socket
# its sound goes through.
FILE, SOCKET = "voice.json", "voice.sock"
# The variable that holds the word of jcode's screen, which only that can read, and the one with its
# server's, which opens its Jev decisions alone.
WORD_ENV, SERVER_ENV = "HASKAP_JCODE_VOICE", "HASKAP_JCODE_VOICE_SERVER"
# Every variable of its run that no command may have.
WORDS = (WORD_ENV, SERVER_ENV, "NARI_API_KEY", "LAYA_API_KEY")
# What a word may open: all of it, or, where jcode is one it built itself, no microphone and no windows.
SOUND = ("speakers", "say", "speech", "jev", "session")
ALL = (*SOUND, "microphone", "windows", "talk")
# Nari's host in jcode (crates/jcode-voice/src/nari.rs, URL).
NARI_HOST = "api.narilabs.com"
JEV_URL = "https://api.typesafe.ai/v1/systemone"
# The longest WAV jcode plays or takes (crates/jcode-voice/src/speech/http.rs, MAX_WAV).
MAX_WAV = 16 * 1024 * 1024
TIMEOUT_S = 45
# A tenth of a second of silence, as the recorders below give sound.
SILENCE = bytes(3200)
# The recorders and players looked for on this computer, in the order jcode does, each giving or
# taking what it does there: 16 kHz mono 16-bit sound to record, a WAV on its input to play.
RECORDERS = (
    ("pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16",
     "--latency", "50ms", "-"),
    ("parecord", "--raw", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=50"),
    ("arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1", "-"),
    ("rec", "-q", "-t", "raw", "-r", "16000", "-c", "1", "-b", "16", "-e", "signed-integer", "-"),
    ("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "pulse", "-i", "default",
     "-ac", "1", "-ar", "16000", "-f", "s16le", "-"),
)
PLAYERS = (("pw-play", "-"), ("aplay", "-q", "-"), ("paplay", "/dev/stdin"))
_JARVIS = {"on": (True, False, False), "always": (True, True, False),
           "screen": (True, False, True), "always screen": (True, True, True)}

# The doors of the runs still going, and what the person allowed each, by its folder of senders
# (kept here, where the jail cannot write).
_DOORS: dict[str, _Door] = {}
_ALLOWED: dict[str, dict[str, bool]] = {}
_LOCK = threading.Lock()


# Returns: What a task's "jarvis:" line asks for: (its spoken replies, its always-on listening, the
#   titles of the open windows), each True or False.
# Errors: ValueError for a line that says something else.
def jarvis(line: str) -> tuple[bool, bool, bool]:
    if not line:
        return False, False, False
    got = _JARVIS.get(" ".join(line.lower().replace(",", " ").split()))
    if got is None:
        raise ValueError('a jarvis: line says "on", "always", "screen" or "always screen"')
    return got


# Returns: The connected ones of its voice's accounts.
def offered() -> tuple[str, ...]:
    from harness.entries import accounts

    return tuple(a for a in (NARI, SPEECH, JEV) if accounts.connected(a))


# Returns: The saved fields of jcode's accounts.
def _saved(entry) -> dict[str, str]:
    from harness.entries import accounts

    return accounts.env_for(entry.manifest)


# Returns: The person's Nari Labs key.
def key(entry) -> str:
    return _saved(entry)["NARI_API_KEY"]


# Returns: What jcode is told of the person's speech service (its model and its voice), or None.
def speech(entry) -> tuple[str, str] | None:
    if SPEECH not in offered():
        return None
    saved = _saved(entry)
    return saved["JCODE_SPEECH_MODEL"], saved["JCODE_SPEECH_VOICE"]


# Makes what a run's voice goes through in its sealed folder ``tools``: the programs jcode records and
# plays with in ``tools``/bin (``script``: shim/haskap_jcode_sound.py) and what it proves itself with:
# one word that opens ``opens``, and one for its Jev decisions alone.
# Returns: Both words.
def begin(tools: Path, script: Path, always: bool, opens: tuple[str, ...] = ALL) -> tuple[str, str]:
    from adapters._shared import host_agents

    words = secrets.token_hex(24), secrets.token_hex(24)
    (Path(tools) / FILE).write_text(json.dumps({
        "words": {hashlib.sha256(w.encode()).hexdigest(): what
                  for w, what in zip(words, (opens, ("jev",)), strict=True)},
        "always": always}) + "\n", "utf-8")
    for name, what in (("pw-record", "record"), ("pw-play", "play"), ("espeak-ng", "say")):
        host_agents.safe_write_program(Path(tools) / "bin" / name, "\n".join([
            "#!/bin/sh", "# Written by Haskap (adapters/jcode_adapter/voice.py).",
            f'exec /usr/bin/python3 -I "{script}" {what} "$@"']) + "\n")
    return words


# Returns: The first program of ``rows`` this computer has, with what it is given; None for none.
def _first(rows) -> list[str] | None:
    for name, *args in rows:
        at = shutil.which(name)
        if at:
            return [at, *args]
    return None


# Returns: Whether the person is at this computer: their own graphical session, active and not
#   locked, as the system's login service says it (jcode-voice, global/session.rs).
def at_the_computer() -> bool:
    row = session()
    return (row.get("Active"), row.get("LockedHint"), row.get("Remote")) == ("yes", "no", "no") \
        and row.get("Type") in ("wayland", "x11")


# Returns: What this computer's login service says of the person's session; {} when it says nothing.
def session() -> dict[str, str]:
    def said(*args: str) -> str:
        return subprocess.run(["loginctl", *args], capture_output=True, text=True, timeout=5,
                              check=False).stdout

    try:
        # (Haskap may run outside any session, as a service: the one with the person's screen.)
        sid = said("show-user", str(os.getuid()), "-p", "Display", "--value").strip()
        if not re.fullmatch(r"\w{1,64}", sid):
            return {}
        return dict(row.split("=", 1) for row in said(
            "show-session", sid, *(x for p in ("Active", "LockedHint", "Remote", "Type")
                                   for x in ("-p", p))).splitlines() if "=" in row)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


# Returns: What the person said to ``what`` ("microphone", "speakers" or "windows") in this run: True, False, or
#   None while they were not asked, or did not answer.
def allowed(ctx, what: str) -> bool | None:
    with _LOCK:
        return _ALLOWED.get(str(ctx.folder), {}).get(what)


# Asks the person whether jcode may use ``what`` ("microphone", "speakers" or "windows") in this run,
# once: a yes holds for the run, and so does a no (its next use then is refused). ``lasts``: not by a tool that
# waits for it (harness.entries.senders.Context.ask).
# Returns: Whether it may.
def _may(ctx, what: str, always: bool, lasts: bool = False) -> bool:
    from harness.ui.words import tr

    key = str(ctx.folder)
    with _LOCK:
        known = _ALLOWED.setdefault(key, {}).get(what)
        waits = _WAITS.setdefault((key, what), threading.Lock())
    if known is not None:
        return known
    # (Two uses at once are one question.)
    with waits:
        with _LOCK:
            known = _ALLOWED[key].get(what)
        if known is not None:
            return known
        if what == "microphone":
            said = tr("jcode wants to listen through this computer's microphone all the time, until "
                      "you pause it (/voice) or leave its screen. When someone speaks, that goes to "
                      "Nari Labs on your account, which turns it into words, and the words go to "
                      "TypeSafe on your account, which decides whether they were meant for jcode. It "
                      "hears nothing while the computer is locked.") if always else \
                tr("jcode wants to use this computer's microphone each time you start speaking to it "
                   "(/voice, Ctrl+Space or the talk key you switched on). What you say goes to Nari Labs "
                   "on your account, which turns it into words.")
        elif what == "speakers":
            said = tr("jcode wants to speak to you through this computer's speakers.")
        else:
            said = tr("jcode wants to know which windows you have open: their names, their titles and "
                      "where they are, while its screen is open. It does not see what is in them.")
        got = ctx.ask(said, [tr("Allow for this run"), tr("No")], **({"lasts": True} if lasts else {}))
        yes = bool(got.get("answered")) and got.get("choice") == 0
        asking.keep(ctx, RECORD, {"asked": what, "always": always,
                                  "decision": "yes" if yes else "no"
                                  if got.get("answered") else "unanswered"})
        # (One nobody answered is asked again the next time.)
        if got.get("answered"):
            with _LOCK:
                _ALLOWED[key][what] = yes
        return yes


_WAITS: dict[tuple[str, str], threading.Lock] = {}
# What each use of this computer needs the person's yes to.
_ASKED = {"microphone": "microphone", "speakers": "speakers", "say": "speakers",
          "windows": "windows"}


# What jcode's voice asks of this computer: {"what": "microphone", "speakers", "windows", "session",
# "say", "speech", "jev" or "talk" (talk.py), "word": the run's word for it, ...}.
# Returns: {"sent": whether it may, "text": the ticket its sound goes through the run's socket with,
#   or what the service answered, or why not}.
def ask_voice(req: dict, ctx) -> dict:
    try:
        doc = asking.request(req, ctx)
        if doc is None:
            return {"sent": True, "text": ""}
        tools = Path(ctx.folder).parent / "jcode-tools"
        said = json.loads((tools / FILE).read_text("utf-8"))
        word = hashlib.sha256(str(doc.get("word") or "").encode()).hexdigest()
        what, always = doc.get("what"), bool(said.get("always"))
        if what not in said["words"].get(word, ()):
            return {"sent": False, "text": "only jcode itself uses its voice"}
        needs = _ASKED.get(what)
        if needs and not _may(ctx, needs, always):
            return {"sent": False, "text": f"you did not let jcode use the {needs}"}
        if what in ("speech", "jev"):
            return {"sent": True, "text": json.dumps(_post(ctx, what, str(doc.get("body") or "")))}
        if what in _Door.WAYS:
            with _LOCK:
                door = _DOORS.get(str(tools))
                if door is None:
                    door = _DOORS[str(tools)] = _Door(
                        ctx, tools, always, any("talk" in w for w in said["words"].values()))
            return {"sent": True, "text": door.ticket(what)}
        return {"sent": False, "text": "that is nothing of jcode's voice"}
    except (OSError, ValueError, KeyError) as exc:
        return {"sent": False, "text": f"it could not be done: {exc}"}


# Closes what the voice of the run with the sealed folder ``tools`` still uses.
def close(tools: Path) -> None:
    with _LOCK:
        door = _DOORS.pop(str(tools), None)
    if door is not None:
        door.close()


# Sends ``body`` to the person's speech service or to TypeSafe, with its key.
# Returns: {"status", "type", "body": base64}.
def _post(ctx, what: str, body: str) -> dict:
    from harness.runtime.egress_guard import urlopen

    saved = _saved(ctx.entry)
    url, key = (JEV_URL, saved.get("TYPESAFE_API_KEY")) if what == "jev" else \
        (saved.get("JCODE_SPEECH_URL") or "", saved.get("JCODE_SPEECH_KEY"))
    where = urllib.parse.urlsplit(url)
    if where.scheme != "https" and not (where.scheme == "http" and (
            not key or where.hostname in ("127.0.0.1", "localhost", "::1"))):
        raise ValueError("your speech service's address must begin with https:// when it takes a key")
    req = urllib.request.Request(url, method="POST", data=body.encode(), headers={
        "Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urlopen(req, timeout=TIMEOUT_S, redirects=False) as r:
            status, kind, got = r.status, r.headers.get("Content-Type") or "", r.read(MAX_WAV + 1)
    except urllib.error.HTTPError as exc:
        status, kind, got = exc.code, exc.headers.get("Content-Type") or "", exc.read(1 << 20)
    _reached(ctx, where.hostname or "")
    return {"status": status, "type": kind, "body": base64.b64encode(got).decode()}


# Says in the run's record that its voice reached ``host``.
def _reached(ctx, host: str) -> None:
    ctx.emit({"event": "adapter_control", "control": "hosts_reached", "hosts": {host: 1},
              "reason": f"{host} (jcode's voice, by Haskap on this computer)"})


# Returns: ``data`` (a WAV) written anew from its sound alone, so a player here reads no more of what
#   the jail wrote than numbers.
# Errors: ValueError when it is not one of whole 16-bit samples.
def clean_wav(data: bytes) -> bytes:
    try:
        with wave.open(io.BytesIO(data)) as r:
            rate, channels, width = r.getframerate(), r.getnchannels(), r.getsampwidth()
            sound = r.readframes(r.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError("it is not a WAV") from exc
    if width not in (1, 2, 3, 4) or channels not in (1, 2) or not 4000 <= rate <= 192000:
        raise ValueError("it is not a WAV Haskap plays")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(sound[:len(sound) - len(sound) % (width * channels)])
    return out.getvalue()


# Returns: ``text`` spoken on this computer, as a WAV: by its espeak-ng, as jcode has it speak without
#   a speech service, or else in Haskap's own voice.
# Errors: ValueError when it has neither.
def say(text: str) -> bytes:
    at = shutil.which("espeak-ng") or shutil.which("espeak")
    if at:
        return subprocess.run([at, "--stdout", f" {text}"], capture_output=True, timeout=60,
                              check=True).stdout
    from harness.voice import runtime, speech

    rt, inst, v = runtime.find(), speech.find(), speech.haskap_voice()
    if rt is None or inst is None or v is None:
        raise ValueError("this computer has no voice: connect a speech service on jcode's page, or "
                         "install Haskap's voices (Settings, Voice)")
    speaker = speech.Speaker(rt, inst)
    try:
        parts = [(rate, pcm) for _s, rate, pcm in speaker.say(text, v, threading.Event())]
    finally:
        speaker.close()
    return speech.wav(b"".join(p for _r, p in parts), parts[0][0] if parts else 24000)


# One run's sound: a socket in its sealed folder, where each connection begins with a ticket ask_voice
# gave out and is then that one thing (``WAYS``) until either side ends it.
class _Door:

    # ``hears``: whether it may hear the person at all.
    def __init__(self, ctx, tools: Path, always: bool, hears: bool = False) -> None:
        self.ctx, self.always, self.at = ctx, always, Path(tools) / SOCKET
        self.tickets: dict[str, str] = {}
        self.open: set[socket.socket] = set()
        self.lock = threading.Lock()
        self.talk = talk.Talk(self) if hears else None
        self.at.unlink(missing_ok=True)
        self.listener = talk.listening(self.at, 16)
        threading.Thread(target=self._accept, daemon=True, name="jcode-voice").start()

    # Returns: A ticket for one connection that does ``what``.
    def ticket(self, what: str) -> str:
        word = secrets.token_hex(16)
        with self.lock:
            self.tickets[word] = what
        return word

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()
        with self.lock:
            conns, self.open = list(self.open), set()
        for c in conns:
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)
        self.at.unlink(missing_ok=True)
        if self.talk is not None:
            self.talk.close()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            with self.lock:
                self.open.add(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(10)
            f = conn.makefile("rb", buffering=0)
            ticket = f.readline(80).decode("ascii", "replace").strip()
            with self.lock:
                what = self.tickets.pop(ticket, "")
            conn.settimeout(None)
            way = self.WAYS.get(what)
            if way is not None:
                way(self, conn, f)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            asking.keep(self.ctx, RECORD, {"failed": str(exc)})
        finally:
            with self.lock:
                self.open.discard(conn)
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            conn.close()

    # Whether the microphone may not record now: the person paused it (talk.py), or, with always-on
    # listening, is not at the computer.
    def _quiet(self) -> bool:
        return (self.talk is not None and self.talk.held) or (self.always and not at_the_computer())

    # The microphone's sound, as long as the other side reads it. With always-on listening it records
    # only while the person is at the computer: locked, nothing records and jcode hears silence, so it
    # goes on by itself once they are back (a sound that ended would be a broken microphone to it).
    def _microphone(self, conn, _f) -> None:
        argv = _first(RECORDERS)
        if argv is None:
            raise ValueError("this computer has none of pw-record, parecord, arecord, rec and ffmpeg")
        while self._record(conn, argv) and self._silence(conn):
            pass

    # Records with ``argv`` for ``conn`` until its end, or until it may not (_quiet).
    # Returns: Whether it was that.
    def _record(self, conn, argv: list[str]) -> bool:
        if self._quiet():
            return True
        try:
            return self._recorded(conn, argv)
        finally:
            if self.talk is not None:
                self.talk.sound(None)

    def _recorded(self, conn, argv: list[str]) -> bool:
        with _started(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as p, \
                selectors.DefaultSelector() as ready:
            ready.register(conn, selectors.EVENT_READ)
            ready.register(p.stdout, selectors.EVENT_READ)
            looked = time.monotonic()
            while True:
                for key, _ in ready.select(1.0):
                    if key.fileobj is conn:
                        return False    # (It says nothing: this is its end.)
                    data = os.read(p.stdout.fileno(), 65536)
                    if not data:
                        return False
                    # (What is said to a push-to-talk, this one's or another jcode's of theirs, is not for it.)
                    if self.always and talk.dictating():
                        data = bytes(len(data))
                    elif self.talk is not None:
                        self.talk.sound(data)
                    conn.sendall(data)
                if self.talk is not None and self.talk.held:
                    return True
                if self.always and time.monotonic() - looked > 2:
                    if not at_the_computer():
                        return True
                    looked = time.monotonic()

    # Gives ``conn`` silence while nothing may record. Returns: Whether it may again; False at the end
    # of ``conn``.
    def _silence(self, conn) -> bool:
        with selectors.DefaultSelector() as ready:
            ready.register(conn, selectors.EVENT_READ)
            looked = 0.0
            while True:
                if time.monotonic() - looked > 1:
                    if not self._quiet():
                        return True
                    looked = time.monotonic()
                if ready.select(0.1):
                    return False
                conn.sendall(SILENCE)

    # A WAV (its length on a line, then itself) on the speakers, until it ends or the other side
    # does; "1" to it once played.
    def _speakers(self, conn, f) -> None:
        self._play(conn, _read(f, int(f.readline(20))))

    # Words (their length on a line, then themselves) spoken on the speakers.
    def _say(self, conn, f) -> None:
        self._play(conn, say(_read(f, min(int(f.readline(20)), 8192)).decode("utf-8", "replace")))

    def _play(self, conn, data: bytes) -> None:
        argv = _first(PLAYERS)
        if argv is None:
            raise ValueError("this computer has none of pw-play, aplay and paplay")
        sound = clean_wav(data)
        with _started(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as p:

            def feed() -> None:
                with contextlib.suppress(OSError), p.stdin:
                    p.stdin.write(sound)

            threading.Thread(target=feed, daemon=True).start()
            conn.settimeout(0.05)
            while p.poll() is None:
                try:
                    if not conn.recv(1):
                        return
                except TimeoutError:
                    continue
            conn.sendall(b"1" if p.returncode == 0 else b"0")

    # Whether the person is at the computer, on a line each time that changes.
    def _session(self, conn, _f) -> None:
        was = None
        conn.settimeout(2.0)
        while True:
            now = at_the_computer()
            if now != was:
                conn.sendall(b"1\n" if now else b"0\n")
                was = now
            try:
                if not conn.recv(1):
                    return
            except TimeoutError:
                continue

    # The names, titles and places of the open windows, from the Niri compositor: only what jcode's
    # own reader asks (crates/jcode-companion/src/screen.rs), never one of its actions.
    def _windows(self, conn, f) -> None:
        at = os.environ.get("NIRI_SOCKET")
        if not at:
            raise ValueError("only the Niri desktop tells which windows are open")
        asked = f.readline(64).strip()
        if asked not in (b'"EventStream"', b'"Windows"', b'"Outputs"'):
            raise ValueError("jcode only reads which windows are open")
        with socket.socket(socket.AF_UNIX) as up:
            up.connect(at)
            up.sendall(asked + b"\n")
            threading.Thread(target=_carry, args=(up, conn), daemon=True).start()
            while conn.recv(1):
                pass

    # What the talk key, the icon and the meter go through, as long as the screen's helper is there.
    def _talk(self, conn, f) -> None:
        if self.talk is not None:
            self.talk.run(conn, f)

    WAYS = {"microphone": _microphone, "speakers": _speakers, "say": _say,  # noqa: RUF012
            "session": _session, "windows": _windows, "talk": _talk}


# Starts a program that the system ends when the one that started it does, however that ended: a recorder that hears
# nothing writes nothing, and would otherwise keep the microphone open once Haskap was killed.
_ENDS_WITH_US = """import ctypes, os, signal, sys
ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)
if os.getppid() != int(sys.argv[1]):
    sys.exit(1)
os.execvp(sys.argv[2], sys.argv[2:])
"""


# ``argv`` running, in a group of its own, for as long as the block is in it.
@contextlib.contextmanager
def _started(argv: list[str], **more):
    if sys.platform == "linux":
        argv = [sys.executable, "-I", "-S", "-c", _ENDS_WITH_US, str(os.getpid()), *argv]
    p = subprocess.Popen(argv, stderr=subprocess.DEVNULL, start_new_session=True, **more)
    try:
        yield p
    finally:
        p.terminate()
        try:
            p.wait(1)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        if p.stdout is not None:
            p.stdout.close()


# Returns: The next ``n`` bytes of ``f``.
# Errors: ValueError when it ends before, or for more than MAX_WAV.
def _read(f, n: int) -> bytes:
    if not 0 < n <= MAX_WAV:
        raise ValueError("it is longer than jcode's own limit of 16 MB")
    parts, left = [], n
    while left:
        data = f.read(min(left, 1 << 20))
        if not data:
            raise ValueError("it ended before its end")
        parts.append(data)
        left -= len(data)
    return b"".join(parts)


# Carries what ``a`` says to ``b`` until either ends.
def _carry(a, b) -> None:
    with contextlib.suppress(OSError):
        while data := a.recv(65536):
            b.sendall(data)
    for s in (a, b):
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)
