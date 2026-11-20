# harness/runtime/sandbox.py
# Purpose: Builds, supervises and verifies the bubblewrap sandbox that every agent-running command runs in.
# Used by: harness.cli, harness.agents.chain, harness.loop.engine, harness.github.publish,
#   harness.runtime.credentials, harness.runtime.dispatch_gate, harness.machines.capabilities,
#   harness.runtime.protected_fs, harness.runtime.provider_keys, harness.runtime.switchgate,
#   harness.context.records_tool, harness.install, harness.specialists.browser,
#   harness.subscription.runtime_records, harness.ui.server, scripts.negative_control.run.
# Agents and the code they write run as the user, and the SDK's in-process tools run in
# the orchestrator, so the unit of isolation is the whole process that runs agents:
# harness.cli re-executes each of its SANDBOXED_COMMANDS (run, resume, spec, spec-turn,
# preflight, sandbox-check, check-target, git-draft, criterion-check) through
# run_supervised, inside bubblewrap.
# What bwrap_argv builds: the host's system places only (harness.runtime.host_view)
# over an empty read-only root, or the whole root read-only when the fallback
# HASKAP_SANDBOX_WHOLE_ROOT was declared; new PID and IPC namespaces, its own session,
# killed with its supervisor; every home and /run/user/<uid> an empty tmpfs; a private
# /tmp; the daemon sockets in DAEMON_SOCKETS shown as /dev/null; Haskap's own data,
# settings, state and cache hidden; only the binds binds_for names shown (the
# checkout and the target read-only, the run's own records and workspaces writable);
# top-level dotenv files, the target repository's untracked secret-like files and every
# secret_paths entry still shown replaced by an empty file or an empty read-only tmpfs; SCRUBBED_ENV unset and secret-named variables
# dropped (without_secrets) unless the supervisor hands them over (env_extra).
# Inside, verify checks this positively from the process's own view, and harness.cli
# refuses to run agents when it reports anything. Where no sandbox can be made
# (available, host_view.refusal), agent commands are refused, never run unsandboxed.
# Not isolated here: the network (shared with the host; the orchestrator reaches
# loopback services, so the UI needs its access key; agent terminals are narrowed by
# confine_net), the user id, and everything the checkout and the shown places hold.
# There is no seccomp filter at this layer; agent processes inside are confined
# further by harness.runtime.confine. Linux only, with unprivileged user namespaces.

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.paths import harness_root
from harness.runtime.credentials import PUBLISHING_NAMES, dotenv_files_in
from harness.runtime.run_env import subprocess_env

MARKER = "HASKAP_SANDBOX"
HARNESS_ROOT = harness_root()

# Environment variables that are, or lead to, publishing credentials.
SCRUBBED_ENV = (
    *PUBLISHING_NAMES,
    # Not credentials, but each leads to one: an agent, a keyring, a daemon.
    "SSH_AUTH_SOCK", "SSH_AGENT_PID", "DBUS_SESSION_BUS_ADDRESS",
    "GIT_ASKPASS", "SSH_ASKPASS", "GNOME_KEYRING_CONTROL", "XDG_RUNTIME_DIR",
    "DOCKER_HOST",
    # The display server: its socket is reachable over the shared network
    # namespace (the abstract X11 socket), and a client on it can read the
    # user's screen and type into their windows.
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
)

# What a variable's name says is a secret, or the way to one, whatever it is
# called: kept out of the run sandbox's environment unless the supervisor hands
# it over by name (``env_extra``: the run's own keys). The agents' terminals
# and the runtimes get an allow-list besides (confine.PASSED_ENV; each
# runtime's own minimal environment).
SECRET_NAME = re.compile(r"(^|_)(TOKEN|SECRET|SECRET_KEY|PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|"
                         r"PRIVATE_KEY|ACCESS_KEY|API_KEY|AUTHTOKEN|SESSION_KEY)($|_)")
SECRET_PREFIXES = ("AWS_", "AZURE_", "KUBECONFIG", "VAULT_", "DOCKER_", "NPM_CONFIG_", "PIP_",
                   "TWINE_", "OP_SESSION", "GCLOUD_", "CLOUDSDK_")


# Returns a copy of env without every variable whose upper-cased name matches SECRET_NAME
# or starts with a SECRET_PREFIXES entry. HASKAP_* names are never dropped here: Haskap's
# own keys among them are removed by name (harness.runtime.run_env).
def without_secrets(env: dict[str, str]) -> dict[str, str]:
    # Whether name looks like a secret by the rule above.
    def secret(name: str) -> bool:
        n = name.upper()
        return not n.startswith("HASKAP_") and bool(
            SECRET_NAME.search(n) or n.startswith(SECRET_PREFIXES))
    return {k: v for k, v in env.items() if not secret(k)}


# Daemon sockets that grant more than the user has: the Docker and Podman
# sockets are root-equivalent for members of their group; libvirt can attach
# host devices; the system bus fronts polkit.
DAEMON_SOCKETS = (
    "/run/docker.sock", "/run/containerd/containerd.sock", "/run/podman/podman.sock",
    "/run/libvirt/libvirt-sock", "/run/libvirt/libvirt-sock-ro", "/run/snapd.socket",
    "/run/dbus/system_bus_socket",
)


# Returns the home directory (expanduser("~"), so $HOME when set), resolved.
def _home() -> Path:
    return Path(os.path.expanduser("~")).resolve()


# Returns the home directories a sandbox hides: $HOME, and the account's own home from the
# password database when it differs, is a directory and is not "/" (a service, script
# or test may point $HOME elsewhere; the person's files stay where the account keeps them).
def homes() -> list[Path]:
    out = [_home()]
    try:
        import pwd

        own = Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    except (KeyError, OSError):
        own = None
    if own is not None and str(own) != "/" and own.is_dir() and own not in out:
        out.append(own)
    return out


# Returns the files and folders that hold or unlock credentials, none of which may be
# reachable inside: the GitHub token and its folder, the saved provider keys, the
# subscriptions file, the Kimi Code, Codex, Claude Code and GLM Coding homes, the legacy
# secret folders, and in each home the SSH, git, gh, netrc, Docker, GnuPG and keyring
# files. The list is fixed: a credential stored anywhere else is not covered by it.
def secret_paths() -> list[Path]:
    from harness.paths import (
        claude_code_home,
        codex_home,
        glm_coding_home,
        kimi_code_home,
        provider_keys_path,
        subscriptions_path,
        token_path,
    )
    from harness.runtime import legacy_names

    from harness.entries.accounts import store_path as entry_accounts_path

    out = [token_path(), token_path().parent, provider_keys_path(), subscriptions_path(),
           entry_accounts_path(),
           kimi_code_home(), codex_home(), claude_code_home(),
           glm_coding_home(), *legacy_names.legacy_secret_dirs()]
    # Entries' own accounts with their vendors (harness.entries.vendor_signins): each bound only
    # into its own entry's jail.
    from harness.entries import vendor_signins as entry_accounts

    out.append(entry_accounts.root())
    for h in homes():
        out += [h / ".ssh", h / ".git-credentials", h / ".config" / "gh",
                h / ".config" / "git" / "credentials", h / ".netrc", h / ".docker" / "config.json",
                h / ".gnupg", h / ".local" / "share" / "keyrings"]
        if sys.platform == "darwin":
            out += [h / ".claude", h / ".claude.json", h / ".codex",
                    h / "Library" / "Keychains",
                    h / "Library" / "Preferences" / "org.haskap.desktop.plist",
                    h / "Library" / "Preferences" / "org.haskap.native.plist"]
            electron = h / "Library" / "Application Support" / "Haskap"
            out += [electron / name for name in ("Cookies", "Network", "Local Storage",
                                                 "Session Storage", "Preferences", "Secure Preferences")]
    return out


