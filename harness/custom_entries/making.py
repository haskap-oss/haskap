# harness/custom_entries/making.py
# Purpose: Makes a custom entry: when Haskap offers it, the run whose agent writes the entry and
#   whose checks Haskap runs, and the run that only checks one that is there already.
# Used by: harness.ui.custom_entries_routes, harness.haskap_agents.saving (the card's Save).
#
# An offer is one quiet card in the chat, never a run: once the person kept the result of a step
# that no catalog entry fitted (the plan's no_entry_fits), when that result is a program that can
# be used again, told from the files themselves (program_in); or when the person asked for it in
# their own words. "Not now" is kept, and that offer is not made again.
#
# The run is a normal host run: its page, its limits, its Stop. Its agent works in a folder of its
# own (harness.custom_entries.kit) and Haskap's checks (checking.of_run) follow it; what fails
# goes back to the agent with the reason, at most REPAIRS times. What it is made of is a program (a
# run's, a folder's, a repository's), or only what the person asks for: the agent then writes the
# program too, under the same checks. An offer has one run at a time (start). An entry that passes is in the
# person's folder, and nothing uses it before the person adds it (store.approve).

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from harness.custom_entries import checking, folder, kit, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock
from harness.ui.words import said_error_text, tr

REPAIRS = 3
# How long after the last change of a file an edited entry is checked again by itself.
SETTLE_S = 5.0
MAX_ABOUT = 4000
FETCH_S = 180
GITHUB = "https://github.com/"
_REPO = re.compile(r"^(?:(?:https://)?(?:www\.)?github\.com/)?([A-Za-z0-9][A-Za-z0-9-]{0,38})/"
                   r"([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")
# What shows, by a file's ending, that it is a program that can be started, and that it takes
# something in: options, arguments, its standard input, or requests (a server, an MCP server).
_ARGS_JS = r"process\.(argv|stdin)|Deno\.args|Bun\.argv|commander|yargs|parseArgs|McpServer|" \
           r"@modelcontextprotocol|createServer|\.listen\("
_JS = (re.compile(r"\A#!.*\b(node|deno|bun|tsx)\b|" + _ARGS_JS), re.compile(_ARGS_JS))
_SHEBANG = re.compile(r"\A#!")
_PROGRAMS = {
    ".py": (re.compile(r"^if __name__ == ['\"]__main__['\"]:|^#!.*python", re.MULTILINE),
            re.compile(r"argparse|sys\.argv|sys\.stdin|\bclick\b|\btyper\b|fileinput|\binput\(|"
                       r"FastMCP|mcp\.server|\.serve_forever\(|uvicorn|app\.run\(")),
    ".sh": (re.compile(r"\A#!.*\b(ba|da|z)?sh\b"),
            re.compile(r"\$[1-9@*#]|\$\{[1-9@*#]|getopts|\bread\b")),
    **dict.fromkeys((".js", ".mjs", ".cjs", ".ts", ".mts"), _JS),
    ".go": (re.compile(r"^package main\b", re.MULTILINE),
            re.compile(r"os\.(Args|Stdin)|\bflag\.|cobra|ListenAndServe|mcp")),
    ".rs": (re.compile(r"^\s*(pub )?(async )?fn main\(", re.MULTILINE),
            re.compile(r"env::args|\bclap\b|stdin\(|TcpListener|axum|actix|rmcp")),
    ".rb": (re.compile(r"\A#!.*ruby|\bARGV\b"), re.compile(r"\bARGV\b|OptionParser|\bgets\b|STDIN")),
    ".pl": (_SHEBANG, re.compile(r"@ARGV|\bshift\b|<STDIN>|Getopt")),
    ".php": (re.compile(r"\A#!.*php|\$argv\b"), re.compile(r"\$argv\b|getopt\(|STDIN")),
    ".c": (re.compile(r"\bint\s+main\s*\("), re.compile(r"\bargv\b|\bstdin\b")),
    ".cpp": (re.compile(r"\bint\s+main\s*\("), re.compile(r"\bargv\b|\bcin\b")),
    ".zig": (re.compile(r"pub fn main\("), re.compile(r"process\.args|getStdIn")),
    ".java": (re.compile(r"static void main\("), re.compile(r"\bargs\b")),
    ".kt": (re.compile(r"\bfun main\("), re.compile(r"\bargs\b|readLine\(")),
    ".swift": (re.compile(r"CommandLine\.arguments|@main"),
               re.compile(r"CommandLine\.arguments|ArgumentParser|readLine\(")),
    ".lua": (_SHEBANG, re.compile(r"\barg\[|io\.read")),
    # (A script with no ending says itself what starts it.)
    "": (_SHEBANG, re.compile(r"argv|ARGV|\$[1-9@*#]|\$\{[1-9@*#]|getopts|stdin|argparse")),
}
# A name that says nothing of what the program does.
_PLAIN_NAMES = frozenset({"main", "app", "cli", "index", "run", "script", "tool", "init",
                          "program", "convert", "start"})
