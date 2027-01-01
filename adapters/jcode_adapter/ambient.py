# adapters/jcode_adapter/ambient.py
# Purpose: jcode's ambient mode (docs/AMBIENT_MODE.md): an agent that looks after a project without
#   being asked: it tends jcode's memory, reads what the last sessions did, does small work it
#   thinks the person wants, and says itself when it wants to wake next. Off until the person
#   starts the entry point ``ambient`` on a project, as jcode's is off until switched on. From then
#   on Haskap starts each next cycle at its time (harness.entries.schedules, on its scheduled jobs' own
#   spending limit), until it is turned off on jcode's Setup, which lists each project. Each is a run
#   of its own on a new copy of the project, and a change it makes waits for the person.
#   Kept between cycles, as jcode's own files (crates/jcode-app-core/src/ambient): how the last
#   ones went, and what is set for later cycles (with the other wake-ups: wakes.py).
#   It waits while any other run of jcode's goes on, as jcode's waits for the person's sessions.
#   What its agent tells the person reaches them in the run, as a notification of Haskap's, and on
#   the Telegram, Discord, ntfy or email they connected; what it asks permission for is a question.
#   What they write back there is replies.py's, which is off.
# Used by: adapters/jcode_adapter/runner.py, wakes.py, sender.py, replies.py,
#   tests/entries/test_jcode_ambient.py.

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

from adapters._shared import own_sessions
from adapters.jcode_adapter import asking, wakes
from harness.runtime import anchored, file_lock

POINT = "ambient"
# Its projects: {key: {"name", "from" (the last Haskap run of it), "on", "since", "next", "last",
# "summary"}}, in wakes.FOLDER.
PROJECTS = "ambient.json"
# What a project's cycles leave each other, in a folder of its own beside that.
KEPT = "projects"
PREFIX = "ambient_"
# jcode's own intervals ([ambient] in its config.toml): the shortest between two cycles, and the one
# when a cycle named no time, in seconds.
SOONEST, DEFAULT = 5 * 60, 120 * 60
# How many of its last cycles are kept: jcode reads five, and shows twenty.
CYCLES = 20
RECORD = "messages.jsonl"
# The variable that holds the run's search grant, as jcode sends it; no command is given it.
SEARCH_ENV = "HASKAP_JCODE_SEARCH"
TELEGRAM_API, DISCORD_API = "https://api.telegram.org", "https://discord.com/api/v10"
TELEGRAM, DISCORD, NTFY, EMAIL = "jcode-telegram", "jcode-discord", "jcode-ntfy", "jcode-email"


# Returns: (what tells the project of the run with ``scratch`` apart, its name): ("none", "") for none.
def project(scratch: Path) -> tuple[str, str]:
    from harness.host import runs

    where = next((p for p in Path(scratch).parents if (p / "host" / "run.json").is_file()), None)
    repo = str((runs.describe(where) or {}).get("repo") or "") if where else ""
    return (hashlib.sha256(repo.encode()).hexdigest()[:16], Path(repo).name) if repo \
        else ("none", "")


# Returns: What is kept of its projects in ``folder``.
def _load(folder: Path) -> dict:
    from adapters.jcode_adapter.runner import _read

    return {k: v for k, v in wakes._json(_read(Path(folder) / PROJECTS)).items()
            if isinstance(v, dict)}


# Changes project ``key``'s row by ``fn(row)``.
def _change(kept: Path, key: str, fn) -> dict:
    folder = Path(kept) / wakes.FOLDER
    with wakes._locked(folder):
        doc = _load(folder)
        row = doc.setdefault(key, {"on": True, "since": _iso(time.time())})
        fn(row)
        wakes._save(folder / PROJECTS, doc)
    return row


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


# Returns: The projects it looks after now, by their key.
def watched(kept: Path) -> dict[str, dict]:
    return {k: r for k, r in _load(Path(kept) / wakes.FOLDER).items() if r.get("on")}


# Returns: Whether ``job`` (one of wakes') is the ambient agent's: set for it, on a project of these.
def its_own(job: dict, projects) -> bool:
    target = job["item"].get("target")
    return isinstance(target, dict) and target.get("kind") == "ambient" \
        and job.get("project") in projects