# Whether a sandbox can be made here.
# Returns: (True, "") or (False, why): not Linux, bwrap not on PATH, a trial bwrap (the
#   whole root read-only, a new PID namespace, running true) that fails, or a
#   host_view.refusal reason.
# Side effects: Runs the trial bwrap.
def available() -> tuple[bool, str]:
    if sys.platform == "darwin":
        from harness.runtime import macos_sandbox
        return macos_sandbox.available()
    if not sys.platform.startswith("linux"):
        return False, "the sandbox uses Linux namespaces; this platform is not Linux"
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False, "bubblewrap (bwrap) is not installed: install the `bubblewrap` package"
    probe = subprocess.run([bwrap, "--ro-bind", "/", "/", "--unshare-pid", "--dev", "/dev",
                            "--proc", "/proc", "true"], capture_output=True, text=True,
                           check=False, env=subprocess_env())
    if probe.returncode != 0:
        return False, ("bubblewrap could not create a namespace here ("
                       + (probe.stderr.strip().splitlines() or ["no detail"])[-1]
                       + "); unprivileged user namespaces may be disabled")
    # The host's places cannot be narrowed and no one chose the whole root,
    # or a basic tool is a snap (harness.runtime.host_view.refusal).
    from harness.runtime import host_view

    why = host_view.refusal()
    if why:
        return False, why
    return True, ""


# --------------------------------------------------------------------------
# Inside: is this process actually contained?
# --------------------------------------------------------------------------

# Returns the filesystem type of the last mount made exactly at path (per
# /proc/self/mountinfo), or None when nothing is mounted there or it is unreadable.
def _mount_at(path: Path | str) -> str | None:
    target = str(path)
    try:
        lines = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return None
    fstype = None
    for line in lines:
        left, _, right = line.partition(" - ")
        parts = left.split()
        # mountinfo escapes space, tab, newline and backslash as \ooo.
        if len(parts) > 4 and re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)),
                                     parts[4]) == target:
            fstype = (right.split() or [""])[0]
    return fstype


# Whether the last mount exactly at path is a tmpfs (its contents are not checked).
def _is_tmpfs(path: Path) -> bool:
    return _mount_at(path) == "tmpfs"


# Whether path (resolved) is masked as mount_plan masks it, seen from this process: an
# empty tmpfs mounted exactly on a directory, or a 0-byte file mounted exactly on a file.
# A positive check: an empty directory or file that is not such a mount does not count.
def masked_here(path: Path | str) -> bool:
    real = os.path.realpath(path)
    fstype = _mount_at(real)
    if fstype is None:
        return False
    try:
        if os.path.isdir(real):
            return fstype == "tmpfs" and not os.listdir(real)
        return os.path.isfile(real) and os.stat(real).st_size == 0
    except OSError:
        return False


# Returns "hidden" (path does not exist, a dangling link counts as existing), "masked"
# (masked_here) or "reachable".
def secret_state(path: Path | str) -> str:
    if not os.path.lexists(path):
        return "hidden"
    return "masked" if masked_here(path) else "reachable"


# Checks from inside that this process is contained; harness.cli refuses to run agents
# when the list is not empty.
# Returns: The problems found; empty means contained. Checked: Landlock ABI at least
#   MIN_CONFINEMENT; MARKER set; /proc/1/exe a program named "bwrap"; a tmpfs mounted at each
#   home; a tmpfs at "/" unless VIEW_ENV says the whole-root fallback; every secret_paths
#   entry hidden or masked; /run/user/<uid> empty; no DAEMON_SOCKETS entry a live
#   socket; no SCRUBBED_ENV name set (XDG_RUNTIME_DIR excepted: its folder is checked
#   instead); the top-level dotenv files of the checkout and cwd empty; no publishing
#   credential in the dotenv files credentials_in_sandbox_files scans or in a managed
#   clone's git config; and record_scope.visible_problems for a scoped command.
# The home check is that a tmpfs is mounted there, not that it is empty. The checks
# cover the listed places only, not every file the process can read.
def verify() -> list[str]:
    if sys.platform == "darwin":
        from harness.runtime import macos_sandbox
        return macos_sandbox.verify()
    problems: list[str] = []
    from harness.record.events import MIN_CONFINEMENT
    from harness.runtime import confine

    if confine.abi() < MIN_CONFINEMENT:
        problems.append(f"the kernel offers Landlock ABI {confine.abi()}, below "
                        f"{MIN_CONFINEMENT}: the agents' tools could not be kept away from "
                        "the run's records (see harness/runtime/confine.py)")
    if os.environ.get(MARKER) != "1":
        problems.append("not started inside the harness sandbox")
    try:
        pid1 = os.readlink("/proc/1/exe")
    except OSError:
        pid1 = ""
    if os.path.basename(pid1) != "bwrap":
        problems.append(f"PID 1 is {pid1 or 'unreadable'}, not the sandbox: host processes "
                        "are visible")
    for h in homes():
        if not _is_tmpfs(h):
            problems.append(f"the home directory {h} is not the sandbox's empty tmpfs")
    # The host's own places: only the system ones are shown, over an empty
    # root, unless the supervisor said it fell back to the whole root (which
    # the run's first record carries: harness.runtime.host_view).
    from harness.runtime import host_view

    said = os.environ.get(host_view.VIEW_ENV, "")
    if not said.startswith(host_view.WHOLE_ROOT) and _mount_at("/") != "tmpfs":
        problems.append("the host's whole filesystem is shown here, not only the system "
                        "places a run needs")
    # Each secret path is absent, or masked by the sandbox where it lies
    # outside the home directory or inside a directory bound back (an empty
    # read-only tmpfs or file mounted exactly there: masked_here).
    for p in secret_paths():
        if secret_state(p) == "reachable":
            problems.append(f"{p} is reachable")
    uid_run = Path(f"/run/user/{os.getuid()}")
    try:
        if uid_run.is_dir() and any(uid_run.iterdir()):
            problems.append(f"{uid_run} (D-Bus, keyring, SSH agent) is reachable")
    except OSError:
        pass
    for s in DAEMON_SOCKETS:
        try:
            if stat.S_ISSOCK(os.stat(s).st_mode):
                problems.append(f"{s} is a live socket")
        except OSError:
            pass
    for name in SCRUBBED_ENV:
        if name in os.environ and name != "XDG_RUNTIME_DIR":
            problems.append(f"${name} is set")
    # Dotenv files the run's directories hold are masked (masked_secret_files):
    # inside, they must read as empty.
    for f in dotenv_files_in(harness_root()) + dotenv_files_in(Path.cwd()):
        try:
            if f.stat().st_size:
                problems.append(f"{f} is readable here: its keys would be the agents' too")
        except OSError:
            pass
    # Files mounted into the sandbox that carry a publishing credential:
    # environment stripping does not reach a token written into a `.env`.
    from harness.runtime.credentials import credentials_in_sandbox_files
    problems += [f"publishing credential readable here: {why}"
                 for why in credentials_in_sandbox_files([Path.cwd()])]
    problems += [f"publishing credential readable here: {why}" for why in _clone_credentials()]
    # The tickets folder shows this command's own records and nothing else
    # (harness.runtime.record_scope): checked from in here, like the rest.
    from harness.runtime import record_scope

    scope = record_scope.current()
    if scope is not None:
        problems += record_scope.visible_problems(scope)
    return problems


