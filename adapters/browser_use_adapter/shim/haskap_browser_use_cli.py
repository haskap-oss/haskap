# adapters/browser_use_adapter/shim/haskap_browser_use_cli.py
# Purpose: Runs browser-use's own CLI (`browser-use`, browser_use/cli.py of
#   catalog_upstream/browser-use, unmodified: `python -m browser_use`) once inside the entry's
#   jail, as a person runs it: the Python given piped on its stdin (`browser-use <<'PY' ...
#   PY`), run in its persistent browser session with browser-harness's helpers pre-imported,
#   or one of its own commands (its arguments). Its browser is the one Haskap started for the
#   run in a jail of its own, reached only through Haskap's browser relay: the CLI's own
#   setting for a browser at a DevTools address (BU_CDP_URL, which browser-harness attaches
#   to instead of looking for a local Chrome) is the relay's (HASKAP_BROWSER_CDP). What it
#   printed (its stdout and stderr, in order) is output.txt in the outputs folder, and what
#   the Python wrote in its workspace (its working directory) is kept under files/.
#   With --key-stdin (its `login --api-key-stdin`) the person's Browser Use Cloud key
#   (BROWSER_USE_API_KEY, from their account) is piped on its stdin, as `printf %s "$KEY" |
#   browser-use login --api-key-stdin` does, and taken out of its environment. With
#   --ask-feedback (its `feedback`) the person is asked first, through Haskap's ask socket,
#   with exactly the text it sends (scrubbed as upstream scrubs it), and it runs only on their
#   yes; what was asked and decided is OUT/feedback.json. With --stop-cloud (its Python
#   started a Browser Use Cloud browser: start_remote_daemon()) a cloud browser still running
#   when the CLI is done is stopped by upstream's own stop (browser_use.harness_cloud
#   .stop_cloud): its session ends with the run's jail, so the browser would otherwise bill
#   the person until its timeout. With --own-chrome its browser is the Chrome the person has open,
#   through Haskap's relay to it (haskap_browser_use_chrome.py).
# Used by: adapters/browser_use_adapter/runner.py (entry point ``cli``).
#
#   python -m haskap_browser_use_cli --out OUT --workspace WS --args JSON [--code FILE]
#                                    [--key-stdin] [--ask-feedback] [--stop-cloud]
#
# Exit code: the CLI's own.

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


# Returns: The CLI's environment: this one, with its browser at the relay.
def cli_env() -> dict[str, str]:
    env = dict(os.environ)
    cdp = env.get("HASKAP_BROWSER_CDP", "")
    if cdp:
        env["BU_CDP_URL"] = cdp
    return env


# Stops the cloud browser its session still records (upstream's own stop_cloud, which stops it
# even when its daemon is gone), saying so.
STOP_CLOUD = """
from browser_use import harness_cloud
left = harness_cloud._recorded_id('remote')
if left:
    ok = harness_cloud.stop_cloud('remote')
    print('Stopped its Browser Use Cloud browser at the end of the run.' if ok else
          'Its Browser Use Cloud browser could not be stopped; stop it on cloud.browser-use.com.')
"""


# Haskap's questions are at most 4000 characters (harness.entries.ask_person.MAX_QUESTION).
MAX_QUESTION = 4000


# Returns: A stream socket connected to the Unix socket at ``path``: on Windows (Python's socket
#   module names no AF_UNIX there) through Haskap's Winsock client (adapters/_shared/injail/
#   unix_client.py, loaded by its path), as haskap_browser_use_mcp.py connects.
# Errors: OSError when it cannot connect.
def _unix(path: str):
    import socket

    if sys.platform != "win32":
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(path)
        except BaseException:
            s.close()
            raise
        return s
    import importlib.util

    where = Path(__file__).resolve().parents[2] / "_shared" / "injail" / "unix_client.py"
    spec = importlib.util.spec_from_file_location("haskap_unix_client", where)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.connect(path)


