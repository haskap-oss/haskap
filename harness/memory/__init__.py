# harness/memory/__init__.py
# Purpose: Project memory: what Haskap keeps about a project between runs, and who is given it.
#   Kept: facts Haskap itself verified from a run's records (harness.memory.harvest), the
#   person's decisions on a run, and what the person asked Haskap (or Settings) to
#   remember; never an agent's claim about itself or its work (harness.memory.store refuses any
#   other source). Every fact names its source, the code version it was true for and the files
#   it refers to, and is marked out of date once one of those files changes (``refresh``).
#   Given to: Haskap, the only reader, which puts the facts each step needs into that
#   step's task (``for_planner``, ``step_text``); agents you invite into its conversation (by @
#   or on a call), only the kinds Settings, Memory both keeps and shares (``for_guests``: the
#   facts Haskap verified by default); and an entry started from its catalog page, as a short
#   notes file it reads (``notes_for``: harness.entries.step gives it to a host agent as its
#   own notes file, outside the working copy, or to any other entry in its task).
#   Nothing is kept or given while Settings, Memory's "Remember between runs" is off, or for a
#   project left out (harness.memory.settings.is_on). A message asks to remember in English or
#   in any language Haskap's page is translated into (``asks_to_remember``).
# Used by: harness.haskap_agents (planner, groupchat, designer), harness.ui.plan_runs,
#   harness.ui.host_runs, harness.ui.memory_routes, tests/memory.
#
# The store is SQLite in Haskap's data folder (memory/memory.sqlite3) behind the MemoryStore
# interface, so an open-source memory engine can replace it (Graphiti, Mem0, Cognee and
# Hindsight were evaluated). When a project has more facts than a reader is given, the ones its
# request is about are found by meaning, with the search model Haskap runs on this computer, and
# by shared words (harness.memory.meaning; by words alone without that model). No LLM writes or
# reads them, and nothing here sends anything anywhere.

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

from harness.haskap_agents.quoted import own_words
from harness.memory import settings
from harness.memory.store import FACT_KINDS, KINDS, Fact, SqliteStore
from harness.runtime import text_words

# How much one reader is given at most.
PLANNER_FACTS, PLANNER_CHARS = 30, 8000
NOTES_FACTS, NOTES_CHARS = 20, 4000
GUEST_FACTS, GUEST_CHARS = 12, 3000
# Words in a person's message that ask Haskap to remember something.
REMEMBER_WORDS = ("remember", "keep in mind", "don't forget", "do not forget", "note that",
                  "from now on", "for next time", "for future", "always ", "never ")
# The same in the other languages of Settings, Language that Haskap's page is translated into
#   (German, French, Spanish, Portuguese, Japanese, Korean, Chinese, Hindi), each a whole word
#   or phrase (harness.runtime.text_words.phrases: "nie" is not found in "Linie").
REMEMBER_OTHER = (
    "merk dir", "merke dir", "merken Sie sich", "denk daran", "denke daran", "denken Sie daran",
    "vergiss nicht", "vergessen Sie nicht", "nicht vergessen", "ab jetzt", "von nun an",
    "künftig", "in Zukunft", "immer", "nie", "niemals",
    "souviens-toi", "souvenez-vous", "rappelle-toi", "rappelez-vous", "retiens", "retenez",
    "n'oublie pas", "n'oubliez pas", "note que", "notez que", "désormais",
    "à partir de maintenant", "à l'avenir", "toujours", "jamais",
    "recuerda", "recuerde", "recordad", "acuérdate", "no olvides", "no olvide", "ten en cuenta",
    "tenga en cuenta", "a partir de ahora", "de ahora en adelante", "en el futuro", "siempre",
    "nunca",
    "lembre", "lembra", "lembre-se", "lembra-te", "não esqueça", "não se esqueça",
    "tenha em mente", "a partir de agora", "de agora em diante", "no futuro", "sempre",
    "覚えて", "覚えておいて", "忘れないで", "記憶して", "今後は", "これからは", "次回から", "常に", "いつも",
    "기억해", "기억하세요", "기억해 줘", "잊지 마", "명심해", "앞으로", "항상",
    "记住", "记得", "别忘了", "不要忘记", "以后", "今后", "从现在起", "总是", "始终", "永远不要",
    "याद रखना", "याद रखें", "याद रखो", "मत भूलना", "भूलना मत", "ध्यान रखें", "ध्यान रखना", "अब से",
    "हमेशा", "कभी नहीं", "कभी भी")
