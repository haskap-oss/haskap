# adapters/hermes_agent_adapter/kept.py
# Purpose: What Hermes Agent keeps from run to run in the home Haskap holds for it, as a person
#   reads it, for Settings > Memory and its page's Setup (harness.entries.setup.kept): each
#   thing by kind (Skills, Memory, Sessions, Scheduled jobs, Other) with a readable name (a
#   skill's own title, "Apple Notes", never "apple-notes/SKILL.md"), what it is, its size and
#   when it changed; its text as Markdown for the page's viewer (a skill or memory file as it is,
#   a session as its conversation, a job as its settings, its packages as a list); and Forget,
#   one thing at a time, the way Hermes itself would remove it: a skill's folder (its skills sync
#   never adds back a skill the person deleted), a memory file, a session from its session store
#   (under the store's merge lock, and named as forgotten so no run's merge brings it back:
#   sessions.py), a job from its jobs file under its own lock (cron/.jobs.lock, as its cron
#   takes it), its packages or Python extras, one project's packages, or what an earlier version left
#   (added.py; only while none of its runs is running: setup asks).
# Used by: adapters/hermes_agent_adapter/runner.py (home_items, home_item_text, home_forget),
#   tests/entries/test_entry_kept.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from adapters._shared.injail import plain_file
from adapters.hermes_agent_adapter import added, job_changes
from harness.runtime import anchored, file_lock, run_database

KINDS = {"skills": "Skills", "memory": "Memory", "sessions": "Sessions",
         "jobs": "Scheduled jobs", "other": "Other"}
# Its memory files, by name, as the person reads them (its memory tool's own two files).
MEMORY_NAMES = {"MEMORY.md": "Its notes", "USER.md": "What it knows about you"}
# What its memory tool puts between two entries of one file.
ENTRY_SEP = "\n§\n"
MAX_SESSIONS = 500
# A project's name in what it keeps (harness.entries.project_names).
PROJECT = re.compile(r"[A-Za-z0-9_-]{1,60}")
MAX_TEXT = 512 * 1024
# How long Forget waits for its cron's lock on its jobs file.
JOBS_LOCK_WAIT = 10.0


def _size(path: Path) -> int:
    try:
        if path.is_symlink():
            return 0
        if path.is_file():
            return path.stat().st_size
        total = 0
        for root, _dirs, files in os.walk(path, followlinks=False):
            for f in files:
                with contextlib.suppress(OSError):
                    p = Path(root) / f
                    if not p.is_symlink():
                        total += p.stat().st_size
        return total
    except OSError:
        return 0


def _changed(path: Path) -> float:
    try:
        if path.is_file():
            return path.stat().st_mtime
        newest = path.stat().st_mtime
        for root, _dirs, files in os.walk(path, followlinks=False):
            for f in files:
                with contextlib.suppress(OSError):
                    newest = max(newest, (Path(root) / f).stat().st_mtime)
        return newest
    except OSError:
        return 0.0


# Words a folder name spells that are written another way ("ai" is "AI").
SPELLED = {"ai": "AI", "api": "API", "cli": "CLI", "devops": "DevOps", "pdf": "PDF",
           "sdlc": "SDLC", "imessage": "iMessage", "github": "GitHub"}


def _words(slug: str) -> str:
    return " ".join(SPELLED.get(w.lower(), w[:1].upper() + w[1:])
                    for w in re.split(r"[-_\s]+", slug) if w)


# Returns: (its front matter as a dict, the text after it) of Markdown ``text``.
def front_matter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    try:
        import yaml

        doc = yaml.safe_load(text[3:end])
    except Exception:
        doc = None
    rest = text[end + 4:]
    return (doc if isinstance(doc, dict) else {}), rest.split("\n", 1)[1] if "\n" in rest else ""