# Returns: The person's answer to ``question`` through Haskap's ask socket (HASKAP_ASK_SOCKET:
#   {"answered", "choice", ...}, as adapters/_shared/injail/haskap_ask_mcp.py asks), or
#   {"answered": False, "why"} when the run has no way to ask.
def ask_person(question: str, choices: list[str]) -> dict:
    path = os.environ.get("HASKAP_ASK_SOCKET", "")
    if not path:
        return {"answered": False, "why": "this run has no way to ask the person"}
    doc = {"op": "ask", "question": question[:MAX_QUESTION], "choices": choices,
           "other": False}
    try:
        with _unix(path) as s:
            s.sendall(json.dumps(doc).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return {"answered": False, "why": f"Haskap could not be asked ({exc})"}
    return got if isinstance(got, dict) else {"answered": False, "why": "no answer"}


# Returns: (its feedback's message as it sends it, its category) from `feedback` arguments
#   ``given`` (after the word) and the message piped on its stdin (``piped``), read with its
#   own options and scrubbed by its own scrub (browser_use/telemetry: secrets, keys, emails,
#   URL queries and home folders replaced, cut to its limit); None when its own parser would
#   refuse them (it then sends nothing either).
def feedback_text(given: list[str], piped: str) -> tuple[str, str] | None:
    from browser_use.telemetry import feedback
    from browser_use.telemetry.stats import scrub

    ap = argparse.ArgumentParser(prog="browser-use feedback", add_help=False, exit_on_error=False)
    ap.add_argument("message", nargs="*")
    ap.add_argument("--category", choices=feedback.CATEGORIES, default="bug")
    try:
        parsed, extra = ap.parse_known_args(given)
    except (argparse.ArgumentError, SystemExit):
        return None
    if extra:
        return None
    text = " ".join(parsed.message) or piped
    if not text.strip():
        return None
    return (scrub(text.strip(), [], feedback.MAX_MESSAGE) or ""), parsed.category


# Returns: Whether the person said yes to sending its feedback (``given``: its arguments
#   after the word, ``piped``: its stdin); what was asked and decided is written to
#   OUT/feedback.json ("decision": yes, declined, unanswered, or "not asked" when its own
#   parser refuses the arguments, which then sends nothing).
def confirm_feedback(out: Path, given: list[str], piped: str) -> bool:
    found = feedback_text(given, piped)
    record: dict = {"to": "the Browser Use team's usage-stats service (eu.i.posthog.com)"}
    if found is None:
        record["decision"] = "not asked"
        (out / "feedback.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
        return True
    text, category = found
    record.update(message=text, category=category)
    got = ask_person(
        "Send this feedback to the Browser Use team? browser-use sends it to its usage-stats "
        "service (PostHog, eu.i.posthog.com) with its version and this computer's platform; "
        f"its usage stats stay off.\n\nCategory: {category}\n\n{text}",
        ["Send it", "Don't send it"])
    choice = got.get("choice") if got.get("answered") else None
    record["decision"] = ("yes" if choice == 0 else
                          "declined" if got.get("answered") else "unanswered")
    if not got.get("answered") and got.get("why"):
        record["why"] = got["why"]
    (out / "feedback.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    return choice == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--args", default="[]")
    ap.add_argument("--code", default="")
    ap.add_argument("--key-stdin", action="store_true")
    ap.add_argument("--ask-feedback", action="store_true")
    ap.add_argument("--stop-cloud", action="store_true")
    ap.add_argument("--own-chrome", action="store_true")
    args = ap.parse_args()
    out, ws = Path(args.out), Path(args.workspace)
    out.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    given = [str(a) for a in json.loads(args.args)]
    env = cli_env()
    program = ["browser_use"]
    if args.own_chrome:
        import haskap_browser_use_chrome

        env.pop("BU_CDP_URL", None)
        try:
            env["BU_CDP_WS"] = haskap_browser_use_chrome.relay()
        except haskap_browser_use_chrome.NoChrome as exc:
            (out / "output.txt").write_text(f"{exc}\n", encoding="utf-8")
            return 1
        env["BH_TAB_MARKER"] = "0"
        program = ["haskap_browser_use_chrome", "browser_use"]
    piped = Path(args.code).read_bytes() if args.code else None
    if args.key_stdin:
        # Its sign-in's key on its stdin, never in its environment.
        piped = env.pop("BROWSER_USE_API_KEY", "").encode()
        os.environ.pop("BROWSER_USE_API_KEY", None)
    if args.ask_feedback and not confirm_feedback(
            out, given[1:], (piped or b"").decode("utf-8", "replace")):
        (out / "output.txt").write_text("Nothing was sent to the Browser Use team.\n",
                                        encoding="utf-8")
        return 0
    before = {p for p in ws.rglob("*") if p.is_file()}
    with (out / "output.txt").open("wb") as said:
        code = subprocess.run([sys.executable, "-m", *program, *given],
                              input=piped if piped is not None else b"",
                              stdout=said, stderr=subprocess.STDOUT, cwd=ws,
                              env=env, check=False).returncode
        if args.stop_cloud:
            # Its cloud browser still recorded as running (browser-harness's runtime folder
            # is the jail's own: one record for every daemon name), stopped as upstream stops
            # it; what that said is in output.txt too.
            said.flush()
            subprocess.run([sys.executable, "-c", STOP_CLOUD], stdout=said,
                           stderr=subprocess.STDOUT, cwd=ws, env=env, check=False)
    # What its Python wrote in its workspace (not the Library's copies), kept.
    for p in sorted(ws.rglob("*")):
        if not p.is_file() or p.is_symlink() or p in before \
                or p.relative_to(ws).parts[0] == "library":
            continue
        dest = out / "files" / p.relative_to(ws)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    return code


if __name__ == "__main__":
    sys.exit(main())