_REMEMBER_OTHER = text_words.phrases(REMEMBER_OTHER)
MAX_FILE_BYTES = 64 * 1024 * 1024
# Memory kept for every project ("Notes for every project" in Settings): only what the person
# asks Haskap to remember, given with the facts of every project that is not left out while
# memory is on.
EVERYWHERE = "*"

_STORES: dict[str, SqliteStore] = {}
_MU = threading.Lock()


# Returns: The store (the one at ``path`` when given, else Haskap's data folder's).
def store(path: Path | None = None) -> SqliteStore:
    if path is None:
        from harness import paths

        path = paths.data_dir() / "memory" / "memory.sqlite3"
    key = str(Path(path))
    with _MU:
        if key not in _STORES:
            _STORES[key] = SqliteStore(Path(path))
        return _STORES[key]


# Returns: How a project is named in memory: its folder, resolved ("" for none).
def project_key(path) -> str:
    if not path:
        return ""
    if path == EVERYWHERE:
        return EVERYWHERE
    try:
        return str(Path(str(path)).expanduser().resolve())
    except (OSError, RuntimeError):
        return ""


# Returns: The commit the project's Git repository has checked out, read from its .git files
#   (no git is run in the person's repository), or "" when it is not a Git repository.
def head(project: str) -> str:
    git = Path(project) / ".git"
    try:
        if git.is_file():
            line = git.read_text(encoding="utf-8").strip()
            if not line.startswith("gitdir:"):
                return ""
            git = (Path(project) / line[len("gitdir:"):].strip()).resolve()
        ref = (git / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not ref.startswith("ref:"):
        return ref if len(ref) == 40 else ""
    name = ref[4:].strip()
    common = git
    with_common = git / "commondir"
    if with_common.is_file():
        try:
            common = (git / with_common.read_text(encoding="utf-8").strip()).resolve()
        except OSError:
            pass
    for d in (git, common):
        try:
            sha = (d / name).read_text(encoding="utf-8").strip()
            if len(sha) == 40:
                return sha
        except OSError:
            pass
        try:
            for line in (d / "packed-refs").read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == name:
                    return parts[0]
        except OSError:
            pass
    return ""


# Returns: The sha256 of file ``rel`` of ``project`` now ("" when it is not there, or is not a
#   regular file inside the project: a link out of it is never read).
def file_sha(project: str, rel: str) -> str:
    root = Path(project).resolve()
    p = root / rel
    try:
        if p.is_symlink() or not p.is_file():
            return ""
        if not p.resolve().is_relative_to(root) or p.stat().st_size > MAX_FILE_BYTES:
            return ""
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


# Reads the records of every finished host run on ``project`` not read yet into its facts
#   (harness.memory.harvest), for the kinds Settings keeps; nothing when memory is off for it.
#   A run started with "don't use memory" is passed over. ``runs_root`` is where host runs
#   are kept (harness.host.cli.runs_root by default).
# Returns: How many facts were kept.
def sync(project: str, runs_root: Path | None = None, *, db: SqliteStore | None = None) -> int:
    from harness.memory import harvest

    project = project_key(project)
    now = settings.current()
    if not settings.is_on(project, now):
        return 0
    if runs_root is None:
        try:
            from harness.host import cli as host_cli

            runs_root = host_cli.runs_root()
        except Exception:  # noqa: BLE001 - no runs folder: nothing to read
            return 0
    db = db or store()
    kept = 0
    try:
        folders = sorted(p for p in Path(runs_root).iterdir()
                         if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return 0
    for run_dir in folders:
        mark = harvest.mark_of(run_dir)
        if not mark or db.seen(run_dir.name, mark):
            continue
        if harvest.project_of(run_dir) != project:
            continue
        if harvest.started_of(run_dir).get("memory") is not False:
            kept += len(harvest.harvest(db, run_dir, project, settings.kinds_on(now)))
        db.mark_seen(run_dir.name, mark, project)
    return kept


# Marks out of date each fact of ``project`` one of whose files changed since it was recorded.
# Returns: The project's facts, newest first, refreshed.
def refresh(project: str, *, db: SqliteStore | None = None) -> list[Fact]:
    db = db or store()
    project = project_key(project)
    out = []
    for f in db.facts(project):
        if f.stale is None and f.files and project != EVERYWHERE and Path(project).is_dir():
            changed = [x["path"] for x in f.files if file_sha(project, x["path"]) != x["sha256"]]
            if changed:
                f = db.update(f.id, stale={"at": time.time(), "files": changed}) or f
        out.append(f)
    return out


# Returns: The facts of ``project`` that may be given now: memory on and the project not left
#   out, of the kinds kept, not out of date (``kinds`` narrows them further: an empty one gives
#   nothing), newest first, then the notes for every project.
def current(project: str, kinds: tuple[str, ...] | None = None, *,
            db: SqliteStore | None = None) -> list[Fact]:
    project = project_key(project)
    now = settings.current()
    if not settings.is_on(project, now):
        return []
    on = set(settings.kinds_on(now)) & set(KINDS if kinds is None else kinds)
    if not on:
        return []
    out = [f for f in refresh(project, db=db) if f.stale is None and f.kind in on]
    # What the person asked to be remembered for every project (given to each one not left out).
    if project != EVERYWHERE:
        out += [f for f in (db or store()).facts(EVERYWHERE) if f.stale is None and f.kind in on]
    return out


# Returns: ``facts`` (kept in ``db``) as far as they fit one reader, at most ``limit`` and
#   ``chars`` long: all of them when they fit, else the ones ``query`` is about, best first
#   (harness.memory.meaning, by words alone without the search model). With ``wait`` False the
#   model is not loaded for it (an agent about to speak on a call).
def ranked(facts: list[Fact], query: str, limit: int, chars: int, *,
           db: SqliteStore | None = None, wait: bool = True) -> list[Fact]:
    from harness.haskap_agents.tool_search import BM25, tokens
    from harness.memory import meaning

    scores = BM25([tokens(f.text) for f in facts]).scores(tokens(query))
    order = sorted(range(len(facts)), key=lambda k: -scores[k])
    if len(facts) > limit or sum(len(f.text) + 80 for f in facts) > chars:
        by_meaning = (db or store()).nearest(facts, query, wait=wait)
        if by_meaning is not None:
            place = {f.id: k for k, f in enumerate(facts)}
            order = meaning.together([place[i] for i in by_meaning],
                                     [k for k in order if scores[k] > 0])
            order += sorted(set(range(len(facts))) - set(order))
    out, used = [], 0
    for k in order[:limit]:
        used += len(facts[k].text) + 80
        if used > chars and out:
            break
        out.append(facts[k])
    return out


# Returns: Where fact ``f`` came from, in a few words (for an agent, or the person: ``you``;
#   with the commit it was verified at unless ``version`` is False).
def source_words(f: Fact, you: bool = False, version: bool = True) -> str:
    s = f.source or {}
    who = "you" if you else "the person"
    at = f" at commit {f.code_version[:10]}" if f.code_version and version else ""
    if f.kind == "decision":
        return f"{who[0].upper() + who[1:]}, deciding on run {s.get('run_id')}"
    if s.get("type") == "run":
        return f"verified by Haskap in run {s.get('run_id')}{at}"
    if s.get("type") == "conversation":
        return (f"{who[0].upper() + who[1:]} asked to remember this (Haskap "
                f"conversation, message {s.get('message')})")
    if s.get("type") == "person":
        return f"{who[0].upper() + who[1:]} added this in Settings"
    return "unknown"


# Returns: (what Haskap is told about ``project``'s memory for ``request``, the refs
#   of the facts given). ("", []) when memory is off for it or it has none.
def for_planner(project: str, request: str, *, db: SqliteStore | None = None
                ) -> tuple[str, list[str]]:
    facts = ranked(current(project, db=db), request, PLANNER_FACTS, PLANNER_CHARS, db=db)
    if not facts:
        return "", []
    lines = [f"[{f.ref}] ({source_words(f)}) {f.text}" for f in facts]
    return ("What Haskap remembers about this project: facts Haskap verified from its own run "
            "records, the person's decisions on runs, and what the person asked it to remember. "
            "Out-of-date facts are left out. Put the ids of the facts a step needs in that "
            "step's \"memory\"; Haskap then adds their text to the step's task. These are not "
            "your findings: never restate them as your own.\n" + "\n".join(lines)), \
        [f.ref for f in facts]


# Returns: The facts of ``project`` named by ``refs`` ("m12"), as they are now and only those
#   still current, in the order named.
def by_refs(project: str, refs, *, db: SqliteStore | None = None) -> list[Fact]:
    have = {f.ref: f for f in current(project, db=db)}
    return [have[r] for r in dict.fromkeys(str(x) for x in refs or ()) if r in have]


# Returns: The text added to a plan step's task for ``facts`` ("" for none).
def step_text(facts: list[Fact]) -> str:
    if not facts:
        return ""
    return ("What Haskap knows about this project (from its own run records and what the "
            "person said; each with where it came from):\n"
            + "\n".join(f"- {f.text} ({source_words(f)})" for f in facts))


# Returns: What an agent the person invited into a conversation (by @ or on a call) is told of
#   ``project``'s memory: only the kinds Settings, Memory both keeps and gives agents you invite
#   (settings.shares_on: the facts Haskap verified by default), ranked for ``query``; "" for
#   none (memory off, the project left out, nothing shared).
def for_guests(project: str, query: str, *, db: SqliteStore | None = None) -> str:
    kinds = settings.shares_on()
    if not kinds:
        return ""
    facts = ranked(current(project, kinds, db=db), query, GUEST_FACTS, GUEST_CHARS, db=db,
                   wait=False)
    if not facts:
        return ""
    groups = {KINDS[k][1] for k in kinds}
    what = [w for g, w in (("fact", "facts Haskap verified from its own run records"),
                           ("decision", "the person's decisions"),
                           ("note", "what the person asked Haskap to remember")) if g in groups]
    head_ = ("What Haskap remembers about this project: "
             + (", ".join(what[:-1]) + " and " + what[-1] if len(what) > 1 else what[0]) + ":")
    return head_ + "\n" + "\n".join(f"- {f.text} ({source_words(f)})" for f in facts)


# Returns: The notes an entry started from its catalog page is given for ``project`` and its
#   ``task`` (Markdown), or "" when memory is off for it or there is nothing to give.
def notes_for(project: str, task: str, *, db: SqliteStore | None = None) -> str:
    facts = ranked(current(project, db=db), task, NOTES_FACTS, NOTES_CHARS, db=db)
    if not facts:
        return ""
    return ("# Project notes from Haskap\n\n"
            "Haskap keeps these notes about this project: facts it verified in earlier runs, "
            "the person's decisions on runs, and what the person asked it to remember. They are "
            "background, not part of the task; out-of-date notes are left out. This file is "
            "not part of the project: do not copy it into the project.\n\n"
            + "\n".join(f"- {f.text} ({source_words(f)})" for f in facts) + "\n")


# Returns: Whether ``text`` (a person's message) asks Haskap to remember something: in English
#   (REMEMBER_WORDS) or another language of Haskap's page (REMEMBER_OTHER).
def asks_to_remember(text: str) -> bool:
    t = " " + " ".join(str(text or "").lower().split()) + " "
    return any(w in t for w in REMEMBER_WORDS) or bool(
        _REMEMBER_OTHER.search(text_words.plain(text)))


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().replace("’", "'").split())


# Returns: [{"path", "sha256"}] for files ``paths`` of ``project`` (each relative, inside it).
# Errors: ValueError naming a path that is not a file of the project.
def _project_files(project: str, paths) -> list[dict]:
    out = []
    for raw in list(paths or [])[:20]:
        rel = str(raw or "").strip().removeprefix("./")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError(f"{raw!r} is not a path inside the project")
        sha = file_sha(project, rel)
        if not sha:
            raise ValueError(f"{rel} is not a file of the project")
        out.append({"path": rel, "sha256": sha})
    return out


# Keeps what the person asked Haskap to remember: ``text`` must be the person's own
#   words, found in one of their messages of ``messages`` (the conversation's, as {"who",
#   "text"}) that asks to remember (the latest such, or message number ``message``, 1 first);
#   ``files`` are paths of the project it refers to.
# Returns: The fact.  Errors: ValueError saying why it was not kept.
def remember(project: str, conversation: str, messages: list[dict], text: str,
             files=None, *, message: int | None = None, db: SqliteStore | None = None) -> Fact:
    project = project_key(project)
    if not project:
        raise ValueError("this conversation has no project, so there is nothing to keep it for")
    now = settings.current()
    if not settings.is_on(project, now):
        raise ValueError("memory is off for this project (Settings, Memory)")
    if "remembered" not in settings.kinds_on(now):
        raise ValueError("Settings, Memory does not keep what the person asks to remember")
    text = str(text or "").strip()
    if not text or len(text) > 1000:
        raise ValueError("give the person's own words to keep, at most 1000 characters")
    numbers = [message] if message is not None else list(range(len(messages), 0, -1))
    found = 0
    for n in numbers:
        if not isinstance(n, int) or not 1 <= n <= len(messages):
            continue
        m = messages[n - 1]
        # A run's output quoted in it (Fix it and try again) is not the person's words.
        said = own_words(m.get("text", ""))
        if m.get("who") == "person" and asks_to_remember(said) and _norm(text) in _norm(said):
            found = n
            break
    if not found:
        raise ValueError("keep only the person's own words, as they said them in a message "
                         "that asks Haskap to remember")
    message = found
    key = "remembered:" + hashlib.sha256(_norm(text).encode()).hexdigest()[:16]
    fact = Fact(project=project, kind="remembered", key=key, text=text,
                source={"type": "conversation", "conversation": conversation,
                        "message": message, "at": time.time()},
                code_version=head(project), files=_project_files(project, files))
    got = (db or store()).put(fact)
    if got is None:
        raise ValueError("it is kept already, as the person last edited it")
    return got


# Keeps a note the person typed in Settings, Memory, for ``project``.
# Returns: The fact.  Errors: ValueError.
def add_note(project: str, text: str, files=None, *, db: SqliteStore | None = None) -> Fact:
    project = project_key(project)
    if not project or (project != EVERYWHERE and not Path(project).is_dir()):
        raise ValueError("choose a project first")
    everywhere = project == EVERYWHERE
    text = str(text or "").strip()
    if not text:
        raise ValueError("type what Haskap should remember")
    key = "remembered:" + hashlib.sha256(_norm(text).encode()).hexdigest()[:16]
    got = (db or store()).put(Fact(project=project, kind="remembered", key=key, text=text[:1000],
                                   source={"type": "person", "at": time.time()},
                                   code_version="" if everywhere else head(project),
                                   files=[] if everywhere else _project_files(project, files)))
    if got is None:
        raise ValueError("that note is kept already")
    return got


# The person edits fact ``fid``'s text. Returns: the fact.  Errors: ValueError.
def edit(fid: int, text: str, *, db: SqliteStore | None = None) -> Fact:
    db = db or store()
    if db.get(fid) is None:
        raise ValueError("there is no such fact")
    got = db.update(fid, text=text, edited=time.time())
    assert got is not None
    return got


# The person says fact ``fid`` still holds: its files' sha256 and the code version are taken
#   again now, and it is no longer out of date. Returns: the fact.  Errors: ValueError.
def confirm(fid: int, *, db: SqliteStore | None = None) -> Fact:
    db = db or store()
    f = db.get(fid)
    if f is None:
        raise ValueError("there is no such fact")
    files = ([{"path": x["path"], "sha256": file_sha(f.project, x["path"])} for x in f.files]
             if f.project != EVERYWHERE else [])
    got = db.update(fid, files=files, code_version=(head(f.project) if f.project != EVERYWHERE
                                                    else "") or f.code_version,
                    stale=None, confirmed=time.time())
    assert got is not None
    return got


# The person deletes fact ``fid``. Returns: whether there was one.
def delete(fid: int, *, db: SqliteStore | None = None) -> bool:
    return (db or store()).delete(fid)


# Returns: The memory view of ``project``: every fact (refreshed), each with its source in
#   words, its code version and whether it is out of date, with whether memory is given to it
#   ("on"), whether Remember between runs is on ("memory_on") and whether it is left out.
def view(project: str, *, db: SqliteStore | None = None) -> dict:
    project = project_key(project)
    now = settings.current()
    on_kinds = set(settings.kinds_on(now))
    rows = []
    for f in refresh(project, db=db) if project else []:
        v = f.view()
        v.update(source_words=source_words(f, you=True, version=False), kept_now=f.kind in on_kinds,
                 code_version_short=f.code_version[:10])
        rows.append(v)
    return {"project": project, "name": project_name(project),
            "on": settings.is_on(project, now), "memory_on": now["on"],
            "left_out": project in now["left_out"], "facts": rows,
            "files": files(rows),
            "head": head(project) if project and project != EVERYWHERE and os.path.isdir(project)
            else ""}


# Returns: The time ``value`` names (a Unix time or an ISO 8601 text) as a Unix time, or 0.
def _when(value) -> float:
    from datetime import datetime

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


# Returns: The projects Haskap knows, by key: {"project", "name", "used" (when it was last
#   used, a Unix time, 0 when not known)}: the ones memory holds facts for (EVERYWHERE among
#   them), and the folders conversations with Haskap were started on; a folder that is gone is
#   left out of the latter. Reads no settings.
def known_projects() -> dict[str, dict]:
    import contextlib
    import json

    out: dict[str, dict] = {}

    def add(key: str, name: str = "", at=0.0, *, must_exist: bool = False) -> None:
        if not key or (must_exist and key != EVERYWHERE and not Path(key).is_dir()):
            return
        row = out.setdefault(key, {"project": key, "name": project_name(key), "used": 0.0})
        if name and key != EVERYWHERE:
            row["name"] = str(name)[:120]
        row["used"] = max(row["used"], _when(at))

    for row in store().overview():
        add(row["project"], at=row["updated"])
    with contextlib.suppress(Exception):   # the list still has the other projects
        from harness.haskap_agents import conversation

        folder = conversation.store()
        for f in folder.glob("planner-*.json") if folder.is_dir() else ():
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            p = doc.get("project") if isinstance(doc, dict) else None
            if isinstance(p, dict) and p.get("path"):
                add(project_key(p["path"]), str(p.get("name") or ""),
                    doc.get("updated") or doc.get("created"), must_exist=True)
    return out


# Returns: How Settings names ``project``: "Everywhere", or its folder's name.
def project_name(project: str) -> str:
    if project == EVERYWHERE:
        return "Everywhere"
    return Path(project).name if project else ""


# The files Settings shows a project's memory as, each built from its facts (view()'s rows,
# newest first): facts.md (what Haskap checked in runs, by kind), decisions.md (the person's
# decisions on runs) and notes.md (what the person asked to be remembered), as Markdown, each
# fact with where it came from; an out-of-date fact is marked so. Only the files that have a
# fact are given.
FILES = (("facts.md", "fact", "Checked facts",
          "Each one Haskap saw hold in a run, from the run's own records."),
         ("decisions.md", "decision", "Your decisions", "What you decided on runs."),
         ("notes.md", "note", "Notes", "What you asked Haskap to remember."))


# Returns: [{"name", "group", "count", "bytes", "text"}] for ``rows`` (view()'s facts).
def files(rows: list[dict]) -> list[dict]:
    out = []
    for name, group, title, lead in FILES:
        mine = [r for r in rows if r.get("group") == group]
        if not mine:
            continue
        lines = [f"# {title}", "", lead, ""]
        if group == "fact":
            for kind, (kind_name, kind_group, _sources) in KINDS.items():
                of = [r for r in mine if r.get("kind") == kind]
                if kind_group != "fact" or not of:
                    continue
                lines += [f"## {kind_name}", ""]
                lines += [_file_line(r) for r in of]
                lines.append("")
        else:
            lines += [_file_line(r) for r in mine]
            lines.append("")
        text = "\n".join(lines).rstrip() + "\n"
        out.append({"name": name, "group": group, "count": len(mine),
                    "bytes": len(text.encode("utf-8")), "text": text})
    return out


# Returns: One fact as a Markdown list item: its text, then where it came from.
def _file_line(r: dict) -> str:
    text = " ".join(str(r.get("text") or "").split())
    where = str(r.get("source_words") or "")
    if r.get("code_version_short"):
        where += f", code version `{r['code_version_short']}`"
    stale = " *(out of date)*" if r.get("stale") else ""
    return f"- {text}{stale}" + (f" ({where})" if where else "")


# The person forgets ``project``'s memory (every project's when it is None): each fact is
#   deleted as delete() does, so harvesting the same runs again does not bring it back.
# Returns: How many facts were deleted.
def forget(project: str | None = None, *, db: SqliteStore | None = None) -> int:
    return (db or store()).forget(project_key(project) if project else None)


__all__ = ("EVERYWHERE", "FACT_KINDS", "FILES", "KINDS", "add_note", "asks_to_remember",
           "by_refs", "confirm", "current", "delete", "edit", "file_sha", "files", "for_guests",
           "for_planner", "forget", "head", "known_projects", "notes_for", "project_key",
           "project_name", "ranked", "refresh", "remember", "settings", "source_words", "step_text", "store", "sync",
           "view")