# Returns: The name a person reads for the skill whose SKILL.md is ``text`` in folder ``slug``:
#   its front matter's title, else its first heading (without what follows a dash, a colon or a
#   bracket, and without a trailing "Skill"), else its front matter's name or its folder in
#   words ("apple-notes" -> "Apple Notes").
def skill_name(text: str, slug: str) -> str:
    fm, body = front_matter(text)
    title = str(fm.get("title") or "").strip()
    if not title:
        m = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        if m:
            title = re.split(r"\s+[—–-]\s+|:\s|\s+\(", m.group(1).strip(), maxsplit=1)[0]
            title = re.sub(r"\s+Skill$", "", title).strip(" #*`")
    if not title:
        name = str(fm.get("name") or "").strip() or slug
        title = _words(name)
    return title[:80]


def _read(home: Path, path: Path, limit: int = MAX_TEXT) -> str:
    try:
        return plain_file.read_bytes(path, home, 4 * limit).decode("utf-8", "replace")[:limit]
    except OSError:
        return ""


# Returns: Its skills: one per SKILL.md under skills/ (its hidden folders left out).
def skills(home: Path) -> list[dict]:
    root = home / "skills"
    out = []
    if not root.is_dir():
        return out
    for md in sorted(root.rglob("SKILL.md")):
        rel = md.relative_to(home)
        if md.is_symlink() or any(p.startswith(".") for p in rel.parts):
            continue
        folder = md.parent
        text = _read(home, md, 64 * 1024)
        fm, _body = front_matter(text)
        group = folder.parent.relative_to(root).as_posix() if folder.parent != root else ""
        desc = " ".join(str(fm.get("description") or "").split())
        detail = " · ".join(x for x in (_words(group.split("/")[-1]) if group else "",
                                         desc[:140] + ("…" if len(desc) > 140 else "")) if x)
        out.append({"kind": "skills", "id": "skill:" + folder.relative_to(home).as_posix(),
                    "name": skill_name(text, folder.name), "detail": detail,
                    "size": _size(folder), "changed": _changed(folder)})
    out.sort(key=lambda r: r["name"].lower())
    return out


# Returns: Its memory files (memories/*.md), each with how many entries it holds.
def memories(home: Path) -> list[dict]:
    root = home / "memories"
    out = []
    if not root.is_dir():
        return out
    for md in sorted(root.rglob("*.md")):
        if md.is_symlink() or not md.is_file():
            continue
        text = _read(home, md)
        n = len([x for x in text.split(ENTRY_SEP) if x.strip()]) if text.strip() else 0
        out.append({"kind": "memory", "id": "memory:" + md.relative_to(home).as_posix(),
                    "name": MEMORY_NAMES.get(md.name, _words(md.stem)),
                    "detail": f"{n} {'entry' if n == 1 else 'entries'}",
                    "count": n, "size": _size(md), "changed": _changed(md)})
    return out


def _db(home: Path) -> Path:
    return home / "state.db"


# (A run of an earlier version could write in this file: it is read by a small process that has an end.)
def _rows(db: Path, of: str, query: str, values: tuple, most: int) -> list[tuple]:
    return run_database.rows(db, of, query, values, most, longest=run_database.LONGEST_COPIED)


# Returns: Number ``value`` of a row; 0 for what is none.
def _number(value) -> float:
    return float(value) if isinstance(value, int | float) and abs(value) < 1e11 else 0.0


# Returns: Its sessions (its session store, newest first), each with where it came from and its
#   message count.
def sessions(home: Path) -> list[dict]:
    try:
        rows = _rows(_db(home), "sessions", "SELECT id, substr(title, 1, 500), substr(source, 1, 100), started_at, ended_at, "
                     "message_count FROM sessions ORDER BY started_at DESC", (), MAX_SESSIONS)
    except (OSError, sqlite3.Error):
        return []
    out = []
    for sid, t, source, started, ended, n in rows:
        where = _words(str(source or "")) or "Haskap"
        n = int(_number(n))
        out.append({"kind": "sessions", "id": f"session:{sid}",
                    "name": str(t or "").strip() or f"Session from {where}",
                    "detail": f"{where} · {n} {'message' if n == 1 else 'messages'}",
                    "size": 0, "changed": _number(ended) or _number(started)})
    return out


def _jobs_doc(home: Path) -> tuple[dict | list | None, list]:
    try:
        data = json.loads(anchored.read_bytes(home, "cron/jobs.json") or b"")
    except (OSError, ValueError):
        return None, []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return data, [j for j in (jobs if isinstance(jobs, list) else []) if isinstance(j, dict)]


