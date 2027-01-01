# harness/host/commits.py
# Purpose: The commits an approved change is put into the person's repository as: the person's own
#   (harness.github.person), one for each commit a step made and one for what it left uncommitted, each
#   with a message about the change. Made in the frozen repository Haskap owns, never in the run's copy.
# Used by: harness.host.checks (make_candidate), harness.host.apply (a candidate an older Haskap made); tests.
#
# How the history from the run's base to the checked commit is written again (sign()):
#   * a commit a step made keeps its files, its place, its merges and its author's date; its message without
#     the lines that say how it was made (change_message.own_words), or the change's plain message when
#     nothing is left of it;
#   * a commit Haskap made of what was left uncommitted (snapshots(); an older Haskap's by its message)
#     has the plain message; with no commit of a step's own there is one commit on the base;
#   * such a commit that holds a password or key and is not the last is left out: what it held is in the
#     next one, so a key taken away before the last check does not come along (a step's own commit is
#     never left out: held_keys() finds the key in it, and the change is stopped);
#   * a commit that is in the person's repository already (a branch of theirs a step merged) stays as it is;
#   * a history that does not come from the base (rebased, begun anew, cut off) gives one commit on the base.
# Every commit made is read back and must be, byte for byte, the one asked for; the last one's files must
# be the checked tree. The commits are made by one `git fast-import`, however many there are.
#
# snapshots.json, in the run's host folder: the ids of the commits Haskap made in the run's copy.

from __future__ import annotations

import json
import re
import secrets as random_words
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import host_git
from harness.runtime.git_ops import GitError

SNAPSHOTS = "snapshots.json"
CANDIDATE = "refs/frozen/candidate"
# Where the new commits are while they are made.
_MAKING = "refs/heads/haskap-making"
# The message of an older Haskap's commit of a run's copy.
_OLDER = re.compile(rb"Haskap host run \S+: the change as checked \(visit \d+\)\s*")
_WHEN = re.compile(r"(\d{1,11}) [+-](\d\d)([0-5]\d)")


# One commit to make: ``of`` the commit it is written again from ("" for none), its ``parents`` those of
# that history (a commit that is not made again stands for itself), ``date`` its author's.
@dataclass(frozen=True)
class _Commit:

    of: str
    tree: str
    parents: tuple[str, ...]
    date: str
    message: str


# Returns: The message of the run's change to ``files``: about the change alone, as the one it is
#   published with is when none was drafted (harness.host.change_message.plain).
def plain(run, files=()) -> str:
    from harness.github.publishing import commit_message_of
    from harness.host import change_message

    words = change_message.text(change_message.plain(
        {"asked": _asked(run), "files": [{"path": str(p)} for p in files]}))
    return commit_message_of(words.encode("utf-8", "replace").decode())


# Returns: What the run was asked.
def _asked(run) -> str:
    return str(run.goal or "").strip() or next(
        (str(n.task) for n in run.workflow.nodes if getattr(n, "task", "")), "")


