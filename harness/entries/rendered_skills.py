# harness/entries/rendered_skills.py
# Purpose: The skills an orchestrator writes for its own agents as it runs, checked and
#   offered by Haskap (AI-Scientist-v3 renders its pinned skills, with the run's paths and
#   data, into each agent call's folder as .claude/skills/<name>/SKILL.md). Before each Claude
#   Code, Codex or OpenCode call the orchestrator makes (.codex/skills, .opencode/skills for
#   those), the wrapper Haskap wrote for it
#   (adapters/_shared/host_agents.py, ``rendered_skills``) sends the call folder's skills here
#   (adapters/_shared/injail/skills_client.py, over a socket bound into the jail). Haskap
#   checks every skill, records each file with its sha256 (offered-skills.jsonl in the run's
#   folder), and only then are they offered to that call: Claude Code's by --plugin-dir,
#   Codex's as the call's home ($HOME/.agents/skills), OpenCode's by a configuration of the
#   call's own naming them and allowing only them:
#   * on this computer Haskap writes the checked copy itself into a folder its jail sees
#     read-only (the LaunchPlan's sealed ``offered_skills``), so the agent can change none;
#   * on a machine, where Haskap cannot write into the jail, the client writes exactly
#     the checked bytes into a folder of the call's own, made read-only, after Haskap checked
#     and recorded them;
#   * from a container the orchestrator started on Haskap's container daemon (its call
#     folder is the container's /workspace, no path here), the client sends the skills' files
#     and Haskap checks, records and writes its copy from those, as on this computer.
#   A skill that would change a control stops the call (the wrapper exits without starting
#   the agent): front matter naming hooks, tools (allowed-tools), a model, an agent or a
#   forked context; inline shell (`!`command``) in its text; a link, a special file, or more
#   files or bytes than the limits. Only regular files in plain folders are taken.
#   The same service writes a hosted GitHub Copilot CLI session's own home and plugin copies
#   where the jail sees them read-only (a request with "copilot": harness.entries.
#   copilot_sessions), so no other session's agent can change them before Copilot CLI reads
#   them.
# Used by: harness.entries.run (one service per entry run whose LaunchPlan offers rendered
#   skills), adapters/_shared/injail/skills_client.py, tests/entries.

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import stat
import tempfile
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from harness.runtime import file_lock

SOCKET_INSIDE = "/run/haskap-skills.sock"
SOCKET_ENV = "HASKAP_SKILLS_SOCKET"
RECORD = "offered-skills.jsonl"
PLUGIN = "rendered"
MAX_SKILLS = 40
MAX_FILES = 400
MAX_BYTES = 32 * 1024 * 1024
MAX_FILE = 4 * 1024 * 1024
MAX_REQUEST = 64 * 1024 * 1024
# The front matter a skill may have: words for the agent, never a control.
ALLOWED_KEYS = frozenset({"name", "description", "license", "metadata", "version",
                          "compatibility", "argument-hint", "when_to_use", "when-to-use",
                          # (Who may invoke it: the person alone, or the model too; spec-kit's
                          # skills set them. Neither changes a control.)
                          "user-invocable", "disable-model-invocation"})
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
# Claude Code's inline shell in a skill's text: `!`command`` (and its fenced form, ```!).
_INLINE_SHELL = re.compile(r"!`[^`\n]+`|^```!", re.MULTILINE)


class Refused(ValueError):
    pass


# Returns: The keys of a SKILL.md's YAML front matter (the block between its first two ---
#   lines), or () when it has none.
# Errors: Refused when the front matter cannot be read.
def front_matter_keys(text: str) -> tuple[str, ...]:
    if not text.startswith("---"):
        return ()
    end = text.find("\n---", 3)
    if end < 0:
        raise Refused("its front matter does not end")
    import yaml

    try:
        doc = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError as exc:
        raise Refused(f"its front matter cannot be read: {exc}") from None
    if not isinstance(doc, dict):
        raise Refused("its front matter is not a mapping")
    return tuple(str(k) for k in doc)


