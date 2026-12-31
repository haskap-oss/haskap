# harness/entries/vendor_signin_session.py
# Purpose: The Sign in and Sign out buttons of a skill pack's own account with its vendor
#   (manifest pack.account: Impeccable): the vendor’s own command#   (harness.entries.vendor_signins.launch), run in a sandbox of its own (bubblewrap:
#   harness.runtime.jail, the host's system places read-only, the pack's installation
#   read-only, only its account folder and a home of its own, which no run is given, writable), with the network it needs to
#   reach its vendor, as Haskap's own "Sign in with Claude" runs Claude Code's sign-in. A
#   "window" sign-in opens its own window on the person’s screen (the
#   display’s socket bound in); a "terminal" one (Impeccable) runs on a terminal of#   its own whose words the page shows in a guided box, with one field for its next answer.
#   What it prints is shown with its folders said in words, never as paths; what the person
#   types is written to it and never kept. One sign-in per entry at a time; each one's start
#   and end (and whether it signed in) is recorded beside the account folder (records), never
#   in it. The credential is the vendor's own, in that folder; Haskap never reads it.
#   On Windows the sandbox is an AppContainer that may open connections to the internet alone
#   (windows_jail.INTERNET_MOUNT), and the terminal a Windows console of its own
#   (TERMINAL_MOUNT, harness.platform.windows.windows_terminal).
# Used by: harness.ui.entry_accounts_routes (GET/POST /api/entry-signin/<id>...),
#   tests/entries/test_vendor_signin_session.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.runtime import run_control

# The most lines of what it printed the page is shown.
MAX_LINES = 200
# The longest one sign-in may wait for the person before it is stopped.
ATTEMPT_SECONDS = 15 * 60
# Terminal control sequences and carriage returns, taken out of what is shown.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]"
                   r"|[\x00-\x08\x0b-\x1f\x7f]")
# A prompt that asks for something secret: its answer's field hides what is typed.
_SECRET = re.compile(r"(password|passphrase|pass phrase)", re.IGNORECASE)
# A web address it shows (a device sign-in's page to open), offered as a link.
_URL = re.compile(r"https://[^\s'\"<>)\]]+")
# What each way of signing in says while it waits.
WAITING = {"window": "{vendor}'s window is open on your screen. Sign in there, then close it.",
           "terminal": "Answer {vendor}'s questions below."}

_LOCK = threading.Lock()
_SESSIONS: dict[str, _Session] = {}


class _Session:
    def __init__(self, entry, action: str, how: str, scrub: list[tuple[str, str]]):
        from harness.entries import vendor_signins

        self.entry = entry
        self.entry_id = entry.manifest.id
        self.account = entry.manifest.pack.account
        self.vendor = vendor_signins.vendor_of(self.account)
        self.action, self.how, self.scrub = action, how, scrub
        self.proc: subprocess.Popen | None = None
        # What the person's answers are written to (a terminal sign-in's; None: none may be).
        self.fd: int | None = None
        self.lines: list[str] = []
        self.partial = ""
        self.state = "running"
        self.error = ""
        self.started = time.time()
        self.ended = 0.0
        self.returncode: int | None = None
        self.signed_in_at_end: bool | None = None

    # Adds ``text`` (what it printed) to its lines: control sequences out, its folders in words.
    def take(self, text: str) -> None:
        text = text.replace("\r\n", "\n")
        for path, words in self.scrub:
            text = text.replace(path, f"({words})")
        text = _ANSI.sub("", text.replace("\r", "\n"))
        with _LOCK:
            rows = (self.partial + text).split("\n")
            self.partial = rows.pop()[-400:]
            self.lines += [r.rstrip()[:400] for r in rows if r.strip()]
            del self.lines[:-MAX_LINES]


