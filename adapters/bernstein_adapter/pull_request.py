# adapters/bernstein_adapter/pull_request.py
# Purpose: The pull request Bernstein's --auto-pr opens, made by Haskap on the person's computer. Upstream
#   pushes the branch and runs the person's own `gh`; here the run only says that its work is merged, and
#   gives its commits as a git bundle with the title and the text Bernstein wrote
#   (shim/haskap_bernstein_pull.py). This
#   * takes that only from the run's own orchestrating program, once, by a word given to it alone (allow()):
#     a run that was not asked for a pull request, and any command an agent runs, is refused, unasked;
#   * finds the repository in Haskap's own record of the run, never in what the run says;
#   * makes each of Bernstein's commits again on the commit the run started from, with only what changed
#     since Bernstein began, by the GitHub account the person connected to Haskap;
#   * looks for passwords and keys in every one of them, and in every word that would be sent, and stops
#     at the first found, before anything is asked or sent;
#   * shows the person the repository, the branch, the title, the text, the commits and the whole change;
#   * and only on their yes makes that one new branch on GitHub and opens the pull request from it.
#   What was shown is what is sent: the commits are in a folder no run can reach, and are pushed by name.
#   The connection's token stays in this process: the run holds none.
# Used by: adapters/bernstein_adapter/runner.py (allow), adapters/bernstein_adapter/sender.py;
#   tests/entries/test_bernstein_pull_request.py.

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from adapters._shared import show_parts
from adapters.bernstein_adapter.shim import haskap_bernstein_own as own
from harness.github import auth, branches, client, identity, publishing, remote
from harness.runtime import file_lock, git_ops, host_git

# The sender's name (harness.entries.senders), and the variable the run's word is in.
NAME = "bernstein-pull-request"
PASS_ENV = "HASKAP_BERNSTEIN_PULL"
# Where git pushes, and what asks GitHub's API (a test's stand-ins take their place).
WEB = remote.GITHUB_WEB
TRANSPORT = client.urllib_transport
# {a run's senders' folder: its word}.
_ALLOWED: dict[str, str] = {}
_SHA = re.compile(r"[0-9a-f]{40}")
# The branch the run's work is on in the bundle it gives.
GIVEN = "refs/heads/haskap"
# (Skills Haskap put where Codex reads them: not a change of the person's.)
MOVED = (".agents/skills", ".codex/skills")
# Characters that would show the person something else than what is sent.
_UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
# The most paths one git command is given, and names listed in the question.
AT_ONCE, NAMED = 200, 20
MAX_BRANCHES = 50


# Lets the run whose senders write in ``folder`` ask for one pull request.
# Returns: The word it asks with, which only the program that may ask is given.
def allow(folder: Path) -> str:
    word = secrets.token_urlsafe(32)
    _ALLOWED[os.path.realpath(folder)] = word
    return word


# Returns: Whether ``word`` is that of the run of ``folder``; it is then used up.
def _taken(folder: Path, word: str) -> bool:
    key = os.path.realpath(folder)
    have = _ALLOWED.get(key, "")
    if not have or not hmac.compare_digest(have.encode(), word.encode()):
        return False
    del _ALLOWED[key]
    return True


# Returns: What git says in ``store``, a repository this made. Errors: GitError.
def _git(store: Path, *args: str, env: dict | None = None) -> str:
    return host_git.out(store, *args, **({"extra_env": env} if env else {}))


# Returns: The run's own settings, as Haskap keeps them (host/run.json).
# Errors: ValueError for a run that is on no project of the person's.
def _settings(ctx) -> dict:
    # (Its connections are recorded in the run's folder, which no jail is given.)
    folder = Path(ctx.record).parent if ctx.record else None
    try:
        got = json.loads((folder / "host" / "run.json").read_text(encoding="utf-8")) if folder else {}
    except (OSError, ValueError):
        got = {}
    if not isinstance(got, dict) or not got.get("repo") or not _SHA.fullmatch(str(got.get("base") or "")):
        raise ValueError("this run is not on a Git project of yours")
    return got


# Makes, in ``room``, a repository with the commit ``base`` of the person's ``repo`` and the run's commits
#   from ``bundle``.
# Returns: Its folder. Errors: ValueError when either cannot be read.
def _store(room: Path, repo: Path, base: str, bundle: Path) -> Path:
    store = room / "commits.git"
    host_git.out(room, "init", "-q", "--bare", str(store))
    got = host_git.run(store, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--end-of-options",
                       str(repo), f"{base}:refs/haskap/base")
    if got.returncode:
        raise ValueError("the commit the run started from is no longer in your project")
    # (What the run wrote is read by a git that can add objects and refs here and change nothing else: not
    # what decides how the next git runs here, which has the person's rights to push.)
    got = host_git.run_confined(store, "-c", "fetch.fsckObjects=true", "-c", "gc.auto=0", "-c",
                                "maintenance.auto=false", "fetch", "--quiet", "--no-tags",
                                "--no-write-fetch-head", "--end-of-options", str(bundle),
                                f"{GIVEN}:refs/haskap/given",
                                writable=(store / "objects", store / "refs"), readable=(bundle.parent,))
    if got.returncode:
        raise ValueError(f"the run's commits could not be read ({got.stderr.strip()[-200:]})")
    return store