# Checks one skill's files ({relative path: bytes}).
# Errors: Refused naming why it may not be offered.
def check_skill(name: str, files: dict[str, bytes]) -> None:
    if not _NAME.match(name):
        raise Refused(f"the skill name {name!r} is not a plain name")
    skill = files.get("SKILL.md")
    if skill is None:
        raise Refused(f"the skill {name} has no SKILL.md")
    text = skill.decode("utf-8", "replace")
    extra = [k for k in front_matter_keys(text) if k not in ALLOWED_KEYS]
    if extra:
        raise Refused(f"the skill {name} would change a control ({', '.join(sorted(extra))} in "
                      "its front matter)")
    for rel, data in files.items():
        if rel.endswith(".md") and _INLINE_SHELL.search(data.decode("utf-8", "replace")):
            raise Refused(f"the skill {name} runs inline shell ({rel})")


# Returns: The skills under ``folder`` as {name: {relative path: bytes}}, read without
#   following any link ({} when there is no such folder).
# Errors: Refused for a link, a special file, a folder with no SKILL.md, or past the limits.
def read_skills(folder: Path) -> dict[str, dict[str, bytes]]:
    folder = Path(folder)
    if os.path.lexists(folder) and (folder.is_symlink() or not folder.is_dir()):
        raise Refused(f"{folder} is not a plain folder")
    if not folder.is_dir():
        return {}
    out: dict[str, dict[str, bytes]] = {}
    count = total = 0
    for entry in sorted(folder.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            raise Refused(f"{entry.name} in the skills folder is not a plain folder")
        if len(out) >= MAX_SKILLS:
            raise Refused(f"more than {MAX_SKILLS} skills")
        files: dict[str, bytes] = {}
        for here, dirs, names in os.walk(entry, followlinks=False):
            for d in dirs:
                if os.path.islink(os.path.join(here, d)):
                    raise Refused(f"a link in the skill {entry.name}: {d}")
            for n in names:
                p = Path(here) / n
                st = os.lstat(p)
                if not stat.S_ISREG(st.st_mode):
                    raise Refused(f"a link or special file in the skill {entry.name}: "
                                  f"{p.relative_to(entry)}")
                count += 1
                total += st.st_size
                if count > MAX_FILES or total > MAX_BYTES or st.st_size > MAX_FILE:
                    raise Refused("the skills are larger than Haskap offers")
                with open(p, "rb") as f:
                    files[p.relative_to(entry).as_posix()] = f.read(MAX_FILE + 1)
        out[entry.name] = files
    return out


# Writes ``skills`` ({name: {path: bytes}}) as a Claude Code plugin folder at ``dest`` (a
# plugin.json naming PLUGIN, skills/<name>/...); with ``read_only`` every file and folder is
# then made read-only (on this computer the jail binds the folder read-only instead).
def write_plugin(dest: Path, skills: dict[str, dict[str, bytes]], *,
                 read_only: bool = False) -> Path:
    dest = Path(dest)
    (dest / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (dest / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": PLUGIN}),
                                                       encoding="utf-8")
    (dest / "skills").mkdir(exist_ok=True)
    for name, files in skills.items():
        for rel, data in files.items():
            parts = PurePosixPath(rel).parts
            if not parts or any(p in ("", ".", "..") for p in parts):
                raise Refused(f"the skill {name} names a file outside itself: {rel}")
            target = dest / "skills" / name / Path(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
    # The same skills where Codex reads a home's skills ($HOME/.agents/skills), in a home of
    # their own beside this folder (<dest>.codex): its wrapper gives the call that folder as its
    # home (adapters/_shared/host_agents.py). Not inside this one: Codex names each skill under
    # a plugin manifest above its folder ("rendered:<name>"), and finds a skill a message names
    # ($speckit-constitution) only by its own name.
    home = codex_home(dest)
    for name, files in skills.items():
        for rel, data in files.items():
            target = home / ".agents" / "skills" / name / Path(*PurePosixPath(rel).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
    (home / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
    if read_only:
        for top in (dest, home):
            for here, _dirs, names in os.walk(top, topdown=False):
                for n in names:
                    os.chmod(Path(here) / n, 0o444)
                os.chmod(here, 0o555)
    return dest


# Returns: The home Codex is given for the checked copy at ``dest`` (write_plugin).
def codex_home(dest: Path) -> Path:
    return Path(f"{Path(dest)}.codex")


# The service for one entry run (see the module header). ``roots`` are the folders a call's
# skills may be read from (the jail's writable places, at the same paths here); ``offered``
# is where this computer's checked copies go (its jail sees it read-only), or None on a
# machine; ``record`` is the run's offered-skills.jsonl.
class SkillService:

    def __init__(self, path: Path, *, roots: tuple[Path, ...], offered: Path | None,
                 record: Path | None, entry_id: str = "") -> None:
        self.path = Path(path)
        self.roots = tuple(Path(r).resolve() for r in roots)
        self.offered = Path(offered) if offered is not None else None
        self.record = Path(record) if record is not None else None
        self.entry_id = entry_id
        self.calls = 0
        self.refusals: list[str] = []
        self._lock = threading.Lock()
        self._srv: socket.socket | None = None
        self._closed = threading.Event()

    def start(self) -> SkillService:
        # (sock_compat.listen_private: bound privately, or Winsock's AF_UNIX on Windows.)
        from harness.runtime.sock_compat import listen_private

        srv = listen_private(str(self.path), 16)
        self._srv = srv
        threading.Thread(target=self._accept, daemon=True, name="skill-service").start()
        return self

    def close(self) -> None:
        self._closed.set()
        if self._srv is not None:
            # Shut down first: a closed listener does not wake a thread blocked in accept().
            from harness.runtime import served

            served.close(self._srv)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()

    def _accept(self) -> None:
        assert self._srv is not None
        while not self._closed.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(60)
                data = b""
                while b"\n" not in data and len(data) <= MAX_REQUEST:
                    chunk = conn.recv(1 << 20)
                    if not chunk:
                        break
                    data += chunk
                conn.sendall(json.dumps(self.decide(data.split(b"\n", 1)[0])).encode() + b"\n")
            except OSError:
                return

    # Returns: The answer to one call's request: {"plugin": folder} (this computer: its
    #   checked copy), {"approved": {name: {path: sha256}}} (a machine: what the client
    #   may write), or {"refused": why}. Fails closed.
    def decide(self, raw: bytes) -> dict:
        try:
            req = json.loads(raw or b"{}")
            if isinstance(req, dict) and "copilot" in req:
                return self._copilot(req["copilot"])
            cwd = str(req.get("cwd") or "") if isinstance(req, dict) else ""
            folder = str(req.get("folder") or ".claude/skills")
            if self.offered is not None and "skills" not in req:
                skills = read_skills(self._inside(cwd) / folder)
            else:
                # Sent by the client: from a machine, or from a container of the run's own
                # whose call folder (its /workspace) is not a path here. Checked the same.
                skills = {str(n): {str(p): base64.b64decode(str(b)) for p, b in fs.items()}
                          for n, fs in (req.get("skills") or {}).items()}
            for name, files in skills.items():
                check_skill(name, files)
            with self._lock:
                self.calls += 1
                n = self.calls
            self._record(n, cwd, skills)
            if self.offered is None:
                return {"call": n, "approved": {name: {p: hashlib.sha256(b).hexdigest()
                                                       for p, b in fs.items()}
                                                for name, fs in skills.items()}}
            dest = write_plugin(self.offered / f"call-{n}", skills)
            return {"call": n, "plugin": str(dest), "codex_home": str(codex_home(dest)),
                    "skills": sorted(skills)}
        except Refused as exc:
            self.refusals.append(str(exc))
            self._record(0, "", {}, refused=str(exc))
            return {"refused": str(exc)}
        except Exception as exc:  # noqa: BLE001 - fail closed on anything
            return {"refused": f"the skills could not be checked ({type(exc).__name__})"}

    # Returns: The answer to a hosted GitHub Copilot CLI session's request for its sealed home
    #   and plugin copies (harness.entries.copilot_sessions.seal), each written into a new
    #   folder of the sealed one and recorded; {"unsealed": why} on a machine, where Haskap
    #   writes nothing into the jail (the session is then given neither, named); or
    #   {"refused": why}.
    def _copilot(self, req) -> dict:
        from harness.entries import copilot_sessions

        if self.offered is None:
            return {"unsealed": "Haskap cannot write into this jail"}
        with self._lock:
            self.calls += 1
            n = self.calls
        try:
            out = copilot_sessions.seal(req, self.offered / f"copilot-{n}")
        except (copilot_sessions.Refused, ValueError, OSError) as exc:
            return {"refused": f"its sealed copy could not be made ({exc})"}
        if self.record is not None:
            ts = datetime.now(UTC).isoformat(timespec="seconds")
            cwd = str(req.get("cwd") or "") if isinstance(req, dict) else ""
            rows = [{"ts": ts, "entry_id": self.entry_id, "status": "sealed", "call": n,
                     "cwd": cwd, **r} for r in copilot_sessions.record_rows(req)]
            with contextlib.suppress(OSError):
                fd = os.open(self.record, os.O_WRONLY | os.O_APPEND | os.O_CREAT
                             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o644)
                try:
                    os.write(fd, "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8"))
                finally:
                    os.close(fd)
        return {"call": n, **out}

    # Returns: ``cwd`` (the call's folder, as the jail names it, the same path here) when it
    #   is inside one of the roots and reached through no link.
    # Errors: Refused otherwise.
    def _inside(self, cwd: str) -> Path:
        # (An absolute path: on Windows one with its drive, C:\...)
        p = Path(os.path.normpath(cwd)) if os.path.isabs(cwd) else None
        if p is None or os.path.realpath(p) != str(p) or not any(
                r == p or r in p.parents for r in self.roots):
            raise Refused(f"the call's folder {cwd!r} is not one the entry may write")
        return p

    def _record(self, n: int, cwd: str, skills: dict, refused: str = "") -> None:
        if self.record is None:
            return
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        rows = ([{"ts": ts, "entry_id": self.entry_id, "status": "refused", "why": refused}]
                if refused else
                [{"ts": ts, "entry_id": self.entry_id, "status": "offered", "call": n,
                  "cwd": cwd, "skill": name, "file": rel, "bytes": len(data),
                  "sha256": hashlib.sha256(data).hexdigest()}
                 for name, files in skills.items() for rel, data in sorted(files.items())]
                or [{"ts": ts, "entry_id": self.entry_id, "status": "none", "call": n,
                     "cwd": cwd}])
        with contextlib.suppress(OSError):
            fd = os.open(self.record, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
                         | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0), 0o644)
            try:
                os.write(fd, "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8"))
            finally:
                os.close(fd)


# Returns: The rows of a run's offered-skills record (oldest first).
def rows(run_dir: Path) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for ln in (Path(run_dir) / RECORD).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                out.append(json.loads(ln))
    return out


# A skill service for one entry run, in a new owner-only folder under ``parent``.
# Yields: The service (its ``path`` is the socket to bind into the jail).
@contextlib.contextmanager
def serve(*, roots, offered, record, entry_id: str = "",
          parent: Path | None = None) -> Iterator[SkillService]:
    from harness.runtime import socket_path

    socket_path.check_mac_in(parent, "hk-", "skills.sock")
    d = tempfile.mkdtemp(prefix="hk-", dir=parent)
    os.chmod(d, 0o700)
    if offered is not None:
        Path(offered).mkdir(parents=True, exist_ok=True)
    svc = SkillService(Path(d) / "skills.sock", roots=roots, offered=offered, record=record,
                       entry_id=entry_id).start()
    try:
        yield svc
    finally:
        svc.close()
        file_lock.rmtree(d, ignore_errors=True)
