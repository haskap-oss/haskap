# adapters/browser_use_adapter/sender.py
# Purpose: Haskap's sender of browser-use's browser_feedback (its MCP server's report to the
#   Browser Use team of what went wrong with browser-use itself), on this computer
#   (harness.entries.senders). Upstream's tool sends nothing from an MCP client with its usage
#   stats off, as here (its client's model is not the person); the person's own
#   `browser-use feedback` is what sends one. So the tool in the host's jail only says what the
#   model would send (shim/haskap_browser_use_mcp.py), and here: the values of the person's
#   connected accounts are replaced as upstream replaces its process's keys (<credential>);
#   upstream's own scrub makes the rest of what it would send, in a jail of its own with no
#   network (shim/haskap_browser_use_feedback.py scrub); the person is asked with exactly
#   that (the message, its category and every property sent with it); and only on their yes
#   upstream's own `browser-use feedback` sends it, from a jail of its own whose one way out
#   reaches its usage-stats service (eu.i.posthog.com) alone, recorded with the run's (send:
#   checked first to be exactly what they approved). The host's jail is never given that
#   service: any PostHog project key there would be a way out. What was asked, decided and
#   said is kept in the run's scratch (senders/feedback.jsonl), and the tool answers whether it
#   was sent. At most MAX_PER_RUN a run, as upstream sends at most that many per server.
#   Another, for a task with a ``browser: chrome`` line, is the relay to the Chrome the person has open
#   (own_chrome; person_chrome.py), for as long as the run lasts.
# Used by: harness.entries.senders (SENDERS, for the browser-use entry's runs),
#   tests/entries/test_senders.py.

from __future__ import annotations

import json
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_browser_use_feedback.py"
# Its usage-stats service (browser_use/telemetry/service.py POSTHOG_HOST).
FEEDBACK_HOST = "eu.i.posthog.com"
# As upstream's browser_feedback (feedback.MAX_PER_RUN) and report_issue() per run.
MAX_PER_RUN = 3
# What it keeps of each, in its folder.
RECORD = "feedback.jsonl"
# Upstream's answers (browser_use/telemetry/feedback.py SENT; the CLI's own lines).
SENT = "Reported to the Browser Use team. Thanks; carry on."
# The shortest value of an account that is replaced (upstream's _env_secrets: 12+).
MIN_SECRET = 12
_LOCK = threading.Lock()


# Returns: ``text`` with the value of each of the person's accounts connected to ``entry``
#   (the variables its server is given: harness.entries.accounts) as <credential>, as
#   upstream's scrub replaces its process's keys and tokens.
def without_accounts(entry, text: str) -> str:
    from harness.entries import accounts

    try:
        values = accounts.env_for(entry.manifest).values()
    except Exception:  # noqa: BLE001 - no accounts read: none replaced
        values = ()
    for v in sorted({str(v) for v in values if v and len(str(v)) >= MIN_SECRET},
                    key=len, reverse=True):
        text = text.replace(v, "<credential>")
    return text


# Returns: The question to the person for what would be sent (``scrubbed``: its message,
#   category and properties, as upstream makes them).
def question(scrubbed: dict) -> str:
    props = {k: v for k, v in (scrubbed.get("properties") or {}).items()
             if k not in ("message", "category")}
    with_it = ", ".join(f"{k}: {v}" for k, v in props.items())
    return ("Send this feedback to the Browser Use team? Your coding agent wrote it with "
            "browser-use's browser_feedback tool, to report what went wrong with browser-use "
            "itself. On your yes Haskap sends it with browser-use's own `browser-use feedback` "
            f"to its usage-stats service (PostHog, {FEEDBACK_HOST}), from a jail of its own on "
            "this computer that reaches only that host; browser-use's usage stats otherwise "
            "stay off. It was scrubbed as browser-use scrubs it (secrets, keys, emails, URL "
            "queries and home folders replaced).\n\n"
            f"Category: {scrubbed.get('category')}\n\n{scrubbed.get('message')}\n\n"
            f"Sent with it: {with_it}")[:4000]


# Returns: The environment of its jails, in ``work``; with the way out for the send.
def jail_env(work: Path, *, way_out: bool = False) -> dict[str, str]:
    from harness.entries import broker

    env = {"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8", "TERM": "dumb",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
           "XDG_CONFIG_HOME": str(work / "config"), "XDG_CACHE_HOME": str(work / "cache"),
           # Its own settings: its usage stats and update check off (its feedback is sent all
           # the same: the person's own send), its configuration in this send's folder.
           "ANONYMIZED_TELEMETRY": "false", "BROWSER_USE_NO_UPDATE_CHECK": "1",
           "DO_NOT_TRACK": "1", "BROWSER_USE_CONFIG_DIR": str(work / "config" / "browseruse")}
    if way_out:
        way = f"http://127.0.0.1:{broker.PROXY_PORT}"
        env.update(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="127.0.0.1,localhost",
                   no_proxy="127.0.0.1,localhost")
    return env