# Returns a problem for each managed clone (<clones_root>/*/*/.git/config) whose config
# carries a token shape, an extraheader, or a user:password in an https URL. Clones are
# mounted read-only, so a token there would be readable inside.
def _clone_credentials() -> list[str]:
    from harness.paths import clones_root
    from harness.runtime.credentials import TOKEN_SHAPE

    out = []
    root = clones_root()
    if not root.is_dir():
        return out
    for cfg in root.glob("*/*/.git/config"):
        try:
            text = cfg.read_text(errors="replace")
        except OSError:
            continue
        if TOKEN_SHAPE.search(text) or "extraheader" in text.lower() or \
                re.search(r"https://[^/\s]+:[^@\s]+@", text):
            out.append(f"{cfg} carries a credential")
    return out


# --------------------------------------------------------------------------
# Outside: build the sandbox and supervise it
# --------------------------------------------------------------------------

# The host paths a sandbox shows, built by binds_for and turned into mounts by _plan:
# read_only, writable, masked (files shown empty), hidden (folders shown as an empty
# tmpfs) and views (a host path shown at another place). Only a description: nothing
# is mounted until bwrap_argv runs.
@dataclass
class Binds:

    read_only: list[Path] = field(default_factory=list)
    writable: list[Path] = field(default_factory=list)
    # Files replaced by an empty one inside: secrets that live in a directory
    # the run must otherwise read.
    masked: list[Path] = field(default_factory=list)
    # Directories replaced by an empty tmpfs inside, where a bind of a parent
    # (the checkout, which holds <checkout>/haskap-data) or a place outside
    # the home directory would otherwise show them: Haskap's data root,
    # settings and state. What the run needs inside them is bound back over
    # the empty directory (bwrap_argv).
    hidden: list[Path] = field(default_factory=list)
    # ``(source, destination, writable)``: a host directory or file shown at
    # another place, mounted after everything above (shortest destination
    # first). The tickets folder is one: a view holding the command's own
    # records only (harness.runtime.record_scope).
    views: list[tuple[Path, Path, bool]] = field(default_factory=list)
    # The run's shared places that agents' tools may not read, besides their own place
    # beneath them (AGENT_HIDE_ENV, agent_scope()): every writable place, the runs and
    # archive roots, the record views and the private /tmp; and what stays readable
    # beneath them (AGENT_READ_ENV): the read-only binds but the runs of the lineage (the
    # checkout, the interpreter, the toolchains, the repository).
    agent_hidden: list[Path] = field(default_factory=list)
    agent_readable: list[Path] = field(default_factory=list)

    # Adds each non-empty path to read_only in both spellings, absolute and resolved: a
    # venv's interpreter is a symlink into a directory that is itself a symlink (uv's
    # cpython-3.12-... to cpython-3.12.14-...), and inside an empty home the unresolved
    # spelling does not exist unless it is bound too.
    def add_ro(self, *paths: Path | str | None) -> None:
        for p in paths:
            if p:
                self.read_only += list({Path(os.path.abspath(p)), Path(p).resolve()})

    # Adds each non-empty path to writable in both spellings (absolute and resolved).
    def add_rw(self, *paths: Path | str | None) -> None:
        for p in paths:
            if p:
                self.writable += list({Path(os.path.abspath(p)), Path(p).resolve()})


# Adds, read-only, what this interpreter needs to start inside: sys.prefix,
# sys.base_prefix, the real executable's install root, and the parent of the "home"
# that pyvenv.cfg records (the symlink spelling its bin/python points through).
# Returns: b, changed in place.
def add_interpreter(b: Binds) -> Binds:
    b.add_ro(Path(sys.prefix), Path(sys.base_prefix),
             Path(os.path.realpath(sys.executable)).parent.parent)
    cfg = Path(sys.prefix) / "pyvenv.cfg"
    if cfg.exists():
        for line in cfg.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home" and value.strip():
                b.add_ro(Path(value.strip()).parent)
    return b


# Returns the directories an unscoped sandbox mounts writable: the runs, worktree,
# archive, copy, snapshot and project roots, <checkout>/.scratch when it exists, and
# tickets_root when given. Anything under them (a run's records included) is
# agent-controlled: a host process must not treat a path found there as the harness's own.
def writable_roots(config, *, harness_root: Path,
                   tickets_root: Path | None = None) -> list[Path]:
    # The snapshot root too: reviewers' snapshots are built there. A relative
    # one lands in the private /tmp, but an absolute one would be read-only
    # inside and every review would fail with EROFS. (Each reviewer's tools may
    # still write only their own snapshot: see harness.agents.roles.writable_for.)
    rw = [Path(config.runs_root), Path(config.worktree_root),
          Path(config.resolved_archive_root), Path(config.resolved_copy_root),
          Path(config.resolved_snapshot_root),
          *(p for p in (harness_root / ".scratch",) if p.exists())]
    if tickets_root is not None:
        rw.append(Path(tickets_root))
    rw.append(Path(config.resolved_project_root))
    return rw


# Returns the dotenv files (credentials.dotenv_files_in: top-level .env*, .envrc, not
# .env.example, not symlinks) of the checkout, the target repository and every managed
# clone, in both spellings of each folder, for mount_plan to show as empty files. They may
# hold a person's secrets, and those folders are mounted; the working copy is made from
# tracked files and never needs them. Deeper secret-like files: untracked_secret_files.
def masked_secret_files(harness_root: Path, repo: Path) -> list[Path]:
    from harness.paths import clones_root
    from harness.runtime.credentials import dotenv_files_in

    roots = [Path(harness_root), Path(repo)]
    clones = clones_root()
    if clones.is_dir():
        roots += [p for owner in clones.iterdir() if owner.is_dir() for p in owner.iterdir()]
    out: list[Path] = []
    for root in roots:
        real = root.expanduser().resolve()
        for f in dotenv_files_in(real):
            out += _in_both(root, f.relative_to(real))
    return out


