# adapters/jcode_adapter/mac_computer.py
# Purpose: jcode's macos_computer_use tool, on the person's own Mac: it sees the screen, clicks and
#   types, and works apps and windows, none of which its jail can. The tool in the jail
#   (shim/haskap_jcode_tools.mjs) only hands over what it would do; here the person is asked once a
#   run whether jcode may see and work their Mac, then before each thing that changes something,
#   with every word of it, unless they allowed all but its scripts for the run (a script can do
#   anything, so each is always shown). What they allow is done by the pinned jcode itself, started
#   outside the jail for that one call (``tool``): in an empty folder and with no model: a stand-in
#   here asks it for exactly this call and takes what it gave, pictures too.
# Used by: adapters/jcode_adapter/{runner,sender}.py, tests/entries/test_jcode_mac_computer.py.

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from adapters.jcode_adapter import asking
from harness.runtime import file_lock

NAME = "macos_computer_use"
RECORD = "mac-computer.jsonl"
# Its actions that only look, or only show the person macOS's own settings (upstream's dispatch and
# is_mutating, crates/jcode-app-core/src/tool/computer/mod.rs). Every other one is asked.
LOOKS = frozenset({
    "discover", "setup", "check_permissions", "screenshot", "ocr", "window_screenshot", "ui",
    "cursor", "find_element", "element_at", "get_value", "list_apps", "list_windows",
    "get_clipboard", "wait_for", "system_state"})
SCRIPTS = frozenset({"run_applescript", "run_jxa"})
# These go to whichever app is in front.
TO_THE_FRONT = frozenset({"click", "double_click", "right_click", "drag", "scroll", "type", "key",
                          "key_down", "key_up", "move"})
# Longer than any of its own waits but wait_for's, which the call itself names.
CALL_S = 120
_FRONT = ('tell application "System Events" to get unix id of first process whose frontmost is '
          "true")
_TO_FRONT = ('tell application "System Events" to set frontmost of (first process whose unix id is '
             "{}) to true")
# What the person allowed, by the run's folder of senders ("use": to look; "all": but scripts), and
# the lock its calls of one run take turns by. Kept here, where the jail cannot write.
_ALLOWED: dict[str, tuple[set[str], threading.Lock]] = {}
_LOCK = threading.Lock()


# Returns: Whether the run ``ctx`` is given the tool: on a Mac, where the person can be asked.
def offered(ctx) -> bool:
    return sys.platform == "darwin" and bool(ctx.asks)


# The model standing in for one call: it asks for ``call`` (name, input), then keeps what the tool
# gave: its text, and its pictures as data addresses.
class _OneCall(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, name: str, given: dict) -> None:
        super().__init__(("127.0.0.1", 0), _Answers)
        self.call, self.token = (name, given), "hx-" + secrets.token_urlsafe(24)
        self.text: str | None = None
        self.pictures: list[str] = []

    # Keeps what the tool gave, from the messages of jcode's next request.
    # Returns: Whether it gave anything yet.
    def keep(self, messages: list[dict]) -> bool:
        at = max((i for i, m in enumerate(messages) if m.get("role") == "tool"), default=None)
        if at is None:
            return False
        if self.text is None:
            words = []
            for m in messages[at:]:
                parts = m.get("content")
                for p in [{"type": "text", "text": parts}] if isinstance(parts, str) \
                        else parts or []:
                    if p.get("type") == "image_url":
                        self.pictures.append(p["image_url"]["url"])
                    elif m.get("role") == "tool":
                        words.append(str(p.get("text") or ""))
            self.text = "\n".join(words)
        return True