# Returns: (the bubblewrap arguments, and the settings, that let a sandboxed program open a
#   window on the person's screen: the X server's sockets and its authority file, a Wayland
#   compositor's socket; "" when it can, else why not).
def display_binds() -> tuple[list[tuple[str, ...]], dict[str, str], str]:
    from harness.runtime import jail

    if sys.platform == "win32":
        # A program of an AppContainer opens its windows on the person's own desktop.
        return [], {}, ""
    mounts: list[tuple[str, ...]] = []
    env: dict[str, str] = {}
    disp = os.environ.get("DISPLAY", "")
    if disp and Path("/tmp/.X11-unix").is_dir():
        env["DISPLAY"] = disp
        mounts.append(jail.ro("/tmp/.X11-unix"))
        auth = os.environ.get("XAUTHORITY", "")
        if auth and Path(auth).is_file():
            mounts.append(jail.ro(auth))
            env["XAUTHORITY"] = auth
    wayland, runtime = os.environ.get("WAYLAND_DISPLAY", ""), os.environ.get("XDG_RUNTIME_DIR", "")
    sock = Path(runtime) / wayland if wayland and runtime else None
    if sock is not None and sock.exists():
        mounts.append(jail.ro(sock))
        env["WAYLAND_DISPLAY"] = str(sock)
    if not env:
        return [], {}, ("this computer has no screen Haskap can open its window on (sign in "
                        "on the computer Haskap runs on, at its own desktop)")
    return mounts, env, ""


# Returns: (the command that runs ``entry``'s sign-in or sign-out in its sandbox, the
#   environment bubblewrap is started with, [(a path it may print, the words said instead)]).
# Errors: ValueError, in the person's words, when it cannot be run (vendor_signins.launch's
#   reasons, no screen for a window, no bubblewrap, macOS).
def jailed(entry, action: str = "signin") -> tuple[list[str], dict, list]:
    from harness.entries import vendor_signins
    from harness.runtime import jail

    if sys.platform == "darwin":
        # Its sandbox is bubblewrap's (with the network its vendor needs, and a window on X11
        # or Wayland); macOS's jail (harness.platform.macos.macos_jail) gives a jail no network but
        # Haskap's own way out, and no window, so it is refused, never run outside one.
        raise ValueError(f"Signing in to {vendor_signins.vendor_of(entry.manifest.pack.account)} "
                         "from Haskap is not available on macOS yet: its sign-in needs its own "
                         "network and window inside a sandbox, which Haskap gives only on Linux. "
                         "It was not started.")
    got = vendor_signins.launch(entry, action)
    where, inst = Path(got["folder"]), Path(got["install"])
    account, linux = entry.manifest.pack.account, sys.platform.startswith("linux")
    # Its home is its own (vendor_signins.signin_home), with only the account's folders in it the ones
    # runs write, each a mount: nothing in here can put a link in the place of one for a run to be
    # given either, and one left before is taken away (vendor_signins.held). An account whose settings
    # name its folder has that too.
    home = vendor_signins.signin_home(entry.manifest.id)
    mounts: list[tuple[str, ...]] = [jail.ro(inst), jail.rw(home),
                                     *(jail.ro(p) for p in got["reads"])]
    try:
        ways = vendor_signins.held(account, where, repair=True)
        if vendor_signins.names_folder(account) or "{account}" in account.signin + account.signout:
            mounts += [jail.rw(where), *(jail.rw(p) for p in ways)]
        for rel in vendor_signins.shared(account):
            kept = vendor_signins.inside(where, f"home/{rel}", repair=True)
            if linux:
                vendor_signins.inside(home, rel, repair=True)
                mounts.append(("--bind", str(kept), str(home / rel)))
            else:
                vendor_signins.link_home(kept, home / rel)
                mounts.append(jail.rw(kept))
    except OSError as exc:
        raise ValueError(f"The folder of your {account.name} cannot be made "
                         f"ready: {exc.strerror or exc}.") from exc
    settings = dict(got["env"])
    if got["how"] == "window":
        binds, shown, why = display_binds()
        if why:
            raise ValueError(f"{vendor_signins.vendor_of(entry.manifest.pack.account)}'s "
                             f"window cannot open: {why}.")
        mounts += binds
        settings.update(shown)
    if settings.get("HOME", str(where / "home")) == str(where / "home"):
        settings["HOME"] = str(home)
    if sys.platform == "win32":
        from harness.platform.windows import windows_jail

        # A Windows program's home: the names it reads it from, and its settings' folders in it.
        settings.setdefault("USERPROFILE", settings["HOME"])
        for name, parts in windows_jail.APPDATA_VARS.items():
            kept = Path(settings["HOME"]).joinpath(*parts)
            kept.mkdir(parents=True, exist_ok=True)
            settings.setdefault(name, str(kept))
        mounts.append((windows_jail.INTERNET_MOUNT,))
        if got["how"] == "terminal":
            mounts.append((windows_jail.TERMINAL_MOUNT,))
    settings["TERM"] = "xterm-256color" if got["how"] == "terminal" else "dumb"
    settings["LANG"] = "C.UTF-8"
    mounts += [jail.setenv(k, v) for k, v in sorted(settings.items())]
    argv = jail.argv(jail.JailSpec(chdir=home, mounts=tuple(mounts)), got["argv"],
                     missing=ValueError("bubblewrap (bwrap) is not installed, so the sign-in "
                                        "cannot be kept in a sandbox; it was not started."))
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        env = {"PATH": os.path.join(root, "System32") + os.pathsep + root, "LANG": "C.UTF-8",
               **{k: os.environ[k] for k in ("LOCALAPPDATA", "TEMP", "TMP", "COMSPEC", "PATHEXT")
                  if k in os.environ}}
    scrub = sorted([(str(where), "its sign-in folder"), (str(inst), "its installation"),
                    (str(where.resolve()), "its sign-in folder"),
                    (str(home), "its sign-in folder"), (str(home.resolve()), "its sign-in folder"),
                    (str(inst.resolve()), "its installation"),
                    (str(Path.home()), "your home folder")],
                   key=lambda x: -len(x[0]))
    return argv, env, scrub