# What a program may change beside its own files without being an edit of the project.
_BESIDE = re.compile(r"(^|/)(readme[^/]*|changelog[^/]*|license[^/]*|\.gitignore|pyproject\.toml|"
                     r"requirements[^/]*\.txt|setup\.(py|cfg)|uv\.lock|package(-lock)?\.json|"
                     r"pnpm-lock\.yaml|yarn\.lock|bun\.lock|go\.(mod|sum)|cargo\.(toml|lock)|"
                     r"makefile|dockerfile|gemfile(\.lock)?|[^/]+\.md)$", re.IGNORECASE)


# ------------------------------------------------------------------ whether to offer it

# Returns: The program a run made, told from its change ``change`` ({"added", "changed",
#   "removed"}) and its working copy ``copy``: {"main": the file that starts it, "files": every
#   file it added}; None when the change is an edit of the project (a file that was there is
#   changed or removed, but for its readme and packaging) or nothing in it can be started with an
#   input.
def program_in(copy: Path, change: dict) -> dict | None:
    added = [str(x) for x in change.get("added") or []]
    old = [str(x) for x in (*(change.get("changed") or []), *(change.get("removed") or []))]
    if not added or len(added) > kit.MAX_FILES or any(not _BESIDE.search(x) for x in old):
        return None
    found = []
    for rel in added:
        kind = Path(rel).suffix.lower()
        parts = rel.split("/")
        if kind not in _PROGRAMS or re.search(r"^test_|^conftest|^setup\.py|[._]test\.|[._]spec\.",
                                              parts[-1]) \
                or "tests" in parts or any(p in folder.IGNORED for p in parts):
            continue
        p = Path(copy) / rel
        try:
            if p.is_symlink() or not p.is_file() or p.stat().st_size > 1 << 20:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        starts, takes = _PROGRAMS[kind]
        if starts.search(text) and takes.search(text):
            found.append(rel)
    if not found:
        return None
    # (The one nearest the top: a program's helpers are beneath it.)
    main = min(found, key=lambda r: (r.count("/"), Path(r).stem not in _PLAIN_NAMES, r))
    return {"main": main, "files": [r for r in added if not kit.secret_name(Path(r).name)]}


# Returns: A name for the program whose main file is ``main``, made for ``title``.
def name_for(main: str, title: str) -> str:
    stem = Path(main).stem
    words = re.sub(r"[_\-.]+", " ", stem).strip()
    if stem.lower() in _PLAIN_NAMES or len(words) < 4:
        words = " ".join(str(title or "").split())
    words = confined_line(words)[:48].strip()
    return (words[:1].upper() + words[1:]) or "My tool"


# Returns: Text ``s`` as one line with nothing invisible in it.
def confined_line(s: str) -> str:
    from harness.custom_entries import confined

    return " ".join(confined.plain(s, 2000).split())


# Returns: Whether run ``rid`` ended well with its result kept, and its folder.
def _kept(state, rid: str) -> Path | None:
    from harness.host import runs
    from harness.ui import host_runs

    where = host_runs.run_dir(state, rid)
    got = runs.describe(where) if where is not None else None
    ok = got is not None and got["state"] == "ended" \
        and (got["status"] or {}).get("outcome") == "completed"
    return where if ok else None