# Returns rel beneath root as written (made absolute) and beneath root resolved: a folder
# reached through a link the sandbox does not show is mounted under both spellings.
def _in_both(root: Path, rel: Path | str) -> list[Path]:
    root = Path(root).expanduser()
    return list({Path(os.path.abspath(root)) / rel, root.resolve() / rel})


# Returns the regular files in repo that git does not track (untracked and ignored) whose
# path matches one of patterns (gitignore-style, as the gate's secret_paths: matched with
# harness.decide.gate.denylisted_paths), in both spellings of repo, for mount_plan to show
# as empty files. The working copy is made from tracked files, so nothing a run does needs
# them; a tracked match is left as it is (it is in the working copy anyway, and an empty
# file there would read as a change to git in the original). Links are not masked (a bind
# over one would follow it).
# Inputs: keep are places the sandbox runs from (the checkout, the interpreter): a
#   repository that holds one (Haskap working on its own checkout, whose untracked files
#   are its environment) gets no masks.
# Errors: none: when git cannot list them (not a repository, a failure, a timeout) every
#   match under repo is masked, found by walking it without following links or entering .git.
def untracked_secret_files(repo: Path, patterns: Iterable[str],
                           keep: Iterable[Path | str] = ()) -> list[Path]:
    from harness.checks.gate import denylisted_paths
    from harness.runtime import host_git

    patterns = [p for p in patterns if p.strip()]
    real = Path(repo).expanduser().resolve()
    kept = [Path(k).resolve() for k in keep]
    if not patterns or not real.is_dir() or any(_under(k, real) for k in kept):
        return []
    # A pathspec per pattern that lists at least what the pattern matches (one with
    # no "/" matches at any depth there, as in the gate), then the gate's own match.
    specs = [":(glob,icase)" + (p if "/" in p.rstrip("/") else "**/" + p) for p in patterns]
    names: list[str] | None = None
    try:
        proc = host_git.run(real, "ls-files", "-z", "--others", "--", *specs, timeout=60,
                            binary=True)
        if proc.returncode == 0:
            names = [n.decode("utf-8", "surrogateescape") for n in proc.stdout.split(b"\0") if n]
    except (OSError, subprocess.SubprocessError, ValueError):
        names = None
    if names is None:
        names = []
        for top, dirs, files in os.walk(real):
            dirs[:] = [d for d in dirs if d != ".git"]
            names += [os.path.relpath(os.path.join(top, f), real) for f in files]
    out: list[Path] = []
    for rel, _pattern in denylisted_paths(names, patterns):
        f = real / rel
        if f.is_file() and not f.is_symlink():
            out += _in_both(Path(repo), rel)
    return out


# Adds to hidden Haskap's own data, settings, state and cache folders, its home, and the
# checkout's <checkout>/haskap-data when it exists (even when this process uses another
# root), in both spellings.
# Returns: b, changed in place.
# Under a home they are hidden by its tmpfs anyway; elsewhere (inside the checkout's
# read-only bind) mount_plan shows them as an empty tmpfs, and only what the run needs
# is bound back over it.
def hide_haskap_places(b: Binds) -> Binds:
    from harness import paths

    places = [paths.data_dir(), paths.config_dir(), paths.state_dir(), paths.cache_dir()]
    home = getattr(paths, "haskap_home", None)      # <checkout>/haskap-data (harness.paths)
    if home is not None:
        places.append(home())
    # The checkout's own data folder too, whatever root this process uses: a
    # Haskap started from the checkout with another root (the demo, a test, a
    # custom HASKAP_HOME) binds the checkout read-only, which would otherwise
    # show the person's <checkout>/haskap-data (provider keys, the GitHub token,
    # their files and runs) inside its agents' sandboxes.
    default = paths.default_home()
    if default is not None and default.exists():
        places.append(default)
    if sys.platform == "darwin":
        # Hide app stores even when the person selected HOME or another broad
        # checkout. Explicitly granted own records and the Python installation
        # remain accessible through the policy's narrower carve-outs.
        for home in homes():
            places += [home / "Library" / "Application Support" / "Haskap",
                       home / "Library" / "Application Support" / "Haskap Native"]
    for p in places:
        b.hidden += list({Path(os.path.abspath(p)), Path(p).resolve()})
    return b


# The id of the run a sandbox was made for, handed to the command inside: the
# sandbox mounts that run's own record directories writable and no others.
RUN_ID_ENV = "HASKAP_SANDBOX_RUN_ID"