# Begins a cycle on the project of the run with ``scratch``: its queue folder ``own`` is given how the
# last cycles went, what is due now, and the person's ``words``. ``start``: whether the person started
# it, which switches it on.
# Returns: The project's key.
def begin(kept: Path, scratch: Path, own: Path, words: str, start: bool) -> str:
    from adapters.jcode_adapter import replies
    from adapters.jcode_adapter.runner import _read

    key, name = project(scratch)
    # (Whatever becomes of this run, the next cycle has a time.)
    row = _change(kept, key, lambda r: r.update(
        {"name": name, "from": wakes.run_of(scratch), "next": _iso(time.time() + DEFAULT),
         **({"on": True} if start else {})}))
    was = Path(kept) / wakes.FOLDER / KEPT / key
    for path in [was / "state.json", *sorted((was / "transcripts").glob("*.json"))]:
        text = _read(path)
        if text is not None:
            to = own / path.relative_to(was)
            to.parent.mkdir(exist_ok=True)
            to.write_text(text, encoding="utf-8")
    said = [{"id": "dir_haskap", "text": words, "received_at": _iso(time.time()),
             "in_reply_to_cycle": str(row.get("last") or "none"), "consumed": False}] if words else []
    said += replies.give(kept, key)
    if said:
        (own / "directives.json").write_text(json.dumps(said), "utf-8")
    return key


# Returns: The items of the queue that are due for the ambient agent of project ``key``.
def due(kept: Path, key: str) -> dict[str, dict]:
    now = time.time()
    return {jid: j for jid, j in wakes.collect(kept).items()
            if not j.get("taken") and j.get("on") is not False and its_own(j, {key})
            and (wakes._due(j["item"]) or 0) <= now}


# Keeps what the cycle of project ``key`` left in ``own``: how it went, and when it wakes next.
# Returns: (jcode's word for how it went, "" when it never ended; its summary).
def end(kept: Path, own: Path, key: str) -> tuple[str, str]:
    from adapters.jcode_adapter import replies
    from adapters.jcode_adapter.runner import _read

    try:
        replies.done(kept, json.loads(_read(own / "directives.json") or "[]"))
    except (ValueError, TypeError, RecursionError):
        pass        # (What it was told goes to the next cycle too.)
    was = Path(kept) / wakes.FOLDER / KEPT / key
    before = {p.name for p in (was / "transcripts").glob("*.json")}
    # (The cycle could write in ``own``: what a link there leads to, itself or a folder, is none of its.)
    docs = {n: wakes._json(own_sessions.text(own, f"transcripts/{n}"))
            for n in anchored.names_in(own, "transcripts") if n.endswith(".json")}
    docs = {n: d for n, d in docs.items() if d}
    fresh = [d for n, d in docs.items() if n not in before]
    state = wakes._json(_read(own / "state.json"))
    if not fresh or not state:
        return "", ""
    file_lock.rmtree(was / "transcripts", ignore_errors=True)
    (was / "transcripts").mkdir(parents=True)
    for name in sorted(docs)[-CYCLES:]:
        wakes._save(was / "transcripts" / name, docs[name])
    wakes._save(was / "state.json", state)
    status = state.get("status") if isinstance(state.get("status"), dict) else {}
    now = time.time()
    named = wakes._due({"scheduled_for": (status.get("Scheduled") or {}).get("next_wake")
                        if isinstance(status.get("Scheduled"), dict) else None})
    summary = str(fresh[-1].get("summary") or "")
    _change(kept, key, lambda r: r.update({
        "next": _iso(max(named or now + DEFAULT, now + SOONEST)), "last": _iso(now),
        "summary": summary[:1000]}))
    return str(fresh[-1].get("status") or ""), summary


# Returns: Its projects as Haskap's schedules show and start them (wakes.jobs); ``mine``: the wake-ups
#   that are the ambient agent's; ``busy``: whether a run of jcode's goes on.
def jobs(kept: Path, mine: list[dict], busy: bool) -> list[dict]:
    from adapters.jcode_adapter import replies
    from harness.ui.words import tr

    out = []
    for key, r in _load(Path(kept) / wakes.FOLDER).items():
        # (What was set for it while it worked may be sooner than the time it named.)
        times = [t for t in (wakes._due({"scheduled_for": r.get("next")}), replies.waiting(kept, key),
                             *(wakes._due(j["item"]) for j in mine if j.get("project") == key))
                 if t is not None]
        at = _iso(min(times)) if times else ""
        out.append({
            "id": PREFIX + key, "schedule": tr("when it decides"),
            "name": tr("Looks after {project} in the background", project=r["name"])
            if r.get("name") else tr("Looks after its memory in the background"),
            "next_run_at": at, "next": "" if busy else at, "enabled": r.get("on") is not False,
            "created_at": str(r.get("since") or ""), "last_run_at": r.get("last"),
            "last_status": str(r.get("summary") or "")[:200],
            "run": {"from": str(r.get("from") or ""), "task": f"wake: {PREFIX}{key}"}})
    return out


# Turns it off or on for the project of job ``jid``. Returns: What it is.
# Errors: ValueError for a project it does not look after.
def turn(kept: Path, jid: str, on: bool) -> str:
    key = jid.removeprefix(PREFIX)
    if key not in _load(Path(kept) / wakes.FOLDER):
        raise ValueError("jcode looks after no such project")
    _change(kept, key, lambda r: r.update({"on": bool(on)}))
    return next(j["name"] for j in jobs(kept, [], False) if j["id"] == jid)