# Returns: What conversation view ``v`` offers to make an entry of, by itself: {"key", "from",
#   "name", "need"} for the latest run whose result was kept, of a step of its plan no entry
#   fitted; None when there is none, or the person said Not now to it.
def offer(state, v: dict) -> dict | None:
    from harness.haskap_agents import planner
    from harness.host import run_files

    for run in reversed((v.get("runs") or [])[-5:]):
        rid = str(run.get("run_id") or "")
        version = run.get("task_version")
        task = v.get("task") or {}
        if version != task.get("version"):
            got = planner.plan_version(str(v.get("id") or ""), int(version or 0))
            task = (got or {}).get("task") or {}
        needs = [x for x in task.get("no_entry_fits") or [] if isinstance(x, dict)]
        where = _kept(state, rid) if needs else None
        if where is None:
            continue
        key = f"run:{rid}"
        if store.declined(key):
            return None
        host = where / run_files.HOST_DIR
        got = program_in(host / "workspace", run_files.read_json(host / run_files.CHANGES) or {})
        if got is not None:
            return {"key": key, "from": {"kind": "run", "run_id": rid},
                    "name": name_for(got["main"], str(task.get("title") or "")),
                    "need": confined_line(str(needs[0].get("need") or ""))[:160]}
    return None


# ------------------------------------------------------------------ what it is made from

# Copies what ``src`` ({"kind", ...}) names to ``dest``. Kinds: "run" (run_id: the files the run
#   added, or the whole of its working copy when it added none), "folder" (path), "repo" (a public
#   GitHub repository: url), "idea" (nothing yet: the agent writes the program, and ``dest`` is not
#   made).
# Returns: One line that says what it is, for the agent.
# Errors: CustomRefused.
def gather(state, src: dict, dest: Path) -> str:
    kind = str(src.get("kind") or "")
    if kind == "run":
        return _from_run(state, str(src.get("run_id") or ""), dest)
    if kind == "folder":
        at = _own_folder(str(src.get("path") or ""))
        kit.copy_program(at, dest)
        return f"source/ is a copy of the person's folder “{confined_line(at.name)}”."
    if kind == "repo":
        full = repo_name(str(src.get("url") or ""))
        _fetch(full, dest)
        return (f"source/ is the public GitHub repository {full}. Keep its licence: name it in "
                "the manifest, copy its licence file to entry/LICENSE and credit it in the "
                "readme. When it has none, say so instead of making the entry.")
    if kind == "idea":
        return "There is no program yet: you write it, to do what the person asks for here."
    raise CustomRefused("There is no program there to make an entry of.")


def _from_run(state, rid: str, dest: Path) -> str:
    from harness.host import run_files

    where = _kept(state, rid)
    if where is None:
        raise CustomRefused("That run did not end with a result you kept.")
    host = where / run_files.HOST_DIR
    if (host / "workspace").is_dir():
        change = run_files.read_json(host / run_files.CHANGES) or {}
        got = program_in(host / "workspace", change)
        only = got["files"] if got else [*(change.get("added") or []),
                                         *(change.get("changed") or [])]
        kit.copy_program(host / "workspace", dest, [str(x) for x in only])
        return "source/ holds the files a finished run of Haskap made." + (
            f" Its program starts with {got['main']}." if got else "")
    made = where / "host" / "nodes"
    kit.copy_program(made, dest)
    return "source/ holds what the steps of a finished run of Haskap made."


# Returns: The person's folder ``path``. Errors: CustomRefused for one that is not there, that
#   holds their home, or that Haskap keeps out of every sandbox (its own data, saved keys).
def _own_folder(path: str) -> Path:
    from harness import paths
    from harness.runtime import sandbox

    at = Path(os.path.realpath(os.path.expanduser(path))) if path.strip() else None
    if at is None or not Path(os.path.expanduser(path)).is_absolute() or not at.is_dir():
        raise CustomRefused("Its folder is not there.")
    kept = [paths.data_dir(), paths.config_dir(), paths.state_dir(), paths.cache_dir(),
            *sandbox.secret_paths()]
    homes = {Path.home().resolve(), Path(os.path.realpath(paths.findable_home()))}
    if any(at == h or at in h.parents for h in homes) or any(
            at == k or k in at.parents or at in k.parents
            for k in (Path(os.path.realpath(p)) for p in kept)):
        raise CustomRefused("Choose the program's own folder: that one holds more of your "
                            "files, or Haskap's.")
    return at


