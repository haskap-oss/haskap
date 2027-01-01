# adapters/browser_use_adapter/shim/haskap_browser_use_chrome.py
# Purpose: browser-use's side of the person's own Chrome (``browser: chrome``), in the entry's jail. The relay to
#   that Chrome runs on the person's computer (adapters/browser_use_adapter/person_chrome.py) and asks the
#   person before each change their approval mode does not allow by itself. Here:
#   * ``relay`` asks Haskap for it over the run's ask socket (a request that stays open for as long as this
#     process works) and passes a loopback port of the jail's on to its socket, for browser-use's own client;
#   * a command the person is asked about is answered at once with a ticket (an answer can take longer than
#     browser-use waits for a command): ``patient`` has each program of browser-use's ask for that ticket's
#     answer until there is one, and the program then has it as if it came at once;
#   * the run is stopped while the person is asked, which no time limit of browser-use's knows:
#     ``own_time`` has those of a cell and of the whole run not count it;
#   * ``browser`` is browser-use's Browser at that port which, as its own Browser('chrome'), knows that the
#     tabs are the person's.
#   As a program, it runs a module of browser-use's with ``patient`` on (its REPL's worker, its CLI).
# Used by: haskap_browser_use_run.py, haskap_browser_use_cli.py.
#
#   python -P -m haskap_browser_use_chrome MODULE [its arguments]

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

ASKED = re.compile(r"haskap-asks:([0-9a-f]{32})")
SENDER, SOCKET = "browser-use-chrome", "own-chrome.sock"
# A stop of the run's is at least so long a gap between two looks at the clock, TICK_S apart.
TICK_S, STOPPED_S = 0.5, 2.0


class NoChrome(RuntimeError):
    pass


# Returns: A connection to the Unix socket at ``path``, however long the path is.
def _unix(path: Path) -> socket.socket:
    folder = os.open(path.parent, os.O_PATH | os.O_DIRECTORY)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(f"/proc/self/fd/{folder}/{path.name}")
    except BaseException:
        s.close()
        raise
    finally:
        os.close(folder)
    return s


def _carry(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(1 << 16):
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


# Asks Haskap for the relay to the person's Chrome, which they may be asked about first.
# Returns: The address browser-use reaches it at. Errors: NoChrome, with why.
def relay() -> str:
    at = Path(os.environ["HOME"]) / "senders" / SOCKET
    said: dict = {}

    def ask() -> None:
        try:
            with _unix(Path(os.environ["HASKAP_ASK_SOCKET"])) as s:
                s.sendall(json.dumps({"op": "send", "sender": SENDER}).encode() + b"\n")
                data = b""
                while not data.endswith(b"\n") and (chunk := s.recv(1 << 16)):
                    data += chunk
            said.update(json.loads(data or b"{}"))
        except (OSError, ValueError, KeyError) as exc:
            said["text"] = f"Haskap could not be asked for the person's Chrome ({exc})."
        said.setdefault("text", "")

    threading.Thread(target=ask, daemon=True, name="own-chrome").start()
    while not at.exists():
        if said:
            raise NoChrome(said["text"] or "Haskap did not give this run the person's Chrome.")
        time.sleep(0.2)
    door = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            conn, _ = door.accept()
            try:
                up = _unix(at)
            except OSError:
                conn.close()
                continue
            for pair in ((conn, up), (up, conn)):
                threading.Thread(target=_carry, args=pair, daemon=True).start()

    threading.Thread(target=serve, daemon=True, name="own-chrome-door").start()
    return f"ws://127.0.0.1:{door.getsockname()[1]}/"


# Has this program's requests to browser-harness's daemon wait for the person where Haskap asks them.
def patient() -> None:
    from browser_harness import _ipc

    once = _ipc.request

    def request(c, token, req):
        got = once(c, token, req)
        while isinstance(got, dict) and (m := ASKED.search(str(got.get("error") or ""))):
            again = {"method": "Haskap.answer", "params": {"ticket": m[1]}, "session_id": None}
            try:
                conn, token = _ipc.connect(os.environ.get("BU_NAME", "default"), timeout=5.0)
                with conn:
                    conn.settimeout(20.0)
                    got = once(conn, token, again)
            except TimeoutError:
                # (The run was stopped meanwhile: its clock went on.)
                continue
        return got

    _ipc.request = request


# A module as another sees it, with ``changed`` in place of some of what it has.
class _Seen:

    def __init__(self, module, **changed) -> None:
        self.__dict__.update(changed)
        self._module = module

    def __getattr__(self, name):
        return getattr(self._module, name)


# The clock without the time this process was stopped, as long as somebody looks at it every TICK_S.
class _Clock:

    def __init__(self) -> None:
        self.last, self.stopped = time.monotonic(), 0.0

    def __call__(self) -> float:
        now = time.monotonic()
        if now - self.last > STOPPED_S:
            self.stopped += now - self.last - TICK_S
        self.last = now
        return now - self.stopped


_clock = _Clock()


# asyncio.timeout(``delay``) by that clock.
class _OwnTime:

    def __init__(self, delay) -> None:
        self.held, self.ticking = asyncio.timeout(delay), None

    def __getattr__(self, name):
        return getattr(self.held, name)

    async def __aenter__(self):
        _clock()
        await self.held.__aenter__()
        loop, before = asyncio.get_running_loop(), _clock.stopped

        # (A call of the loop's, due before the time limit is, so it runs first after a stop.)
        def tick() -> None:
            nonlocal before
            _clock()
            due = self.held.when()
            if _clock.stopped > before and due is not None and not self.held.expired():
                self.held.reschedule(due + _clock.stopped - before)
            before = _clock.stopped
            self.ticking = loop.call_later(TICK_S, tick)

        self.ticking = loop.call_later(TICK_S, tick)
        return self

    async def __aexit__(self, *exc):
        self.ticking.cancel()
        return await self.held.__aexit__(*exc)


# Has browser-use's time limits of a cell and of its run count only the time it works, and its REPL's
# worker start through this module.
def own_time() -> None:
    import subprocess

    from browser_use.agent import loop
    from browser_use.repl import session

    def popen(argv, **kw):
        at = argv.index("-m") + 1
        return subprocess.Popen([*argv[:at], "haskap_browser_use_chrome", *argv[at:]], **kw)

    for module in (loop, session):
        module.asyncio = _Seen(asyncio, timeout=_OwnTime)
    loop.time = _Seen(time, monotonic=_clock)
    made = loop.Session.__init__

    def begun(self, *args, **kw) -> None:
        made(self, *args, **kw)
        self.started = _clock()

    loop.Session.__init__ = begun
    session.subprocess = _Seen(subprocess, Popen=popen)


# Returns: browser-use's Browser in the person's own Chrome, with its ``options``.
# Errors: NoChrome, with why.
def browser(**options):
    from browser_use import Browser

    class PersonsChrome(Browser):

        # Its tabs are the person's too, as upstream says of Browser('chrome'): it leaves alone those it
        # did not touch.
        def _attached(self) -> bool:
            return True

        async def _start(self):
            # (Its second connection, which holds pages to allowed-domains, is not made in Browser('chrome')
            # either: its helpers refuse other addresses there.)
            domains, self.domains = self.domains, None
            try:
                env = await super()._start()
            finally:
                self.domains = domains
            env.pop("BU_OWN_BROWSER", None)
            return env

    patient()
    own_time()
    return PersonsChrome(cdp_url=relay(), **options)


def main() -> None:
    import runpy

    module = sys.argv[1]
    sys.argv = sys.argv[1:]
    patient()
    runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