# Returns: Whether a cycle of the run ``ctx`` may search the web.
def searches(ctx) -> bool:
    return bool(getattr(ctx, "search_token", "")) and not getattr(ctx, "search_refusal", "")


# Returns: What its config.toml has more for a cycle. (Its messages' own way is added in the jail.) Its
#   ambient agent is given no MCP server, so none of Haskap's tools: its own ``websearch`` asks Haskap's
#   search service, as a search engine of the person's own (its engine "custom"), and pages are read
#   with its ``browser``.
def config(ctx) -> str:
    text = ("[ambient]\nenabled = true\nvisible = false\npause_on_active_session = false\n")
    if searches(ctx):
        from adapters._shared import search_env

        text += ('[websearch]\nengine = "custom"\nprefer_native = false\nfallback_engines = []\n'
                 f'[websearch.custom]\nendpoint = "{search_env.url(ctx)}"\nmethod = "POST"\n'
                 'query_param = "query"\ncount_param = "max_results"\n'
                 f'[websearch.custom.header_env]\nAuthorization = "{SEARCH_ENV}"\n')
    return text


# Tells the person what its agent has to say: {"text"}.
def message(req: dict, ctx) -> dict:
    from adapters.jcode_adapter import replies
    from adapters.jcode_adapter.runner import kept_root
    from harness.entries import accounts
    from harness.runtime import notifications
    from harness.ui.words import tr

    try:
        doc = asking.request(req, ctx)
        if doc is None:
            return {"sent": True, "text": ""}
        text = str(doc.get("text") or "").strip()
        if not text:
            return {"sent": False, "text": "there is nothing to say"}
        run = wakes.run_of(ctx.folder)
        notifications.record("done", tr("A message from jcode"), text, run=run,
                             open={"kind": "entryrun", "id": run} if run else None, name="jcode")
        saved = accounts.env_for(ctx.entry.manifest)
        went, failed = [], []
        for account, way in WAYS.items():
            if not accounts.connected(account):
                continue
            try:
                refs = way(ctx, saved, text)
                went.append(account)
                if replies.offered():
                    replies.sent(kept_root(ctx), account, project(ctx.folder)[0], refs)
            except (OSError, ValueError) as exc:
                failed.append(f"{account.removeprefix('jcode-')}: {exc}")
        asking.keep(ctx, RECORD, {"message": text, "sent": went, "failed": failed})
        # (Haskap has it in any case.)
        return {"sent": True, "text": "; ".join(failed)}
    except (OSError, ValueError, KeyError) as exc:
        return {"sent": False, "text": f"it could not be said: {exc}"}


# Sends ``data`` (``kind``: its content type) to ``url``, never on to where an answer points.
# Returns: What it answered, {} when that is no JSON.
# Errors: OSError when it was not taken; its words never hold the address, which may hold a key.
def _post(ctx, url: str, data: bytes, headers: dict[str, str]) -> dict:
    import urllib.error
    import urllib.request

    from harness.runtime.egress_guard import urlopen

    where = urllib.parse.urlsplit(url)
    if where.scheme != "https" and where.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("its address must begin with https://")
    try:
        with urlopen(urllib.request.Request(url, data=data, headers=headers, method="POST"),
                     timeout=30, redirects=False) as r:
            got = r.read(1 << 20)
    except urllib.error.HTTPError as exc:
        raise OSError(f"it answered {exc.code}") from None
    _reached(ctx, where.hostname or "")
    return wakes._json(got.decode("utf-8", "replace"))


# Returns: ``word`` as one part of an address.
def _part(word: str) -> str:
    return urllib.parse.quote(word.strip(), safe=":")


# Records that the message went to ``host``.
def _reached(ctx, host: str) -> None:
    ctx.emit({"event": "adapter_control", "control": "hosts_reached", "hosts": {host: 1},
              "reason": f"{host} (a message of jcode's to you, by Haskap on this computer)"})


# Its message on the person's Telegram, from their own bot (4096 characters a message at most).
# Returns: The ids Telegram gave its messages.
def _telegram(ctx, saved: dict, text: str) -> list:
    got = [_post(ctx, f"{TELEGRAM_API}/bot{_part(saved['JCODE_TELEGRAM_BOT_TOKEN'])}/sendMessage",
                 json.dumps({"chat_id": saved["JCODE_TELEGRAM_CHAT_ID"],
                             "text": text[i:i + 4000]}).encode(), {"Content-Type": "application/json"})
           for i in range(0, len(text), 4000)]
    return [(g.get("result") or {}).get("message_id") for g in got if g]