# Returns: "owner/name" of the public GitHub repository ``url``.
# Errors: CustomRefused for any other address.
def repo_name(url: str) -> str:
    got = _REPO.match(str(url or "").strip())
    if got is None or got[2] in (".", ".."):
        raise CustomRefused("Give a public GitHub repository, as github.com/owner/name.")
    return f"{got[1]}/{got[2]}"


# Fetches the newest commit of repository ``full`` to ``dest`` with git alone: no account, no
#   submodules, no large-file downloads, and nothing of it run.
# Errors: CustomRefused.
def _fetch(full: str, dest: Path) -> None:
    from harness.runtime.run_env import subprocess_env

    work = dest.parent / ".fetched"
    env = {**subprocess_env(harness_tools=False), "GIT_TERMINAL_PROMPT": "0",
           "GIT_LFS_SKIP_SMUDGE": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_ASKPASS": ""}
    try:
        got = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
             "-c", "core.symlinks=false", "clone", "--quiet", "--depth", "1", "--no-tags",
             "--template=", "--", GITHUB + full, str(work)],
            env=env, check=False, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=FETCH_S)
        if got.returncode != 0:
            raise CustomRefused("{repo} could not be fetched. Check that it is a public "
                                "repository on GitHub.", repo=full)
        kit.copy_program(work, dest)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CustomRefused("{repo} could not be fetched. Check that it is a public "
                            "repository on GitHub.", repo=full) from exc
    finally:
        file_lock.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ who makes it

# Returns: Who can make it: [{"id", "name", "saved", "installed"}], the coding agents of the
#   catalog, then the person's own agents.
def agents() -> list[dict]:
    from harness.catalog import custom
    from harness.entries import registry as built_in
    from harness.host import saved_agents
    from harness.host.workflow import HOST_AGENTS
    from harness.ui import entries_routes

    out = []
    for eid in HOST_AGENTS:
        e = built_in.get(eid)
        if e is not None:
            out.append({"id": eid, "name": e.manifest.name, "saved": False,
                        "installed": bool(entries_routes.card(e)["installed"])})
    try:
        rows = custom.listing()["agents"]
    except Exception:  # noqa: BLE001 - agents that cannot be read are not offered
        rows = []
    for a in rows:
        if saved_agents.EDITS in a.capabilities and not saved_agents.problem(a.id, a.version,
                                                                            a.name):
            out.append({"id": a.id, "name": a.name, "saved": True, "version": a.version,
                        "installed": out[0]["installed"] if out else False})
    return out


# Returns: The connections agent ``agent`` (agents' "id") can work on, as
#   host_runs.connections_for.
def models_for(agent: str) -> list[dict]:
    from harness.entries import registry as built_in
    from harness.host import workflow as hw
    from harness.ui import host_runs

    e = built_in.get(hw.SAVED_AGENT_HOST if agent.startswith("ca-") else agent)
    return [c for c in host_runs.connections_for(e.manifest) if c["works"]] if e else []


# Returns: Who makes it and on which model when nothing else is asked: the model ``wanted`` (the
#   conversation's), with the coding agent that is its own client.
def usual(wanted: str) -> dict:
    from harness.host.workflow import HOST_AGENTS, host_agent_for

    agent = host_agent_for(wanted.partition("/")[0]) if wanted else HOST_AGENTS[0]
    refs = [c["ref"] for c in models_for(agent)]
    return {"agent": agent, "model": wanted if wanted in refs else refs[0] if refs else ""}


# ------------------------------------------------------------------ the runs

# Returns: The host workflow that makes entry ``slug``, called ``name``: agent ``who`` (a row of
#   agents()) writes it, Haskap's checks follow, and what fails goes back at most REPAIRS times.
#   ``was``: the hash of the person's folder it is a new version of ("" for a new entry).
def workflow(slug: str, name: str, who: dict, was: str = "") -> dict:
    from harness.host import workflow as hw

    agent = {"id": "make", "type": "agent", "label": f"Make {name} a custom entry",
             "agent": hw.SAVED_AGENT_HOST if who.get("saved") else who["id"],
             "task": ("Read HOW.md in the working folder and do what it says: make the custom "
                      "entry in the folder entry/. Change nothing outside entry/. If Haskap's "
                      "checks handed something on below, correct exactly that."),
             "inputs": ["check"], "workspace": "shared"}
    if who.get("saved"):
        agent["saved_agent"] = {"id": who["id"], "version": who["version"], "name": who["name"]}
    return {"format": hw.FORMAT, "name": f"Make {name} a custom entry", "start": "make",
            "description": "", "max_steps": 2 * (REPAIRS + 1) + 2,
            "nodes": [agent, _check_node(slug, True, was),
                      {"id": "blocked", "type": "end", "outcome": "external_blocker",
                       "detail": "A step of the plan could not finish: it failed or was stopped."},
                      _not_passed()],
            "edges": [{"from": "make", "to": "check", "when": ["completed"]},
                      {"from": "make", "to": "blocked"},
                      {"from": "check", "to": "end", "when": ["passed"]},
                      {"from": "check", "to": "make", "when": ["failed"], "max": REPAIRS},
                      {"from": "check", "to": "not-passed"}]}