# Answers jcode's requests to _OneCall.
class _Answers(BaseHTTPRequestHandler):

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self.send_error(401)
            return
        name, given = self.server.call
        if self.server.keep(json.loads(body)["messages"]):
            delta, why = {"role": "assistant", "content": "Done."}, "stop"
        else:
            delta, why = {"role": "assistant", "tool_calls": [{
                "index": 0, "id": "call_1", "type": "function",
                "function": {"name": name, "arguments": json.dumps(given)}}]}, "tool_calls"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        base = {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "one-call"}
        for choice in ({"index": 0, "delta": delta, "finish_reason": None},
                       {"index": 0, "delta": {}, "finish_reason": why}):
            self.wfile.write(b"data: " + json.dumps({**base, "choices": [choice]}).encode()
                             + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *_a) -> None:
        pass


# Has the pinned jcode, ``program``, do one call of its tool ``name`` with ``given``, outside every
# jail: in an empty folder and home of its own, and with none of this process's environment.
# Returns: (its text, its pictures as (type, base64)).
# Errors: OSError when it gave nothing.
def tool(program: Path, name: str, given: dict, timeout_s: float = CALL_S
         ) -> tuple[str, list[tuple[str, str]]]:
    from adapters.jcode_adapter import runner

    server = _OneCall(name, given)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    folder = Path(tempfile.mkdtemp(prefix="hxj-"))
    try:
        for d in ("home", "jcode", "work", "r"):
            (folder / d).mkdir()
        (folder / "jcode" / "config.toml").write_text(runner.config_text(
            f"http://127.0.0.1:{server.server_address[1]}/v1", "one-call", ()), encoding="utf-8")
        got = subprocess.run(
            [str(program), "--quiet", "--no-update", "--no-selfdev", "--provider-profile",
             runner.PROFILE, "-m", "one-call", "--tools", name, "run", "--ndjson", "Go."],
            cwd=folder / "work", stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=timeout_s, check=False,
            env={"HOME": str(folder / "home"), "TMPDIR": str(folder), "LANG": "en_US.UTF-8",
                 "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "JCODE_HOME": str(folder / "jcode"),
                 "JCODE_RUNTIME_DIR": str(folder / "r"), runner.GRANT_ENV: server.token,
                 **runner.QUIET_ENV})
        if server.text is None:
            raise OSError((got.stderr or got.stdout).strip()[-500:] or "it said nothing")
    except subprocess.TimeoutExpired as exc:
        if server.text is None:
            raise OSError("it took too long") from exc
    finally:
        server.shutdown()
        server.server_close()
        file_lock.rmtree(folder, ignore_errors=True)
    found = (re.fullmatch(r"data:([\w/.+-]+);base64,(.*)", u, re.DOTALL)
             for u in server.pictures)
    return server.text, [(m.group(1), m.group(2)) for m in found if m]