# A next time of 0 is the Unix epoch, which is set. Only a missing or blank time is not.
def _given(value) -> bool:
    return value is not None and value != ""


def _schedule(j: dict) -> str:
    s = j.get("schedule")
    return str((s or {}).get("display") or (s or {}).get("expr") or "") if isinstance(s, dict) \
        else str(s or "")


# Returns: Its scheduled jobs (cron/jobs.json).
def jobs(home: Path) -> list[dict]:
    _data, rows = _jobs_doc(home)
    out = []
    for j in rows:
        jid = str(j.get("id") or "")
        if not jid:
            continue
        sched = _schedule(j)
        on = j.get("enabled", True) is not False
        out.append({"kind": "jobs", "id": f"job:{jid}",
                    "name": str(j.get("name") or j.get("prompt") or jid)[:80],
                    "detail": " · ".join(x for x in (sched, "on" if on else "off",
                                                      ("next " + str(j["next_run_at"]))
                                                      if _given(j.get("next_run_at")) and on
                                                      else "") if x),
                    "size": 0, "changed": 0.0})
    return out


# Returns: The folders of what its agent installed with pip, one for each project (added.project_home).
def _projects(home: Path) -> list[Path]:
    top = added.programs(home) / added.PROJECTS
    return sorted(p for p in top.iterdir() if PROJECT.fullmatch(p.name)) if top.is_dir() else []


# Returns: The project of the name ``name`` (harness.entries.project_names), as a person knows it.
def _project(name: str) -> str:
    from harness.entries import project_names

    return project_names.shown(name)


# Returns: The rest it keeps: its packages and its Python extras (Forget only while idle).
def others(home: Path) -> list[dict]:
    out = []
    for ref, name, what in (("packages", "Packages it installed",
                                ("What it installed on first use, each checked against its "
                                "sha256")),
                               ("python-extras", "Python extras",
                                "Python packages added from its own lock"),
                               *((f"{added.PROJECTS}/{p.name}", f"Python packages of {_project(p.name)}",
                                  ("What its agent installed with pip in this project's runs, for the "
                                   "commands and code it runs there")) for p in _projects(home)),
                               (added.ASIDE, "Programs of an earlier version",
                                ("Put aside when each run's programs became its own: not used any more, "
                                 "what was installed there is installed again"))):
        p = added.programs(home) / ref
        size = _size(p)
        if size:
            out.append({"kind": "other", "id": f"other:{ref}", "name": name, "detail": what,
                        "size": size, "changed": _changed(p), "needs_idle": True})
    return out


# Returns: Everything it keeps, by kind (see the header).
def items(home: Path) -> list[dict]:
    return [*skills(home), *memories(home), *sessions(home), *jobs(home), *others(home)]


def _inside(home: Path, rel: str) -> Path:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError("no such thing")
    f = home / p
    if f.is_symlink() or home.resolve() not in f.resolve().parents:
        raise ValueError("no such thing")
    return f


def _session_text(home: Path, sid: str) -> str:
    db, most = _db(home), 40
    try:
        found = _rows(db, "sessions", "SELECT substr(title, 1, 500), substr(source, 1, 100), started_at FROM sessions "
                      "WHERE id = ?", (sid,), 1)
        msgs, last = [], None if found else 0
        # (As many as are shown, a part at a time; what its tools answered is not shown.)
        while last != 0 and len(msgs) < 2000 and sum(len(str(m[1])) for m in msgs) < MAX_TEXT:
            part = _rows(db, "messages", "SELECT id, role, CASE WHEN role <> 'tool' THEN substr(content, 1, ?) END, "
                         "substr(tool_name, 1, 200) FROM messages WHERE session_id = ? AND id > ? ORDER BY id",
                         (MAX_TEXT, sid, last or -1), most)
            msgs += [tuple(m[1:]) for m in part]
            last = part[-1][0] if len(part) == most else 0
    except (OSError, sqlite3.Error) as exc:
        raise ValueError(f"its session history could not be read: {exc}") from None
    if not found:
        raise ValueError("no such session")
    s = found[0]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(_number(s[2])))
    lines = [f"# {s[0] or 'Session'}", "", (f"From {_words(str(s[1] or '')) or 'Haskap'}, "
             f"started {when}."), ""]
    who = {"user": "You", "assistant": "Hermes", "system": "Instructions"}
    for role, content, tool in msgs:
        if role == "tool":
            lines += [f"*Its tool {tool or ''} answered.*".replace("  ", " "), ""]
            continue
        text = str(content or "").strip()
        if not text:
            continue
        lines += [f"**{who.get(role, _words(str(role)))}:** {text}", ""]
    return "\n".join(lines)[:MAX_TEXT]