# Returns: The host workflow that checks version ``digest`` of entry ``slug`` ("" for the approved
#   one), and does nothing else.
def check_workflow(slug: str, name: str, digest: str = "") -> dict:
    from harness.host import workflow as hw

    return {"format": hw.FORMAT, "name": f"Check {name}", "start": "check", "description": "",
            "max_steps": 3, "nodes": [_check_node(slug, False, digest=digest), _not_passed()],
            "edges": [{"from": "check", "to": "end", "when": ["passed"]},
                      {"from": "check", "to": "not-passed"}]}


def _check_node(slug: str, made: bool, was: str = "", digest: str = "") -> dict:
    return {"id": "check", "type": "check", "label": "Haskap's checks", "of": [],
            "custom_entry": {"slug": slug, "made": made, "was": was, "digest": digest}}


def _not_passed() -> dict:
    return {"id": "not-passed", "type": "end", "outcome": "target_unmet",
            "detail": "Haskap's checks of what the plan made did not pass."}


# The starts under way, by offer: one at a time.
_STARTING: dict[str, threading.Lock] = {}


# Returns: The run of offer ``offer`` in conversation ``cid`` that still makes its entry, or made one
#   that waits for the person, as start answers it; None when there is none.
def _begun(state, cid: str, offer: str) -> dict | None:
    for slug, ran in store.runs_of(cid).items():
        if ran.get("offer") != offer or ran.get("checks"):
            continue
        stands = standing(state, slug)
        if stands is not None and (stands["state"] == "running" or stands["state"] == "passed"
                                   and folder.of(slug).is_dir()):
            return {"run_id": stands["run_id"], "slug": slug, "repeated": True}
    return None


# Starts the run that makes an entry, once for an offer: pressed again (in another window too) while its
#   run goes, or once it made the entry, the answer is that run.
# Inputs, Returns: _start's.
def start(state, body: dict) -> tuple[int, dict]:
    offer = str(body.get("offer") or "")[:200]
    cid = str(body.get("conversation") or "")[:80]
    if not offer or not cid:
        return _start(state, body)
    with _STARTING.setdefault(offer, threading.Lock()):
        going = _begun(state, cid, offer)
        return (202, going) if going is not None else _start(state, body)