# Builds the Binds a command's sandbox gets from its config.
# Returns: The Binds: the checkout, the interpreter and the toolchains read-only;
#   Haskap's places hidden; the target repository read-only (unless a scoped command
#   names the projects root itself); the managed clones read-only, or hidden when
#   scoped; the dotenv files masked, and the untracked files matching the config's
#   gate.secret_paths (the defaults without one) in the target repository and in the
#   clones shown; extra_ro read-only; and the writable set below.
# Side effects: Creates every writable directory (a bind needs a target), and the runs
#   and archive roots when they are hidden; runs git ls-files in the target repository
#   and the clones shown (untracked_secret_files).
# Unscoped (records None): writable_roots and extra_rw. Scoped (records, a
# record_scope.View): only extra_rw and own are writable, the shared roots (copies,
# worktrees, snapshots, projects) are hidden, and records.mount adds the tickets view.
# With run_id or scoped: the runs and archive roots are hidden; read_runs (a resume's
# lineage) directly under either are bound back read-only; with run_id, its own
# directory in each is writable, with the claims folder (scoped: only the delegation
# tree's, delegation_root or run_id). A confined process can change the mode of a file
# it cannot write (Landlock does not govern metadata), so only a read-only mount keeps
# another run's records unchanged (EROFS).
def binds_for(config, *, harness_root: Path, extra_rw: Iterable[Path] = (),
              extra_ro: Iterable[Path] = (), tickets_root: Path | None = None,
              run_id: str | None = None, read_runs: Iterable[Path] = (),
              records=None, own: Iterable[Path] = (), delegation_root: str = "") -> Binds:
    from harness.paths import clones_root
    from harness.runtime import toolchains
    from harness.sources import library as source_library

    b = Binds()
    b.add_ro(harness_root)
    add_interpreter(b)
    hide_haskap_places(b)
    toolchains.bind(b)
    for mounted in source_library.mounts():
        b.add_ro(Path(mounted["path"]).parent)
    scoped = records is not None
    repo = Path(config.repo_path).expanduser()
    # A greenfield command that has no project of its own names the projects
    # root itself as its repository: not every project's code.
    shown = repo.exists() and not (scoped and _same_dir(repo, config.resolved_project_root))
    if shown:
        b.add_ro(repo)
    if clones_root().exists():
        if scoped:
            b.hidden += _spellings(clones_root())
        else:
            b.add_ro(clones_root())
    b.masked += masked_secret_files(harness_root, repo)
    # Secret-like files a person keeps untracked in the repository (a key under
    # certs/, a dotenv file below the top level), and in the managed clones when
    # they are shown: never part of the working copy.
    secrets = getattr(getattr(config, "gate", None), "secret_paths", None)
    if secrets is None:
        from harness.config import GateConfig

        secrets = GateConfig().secret_paths
    run_from = [harness_root, Path(sys.prefix), Path(sys.base_prefix)]
    if shown:
        b.masked += untracked_secret_files(repo, secrets, keep=run_from)
    if clones_root().is_dir() and not scoped:
        for owner in (p for p in clones_root().iterdir() if p.is_dir()):
            for clone in (p for p in owner.iterdir() if p.is_dir() and not _same_dir(p, repo)):
                b.masked += untracked_secret_files(clone, secrets, keep=run_from)
    for p in extra_ro:
        b.add_ro(p)
    if scoped:
        rw = [*extra_rw, *own]
        from harness.runtime import repo_copy

        for shared in shared_roots(config):
            if shared.is_dir():
                b.hidden += _spellings(shared)
                # Its pytest boundary shown over the hiding, so a copy's tests stop there
                # as outside (repo_copy.PYTEST_BOUNDARY).
                b.add_ro(repo_copy.pytest_boundary(shared))
        records.mount(b)
    else:
        rw = [*writable_roots(config, harness_root=harness_root, tickets_root=tickets_root),
              *extra_rw]
    if run_id or scoped:
        runs, archive = Path(config.runs_root), Path(config.resolved_archive_root)
        rw = [p for p in rw if p not in (runs, archive)]
        read_runs = [Path(d) for d in read_runs]
        for shared in (runs, archive):
            shared = shared.expanduser()
            shared.mkdir(parents=True, exist_ok=True)
            b.hidden += list({Path(os.path.abspath(shared)), shared.resolve()})
            # A run of the lineage is mounted where it is, in either root only.
            for d in read_runs:
                if _same_dir(d.parent, shared) and d.name not in (".", "..") and d.is_dir():
                    b.add_ro(shared / d.name)
        if run_id:
            rw += [runs / run_id, archive / run_id]
            rw.append(runs / "claims" / "delegation" / (delegation_root or run_id) if scoped
                      else runs / "claims")
    for p in rw:
        p = p.expanduser()
        p.mkdir(parents=True, exist_ok=True)
        b.add_rw(p)
    hide = [*rw, Path("/tmp"), *(dest for _src, dest, _w in b.views)]
    records = [Path(config.runs_root), Path(config.resolved_archive_root)]
    if run_id or scoped:
        hide += records
    b.agent_hidden = list(dict.fromkeys(q for p in hide for q in _spellings(p.expanduser())))
    roots = [q for p in records for q in _spellings(p.expanduser())]
    b.agent_readable = list(dict.fromkeys(
        p for p in b.read_only if not any(p == r or p.is_relative_to(r) for r in roots)))
    return b


# Returns p as written (made absolute) and resolved, without duplicates.
def _spellings(p: Path) -> list[Path]:
    return list({Path(os.path.abspath(p)), Path(p).resolve()})


# Whether a and b (b with ~ expanded) resolve to the same path; False on OSError.
def _same_dir(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).expanduser().resolve()
    except OSError:
        return False


# Returns the roots every run's work shares (copies, worktrees, snapshots, projects),
# with ~ expanded: binds_for hides them for a scoped command and binds back its own part.
def shared_roots(config) -> list[Path]:
    return [Path(p).expanduser() for p in (
        config.resolved_copy_root, config.worktree_root, config.resolved_snapshot_root,
        config.resolved_project_root) if p]


# Returns the directories of run_id and the runs it continues, nearest first, in the runs
# folder or the archive: what a resume of it reads inside (harness.record.lineage.of).
def lineage(runs_root: Path, run_id: str) -> list[Path]:
    from harness.record import lineage as _lineage

    return _lineage.of(runs_root, run_id)