# Returns: What the AppleScript ``script`` of Haskap's own says, "" when macOS does not let it.
def _osascript(script: str) -> str:
    try:
        return subprocess.run(["/usr/bin/osascript", "-e", script], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10,
                              check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# Asks once a run whether jcode may see and work the person's Mac.
# Returns: "" when it may, else why not.
def _use(ctx, allowed: set[str]) -> str:
    from harness.ui.words import tr

    if "use" in allowed:
        return ""
    n, why = asking.show(ctx, tr(
        "Let jcode see this Mac's screen and work its apps for this run? It can then take pictures "
        "of the screen and read windows, their text and the clipboard, and what it sees goes to the "
        "model. Before it clicks, types, opens, changes or runs anything, Haskap asks you and shows "
        "you exactly what. macOS asks you too, once, to let Haskap record the screen and control "
        "this computer."), "", [tr("Let it"), tr("Don't let it")])
    asking.keep(ctx, RECORD, {"asked": "use",
                              "decision": {0: "yes", 1: "no"}.get(n, "unanswered")})
    if n == 0:
        allowed.add("use")
        return ""
    return f"The person did not answer ({why})." if n is None else \
        "The person does not let jcode work their Mac in this run."


# Asks whether ``action`` may be done with ``given``.
# Returns: "" when it may, else why not.
def _allowed(ctx, action: str, given: dict, allowed: set[str]) -> str:
    from harness.ui.words import tr

    whole = action not in SCRIPTS
    if action in LOOKS or given.get("dry_run") is True or (whole and "all" in allowed):
        return ""
    body = "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                     for k, v in given.items() if k != "action")
    choices = [tr("Allow it"),
               *([tr("Allow all it does on this Mac but its scripts, for this run")]
                 if whole else []), tr("Don't allow it")]
    n, why = asking.show(ctx, tr("jcode wants to do this on your Mac: {action}", action=action),
                         body, choices)
    yes = n is not None and n < len(choices) - 1
    asking.keep(ctx, RECORD, {"asked": action, "input": given, "decision":
                              "unanswered" if n is None else "yes" if yes else "no"})
    if yes and whole and n == 1:
        allowed.add("all")
    if yes:
        return ""
    return f"The person did not answer ({why}): nothing was done." if n is None else \
        "The person did not allow it: nothing was done."


# Returns: Whether a question to the person waits on Haskap's page, of the run recorded at ``record`` or
#   of another beside it: a click it was allowed must answer none of them.
def _asks_them(record) -> bool:
    from harness.entries import ask_person

    if not record:
        return False
    mine = Path(record).parent
    if ask_person.pending(mine):
        return True
    now = datetime.now(UTC)
    for run in mine.parent.iterdir():
        for q in ask_person.pending(run) if run != mine else ():
            # (One left by a run that broke off waits for no one once its time is over.)
            try:
                since = (now - datetime.fromisoformat(str(q.get("asked_at")))).total_seconds()
            except (TypeError, ValueError):
                continue
            if since < float(q.get("max_s") or 0):
                return True
    return False


# Does ``req`` ({"input": the tool's}) of the run whose sender context is ``ctx``.
# Returns: {"sent", "text"}: the text is JSON, {"text", "pictures": [{"type", "data"}]}.
def act(req: dict, ctx) -> dict:
    from harness.entries import install

    def answer(ok: bool, text: str, pictures=()) -> dict:
        return {"sent": ok, "text": json.dumps(
            {"text": text, "pictures": [{"type": t, "data": d} for t, d in pictures]},
            ensure_ascii=False)}

    if sys.platform != "darwin":
        return answer(False, "The `macos_computer_use` tool is only supported on macOS.")
    try:
        req = asking.request(req, ctx)
    except ValueError as exc:
        return answer(False, str(exc))
    if req is None:
        return answer(True, "")
    given = req.get("input")
    if not isinstance(given, dict) or not isinstance(given.get("action"), str):
        return answer(False, "missing `action`")
    given = {k: v for k, v in given.items() if k != "intent"}
    action = given["action"]
    installed = install.installed(ctx.entry)
    if installed is None:
        return answer(False, "jcode is not installed on this Mac.")
    with _LOCK:
        allowed, turn = _ALLOWED.setdefault(str(ctx.folder), (set(), threading.Lock()))
    # (One at a time: a click cannot answer the question another of its calls waits on.)
    with turn:
        # (Its list of actions is only words.)
        why = "" if action == "discover" else _use(ctx, allowed)
        if why:
            return answer(False, why)
        front = _osascript(_FRONT) if action in TO_THE_FRONT else ""
        why = _allowed(ctx, action, given, allowed)
        if why:
            return answer(False, why)
        if action not in LOOKS and _asks_them(ctx.record):
            return answer(False, "Another question to the person is waiting on this screen: "
                                 "nothing was done. Try again once it is answered.")
        # (Answering put Haskap's window in front: the app that was there is put back.)
        if front.isdigit():
            _osascript(_TO_FRONT.format(front))
        wait = given.get("timeout_ms")
        try:
            text, pictures = tool(
                install.program(ctx.entry, installed), NAME, given,
                CALL_S + (wait / 1000 if isinstance(wait, int) and wait > 0 else 0))
        except OSError as exc:
            return answer(False, f"jcode's tool could not be run ({exc}).")
    return answer(True, text, pictures)