# Starts the run that makes an entry.
# Inputs: body {"from": gather's, or {"kind": "entry", "slug"} for a new version of one that is
#   there, "name", "about" (what the person asked for), "agent", "model" ("route/model"),
#   "max_usd", "conversation", "offer" (the offer's key), "request_id"}.
# Returns: (202, {"run_id", "slug"}), or (status, {"error"}) with nothing started.
def _start(state, body: dict) -> tuple[int, dict]:
    from harness.ui import host_runs

    request_id = str(body.get("request_id") or "")[:128]
    if host_runs.repeated(request_id):
        return 202, {"run_id": host_runs.repeated(request_id), "repeated": True}
    src = body.get("from") if isinstance(body.get("from"), dict) else {}
    updating = src.get("kind") == "entry"
    chosen = usual(str(body.get("model") or ""))
    agent = str(body.get("agent") or chosen["agent"])
    who = next((a for a in agents() if a["id"] == agent), None)
    if who is None:
        return 400, {"error": tr("Choose who makes it.")}
    if not who["installed"]:
        return 409, {"error": tr("{name} is not installed.", name=who["name"])}
    refs = [c["ref"] for c in models_for(agent)]
    model = str(body.get("model") or "") or chosen["model"]
    if model not in refs:
        return 400, {"error": tr("Choose one of your connections.")}
    usd, why = host_runs._usd(body.get("max_usd") or usual_usd(state))
    if usd is None:
        return host_runs._both(400, why)
    run_id = host_runs.new_run_id()
    ui = host_runs._ui_dir(state, run_id)
    docs = ui / "documents"
    about = str(body.get("about") or "").strip()[:MAX_ABOUT]
    was = ""
    try:
        if updating:
            slug = str(src.get("slug") or "")
            v = store.view(slug)
            name, was = v.authored.name if v.authored else slug, v.digest
            if not about:
                return 400, {"error": tr("Say what should change.")}
            kit.write(docs, name, about, entry=folder.of(slug))
        else:
            name = confined_line(str(body.get("name") or ""))[:48].strip()
            if len(name) < 2:
                return 400, {"error": tr("Give it a name.")}
            slug = store.free_slug(name)
            refused = store.name_refusal(name, slug)
            if refused is not None:
                raise refused
            if src.get("kind") == "idea" and not about:
                return 400, {"error": tr("Say what it should do.")}
            docs.parent.mkdir(parents=True, exist_ok=True)
            told, program = gather(state, src, ui / "program"), ui / "program"
            kit.write(docs, name, "\n\n".join(x for x in (told, about) if x),
                      program=program if program.is_dir() else None)
        return _launch(state, run_id, workflow(slug, name, who, was), agent, slug, name,
                       model=model, usd=usd, repo=str(docs), body=body)
    except CustomRefused as exc:
        file_lock.rmtree(ui, ignore_errors=True)
        return 409, {"error": said_error_text(exc)}
    except OSError as exc:
        file_lock.rmtree(ui, ignore_errors=True)
        return 500, {"error": tr("The run could not be prepared: {error}.",
                                 error=type(exc).__name__)}


# Returns: The spending limit of a run that makes or checks an entry: as any run of the person's,
#   that of the last one they started here, else what every run starts with.
def usual_usd(state) -> float:
    from harness.host import runs
    from harness.ui import host_runs

    root = host_runs.root_of(state)
    for r in runs.list_runs(root)[:20]:
        got = host_runs._read(root / host_runs.UI_DIR / r["run_id"] / "started.json")
        usd = got.get("max_usd") if isinstance(got, dict) and not got.get("purpose") else None
        if isinstance(usd, (int, float)) and 0 < usd <= host_runs.MAX_USD:
            return float(usd)
    return host_runs.DEFAULT_USD


# Starts the run that checks entry ``slug``: its approved version (one received or put there by
#   hand: the last thing before it can be used), or the folder as it is now of one the person
#   made here and edited, whose approved version goes on working meanwhile.
# Returns: (202, {"run_id"}), or (status, {"error"}) with nothing started.
def check(state, slug: str, body: dict | None = None) -> tuple[int, dict]:
    from harness.ui import host_runs

    v = store.view(slug)
    digest = store.keep_edited(slug) if v.state == "edited" \
        else str(v.record.get("approved") or "")
    if not digest:
        return 409, {"error": tr("Approve it first.")}
    e = registry.made(slug, digest, store.version_dir(slug, digest))
    if live_run(state, slug):
        return 202, {"run_id": live_run(state, slug), "repeated": True}
    calls = e.manifest.models.protocol != "none"
    model = ""
    if calls:
        works = [c["ref"] for c in host_runs.connections_for(e.manifest) if c["works"]]
        wanted = str((body or {}).get("model") or "")
        model = wanted if wanted in works else works[0] if works else ""
        if not model:
            return 409, {"error": tr("It calls a model, and none of your connections can run it. "
                                     "Connect one in Settings, Models.")}
    run_id = host_runs.new_run_id()
    return _launch(state, run_id, check_workflow(slug, e.manifest.name, digest), e.id, slug,
                   e.manifest.name, model=model, usd=usual_usd(state), repo="", body=body or {},
                   digest=digest)


# One of these at a time (keep_current).
_KEEPING = threading.Lock()