# Starts ``entry``'s sign-in (``action`` "signin") or sign-out ("signout") in its sandbox, unless
# one is already running for it.
# Returns: view() of it.
# Errors: ValueError, in the person's words, when it cannot start.
def start(entry, action: str = "signin") -> dict:
    eid = entry.manifest.id
    with _LOCK:
        now = _SESSIONS.get(eid)
        if now is not None and now.state == "running":
            return {**_view(now), "joined": True}
    from harness.runtime.run_env import subprocess_env

    argv, fixed, scrub = jailed(entry, action)
    # Through subprocess_env like every spawn: what reaches the sign-in never holds a credential.
    env = subprocess_env(fixed, harness_tools=False)
    how =entry.manifest.pack.account.signin_how
    s = _Session(entry, action, how, scrub)
    if sys.platform == "win32":
        # (Its launcher makes the terminal: what it is sent is typed there.)
        typed = subprocess.PIPE if how == "terminal" else subprocess.DEVNULL
        try:
            s.proc = subprocess.Popen(argv, stdin=typed, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, env=env,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            raise ValueError(f"The sign-in could not start: {exc.strerror or exc}.") from exc
        if s.proc.stdin is not None:
            s.fd = s.proc.stdin.fileno()
    elif how == "terminal":
        import termios

        master, slave = os.openpty()
        # Nothing typed is echoed back by the terminal itself, so an answer is never shown
        # in what it prints (the program shows what it chooses to).
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        try:
            s.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env,
                                      start_new_session=True, close_fds=True)
        except OSError as exc:
            os.close(master)
            raise ValueError(f"The sign-in could not start: {exc.strerror or exc}.") from exc
        finally:
            os.close(slave)
        s.fd = master
    else:
        try:
            s.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, env=env,
                                      start_new_session=True, close_fds=True)
        except OSError as exc:
            raise ValueError(f"The sign-in could not start: {exc.strerror or exc}.") from exc
    with _LOCK:
        _SESSIONS[eid] = s
    _record(s, "started")
    threading.Thread(target=_read, args=(s,), daemon=True, name=f"signin-{eid}").start()
    return view(eid)