def _job_text(home: Path, jid: str) -> str:
    _data, rows = _jobs_doc(home)
    j = next((x for x in rows if str(x.get("id") or "") == jid), None)
    if j is None:
        raise ValueError("no such job")
    lines = [f"# {j.get('name') or jid}", "",
             f"- **When:** {_schedule(j) or 'not said'}",
             f"- **On:** {'yes' if j.get('enabled', True) is not False else 'no'}"]
    if _given(j.get("next_run_at")):
        lines.append(f"- **Next:** {j['next_run_at']}")
    if _given(j.get("last_run_at")):
        lines.append(f"- **Last:** {j['last_run_at']}")
    if j.get("skills"):
        lines.append(f"- **Skills:** {', '.join(str(x) for x in j['skills'])}")
    if j.get("prompt"):
        lines += ["", "## What it does", "", str(j["prompt"])]
    return "\n".join(lines)


def _other_text(home: Path, folder: str) -> str:
    if folder == "packages":
        from adapters.hermes_agent_adapter import runner

        rows = runner.packages(home)
        head = "# Packages it installed"
        body = [f"- {r['name']} {r['version']}" + (f" · sha256 `{r['sha256'][:16]}…`"
                                                   if r["sha256"] else "") for r in rows]
    elif folder == "python-extras" or _is_projects(folder):
        own = added.programs(home)
        at = own / folder if folder == "python-extras" else own / folder / "python-extras"
        try:
            rows = json.loads(plain_file.read_text(at / "installed.json", within=own))
        except (OSError, ValueError):
            rows = []
        rows = rows if isinstance(rows, list) else []
        head = "# Python extras"
        body = [f"- {r.get('name')} {r.get('version')}" + (f" · for {r['for']}" if r.get("for")
                                                           else "")
                for r in rows if isinstance(r, dict)]
    elif folder == added.ASIDE:
        head = "# Programs of an earlier version"
        at = added.programs(home) / folder
        body = [f"- {p.name}" for p in sorted(at.iterdir())] if at.is_dir() else []
    else:
        raise ValueError("no such thing")
    return "\n".join([head, "", *(body or ["Nothing listed."])])


# Returns: Whether ``ref`` names the packages of one project (added.PROJECTS/<its name>).
def _is_projects(ref: str) -> bool:
    top, _, name = ref.partition("/")
    return top == added.PROJECTS and bool(PROJECT.fullmatch(name))


# Returns: Item ``item``'s text as Markdown, for the page's viewer.
# Errors: ValueError for an item it does not keep.
def text(home: Path, item: str) -> str:
    kind, _, ref = str(item or "").partition(":")
    if kind == "skill":
        return _read(home, _inside(home, ref + "/SKILL.md"))
    if kind == "memory":
        f = _inside(home, ref)
        if f.suffix.lower() != ".md" or f.relative_to(home).parts[0] != "memories":
            raise ValueError("no such memory file")
        return _read(home, f).replace(ENTRY_SEP, "\n\n---\n\n")
    if kind == "session":
        return _session_text(home, ref)
    if kind == "job":
        return _job_text(home, ref)
    if kind == "other":
        return _other_text(home, ref)
    raise ValueError("no such thing")