def _keep(folder: Path, doc: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / RECORD).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False) + "\n")


# Returns: How many it was asked to send in the run whose folder is ``folder``.
def _asked(folder: Path) -> int:
    try:
        lines = (folder / RECORD).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    return sum(1 for ln in lines if ln.strip() and json.loads(ln).get("decision") == "asking")


# Returns: {"sent", "text"} for browser_feedback's ``req`` ({"message", "category"}) of the run
#   whose sender context is ``ctx`` (harness.entries.senders.Context).
def feedback(req: dict, ctx) -> dict:
    from harness.entries import install, senders

    message, category = req.get("message"), req.get("category") or "bug"
    if not isinstance(message, str) or not message.strip():
        return {"sent": False, "text": "Error: 'message' must be a non-empty string"}
    with _LOCK:
        if _asked(ctx.folder) >= MAX_PER_RUN:
            return {"sent": False, "text": f"Already reported {MAX_PER_RUN} issues this "
                                           "session: nothing more was sent."}
        _keep(ctx.folder, {"decision": "asking"})
    installed = install.installed(ctx.entry)
    if installed is None:
        return {"sent": False, "text": "browser-use is not installed as pinned here: nothing "
                                       "was sent."}
    python = install.venv_python(installed / "venv")
    interpreter = install.interpreter_root(installed)
    ro = [installed, ctx.entry.source_dir, HERE / "shim", *([interpreter] if interpreter else [])]
    work = ctx.work("feedback")
    try:
        (work / "request.json").write_text(json.dumps(
            {"message": without_accounts(ctx.entry, message),
             "category": category if isinstance(category, str) else "bug"}), encoding="utf-8")
        argv = [str(python), "-I", str(SHIM), str(ctx.entry.source_dir)]
        last, _ = ctx.jailed([*argv, "scrub", str(work)], env=jail_env(work), ro=ro, rw=[work],
                             chdir=work)
        try:
            scrubbed = json.loads((work / "scrubbed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            why = str(last.get("reason") or last.get("output") or "")[-300:]
            return {"sent": False, "text": "browser-use could not make what it would send "
                                           f"({why.strip() or 'no reason given'}): nothing "
                                           "was sent."}
        got = ctx.ask(question(scrubbed), ["Send it", "Don't send it"])
        record = {"to": f"the Browser Use team's usage-stats service ({FEEDBACK_HOST})",
                  "message": scrubbed.get("message"), "category": scrubbed.get("category"),
                  "properties": scrubbed.get("properties")}
        if not got.get("answered") or got.get("choice") != 0:
            decision = "declined" if got.get("answered") else "unanswered"
            _keep(ctx.folder, {**record, "decision": decision,
                               **({"why": got["why"]} if got.get("why") else {})})
            return {"sent": False, "text": (
                "The person chose not to send it to the Browser Use team: nothing was sent."
                if decision == "declined" else
                f"The person did not answer ({got.get('why') or 'no answer came'}): nothing "
                "was sent.")}
        (work / "approved.json").write_text(json.dumps(scrubbed, ensure_ascii=False),
                                            encoding="utf-8")
        last, reached = ctx.jailed([*argv, "send", str(work)],
                                   env=jail_env(work, way_out=True), ro=ro, rw=[work],
                                   chdir=work, hosts=(FEEDBACK_HOST,))
        try:
            sent = json.loads((work / "sent.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sent = {"sent": False, "said": str(last.get("reason") or last.get("output") or "")}
        said = str(sent.get("said") or "").strip()
        _keep(ctx.folder, {**record, "decision": "yes", "sent": bool(sent.get("sent")),
                           "said": said[-1000:], "reached": reached})
        if sent.get("sent"):
            return {"sent": True, "text": SENT}
        return {"sent": False, "text": "The person said yes, but browser-use could not send "
                                       f"it: {said[-300:] or 'no reason given'}"}
    finally:
        senders.done(work)


# The run's relay to the person's own Chrome, where its task asks for it (the task itself: its jail could
#   ask for it in any run).
# Returns: {"sent", "text"}, once the run or that Chrome ended, or why there is none.
def own_chrome(_req: dict, ctx) -> dict:
    from adapters.browser_use_adapter import person_chrome, runner

    try:
        asked = runner.wants_own_chrome(Path(ctx.task).read_text(encoding="utf-8")) if ctx.task else False
    except (OSError, UnicodeDecodeError):
        asked = False
    if not asked:
        return {"sent": False, "text": "The task does not ask for the person's own Chrome (a first line "
                                       "browser: chrome)."}
    return person_chrome.hold(ctx)


SENDERS = {"browser-use-feedback": feedback, "browser-use-chrome": own_chrome}