# Returns: What each request to Discord as the person's bot says.
def discord_headers(saved: dict) -> dict[str, str]:
    return {"User-Agent": "DiscordBot (Haskap, 1)", "Authorization": f"Bot {saved['JCODE_DISCORD_BOT_TOKEN']}"}


# The same in a Discord channel (2000 characters a message at most).
def _discord(ctx, saved: dict, text: str) -> list:
    got = [_post(ctx, f"{DISCORD_API}/channels/{_part(saved['JCODE_DISCORD_CHANNEL_ID'])}/messages",
                 json.dumps({"content": text[i:i + 1900], "allowed_mentions": {"parse": []}}).encode(),
                 {"Content-Type": "application/json", **discord_headers(saved)})
           for i in range(0, len(text), 1900)]
    return [g.get("id") for g in got if g]


# A push through ntfy: that there is a message, not what it says, since anyone may read a topic (as
# jcode's own safe_body).
def _ntfy(ctx, saved: dict, text: str) -> None:
    server = (saved.get("JCODE_NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    _post(ctx, f"{server}/{_part(saved['JCODE_NTFY_TOPIC'])}", b"jcode has a message for you in Haskap.",
          {"Title": "jcode", "Tags": "robot"})


# The same as an email, from the person's own mail server to themselves.
# Returns: The word an answer to it holds, when answers are read.
def _email(ctx, saved: dict, text: str) -> list:
    import smtplib
    import ssl

    from adapters.jcode_adapter import replies

    mail = EmailMessage()
    mail["Subject"] = "jcode: " + " ".join(text.split())[:80]
    mail["From"], mail["To"] = saved["JCODE_EMAIL_FROM"], saved["JCODE_EMAIL_TO"]
    mail.set_content(text)
    words = [replies.word()] if EMAIL in (replies.whose(saved) if replies.offered() else ()) else []
    for word in words:
        mail["Message-ID"] = f"<ambient-{word}{replies.MARK}>"
    host, _, port = saved["JCODE_EMAIL_SMTP"].partition(":")
    safe = ssl.create_default_context()
    if port == "465":
        conn = smtplib.SMTP_SSL(host, 465, timeout=30, context=safe)
    else:
        conn = smtplib.SMTP(host, int(port or 587), timeout=30)
        conn.starttls(context=safe)
    with conn:
        if saved.get("JCODE_SMTP_PASSWORD"):
            conn.login(saved["JCODE_EMAIL_FROM"], saved["JCODE_SMTP_PASSWORD"])
        conn.send_message(mail)
    _reached(ctx, host)
    return words


WAYS = {TELEGRAM: _telegram, DISCORD: _discord, NTFY: _ntfy, EMAIL: _email}


# Asks the person for what its agent asks permission for: {"request": as jcode wrote it}.
# Returns: {"sent": whether they answered yes, "text": their answer, for the agent}.
def permission(req: dict, ctx) -> dict:
    from harness.ui.words import tr

    try:
        doc = asking.request(req, ctx)
        if doc is None:
            return {"sent": True, "text": ""}
        r = doc.get("request")
        if not isinstance(r, dict):
            return {"sent": False, "text": "it is not a request"}
        got, why = asking.show(
            ctx, tr("jcode, looking after your project in the background, asks for your permission. A "
                    "yes tells it to go on: what it changes in the project still waits for you, "
                    "and what it sends or does outside is asked of you by itself."),
            _wording(r), [tr("Yes, go on"), tr("No")])
        asking.keep(ctx, RECORD, {"permission": r, "decision": {0: "yes", 1: "no"}.get(
            got, "unanswered"), "why": why})
    except (OSError, ValueError, KeyError) as exc:
        return {"sent": False, "text": f"The user could not be asked: {exc}"}
    return {0: {"sent": True, "text": "The user approved it: go on with it now."},
            1: {"sent": False, "text": "The user denied it: do not do it."}}.get(
        got, {"sent": False, "text": "The user did not answer: do not do it. " + why})


# Returns: Request ``r`` as jcode's own review shows it (tool/ambient.rs, build_permission_review_context).
def _wording(r: dict) -> str:
    context = r.get("context") if isinstance(r.get("context"), dict) else {}
    review = context.get("review") if isinstance(context.get("review"), dict) else {}
    lines = [f"{r.get('action')}: {r.get('description')}", "", str(r.get("rationale") or "")]
    for k, v in review.items():
        if k in ("requested_action",) or v in (r.get("description"), r.get("rationale")):
            continue
        said = "\n".join(f"- {x}" for x in v) if isinstance(v, list) else str(v)
        lines += ["", f"{k.replace('_', ' ').capitalize()}:", said]
    return "\n".join(lines).strip()