# Returns GIT_AUTHOR_* and GIT_COMMITTER_* names and emails for the sandbox, so commits
# inside work without ~/.gitconfig: an exported variable first, then the host's global
# git config, then "haskap" / "haskap@localhost". Those commits are the run's internal
# candidate commits, never published as they are: the commit Haskap publishes is made anew,
# by the connected GitHub account (harness.github.identity).
# Side effects: Runs "git config --global" twice.
def _git_identity() -> dict[str, str]:
    out: dict[str, str] = {}
    for key, names in (("user.name", ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")),
                       ("user.email", ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"))):
        v = subprocess.run(["git", "config", "--global", key], capture_output=True,
                           text=True, check=False, env=subprocess_env()).stdout.strip()
        v = v or ("haskap" if key == "user.name" else "haskap@localhost")
        for n in names:
            out.setdefault(n, os.environ.get(n) or v)
    return out


EMPTY_FILE = "<empty file>"


# Whether p is root or lies beneath it (path components, no resolution).
def _under(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


# Whether host path p is visible inside, given the mounts in the order they are made as
# (path, shows the host's content): the last one at or above p decides; True when none is.
def _shown(p: Path, layers: list[tuple[Path, bool]]) -> bool:
    shown = True
    for root, shows in layers:
        if _under(p, root):
            shown = shows
    return shown


# Returns where a bind of host path p is mounted: p itself, or p resolved when the first
# symbolic link on its way is shown inside (as with the whole-root fallback).
# bwrap mounts after leaving the host's root, where an absolute link (uv's
# cpython-3.12-linux-x86_64-gnu pointing into the home) leads nowhere and the sandbox
# would not start; inside, the shown link leads to the mount all the same. Where the
# way is not shown (under the empty home), bwrap makes it of directories.
def _bind_dest(p: Path, layers: list[tuple[Path, bool]]) -> Path:
    cur = Path("/")
    for part in p.parts[1:]:
        cur = cur / part
        if cur.is_symlink():
            return Path(os.path.realpath(p)) if _shown(cur, layers) else p
    return p


# The links the sandbox does not show on the way to a place it binds as written, as a JSON
# list of [link, the link resolved] set by bwrap_argv: inside, that spelling is made of
# plain folders, and host_spelling turns a path under it back into the host's.
SPELLINGS_ENV = "HASKAP_SANDBOX_SPELLINGS"
# Set inside: Binds.agent_hidden and Binds.agent_readable, os.pathsep-separated
# (agent_scope()).
AGENT_HIDE_ENV = "HASKAP_SANDBOX_AGENT_HIDDEN"
AGENT_READ_ENV = "HASKAP_SANDBOX_AGENT_READABLE"


# Returns: The places inside this sandbox agents' tools may not read (agent_scope()'s first
#   part); [] outside a sandbox.
def agent_hidden() -> list[str]:
    return agent_scope()[0]


# Returns: (hidden, readable) inside this sandbox for agents' tools (confine.command's hidden
#   and readable): the places they may not read (Binds.agent_hidden) and what stays
#   readable beneath them (Binds.agent_readable); ([], []) outside a sandbox. The run's own
#   Python environment folder is not hidden as a whole: only its scratch (every call's own)
#   and candidates (each candidate's environment) folders are, so the interpreter and
#   packages every call uses stay readable.
def agent_scope() -> tuple[list[str], list[str]]:
    raw = [p for p in os.environ.get(AGENT_HIDE_ENV, "").split(os.pathsep) if p]
    if not raw:
        return [], []
    from harness.runtime import run_python

    rp = run_python.given()
    places = {str(rp.place), os.path.realpath(rp.place)} if rp is not None else set()
    out: list[str] = []
    for p in raw:
        out += [os.path.join(p, "scratch"), os.path.join(p, "candidates")] if p in places else [p]
    keep = [p for p in os.environ.get(AGENT_READ_ENV, "").split(os.pathsep) if p]
    return list(dict.fromkeys(out)), keep


# Returns the [link, resolved] pairs for SPELLINGS_ENV: for each bind mounted at its
# source as written (ops from mount_plan), the first symbolic link on its way, when there
# is one.
def _hidden_links(ops: Iterable[tuple[str, str, str]]) -> list[list[str]]:
    out: list[list[str]] = []
    for op, src, dest in ops:
        if op not in ("--bind", "--ro-bind") or src != dest or not os.path.isabs(src):
            continue
        cur = Path("/")
        for part in Path(src).parts[1:]:
            cur = cur / part
            if cur.is_symlink():
                pair = [str(cur), os.path.realpath(cur)]
                if pair not in out:
                    out.append(pair)
                break
    return out


# Returns path, made absolute, as the host spells it: inside the sandbox (MARKER set), a
# path beneath a link of SPELLINGS_ENV (the longest that fits) has that link replaced by
# what it resolves to, so a name derived from the resolved path (repo_copy.key_for) and a
# place the supervisor bound under its resolved spelling are the host's. Unchanged
# outside the sandbox, or when no link fits or the variable cannot be read.
def host_spelling(path: Path | str) -> Path:
    p = os.path.abspath(os.path.expanduser(str(path)))
    if os.environ.get(MARKER) != "1":
        return Path(p)
    try:
        pairs = json.loads(os.environ.get(SPELLINGS_ENV) or "[]")
    except ValueError:
        return Path(p)
    best: tuple[str, str] | None = None
    for pair in pairs if isinstance(pairs, list) else []:
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
            continue
        link, real = pair
        if (p == link or p.startswith(link.rstrip("/") + "/")) and (
                best is None or len(link) > len(best[0])):
            best = (link, real)
    return Path(p) if best is None else Path(best[1] + p[len(best[0]):])


# Returns the (bwrap option, source, destination) mounts bwrap_argv makes for binds (_plan).
def mount_plan(binds: Binds, *, home: Path, run_user: Path | None = None, view=None
               ) -> list[tuple[str, str, str]]:
    return _plan(binds, home=home, run_user=run_user, view=view)[0]


# Plans the mounts made over the host view (view, default host_view.view()), the empty
# homes, /run/user and the private /tmp.
# Returns: (ops, layers): ops as (bwrap option, source, destination) in order; layers
#   as (path, shows host content), for _shown.
# Order: 1. read-only binds outside every hidden folder, shortest first; 2. each hidden
# folder still shown, as an empty tmpfs; 3. read-only binds inside them; 4. writable
# binds, shortest first, so runs/ inside the read-only checkout is writable; 5. views,
# outer first; then the empty tmpfs folders remounted read-only; 6. last, the masked
# files as an empty file, and every secret_paths entry still shown as an empty file or
# an empty read-only tmpfs. Every op hides something or binds a path the caller named;
# verify checks the result from inside.
def _plan(binds: Binds, *, home: Path, run_user: Path | None = None, view=None
          ) -> tuple[list[tuple[str, str, str]], list[tuple[Path, bool]]]:
    from harness.runtime import host_view

    view = view if view is not None else host_view.view()
    # Nothing of the host is shown but what the view names: a hidden
    # directory or a secret elsewhere needs no mask, it is not there.
    layers: list[tuple[Path, bool]] = [*host_view.layers(view),
                                       (Path("/tmp"), False),
                                       *((h, False) for h in sorted({home, *homes()},
                                                                    key=lambda x: len(str(x))))]
    if run_user is not None:
        layers.append((run_user, False))
    ops: list[tuple[str, str, str]] = []

    # Appends one mount to ops (source defaults to p) and its effect to layers.
    def add(op: str, p: Path, shows: bool, src: str | None = None) -> None:
        ops.append((op, src if src is not None else str(p), str(p)))
        layers.append((p, shows))

    hidden = sorted({p for p in binds.hidden if p.is_dir() and str(p) != "/"},
                    key=lambda x: len(str(x)))
    ro = sorted({p for p in binds.read_only if p.exists() and str(p) != "/"},
                key=lambda x: len(str(x)))
    outer = [p for p in ro if not any(_under(p, h) and p != h for h in hidden)]
    for p in outer:
        add("--ro-bind", _bind_dest(p, layers), True, src=str(p))
    for h in hidden:
        if _shown(h, layers):
            add("--tmpfs", h, False)
    for p in ro:
        if p not in outer:
            add("--ro-bind", _bind_dest(p, layers), True, src=str(p))
    for p in sorted({p for p in binds.writable if p.exists() and str(p) != "/"},
                    key=lambda x: len(str(x))):
        add("--bind", _bind_dest(p, layers), True, src=str(p))
    # Views: each source shown at its destination, outer first, so a record
    # bound into the view (a conversation's attachment) is mounted over it.
    for src, dest, rw in sorted({(Path(s), Path(d), bool(w)) for s, d, w in binds.views
                                 if Path(s).exists() and str(d) != "/"},
                                key=lambda v: (len(str(v[1])), str(v[1]))):
        add("--bind" if rw else "--ro-bind", dest, True, src=str(src))
    # The empty directories read-only once what is bound back has its mount
    # point: nothing can be put there to be taken for Haskap's own.
    for op, _src, dest in list(ops):
        if op == "--tmpfs":
            ops.append(("--remount-ro", "", dest))
    # An empty regular file (a device node cannot be opened on bwrap's nodev
    # mounts), made by bwrap_argv beside the private /tmp on the host, where
    # the sandbox does not see it.
    for p in sorted({p for p in binds.masked if p.is_file()}):
        add("--ro-bind", p, False, src=EMPTY_FILE)
    done = {Path(d) for _, _, d in ops if d}
    for p in sorted({Path(os.path.realpath(s)) for s in secret_paths()}, key=lambda x: len(str(x))):
        if p in done or not os.path.lexists(p) or not _shown(p, layers):
            continue
        if p.is_dir():
            add("--tmpfs", p, False)
            ops.append(("--remount-ro", "", str(p)))
        elif p.is_file():
            add("--ro-bind", p, False, src=EMPTY_FILE)
        done.add(p)
    return ops, layers


# Whether path (resolved) would be visible inside a sandbox made from binds with the
# default host view, for a host process deciding where a secret may be kept.
def shown_inside(binds: Binds, path: Path | str) -> bool:
    if sys.platform == "darwin":
        from harness.runtime import macos_sandbox
        return macos_sandbox.shown_inside(binds, path)
    layers = _plan(binds, home=_home(), run_user=Path(f"/run/user/{os.getuid()}"))[1]
    return _shown(Path(os.path.realpath(path)), layers)


# Returns the PATH value reduced to the entries a sandbox from binds shows, never a snap's
# (confine_check.filter_path), and a note for each entry dropped. A command then resolves
# to an allow-listed place or not at all.
def path_inside(value: str, binds: Binds) -> tuple[str, list[str]]:
    if sys.platform == "darwin":
        from harness.runtime import macos_sandbox, macos_seatbelt
        system = [Path(p).resolve() for p in macos_seatbelt.default_readable()]
        kept, notes = [], []
        for entry in value.split(os.pathsep):
            p = Path(entry).resolve()
            if macos_sandbox.shown_inside(binds, p) or any(p == r or p.is_relative_to(r) for r in system):
                kept.append(entry)
            else:
                notes.append(f"{entry}: outside the native workflow view")
        return os.pathsep.join(kept), notes
    from harness.runtime import confine_check

    layers = _plan(binds, home=_home(), run_user=Path(f"/run/user/{os.getuid()}"))[1]
    kept, notes = confine_check.filter_path(value.split(os.pathsep),
                                            lambda p: _shown(p, layers))
    return os.pathsep.join(kept), notes


# Returns a copy of env with PATH reduced by path_inside and the dropped entries' notes,
# as JSON, in confine_check.PATH_NOTES_ENV.
def _path_shown(env: dict[str, str], binds: Binds) -> dict[str, str]:
    from harness.runtime import confine_check

    path, dropped = path_inside(env.get("PATH", ""), binds)
    return {**env, "PATH": path, confine_check.PATH_NOTES_ENV: json.dumps(dropped)}


# Builds the bwrap command line that runs argv in the sandbox binds describe, in cwd,
# with private_tmp as its /tmp.
# Inputs: network says whether the sandbox will share the host's network, and so only
#   whether the DNS resolver is shown: this argv never unshares the network (the
#   browser checks add --unshare-net themselves). info_fd receives bwrap's JSON with
#   the child's host pid.
# Returns: ["bwrap", options..., "--", *argv]: the host view, /dev, /proc,
#   --unshare-pid, --unshare-ipc, --die-with-parent, --new-session, the private /tmp,
#   each home and /run/user/<uid> as an empty tmpfs, the shown DAEMON_SOCKETS as
#   /dev/null, the mount_plan, the view sealed read-only, SCRUBBED_ENV unset, and the
#   git identity, VIEW_ENV, TMPDIR=/tmp, MARKER=1 and SPELLINGS_ENV set.
# Side effects: Writes the sandbox's passwd and group (host_view.identity_files) and,
#   when a file is masked, a 0400 empty file, all beside private_tmp; runs git config.
def bwrap_argv(argv: Sequence[str], binds: Binds, *, private_tmp: Path, cwd: Path,
               info_fd: int | None = None, network: bool = True) -> list[str]:
    from harness.runtime import host_view

    home = _home()
    uid = os.getuid()
    # The host's system places only (harness.runtime.host_view), with the
    # sandbox's own passwd and group beside its private /tmp, outside it.
    view = host_view.view(network=network, identity=host_view.identity_files(private_tmp))
    # --new-session: no controlling terminal inside, so nothing there can
    # push input into the terminal it was started from (TIOCSTI).
    cmd = ["bwrap", *host_view.args(view), "--dev", "/dev", "--proc", "/proc",
           "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session",
           "--bind", str(private_tmp), "/tmp"]
    # $HOME and the account's own home directory, when $HOME names another.
    for h in sorted({home, *homes()}, key=lambda x: len(str(x))):
        cmd += ["--tmpfs", str(h)]
    run_user = Path(f"/run/user/{uid}")
    if run_user.exists():
        cmd += ["--tmpfs", str(run_user)]
    seen: set[str] = set()
    for s in DAEMON_SOCKETS:
        real = os.path.realpath(s)
        if real in seen or not os.path.exists(real) or \
                not _shown(Path(real), host_view.layers(view)):
            continue
        seen.add(real)
        cmd += ["--ro-bind", "/dev/null", real]
    plan = mount_plan(binds, home=home, run_user=run_user, view=view)
    for op, src, dest in plan:
        if op == "--ro-bind" and src == EMPTY_FILE:
            empty = private_tmp.with_name(private_tmp.name + ".empty")
            empty.touch(mode=0o400, exist_ok=True)
            src = str(empty)
        cmd += [op, dest] if op in ("--tmpfs", "--remount-ro") else [op, src, dest]
    for name in SCRUBBED_ENV:
        cmd += ["--unsetenv", name]
    for k, v in _git_identity().items():
        cmd += ["--setenv", k, v]
    # /tmp is the run's own private directory; a TMPDIR inherited from the
    # host would point into the hidden home or the host's /tmp elsewhere.
    cmd += [*host_view.seal(view), "--setenv", host_view.VIEW_ENV, view.label]
    cmd += ["--setenv", "TMPDIR", "/tmp", "--setenv", MARKER, "1", "--chdir", str(cwd)]
    cmd += ["--setenv", SPELLINGS_ENV, json.dumps(_hidden_links(plan))]
    if binds.agent_hidden:
        cmd += ["--setenv", AGENT_HIDE_ENV, os.pathsep.join(str(p) for p in binds.agent_hidden),
                "--setenv", AGENT_READ_ENV,
                os.pathsep.join(str(p) for p in binds.agent_readable)]
    if info_fd is not None:
        cmd += ["--info-fd", str(info_fd)]
    return [*cmd, "--", *argv]


# The supervisor's short way to the run's private /tmp (``socket_alias``).
ALIAS_BASE = Path("/tmp")
ALIAS_PREFIX = "haskap-s-"


# Makes a short host path to private_tmp for the supervisor's socket addresses: a link
# "t" in a new /tmp/haskap-s-* directory (0700, from mkdtemp), claimed for tmp_sweep.
# Returns: The link's path.
# Side effects: Creates the directory and the link.
# An AF_UNIX address holds at most 107 bytes, and private_tmp is as deep as the
# temporary directory it was made in; through the alias the sockets bound there have
# one length wherever that is. Inside the sandbox /tmp is private_tmp itself.
def socket_alias(private_tmp: Path) -> Path:
    from harness.runtime import tmp_sweep

    d = Path(tempfile.mkdtemp(prefix=ALIAS_PREFIX, dir=ALIAS_BASE))
    tmp_sweep.claim(d)
    (d / "t").symlink_to(private_tmp, target_is_directory=True)
    return d / "t"


# Removes the alias link and its folder, then releases the folder's tmp_sweep claim;
# stops quietly when the folder cannot be removed.
def _drop_alias(alias: Path) -> None:
    from harness.runtime import tmp_sweep

    alias.unlink(missing_ok=True)
    try:
        alias.parent.rmdir()
    except OSError:
        return
    tmp_sweep.release(alias.parent)


# Runs argv in the sandbox binds describe and waits for it, staying on the host as its
# supervisor.
# Inputs: cwd (default the current directory) is added read-only when no bind covers it;
#   env_extra is handed in by name past without_secrets; services(alias) returns
#   (environment, stop) for a service the supervisor runs for the command.
# Returns: bwrap's exit code (Popen.wait).
# Errors: confine_check.ConfinementRefused when host_view.refusal refuses this host;
#   OSError through Popen and the file operations.
# Side effects: Sweeps abandoned temporary trees; makes the private /tmp and its alias;
#   starts the protected_fs service (and services); replaces the SIGTERM, SIGINT and
#   SIGHUP handlers while it runs; removes all of them at the end.
# bwrap does not forward signals, so the supervisor sends each stop to the sandboxed
# command itself (the child of the sandbox's init, whose host pid --info-fd reports);
# a stop that arrives before that pid is known is held, then delivered. bwrap is
# resolved on the harness's PATH before the sandbox environment is built, so a planted
# bwrap in <cwd>/.venv/bin is not run.
def run_supervised(argv: Sequence[str], binds: Binds, *, cwd: Path | None = None,
                   env_extra: dict[str, str] | None = None, services=None) -> int:
    if sys.platform == "darwin":
        from harness.runtime import macos_sandbox
        return macos_sandbox.run_supervised(argv, binds, cwd=cwd, env_extra=env_extra,
                                            services=services)
    cwd = (cwd or Path.cwd()).resolve()
    if cwd not in binds.writable and not any(cwd.is_relative_to(p) for p in
                                             binds.read_only + binds.writable):
        binds.add_ro(cwd)
    # Never a weaker sandbox than was chosen: a host whose places cannot be
    # narrowed, with no fallback declared, or a basic tool that is a snap.
    from harness.runtime import confine_check, host_view

    why = host_view.refusal()
    if why:
        raise confine_check.ConfinementRefused("run", [why])
    # What a killed supervisor left (its private /tmp: copies of candidate
    # trees), removed before this one makes its own (harness.runtime.tmp_sweep).
    from harness.runtime import tmp_sweep

    tmp_sweep.sweep()
    tmp_sweep.sweep(ALIAS_BASE, (ALIAS_PREFIX,))
    private_tmp = Path(tempfile.mkdtemp(prefix="haskap-sandbox-"))
    tmp_sweep.claim(private_tmp)
    alias = socket_alias(private_tmp)
    r, w = os.pipe()
    # Installed before anything starts: a stop that arrives before the child
    # is known is held, not the default "die now", which with
    # --die-with-parent would take the sandboxed run with it and leave no
    # record.
    state: dict = {"proc": None, "init": None, "pending": []}

    # Returns the host pid of the sandbox init's first child (the command), or None
    # while init is unknown or has no child.
    def command_pid() -> int | None:
        if state["init"] is None:
            return None
        try:
            kids = Path(f"/proc/{state['init']}/task/{state['init']}/children").read_text().split()
        except OSError:
            return None
        return int(kids[0]) if kids else None

    # Sends signum to the command, or to bwrap itself when the command is not found.
    def deliver(signum) -> None:
        pid = command_pid()
        if pid is not None:
            try:
                os.kill(pid, signum)
                return
            except ProcessLookupError:
                pass
        if state["proc"] is not None:
            state["proc"].send_signal(signum)

    # Signal handler: holds the signal until the init pid is known, else delivers it.
    def forward(signum, _frame):
        # Every stop reaches the command through here, Ctrl-C at a terminal
        # included: bubblewrap and the command are in sessions of their own,
        # so the terminal signals neither.
        if state["init"] is None:
            state["pending"].append(signum)     # delivered once the child is known
            return
        deliver(signum)

    previous = {s: signal.signal(s, forward) for s in (signal.SIGTERM, signal.SIGINT,
                                                       signal.SIGHUP)}
    # Services the supervisor runs for the sandboxed command, from outside it
    # (the browser broker): given the private /tmp (by its short alias), each
    # returns the environment that tells the command where to find it, and how to stop it.
    stop_service = None
    if services is not None:
        extra, stop_service = services(alias)
        env_extra = {**(env_extra or {}), **extra}
    # The task's protected inputs, made read-only inside by this supervisor
    # when the command asks, for every workspace in its writable places
    # (harness.runtime.protected_fs): only a process outside holds the rights.
    from harness.runtime import protected_fs

    protect_env, stop_protect = protected_fs.start_service(
        alias, lambda: state["init"], binds.writable)
    env_extra = {**(env_extra or {}), **protect_env}
    try:
        cmd = bwrap_argv(argv, binds, private_tmp=private_tmp, cwd=cwd, info_fd=w)
        # Resolved on the harness's own PATH before the environment below is
        # built: that one puts `<cwd>/.venv/bin` first, and Popen looks the
        # program up in it, so a planted `bwrap` there would run outside the sandbox.
        cmd[0] = shutil.which("bwrap", path=os.environ.get("PATH", "")) or cmd[0]
        from harness.runtime import toolchains

        # The declared toolchains, bound read-only by binds_for, on PATH; and
        # on it only what the sandbox shows (path_inside), the rest dropped
        # with why, which the run records (run_start.path_dropped).
        # Its own session: a Ctrl-C at the terminal would otherwise end
        # bubblewrap at once, and --die-with-parent the command with it.
        state["proc"] = proc = subprocess.Popen(cmd, pass_fds=(w,), env=_path_shown(
            toolchains.on_path({**without_secrets(subprocess_env(cwd=cwd)),
                                **(env_extra or {})}), binds), start_new_session=True)
        os.close(w)
        buf = b""
        while True:
            chunk = os.read(r, 4096)
            if not chunk:
                break
            buf += chunk
            try:
                state["init"] = json.loads(buf)["child-pid"]
                break
            except (ValueError, KeyError):
                continue
        if state["init"] is None:
            state["init"] = 0               # bwrap ended before reporting a child
        for signum in state["pending"]:
            deliver(signum)
        return proc.wait()
    finally:
        stop_protect()
        if stop_service is not None:
            stop_service()
        for s, h in previous.items():
            signal.signal(s, h)
        os.close(r)
        _drop_alias(alias)
        shutil.rmtree(private_tmp, ignore_errors=True)
        private_tmp.with_name(private_tmp.name + ".empty").unlink(missing_ok=True)
        for side in (".passwd", ".group"):
            private_tmp.with_name(private_tmp.name + side).unlink(missing_ok=True)
        if not private_tmp.exists():
            tmp_sweep.release(private_tmp)