# Returns: [(mode, object, path)] of what changed from ``a`` to ``b`` in ``store``, mode "" for a file that
#   is gone; without what is not the run's own work (own.OWN and ``but``).
def _changed(store: Path, a: str, b: str, but: tuple[str, ...] = ()) -> list[tuple[str, str, str]]:
    raw = host_git.run(store, "diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", a, b, binary=True)
    if raw.returncode:
        raise host_git.GitError("the run's commits could not be compared")
    parts = raw.stdout.split(b"\0")
    out = []
    for head, name in zip(parts[::2], parts[1::2], strict=False):
        _, mode, _, sha, state = head.decode().split(" ")
        path = os.fsdecode(name)
        if not own.is_own(path) and not any(path == p or path.startswith(p + "/") for p in but):
            out.append(("" if state == "D" else mode, sha, path))
    return out


# Returns: ``rows``, of _changed since ``start``, without what Bernstein wrote in a file the project may have too (own.kept).
def _without_its_own(store: Path, start: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    def read(name: str) -> bytes | None:
        size = host_git.run(store, "cat-file", "-s", name)
        if size.returncode or int(size.stdout) > own.MOST:
            return None
        return host_git.run(store, "cat-file", "blob", name, binary=True).stdout

    out = []
    for mode, sha, path in rows:
        now = read(sha) if mode in ("100644", "100755") and path in own.SHARED else None
        if now is not None:
            had = read(f"{start}:{path}")
            try:
                want = own.kept(path, now, had)
            except Exception:  # noqa: BLE001 - it is shown to the person as it is
                want = now
            if want == had:
                continue
            if want != now:
                sha = host_git.out(store, "hash-object", "-w", "--stdin", input=want).strip()
        out.append((mode, sha, path))
    return out


# Returns: The tree of commit ``base`` in ``store`` with what changed from ``start`` to ``commit`` put on it.
def _tree(store: Path, base: str, start: str, commit: str) -> str:
    index = store.parent / "index"
    index.unlink(missing_ok=True)
    env = {"GIT_INDEX_FILE": str(index)}
    _git(store, "read-tree", base, env=env)
    rows = _without_its_own(store, start, _changed(store, start, commit))
    gone = [p for mode, _, p in rows if not mode]
    there = [x for mode, sha, p in rows if mode for x in ("--cacheinfo", f"{mode},{sha},{p}")]
    for i in range(0, len(gone), AT_ONCE):
        # (It asks for a folder of files, which it does not look at; one that does not hold ``store``,
        # or the names would be taken from there.)
        _git(store, "--work-tree", str(store / "info"), "update-index", "--force-remove", "--",
             *gone[i:i + AT_ONCE], env=env)
    for i in range(0, len(there), 2 * AT_ONCE):
        _git(store, "update-index", "--add", "--replace", *there[i:i + 2 * AT_ONCE], env=env)
    return _git(store, "write-tree", env=env).strip()


# Returns: ``text`` of the run's without the lines that say who or what made it, as Haskap takes them from
#   every commit it makes; ``known``: the change (change_message.own_words).
def _own(text: str, known: str) -> str:
    from harness.host import change_message

    return change_message.own_words(_UNSEEN.sub("", text), ["Bernstein"], known).strip()


# Returns: The message ``text`` of one of the run's commits, by _own.
def message_of(text: str, known: str) -> str:
    return _own(text, known) or "Update the project"


# Makes the run's commits after ``start`` again on ``base``, each with its own message and what it holds,
#   by ``who``; one that changes nothing of the project is left out.
# Returns: ([(commit, its first parent, its message)], oldest first; the one the branch ends at).
# Errors: ValueError when ``start`` does not lead to them, or they change nothing.
def _again(store: Path, base: str, start: str, who: dict) -> tuple[list[tuple[str, str, str]], str]:
    if not _SHA.fullmatch(start) or host_git.run(
            store, "merge-base", "--is-ancestor", start, "refs/haskap/given").returncode:
        raise ValueError("the run's commits do not go on from where it began")
    env = identity.commit_env(who, f"@{int(time.time())} +0000")
    made: dict[str, str] = {}
    trees = {base: _git(store, "rev-parse", f"{base}^{{tree}}").strip()}
    known = git_ops.diff_between(store, start, "refs/haskap/given").patch
    out = []
    for line in _git(store, "rev-list", "--topo-order", "--reverse", "--parents",
                     f"{start}..refs/haskap/given").splitlines():
        commit, *before = line.split()
        parents = list(dict.fromkeys(made.get(p, base) for p in before)) or [base]
        tree = _tree(store, base, start, commit)
        if len(parents) == 1 and tree == trees[parents[0]]:
            made[commit] = parents[0]
            continue
        words = message_of(_git(store, "show", "-s", "--format=%B", commit), known)
        new = _git(store, "-c", "commit.gpgSign=false", "commit-tree", tree,
                   *(x for p in parents for x in ("-p", p)), "-m", words, env=env).strip()
        identity.refuse_other_author(identity.commit_facts(store, new), who)
        made[commit], trees[new] = new, tree
        out.append((new, parents[0], words))
    tip = made.get(_git(store, "rev-parse", "refs/haskap/given").strip(), base)
    if tip == base:
        raise ValueError("nothing was changed, so there is no pull request to open")
    return out, tip


# Stops where a commit of ``made`` in ``store``, or one of the ``words`` sent beside them, holds what looks
#   like a password or key, or a file of the kind that does (the rules of Haskap's own check of a change).
# Errors: ValueError saying where, never what.
def _no_keys(store: Path, made: list[tuple[str, str, str]], words: dict[str, str]) -> None:
    from harness.checks import gate
    from harness.checks import secrets as keys
    from harness.host.checks import gate_config

    known, kinds = keys._run_key_values(), gate_config().secret_paths

    # Whether ``text`` holds one.
    def held(text: str) -> bool:
        lines = text.split("\n")
        return bool(keys.scan_secrets(f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(f"+{x}" for x in lines),
                                      known=known))

    where = [f"the {name}" for name, text in words.items() if held(text)]
    for commit, before, text in made:
        diff = git_ops.diff_between(store, before, commit)
        subject = text.split("\n")[0][:60]
        in_words = held(text)
        if in_words:
            where.append("the message of a commit")
        files = [f.file for f in keys.scan_change(diff, known=known)]
        files += [p for p, _ in gate.denylisted_paths(
            [p for mode, _, p in _changed(store, before, commit) if mode], kinds)]
        where += [f"{f}" + ("" if in_words else f' in the commit "{subject}"') for f in files]
    if where:
        seen = list(dict.fromkeys(where))
        raise ValueError(f"what looks like a password or key is in {'; '.join(seen[:5])}"
                         + (f" and {len(seen) - 5} more places" if len(seen) > 5 else "")
                         + ", so nothing was sent. Taking it away in a later commit is not enough: it would "
                           "stay in the branch's history")


# Returns: A name for the new branch, from ``title``, that ``full`` has no branch of yet.
# Errors: ValueError when there is none.
def _branch(hub: client.GitHubClient, full: str, title: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", title.lower().removeprefix("bernstein:")).strip("-")[:40].strip("-")
    for n in range(1, MAX_BRANCHES):
        name = f"bernstein/{words or 'work'}" + (f"-{n}" if n > 1 else "")
        if not branches.problem(name) and hub.branch_sha(full, name) is None:
            return name
    raise ValueError(f"{full} already has a branch of every name tried: remove those you no longer need")


# Returns: ``text`` with each character the person would not see, or that would turn what they see around,
#   written out.
def plain(text: str) -> str:
    from harness.host import deliverables

    return _UNSEEN.sub(lambda m: f"<U+{ord(m[0]):04X}>", deliverables.visible(text))


# Returns: ``names`` in one line, the first of them.
def _some(names: list[str]) -> str:
    more = f" and {len(names) - NAMED} more" if len(names) > NAMED else ""
    return ", ".join(names[:NAMED]) + more


# Asks the person about the pull request, then sends it. ``room``: a folder of its own on this computer.
# Returns: {"sent", "text"}: the pull request's address, or why there is none.
# Errors: ValueError, GitHubError, GitError saying why nothing was sent.
def _sent(req: dict, ctx, room: Path, token: str) -> dict:
    settings = _settings(ctx)
    repo, base = Path(settings["repo"]), str(settings["base"])
    full = remote.repo_of(repo, base=WEB)
    if not full:
        raise ValueError("your project comes from no GitHub repository, so there is nowhere to open it")
    calls = [0]

    # GitHub's API, each request counted.
    def ask_api(*a):
        calls[0] += 1
        return TRANSPORT(*a)

    hub = client.GitHubClient(token, transport=ask_api, live=True)
    who = identity.require(None, hub.viewer())
    there = hub.repo(full)
    main = there.default_branch
    if not there.can_push:
        raise ValueError(f"your GitHub account {who['login']} may not push to {full}")
    where = hub.base_is_on(full, main, base)
    if where != "contained":
        raise ValueError(f"the commit the run started from is not on {main} at {full}"
                         + (": push it there first" if where == "missing" else ", so the pull request would "
                            "bring commits you were not shown"))
    bundle = ctx.file(str(req.get("bundle") or ""), room / "given.bundle")
    store, start = _store(room, repo, base, bundle), str(req.get("start") or "")
    made, tip = _again(store, base, start, who)
    from harness.host import publish

    title = publish._plain(_UNSEEN.sub("", str(req.get("title") or "")), one_line=True)[:publish.MAX_TITLE].strip() \
        or made[-1][2].split("\n")[0][:publish.MAX_TITLE]
    # (Without its last line, "Generated by Bernstein", and the rule above it, as with the commits.)
    text = re.sub(r"\n-{3}\s*$", "", _own(str(req.get("body") or ""), git_ops.diff_between(store, base, tip).patch))
    text = publish._plain(text)[:publish.MAX_BODY]
    branch = _branch(hub, full, title)
    _no_keys(store, made, {"title": title, "text": text, "branch's name": branch})
    change = git_ops.diff_between(store, base, tip)
    mine = set(change.files)
    others = [p for mode, _, p in _changed(store, base, start, MOVED) if mode and p not in mine]
    newer = hub.compare(full, base, main).get("ahead_by") or 0
    # (A name in it is written so that GitHub tells nobody of it: publish._plain.)
    quiet = "@\u200b"
    about = "\n".join([
        f"Repository: {full}", f"Branch: {branch} (new), into {main}", f"Title: {title.replace(quiet, '@')}",
        f"By: {identity.author_of(who)} (its commits too)", "", "Text:", text.replace(quiet, "@"), "",
        f"Commits ({len(made)}):", *("- " + m.replace("\n", "\n  ") for _, _, m in made), "",
        "Haskap has not checked this change yet; it looked only for passwords and keys.",
        *([f"{main} on GitHub is {newer} commit(s) further than where the run started."] if newer else []),
        *([f"Not in it, as they were changed before Bernstein began: {_some(others)}."] if others else []),
        "", f"The change ({len(change.files)} file(s)):", change.patch])
    if no := show_parts.refused(show_parts.asked(
            ctx, f"Open this pull request with your GitHub account {who['login']}? Bernstein asks to send",
            plain(about)), "GitHub"):
        return {"sent": False, "text": no}
    # (They may have connected another account while it waited.)
    identity.require(who, hub.viewer())
    hub.check_connection()
    # Only a branch that is not there yet is made: another's work under its name is never replaced.
    got = host_git.run(store, "push", "--porcelain", "--no-verify", f"--force-with-lease=refs/heads/{branch}:",
                       remote.git_url(full, base=WEB), f"{tip}:refs/heads/{branch}",
                       extra_env=auth.git_auth_env(token))
    if got.returncode:
        raise publishing.push_failed(got, branch, token)
    try:
        pr = hub.create_pull(full, head=branch, base=main, title=title, body=text, draft=False)
        why = publishing.pr_not_ours(pr, full=full, head=branch, sha=tip, base=main, recorded=[])
        if why:
            raise ValueError(f"GitHub opened number {pr.get('number')}, but {why}")
    except (client.GitHubError, ValueError) as exc:
        raise ValueError(f"the branch {branch} is on GitHub, but the pull request was not opened: {exc}. "
                         f"Open it yourself at https://github.com/{full}/pull/new/{branch}") from None
    ctx.emit({"event": "adapter_control", "control": "hosts_reached",
              "hosts": {"api.github.com": calls[0], "github.com": 1},
              "reason": "api.github.com, github.com (its pull request, sent on this computer)"})
    return {"sent": True, "text": str(pr.get("html_url") or "")}


# Returns: {"sent", "text"} for the request ``req`` of the run of ``ctx`` ({"pass", "bundle": a file of the
#   run's, "start": the commit its work goes on from, "title", "body"}).
def handle(req: dict, ctx) -> dict:
    if not _taken(ctx.folder, str(req.get("pass") or "")):
        return {"sent": False, "text": "this is not Bernstein's own request for a pull request it was asked to "
                                       "open, so nothing was sent"}
    token = None
    try:
        token, _ = auth.load_token()
        if not token:
            raise ValueError("GitHub is not connected to Haskap: connect it, then ask again")
        with file_lock.temporary_folder(prefix="haskap-pull-") as room:
            return _sent(req, ctx, Path(room), token)
    # (git's and the connection's own refusals are RuntimeErrors.)
    except (ValueError, OSError, RuntimeError, client.GitHubError, subprocess.SubprocessError) as exc:
        return {"sent": False, "text": auth.redact(str(exc), token)}
