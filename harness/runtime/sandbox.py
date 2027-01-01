# harness/runtime/sandbox.py
# Purpose: What every sandbox keeps out of reach (secret_paths, DAEMON_SOCKETS, SCRUBBED_ENV), whether bubblewrap works here, and the jail of a catalog entry's build from source.
# Used by: harness.cli, harness.entries.own_programs, harness.entries.py_source_build,
#   harness.install, harness.machines.capabilities, harness.providers.chain and other modules.
# secret_paths lists the files and folders that hold or unlock credentials: the entries'
# jails, Haskap's confined checks and `harness sandbox-check` (which probes an entry's jail
# for them, harness.runtime.confine_check.jail_probe) all start from it. available says
# whether bubblewrap can make a namespace here (on macOS: whether the native Seatbelt
# boundary holds, harness.platform.macos.macos_sandbox). MARKER is set inside a sandbox Haskap
# made; it is an environment variable, so not proof.
# Binds and bwrap_argv make the jail of a catalog entry's build from source
# (harness.entries.py_source_build): the host's system places only
# (harness.runtime.host_view) over an empty read-only root, or the whole root read-only
# when the fallback HASKAP_SANDBOX_WHOLE_ROOT was declared; new PID and IPC namespaces, its
# own session, killed with its parent; every home and /run/user/<uid> an empty tmpfs; a
# private /tmp; the daemon sockets in DAEMON_SOCKETS shown as /dev/null; only the paths
# the build names bound in, and every secret_paths entry a bind would still show replaced
# by an empty file or an empty read-only tmpfs; SCRUBBED_ENV unset. The build adds
# --unshare-net. Linux only, with unprivileged user namespaces.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime.credentials import PUBLISHING_NAMES
from harness.runtime.run_env import subprocess_env

MARKER = "HASKAP_SANDBOX"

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
    except (ImportError, KeyError, OSError):   # (Windows has no password database: $HOME is it)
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
    from harness.entries.accounts import store_path as entry_accounts_path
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
    from harness.runtime.run_keys import store_path as run_keys_path

    out = [token_path(), token_path().parent, provider_keys_path(), subscriptions_path(),
           entry_accounts_path(), run_keys_path(),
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
        from harness.platform.macos import macos_sandbox
        return macos_sandbox.available()
    if not sys.platform.startswith("linux"):
        return False, "the sandbox uses Linux namespaces; this platform is not Linux"
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return False, "bubblewrap (bwrap) is not installed: install the `bubblewrap` package"
    probe = subprocess.run([bwrap, "--ro-bind", "/", "/", "--unshare-pid", "--dev", "/dev",
                            "--proc", "/proc", "true"], capture_output=True, text=True, encoding="utf-8", errors="replace",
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


# The host paths a source build's jail shows (harness.entries.py_source_build): read_only
# and writable, turned into mounts by mount_plan. Only a description: nothing is mounted
# until bwrap_argv runs.
@dataclass
class Binds:

    read_only: list[Path] = field(default_factory=list)
    writable: list[Path] = field(default_factory=list)

    # Adds each non-empty path to read_only in both spellings, absolute and resolved: a
    # venv's interpreter is a symlink into a directory that is itself a symlink (uv's
    # cpython-3.12-... to cpython-3.12.14-...), and inside an empty home the unresolved
    # spelling does not exist unless it is bound too.
    def add_ro(self, *paths: Path | str | None) -> None:
        for p in paths:
            if p:
                self.read_only += list({Path(os.path.abspath(p)), Path(p).resolve()})


# Returns GIT_AUTHOR_* and GIT_COMMITTER_* names and emails for the sandbox, so commits
# inside work without ~/.gitconfig: an exported variable first, then the host's global
# git config, then "haskap" / "haskap@localhost" (a build that commits, as some packages'
# build steps do, works without the person's git configuration). Only entries' builds run in
# this sandbox: what they commit is thrown away with their build folder.
# Side effects: Runs "git config --global" twice.
def _git_identity() -> dict[str, str]:
    out: dict[str, str] = {}
    for key, names in (("user.name", ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")),
                       ("user.email", ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"))):
        v = subprocess.run(["git", "config", "--global", key], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", check=False, env=subprocess_env()).stdout.strip()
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


# Plans the mounts made over the host view (view, default host_view.view()), the empty
# homes, /run/user and the private /tmp.
# Returns: The mounts as (bwrap option, source, destination), in order: 1. the read-only
#   binds, shortest first; 2. the writable binds, shortest first; 3. last, every
#   secret_paths entry a bind above still shows, as an empty file or an empty read-only
#   tmpfs. Every op hides something or binds a path the caller named.
def mount_plan(binds: Binds, *, home: Path, run_user: Path | None = None, view=None
               ) -> list[tuple[str, str, str]]:
    from harness.runtime import host_view

    view = view if view is not None else host_view.view()
    # Nothing of the host is shown but what the view names: a secret elsewhere needs no
    # mask, it is not there.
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

    for p in sorted({p for p in binds.read_only if p.exists() and str(p) != "/"},
                    key=lambda x: len(str(x))):
        add("--ro-bind", _bind_dest(p, layers), True, src=str(p))
    for p in sorted({p for p in binds.writable if p.exists() and str(p) != "/"},
                    key=lambda x: len(str(x))):
        add("--bind", _bind_dest(p, layers), True, src=str(p))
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
    return ops


# Builds the bwrap command line that runs argv in the sandbox binds describe, in cwd,
# with private_tmp as its /tmp.
# Inputs: network says whether the sandbox will share the host's network, and so only
#   whether the DNS resolver is shown: this argv never unshares the network (the
#   source build adds --unshare-net itself).
# Returns: ["bwrap", options..., "--", *argv]: the host view, /dev, /proc,
#   --unshare-pid, --unshare-ipc, --die-with-parent, --new-session, the private /tmp,
#   each home and /run/user/<uid> as an empty tmpfs, the shown DAEMON_SOCKETS as
#   /dev/null, the mount_plan, the view sealed read-only, SCRUBBED_ENV unset, and the
#   git identity, VIEW_ENV, TMPDIR=/tmp and MARKER=1 set.
# Side effects: Writes the sandbox's passwd and group (host_view.identity_files) and,
#   when a file is masked, a 0400 empty file, all beside private_tmp; runs git config.
# Errors: ValueError when private_tmp or a writable bind is under the toolchains' root (but an
#   entry's cache or staging folders) or holds it once files were shared
#   (harness.entries.shared_files.writable_refusal).
def bwrap_argv(argv: Sequence[str], binds: Binds, *, private_tmp: Path, cwd: Path,
               network: bool = True) -> list[str]:
    from harness.entries.shared_files import writable_refusal
    from harness.runtime import host_view, jail_tie

    # Nothing under the toolchains' root is writable but an entry's cache and staging folders,
    # nor a folder holding that root once installations share files (writable_refusal).
    for p in [private_tmp, *binds.writable]:
        why = writable_refusal(p)
        if why:
            raise ValueError(f"refused: {why}")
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
    cmd += [*jail_tie.bind(), *host_view.seal(view), "--setenv", host_view.VIEW_ENV, view.label]
    cmd += ["--setenv", "TMPDIR", "/tmp", "--setenv", MARKER, "1", "--chdir", str(cwd)]
    return [*cmd, "--", *jail_tie.started(argv)]