@contextlib.contextmanager
def _jobs_lock(home: Path):
    # (Its runs write in that folder: no link one left there is followed.)
    lock = anchored.folder(home, "cron") / ".jobs.lock"
    if lock.is_symlink():
        lock.unlink(missing_ok=True)
    with os.fdopen(os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                           | getattr(os, "O_NOFOLLOW", 0), 0o600), "a") as fh:
        deadline = time.monotonic() + JOBS_LOCK_WAIT
        while True:
            try:
                file_lock.flock(fh.fileno(), file_lock.LOCK_EX | file_lock.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise ValueError("its scheduled jobs are being changed now; try again in a "
                                     "moment") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Deletes what is at ``rel`` in ``home``, a folder with all it holds. Its runs write there, and some of its names are
#   ones they chose (a job's id): nothing is deleted through a link, nor by a name that is a way out of ``home``.
# Errors: ValueError when it cannot be deleted.
def _delete(home: Path, rel: str) -> None:
    try:
        anchored.remove(home, rel)
    except OSError as exc:
        raise ValueError("it could not be deleted: it is not a file or folder that Hermes Agent keeps") from exc


# What is done within to its jobs is the person's doing: their page says it of no run (job_changes.py).
@contextlib.contextmanager
def _by_the_person(home: Path):
    with contextlib.suppress(OSError):
        job_changes.look(home)
    yield
    with contextlib.suppress(OSError):
        job_changes.look(home, person=True)


def _forget_job(home: Path, jid: str) -> None:
    with _by_the_person(home), _jobs_lock(home):
        data, rows = _jobs_doc(home)
        if not any(str(j.get("id") or "") == jid for j in rows):
            raise ValueError("no such job")
        kept = [j for j in rows if str(j.get("id") or "") != jid]
        doc = {**data, "jobs": kept} if isinstance(data, dict) else kept
        anchored.put_bytes(home, "cron/jobs.json", json.dumps(doc, indent=2).encode())
    # (An id that is no plain name has no output of its own.)
    if jid == Path(jid).name != "..":
        _delete(home, f"cron/output/{jid}")


# Turns its job ``jid`` off or on in its jobs file, under its cron's own lock, as its cron's
# pause and resume do: off, not enabled and "paused" (its next time kept); on, enabled and
# "scheduled" again (a time already past fires once, as its own resume's late run does).
# Returns: The job's name.  Errors: ValueError for a job it does not have.
def turn_job(home: Path, jid: str, on: bool) -> str:
    with _by_the_person(home), _jobs_lock(home):
        data, rows = _jobs_doc(home)
        job = next((j for j in rows if str(j.get("id") or "") == jid), None)
        if job is None:
            raise ValueError("no such scheduled job")
        job["enabled"] = bool(on)
        job["state"] = "scheduled" if on else "paused"
        job["paused_at"] = None if on else time.strftime("%Y-%m-%dT%H:%M:%S%z")
        job["paused_reason"] = None if on else "Turned off in Haskap."
        anchored.put_bytes(home, "cron/jobs.json", json.dumps(data, indent=2).encode())
    return str(job.get("name") or jid)


# Forgets item ``item`` (see the header). Errors: ValueError, saying why, for one it does not
# keep.
def forget(home: Path, item: str) -> None:
    kind, _, ref = str(item or "").partition(":")
    if kind == "skill":
        f = _inside(home, ref)
        if f.relative_to(home).parts[0] != "skills" or not (f / "SKILL.md").is_file():
            raise ValueError("no such skill")
        _delete(home, ref)
    elif kind == "memory":
        f = _inside(home, ref)
        if f.suffix.lower() != ".md" or f.relative_to(home).parts[0] != "memories" \
                or not f.is_file():
            raise ValueError("no such memory file")
        _delete(home, ref)
    elif kind == "session":
        from adapters.hermes_agent_adapter import sessions as store

        if not store.forget(_db(home), ref):
            raise ValueError("no such session")
        for name in (f"{ref}.jsonl", f"{ref}.json"):
            if name == Path(name).name:
                _delete(home, f"sessions/{name}")
    elif kind == "job":
        _forget_job(home, ref)
    elif kind == "other" and (ref in ("packages", "python-extras", added.ASIDE) or _is_projects(ref)):
        _delete(added.programs(home), ref)
    else:
        raise ValueError("no such thing")