# Checks by itself every entry the person made here whose folder they edited, once its files are
#   left alone for SETTLE_S and that version was not checked yet, and every one with a sample
#   that could not be tried when an account was not connected, once it is.
# Returns: The slugs of those a check was started for.
def keep_current(state) -> list[str]:
    out = []
    if not registry.on():
        return out
    if not _KEEPING.acquire(blocking=False):
        return out
    try:
        for v in store.views():
            if v.state not in ("edited", "ready") or live_run(state, v.slug) \
                    or not _due(v, store.run_of(v.slug)):
                continue
            status, _out = check(state, v.slug)
            if status == 202:
                out.append(v.slug)
    except (CustomRefused, OSError):
        pass                    # (A folder that changes meanwhile: the next time.)
    finally:
        _KEEPING.release()
    return out


# Returns: Whether entry ``v`` is to be checked by itself now; ``ran``: its last run.
def _due(v, ran: dict) -> bool:
    from harness.entries import accounts

    got = (v.record.get("checks") or {}).get(v.digest)
    if v.state == "edited":
        # (A check of it that was stopped is not started again by itself.)
        return not got and ran.get("digest") != v.digest \
            and time.time() - folder.touched(folder.of(v.slug)) >= SETTLE_S
    e = registry.get(v.id) if (got or {}).get("untried") else None
    uses = accounts.uses(e.manifest) if e is not None else []
    times = [a for a in uses if a["required"]]
    return bool(times) and all(a["connected"] for a in times) \
        and float(ran.get("at") or 0) < _connected_at()


# Returns: When the person's accounts were last changed (0.0 when they never were).
def _connected_at() -> float:
    from harness.entries import accounts

    try:
        return accounts.store_path().stat().st_mtime
    except OSError:
        return 0.0


# Writes run ``run_id``'s record and workflow ``wf`` and starts it.
def _launch(state, run_id: str, wf: dict, entry: str, slug: str, name: str, *, model: str,
            usd: float, repo: str, body: dict, digest: str = "") -> tuple[int, dict]:
    from harness.host import workflow as hw
    from harness.ui import host_runs

    ui = host_runs._ui_dir(state, run_id)
    record = {"run_id": run_id, "entry": entry, "works_on": "documents" if repo else "nothing",
              "model": model, "second_model": "", "compute": "local", "max_usd": usd,
              "memory": False, "request_id": str(body.get("request_id") or "")[:128],
              "custom_entry": {"slug": slug, "name": name, "makes": bool(repo)}}
    host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
    hw.parse(wf)
    host_runs._write(ui / "workflow.json", wf)
    code, out = host_runs.launch(state, run_id, record, model=model or host_runs.NO_MODEL,
                                 usd=usd, goal=wf["name"], repo=repo, search=bool(repo))
    if code == 202:
        store.making(slug, run_id, name, str(body.get("conversation") or "")[:80],
                     str(body.get("offer") or "")[:200], checks=not repo, digest=digest)
        out = {**out, "slug": slug}
    return code, out


# Returns: The id of the run that makes or checks entry ``slug`` now, or "".
def live_run(state, slug: str) -> str:
    from harness.ui import host_runs

    rid = str((store.run_of(slug) or {}).get("run_id") or "")
    return rid if rid and host_runs.unfinished(state, rid) else ""


# Returns: How the last making or checking run of entry ``slug`` stands: {"run_id", "state":
#   "running" | "passed" | "failed" | "stopped", "problems": [what its checks said, in the
#   person's language]}, or None when it had none.
def standing(state, slug: str) -> dict | None:
    from harness.host import run_files, runs
    from harness.ui import host_runs
    from harness.ui.words import saying_text

    row = store.run_of(slug)
    if not row:
        return None
    rid = str(row.get("run_id") or "")
    if host_runs.unfinished(state, rid):
        return {"run_id": rid, "state": "running", "problems": []}
    where = host_runs.run_dir(state, rid)
    got = runs.describe(where) if where is not None else None
    if got is None or got["state"] != "ended":
        return {"run_id": rid, "state": "stopped", "problems": []}
    if (got["status"] or {}).get("outcome") == "completed":
        return {"run_id": rid, "state": "passed", "problems": []}
    said = run_files.read_json(where / run_files.HOST_DIR / "custom-entry" / checking.LAST) or {}
    return {"run_id": rid, "state": "failed" if said.get("problems") else "stopped",
            "problems": [saying_text(p) for p in said.get("problems") or [] if p]}