# Returns: The commits Haskap made in the run's copy.
def snapshots(run) -> set[str]:
    try:
        got = json.loads((Path(run.host_dir) / SNAPSHOTS).read_text(encoding="utf-8"))
        return {str(x) for x in got["commits"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


# Notes that Haskap made ``commit`` in the run's copy.
def note(run, commit: str) -> None:
    from harness.host import run_files

    run_files.write_json(Path(run.host_dir) / SNAPSHOTS, {"commits": sorted(snapshots(run) | {commit})})


# Returns: git's output in ``frozen``, as bytes, given ``data``.
# Errors: GitError.
def _git(frozen: Path, *args: str, data: bytes | None = None) -> bytes:
    got = host_git.run(frozen, *args, binary=True, input=data)
    if got.returncode:
        raise GitError(f"git {args[0]} failed: {got.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return got.stdout


# Returns: {commit: its object's bytes} for each of ``ids`` in ``frozen``.
# Errors: GitError when one is not there.
def objects(frozen: Path, ids: list[str]) -> dict[str, bytes]:
    data, at, out = _git(frozen, "cat-file", "--batch", data="".join(f"{i}\n" for i in ids).encode()), 0, {}
    for i in ids:
        end = data.find(b"\n", at)
        head = data[at:end].split()
        if end < 0 or len(head) != 3 or head[:2] != [i.encode(), b"commit"]:
            raise GitError(f"commit {i[:12]} cannot be read")
        at = end + 1 + int(head[2]) + 1
        out[i] = data[end + 1:at - 1]
    return out


# Returns: (tree, parents, the author's date or "" for one git would not take, message as bytes, the
#   message as text) of commit object ``raw``.
def _parsed(raw: bytes) -> tuple[str, tuple[str, ...], str, bytes, str]:
    head, _, message = raw.partition(b"\n\n")
    fields: dict[str, list[str]] = {}
    for line in head.split(b"\n"):
        name, _, value = line.partition(b" ")
        if name:                # (A line that goes on begins with a space: a signature's.)
            fields.setdefault(name.decode("ascii", "replace"), []).append(value.decode("utf-8", "replace"))
    date = _WHEN.fullmatch((fields.get("author") or [""])[0].rpartition("> ")[2])
    known = date and int(date.group(2)) * 60 + int(date.group(3)) <= 14 * 60
    try:
        text = message.decode((fields.get("encoding") or ["utf-8"])[0], "replace")
    except LookupError:
        text = message.decode("utf-8", "replace")
    return (fields["tree"][0], tuple(fields.get("parent") or ()), date.group(0) if known else "", message, text)


# Returns: The files each of commits ``ids`` changed (a merge, from its first parent), in one reading.
def _files(frozen: Path, ids: list[str]) -> dict[str, list[str]]:
    if not ids:
        return {}
    out: dict[str, list[str]] = {i: [] for i in ids}
    said = _git(frozen, "diff-tree", "--stdin", "-z", "-r", "--root", "--name-only", "--no-renames",
                "--diff-merges=first-parent", data="".join(f"{i}\n" for i in ids).encode())
    now = ""
    # (Each commit's id on a line of its own or ended as a name is, then its names.)
    for word in said.split(b"\0"):
        first, _, rest = word.partition(b"\n")
        if first.decode("ascii", "replace") in out:
            now, word = first.decode("ascii"), rest
        if word and now:
            out[now].append(word.decode("utf-8", "replace"))
    return out


# Returns: Those commits of the person's repository, reachable from its branches and tags, that its
#   ``base`` does not hold; none when it cannot be read.
def _theirs(run, base: str) -> set[str]:
    if not run.repo:
        return set()
    got = host_git.run_confined(run.repo, "rev-list", "--all", "--not", base, "--", persons=True)
    return set(got.stdout.split()) if got.returncode == 0 else set()


# Returns: {commit: [harness.checks.secrets.SecretFinding]} for those of ``ids`` in ``frozen`` that hold what
#   looks like a password or key: on a line the commit itself brought (of a merge, one none of its parents
#   has), or in its message (a finding in no file).
# Errors: GitError.
def _with_keys(frozen: Path, ids: list[str]) -> dict[str, list]:
    from harness.checks import secrets
    from harness.runtime import changed

    if not ids:
        return {}
    known = secrets._run_key_values()
    read = {i: _parsed(raw) for i, raw in objects(frozen, ids).items()}
    # (One comparison for each parent; a first commit is compared with nothing.)
    asked = [(i, p) for i in ids for p in (read[i][1] or ("",))]
    mark = f"haskap-{random_words.token_hex(16)}"
    said = _git(frozen, *host_git.AS_IT_IS, "diff-tree", "--stdin", "--root", "--always", "-r", "-p", "--full-index",
                *host_git.DIFF_FLAGS, f"--format=tformat:{mark}", data="".join(f"{i} {p}".strip() + "\n" for i, p in asked).encode())
    patches = said.decode("utf-8", "replace").split(f"{mark}\n")[1:]
    if len(patches) != len(asked):
        raise GitError("git did not show every commit of the change")
    seen: dict[str, list[list]] = {}
    for (i, _p), patch in zip(asked, patches, strict=True):
        seen.setdefault(i, []).append(secrets.scan_change(changed.read(patch, changed.Contents(frozen)), known=known))
    out = {}
    for i in ids:
        first, *others = seen[i]
        there = [{(f.kind, f.file, f.line_no) for f in found} for found in others]
        lines = read[i][4].split("\n")
        words = f"+++ \n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(f"+{ln}" for ln in lines)
        found = [f for f in first if all((f.kind, f.file, f.line_no) in t for t in there)]
        found += secrets.scan_secrets(words, known=known)
        if found:
            out[i] = found
    return out


# Returns: What looks like a password or key in the commits a change is put into the person's repository as,
#   from ``base`` to ``sha``: [(the commit's subject, its SecretFinding)], oldest first. The check of the whole
#   change (harness.checks.candidate) does not see one that a later commit takes away; the branch's history
#   would hold it. Commits that are in the person's repository already are not looked at.
# Errors: GitError.
def held_keys(run, frozen: Path, sha: str, base: str) -> list[tuple[str, object]]:
    ids = host_git.out(frozen, "rev-list", "--topo-order", "--reverse", f"{base}..{sha}").split()
    theirs = _theirs(run, base)
    ids = [i for i in ids if i not in theirs]
    found = _with_keys(frozen, ids)
    read = objects(frozen, list(found))
    return [(_parsed(read[i])[4].strip().split("\n")[0], f) for i in ids for f in found.get(i, ())]


# Returns: held_keys() in words, for the person and for the agent that has to put it right: where each is, never
#   what it is.
def keys_words(held: list[tuple[str, object]]) -> str:
    # (A subject may be where the key is.)
    in_words = {s for s, f in held if not f.file}
    places = list(dict.fromkeys(
        "the message of one of its commits" if not f.file else
        f.file + ("" if s in in_words or not s else f' in the commit "{s[:60]}"') for s, f in held))
    more = f" and {len(places) - 5} more" if len(places) > 5 else ""
    return (f"a commit of this change holds what looks like a password or key ({'; '.join(places[:5])}{more}). "
            "Taking it away in a later commit is not enough: it would stay in the branch's history. Make that "
            "commit again without it; if it is a real key, replace it where it was issued")


# Returns: The names of the catalog entries that worked on the change.
def _names(run) -> list[str]:
    from harness.host import publish

    return [str(c["name"]) for c in publish.credits(run.run_dir) if c.get("name")]


# Has ``frozen`` hold the run's base, which a history that does not come from it may not have brought.
# Errors: GitError.
def _with_base(run, frozen: Path, base: str) -> None:
    if host_git.run(frozen, "cat-file", "-e", f"{base}^{{commit}}").returncode == 0:
        return
    if not run.repo:
        raise GitError("the change's history does not hold the commit the run started from")
    _git(frozen, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--update-shallow",
         "--end-of-options", str(Path(run.repo).resolve()), base)


# Returns: The commits to make, each after its parents, for the history of ``sha`` from ``base``.
def _planned(run, frozen: Path, sha: str, base: str, now: str) -> list[_Commit]:
    from harness.host import change_message
    from harness.runtime import git_ops

    # Returns: The whole change as one commit on the base.
    def one() -> list[_Commit]:
        _with_base(run, frozen, base)
        diff = git_ops.diff_between(frozen, base, sha)
        tree = host_git.out(frozen, "rev-parse", "--verify", f"{sha}^{{tree}}").strip()
        return [_Commit("", tree, (base,), now, plain(run, diff.files))]

    if host_git.run(frozen, "merge-base", "--is-ancestor", base, sha).returncode:
        return one()
    ids = host_git.out(frozen, "rev-list", "--topo-order", "--reverse", f"{base}..{sha}").split()
    read = {i: _parsed(raw) for i, raw in objects(frozen, ids).items()} if ids else {}
    ours = snapshots(run)
    ours |= {i for i in ids if _OLDER.fullmatch(read[i][3])}
    if not set(ids) - ours:
        return one()
    theirs = _theirs(run, base)
    # (Those the last one comes from: what is behind a commit of the person's own is theirs.)
    needed, left = set(), [sha]
    while left:
        i = left.pop()
        if i in read and i not in needed and i not in theirs:
            needed.add(i)
            left += read[i][1]
    ids = [i for i in ids if i in needed]
    if not ids:
        return one()
    # (Haskap's own, with a key in it that a later one may have taken away: the next one stands on its parent.)
    left_out = {i: read[i][1][0] for i in _with_keys(frozen, [i for i in ids if i in ours and i != sha])
                if len(read[i][1]) == 1}
    if left_out:
        def stands_on(p: str) -> str:
            while p in left_out:
                p = left_out[p]
            return p

        ids = [i for i in ids if i not in left_out]
        read = {i: (r[0], tuple(stands_on(p) for p in r[1]), *r[2:]) for i, r in read.items()}
    known = f"{_asked(run)}\n{git_ops.diff_between(frozen, base, sha).patch}"
    names = _names(run)
    said = {i: "" if i in ours else change_message.own_words(read[i][4], names, known) for i in ids}
    files = _files(frozen, [i for i in ids if not said[i]])
    return [_Commit(i, read[i][0], read[i][1], read[i][2] or now, said[i] or plain(run, files[i]))
            for i in ids]


# Writes the history of ``sha``, the candidate of ``frozen``, from ``base`` again as commits by ``who``
#   (harness.github.person.of) at ``when`` (seconds since 1970).
# Returns: (the last commit, now refs/frozen/candidate; its tree, which is that of ``sha``).
# Errors: GitError when git fails, or when what it made is not exactly what was asked for: the candidate
#   is then as it was.
def sign(run, frozen: Path, sha: str, base: str, who: dict, when: int) -> tuple[str, str]:
    from harness.github import identity

    now = f"{int(when)} +0000"
    tree = host_git.out(frozen, "rev-parse", "--verify", f"{sha}^{{tree}}").strip()
    commits = _planned(run, frozen, sha, base, now)
    if commits[-1].tree != tree or commits[-1].of not in ("", sha):
        raise GitError("the change's history does not end in the checked files")
    by = identity.author_of(who).encode("utf-8", "replace")
    marks = {c.of: f":{n}" for n, c in enumerate(commits, 1)}
    lines = [b"feature done\n"]
    for n, c in enumerate(commits, 1):
        text = c.message.encode("utf-8", "replace")
        # (Begun anew each time: a commit's parents are those it names, none for a first one.)
        lines.append(b"reset %s\n\ncommit %s\nmark :%d\nauthor %s %s\ncommitter %s %s\ndata %d\n%s\n" % (
            _MAKING.encode(), _MAKING.encode(), n, by, c.date.encode(), by, now.encode(), len(text), text))
        lines += [b"%s %s\n" % (b"merge" if k else b"from", marks.get(p, p).encode())
                  for k, p in enumerate(c.parents)]
        lines.append(b'M 040000 %s ""\n\n' % c.tree.encode())
    lines += [b"get-mark :%d\n" % n for n in range(1, len(commits) + 1)]
    made = _git(frozen, "fast-import", "--quiet", "--date-format=raw", data=b"".join([*lines, b"done\n"])
                ).decode("ascii", "replace").split()
    if len(made) != len(commits):
        raise GitError("git did not make the commits it was asked for")
    new = {c.of: i for c, i in zip(commits, made, strict=True)}
    read = objects(frozen, made)
    for c, i in zip(commits, made, strict=True):
        parents = b"".join(b"parent %s\n" % new.get(p, p).encode() for p in c.parents)
        if read[i] != b"tree %s\n%sauthor %s %s\ncommitter %s %s\n\n%s" % (
                c.tree.encode(), parents, by, c.date.encode(), by, now.encode(),
                c.message.encode("utf-8", "replace")):
            raise GitError("git did not make the commit it was asked for")
    host_git.out(frozen, "update-ref", CANDIDATE, made[-1], sha)
    host_git.run(frozen, "update-ref", "-d", _MAKING)
    return made[-1], tree