# Reads what the sign-in prints until it ends, then records how it ended.
def _read(s: _Session) -> None:
    deadline = s.started + ATTEMPT_SECONDS
    late = "It waited too long and was stopped. Press Sign in to try again."
    try:
        if sys.platform == "win32":
            from harness.platform.windows import windows_terminal

            words = windows_terminal.Words()
            # (Windows cannot wait on a pipe for a time: a timer ends one that waits too long.)
            timer = threading.Timer(ATTEMPT_SECONDS, _stop, (s, late))
            timer.daemon = True
            timer.start()
            try:
                while data := os.read(s.proc.stdout.fileno(), 4096):
                    s.take(words.take(data))
            finally:
                timer.cancel()
        elif s.fd is not None:
            import select

            while True:
                if time.time() > deadline:
                    _stop(s, late)
                    break
                ready, _w, _x = select.select([s.fd], [], [], 1.0)
                if not ready:
                    if s.proc.poll() is not None:
                        break
                    continue
                try:
                    data = os.read(s.fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                s.take(data.decode("utf-8", "replace"))
        else:
            for raw in iter(s.proc.stdout.readline, b""):
                s.take(raw.decode("utf-8", "replace"))
                if time.time() > deadline:
                    _stop(s, late)
                    break
    finally:
        code = s.proc.wait()
        if s.proc.stdin is not None:
            s.fd = None
            with contextlib.suppress(OSError):
                s.proc.stdin.close()
        elif s.fd is not None:
            with contextlib.suppress(OSError):
                os.close(s.fd)
            s.fd = None
        if s.proc.stdout is not None:
            s.proc.stdout.close()
        from harness.entries import vendor_signins

        with contextlib.suppress(OSError):
            vendor_signins.give_programs(s.entry_id, s.account)
        signed = vendor_signins.signed_in(s.account, vendor_signins.folder(s.entry_id))
        with _LOCK:
            s.returncode, s.ended, s.signed_in_at_end = code, time.time(), signed
            if s.state == "running":
                s.state = "ended"
        _record(s, "ended")
        _notify(s, signed)


# Says in the person's notifications (harness.runtime.notifications) that sign-in ``s`` ended
# signed in, or a sign-out signed out; nothing for one that did not.
def _notify(s: _Session, signed: bool) -> None:
    if (s.action == "signout") == bool(signed):
        return
    from harness.ui.words import as_sayings, tr

    name = s.entry.manifest.name
    # (Kept with their sayings: the list says them in the language in force when read.)
    with as_sayings():
        title = tr("Signed in to {vendor}", vendor=s.vendor) if signed else \
            tr("Signed out of {vendor}", vendor=s.vendor)
        words = (tr("{name} can use your {vendor} account now.", name=name, vendor=s.vendor)
                 if signed else
                 tr("{name} no longer uses your {vendor} account.", name=name, vendor=s.vendor))
        where = tr("Catalog · {name}", name=name)
    with contextlib.suppress(Exception):
        from harness.runtime import notifications

        notifications.record(event="done", title=title, words=words,
                             where=where,
                             open={"kind": "catalog", "id": s.entry_id},
                             part="entry-signin-toast")


# Stops sign-in ``s``'s sandbox (its whole process group), saying ``why``.
def _stop(s: _Session, why: str) -> None:
    with _LOCK:
        if s.state == "running":
            s.state, s.error = "stopped", why
    if s.proc is not None and s.proc.poll() is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            run_control.signal_popen_group(s.proc, signal.SIGTERM)


# Records sign-in ``s``'s start or end (``what``) beside the account folder, never in it: when,
# which entry, sign-in or sign-out, how it showed, and at its end how it ended and whether the
# person is signed in. Never what it printed or what the person typed.
def _record(s: _Session, what: str) -> None:
    row ={"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "entry": s.entry_id,
           "event": what, "action": s.action, "how": s.how}
    if what == "ended":
        row.update(state=s.state, returncode=s.returncode, signed_in=s.signed_in_at_end)
    try:
        path = records_path(s.entry_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


# Returns: The file entry ``entry_id``'s sign-ins are recorded in (beside its account folder).
def records_path(entry_id: str) -> Path:
    from harness.entries import vendor_signins

    return vendor_signins.root() / f"{entry_id}.signins.jsonl"


# Returns: The records of entry ``entry_id``'s sign-ins, oldest first ([] when none).
def records(entry_id: str) -> list[dict]:
    try:
        rows = records_path(entry_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for r in rows:
        with contextlib.suppress(ValueError):
            out.append(json.loads(r))
    return out


def _view(s: _Session) -> dict:
    from harness.entries import vendor_signins

    signed = vendor_signins.signed_in(s.account, vendor_signins.folder(s.entry_id))
    prompt = s.partial.strip()
    said = s.error
    if s.state == "running":
        said = WAITING[s.how].format(vendor=s.vendor)
    elif s.state == "ended" and not said:
        if s.action == "signout":
            said = "Signed out." if not signed else f"{s.vendor} still says you are signed in."
        else:
            said = (f"Signed in to {s.vendor}." if signed else
                    f"{s.vendor}'s sign-in ended without signing in. Press Sign in to try again.")
    links = list(dict.fromkeys(m.group(0).rstrip(".,;") for line in [*s.lines, prompt]
                               for m in _URL.finditer(line)))[-3:]
    return {"entry": s.entry_id, "state": s.state, "action": s.action, "how": s.how,
            "vendor": s.vendor, "lines": list(s.lines), "prompt": prompt,
            "secret": bool(_SECRET.search(prompt)), "links": links, "said": said,
            "signed_in": signed, "can_answer": s.state == "running" and s.fd is not None}


# Returns: Where entry ``entry_id``'s sign-in stands: {"state" ("idle" when none was started in
#   this Haskap; "running", "ended", "stopped"), "action", "how", "vendor", "lines" (what it
#   printed, folders said in words), "prompt" (the question it waits on), "secret" (that
#   question asks for a password), "links" (web addresses it showed), "said" (where it is, in
#   words), "signed_in", "can_answer"}.
def view(entry_id: str) -> dict:
    with _LOCK:
        s = _SESSIONS.get(entry_id)
    if s is None:
        return {"entry": entry_id, "state": "idle", "lines": [], "prompt": "", "secret": False,
                "links": [], "said": "", "can_answer": False}
    with _LOCK:
        return _view(s)


# Writes the person's answer ``text`` (one line) to entry ``entry_id``'s running terminal
# sign-in. Nothing of it is kept.
# Returns: view().
# Errors: ValueError when no terminal sign-in of it is waiting.
def send(entry_id: str, text: str) -> dict:
    with _LOCK:
        s = _SESSIONS.get(entry_id)
        fd = s.fd if s is not None and s.state == "running" else None
    if fd is None:
        raise ValueError("No sign-in is waiting for an answer. Press Sign in to start one.")
    line = str(text or "").replace("\r", "").replace("\n", "")[:512]
    try:
        # (The Enter key of a Windows console is a carriage return.)
        os.write(fd, (line + ("\r" if sys.platform == "win32" else "\n")).encode("utf-8"))
    except OSError as exc:
        raise ValueError("The sign-in has ended. Press Sign in to start again.") from exc
    finally:
        del line, text
    return view(entry_id)


# Stops entry ``entry_id``'s running sign-in. Returns: view().
def cancel(entry_id: str) -> dict:
    with _LOCK:
        s = _SESSIONS.get(entry_id)
    if s is not None:
        _stop(s, "Stopped. Press Sign in to start again.")
    return view(entry_id)
