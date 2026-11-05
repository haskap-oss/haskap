# harness/runtime/exec_hosts.py
# Purpose: Registers SSH execution hosts, pins their host keys and checks their readiness.
# Used by: harness.ui.server.
# Execution hosts: this computer, and SSH hosts registered from the Hosts page. An SSH
# host is a host name or IPv4 address, port, user and the path of a private key file on
# this computer. The key is not copied or stored (the registry keeps only its path) and
# never shown. When a host is added, this process reads the key file once to check that
# its first 64 bytes look like a private key; ssh-keygen and ssh read it otherwise. The
# file must resolve to a place under the home directory, which the sandbox replaces with
# an empty one, and, when the caller passes them (the UI server passes agent_roots), not
# inside a place agents can read. These checks run when the host is added and again
# before every Test connection and rescan (_key_now): a key file that fails them then (a
# symlink swapped to a key outside the home directory, for one) makes the host
# key_unusable, its shared connection is ended and nothing connects. ssh is given the path
# that check resolved.
# Host keys are pinned, never trusted on first use. Adding a host scans its keys and shows
# their fingerprints; nothing is trusted until a person confirms them (trust). Every
# connection runs with -F /dev/null, StrictHostKeyChecking=yes, this module's own
# known-hosts file (generated from the pinned keys only), no global known-hosts file and
# UpdateHostKeys=no, so a changed key stops the connection. Replacing a pinned key is a
# separate step: rescan shows the offered keys beside the pinned ones, then trust.
# Readiness is read over that connection (PROBE): which programs the host has, whether a
# run is working there, and when it last answered. A host that does not answer is
# "unreachable" as of the last attempt; the page cannot tell an unreachable host from one
# that is off. Ordinary runs execute on this computer; declared measurement commands can run
# on a saved SSH host through harness.compute (docs/compute.md).
# Every change to the registry is a read, change and write under one file lock (_locked),
# so two changes at once cannot undo each other (a removed host coming back, for one).
# No ssh outlives this process: ssh and ssh-keyscan get SIGKILL when the thread that
# started them ends (_dies_with_parent). The shared connection ssh keeps for a host (its
# ControlMaster, which does not inherit that) ends 5 seconds after its last use
# (ControlPersist), when the UI stops (close_all), when the host is removed or its pinned
# key replaced, and about 6 to 9 seconds after a host stops answering (keepalives).

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from harness.paths import APP, _xdg, config_dir
from harness.runtime.run_env import subprocess_env

_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                   r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")

# What a capability needs on a host, as programs on its PATH.
CAPABILITIES = {
    "bubblewrap": ["bwrap"],
    "git": ["git"],
    "python3": ["python3"],
    # The browser roles launch Google Chrome itself (Playwright's "chrome"
    # channel, specialists/browser_worker.py); Chromium does not do.
    "chrome": ["google-chrome", "google-chrome-stable"],
    "playwright": [],     # a Python package: checked by import
    "docker": ["docker"],
    "node": ["node"],     # here: the version config/toolchains.yaml declares
    "cad": [],            # here: Haskap's CAD tools, by their preflight
    "documents": [],      # here: Haskap's document readers, by their preflight
    "tectonic": [],       # here: Haskap's offline TeX engine and template cache
    "diagrams": [],       # here: Haskap's offline Graphviz and Mermaid tools
}
SETUP = {
    "bubblewrap": "Install bubblewrap (Ubuntu: sudo apt install bubblewrap).",
    "git": "Install git (Ubuntu: sudo apt install git).",
    "python3": "Install Python 3.12 or later.",
    "chrome": "Install Google Chrome (google.com/chrome) on this host; Chromium does not do.",
    "playwright": "In the Haskap checkout: ./setup.sh (Playwright is one of Haskap's "
                  "Python packages; it uses the installed Chrome and downloads no browser).",
    "docker": "Install Docker Engine and add your user to the docker group.",
    "node": "In the Haskap checkout: ./setup.sh install node (Node from nodejs.org, "
            "checked against the sha256 in config/toolchains.yaml).",
    "cad": "The CAD tools are missing from this installation: in the Haskap checkout, run "
           "./setup.sh to repair it.",
    "documents": "The document readers are missing from this installation: in the Haskap "
                 "checkout, run ./setup.sh to repair it.",
    "tectonic": "The offline TeX engine or templates are missing: in the Haskap checkout, run "
                "./setup.sh install writing to repair them.",
    "diagrams": "The offline diagram tools are missing: in the Haskap checkout, run "
                "./setup.sh install writing to repair them.",
}


# Raised for a host that cannot be added or used; the message is the reason shown on the
# page. A ValueError.
class HostError(ValueError):
    pass


# Returns the settings folder, creating it if missing and setting it to 0700.
# Errors: OSError through mkdir or chmod.
def _dir() -> Path:
    d = config_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns the host registry's path, <settings folder>/hosts.json.
def registry_path() -> Path:
    return config_dir() / "hosts.json"


# Returns the path of this module's known-hosts file, <settings folder>/known_hosts.
def known_hosts_path() -> Path:
    return config_dir() / "known_hosts"


# Returns the folder for ssh's connection-sharing sockets: $XDG_RUNTIME_DIR/haskap-ssh
# (~/.cache/haskap-ssh when unset), created and set to 0700.
# Errors: OSError through mkdir or chmod.
# Each socket there is a live authenticated session, hence 0700; the path is kept short
# because a socket path has a length limit.
def control_dir() -> Path:
    d = _xdg("XDG_RUNTIME_DIR", ".cache") / f"{APP}-ssh"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Writes text to path atomically with mode 0600 (temporary file in the same folder, then
# os.replace; not fsynced).
# Errors: OSError through _dir, mkstemp, write or replace; the temporary file is removed.
# Side effects: Creates the settings folder (0700) first.
def _write_private(path: Path, text: str) -> None:
    _dir()
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Returns the registered hosts: the dict entries of the registry's "hosts" list.
# Returns: [] when the registry is missing, unreadable, not JSON, or not a JSON object.
def load() -> list[dict]:
    try:
        raw = json.loads(registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    hosts = raw.get("hosts") if isinstance(raw, dict) else None
    return [h for h in hosts if isinstance(h, dict)] if isinstance(hosts, list) else []


# Context manager holding the registry's lock (flock on <settings folder>/hosts.lock, 0600)
# while a change reads, changes and writes the registry.
# Errors: OSError through _dir, open or flock.
@contextlib.contextmanager
def _locked():
    _dir()
    fd = os.open(config_dir() / "hosts.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Writes the registry, then regenerates the known-hosts file from every host's pinned key
# lines, both 0600.
# Errors: OSError through _write_private.
# The two writes are separate, not one atomic step.
def _save(hosts: list[dict]) -> None:
    _write_private(registry_path(), json.dumps({"version": 1, "hosts": hosts}, indent=1))
    # The known-hosts file is generated from what is pinned, never edited in
    # place: what is trusted is exactly the registry.
    lines = [p["line"] for h in hosts for p in h.get("pinned") or []]
    _write_private(known_hosts_path(), "".join(line.rstrip("\n") + "\n" for line in lines))


# Returns the registered host hid.
# Errors: HostError when there is none.
def get(hid: str) -> dict:
    h = next((x for x in load() if x["id"] == hid), None)
    if h is None:
        raise HostError(f"no host {hid!r}")
    return h


# Returns the minimal base environment for ssh, ssh-keygen and ssh-keyscan: PATH, HOME and
# LANG only, so no SSH_AUTH_SOCK, SSH_ASKPASS or DISPLAY reaches them.
def _base_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home()),
            "LANG": "C.UTF-8"}


# A HostError for an OpenSSH program that could not be started: a problem of this
# computer, not of the host or its key.
class _ToolMissing(HostError):
    pass


# Returns the HostError for an OpenSSH program (ssh, ssh-keygen) that could not be started,
# so the page says what is missing instead of failing the request.
def _cannot_run(program: str, exc: OSError) -> HostError:
    if isinstance(exc, FileNotFoundError):
        from harness import desktop_host

        if desktop_host.kind() == desktop_host.NATIVE_MACOS:
            # OpenSSH is part of macOS: nothing to install, so no "choose Install".
            return _ToolMissing(f"{program} was not found on this Mac. OpenSSH ships with "
                                f"macOS (/usr/bin/{program}), so check that it has not been "
                                "removed or blocked.")
        return _ToolMissing(desktop_host.say(
            f"{program} is not installed on the execution computer. Install the "
            "OpenSSH client (Ubuntu: sudo apt install openssh-client).", "install",
            f"{program} is not installed in the backend"))
    return _ToolMissing(f"{program} could not run: {exc.strerror or exc}")


# A wrapper that makes the program it execs receive SIGKILL when the thread that started
# it ends (PR_SET_PDEATHSIG, kept across exec; the pattern of
# harness.ui.server._DIE_WITH_PARENT). Each caller's thread waits for the child, so this
# fires when this process ends (killed or crashed) while the child runs. If this process
# is already gone before the setting took hold, nothing starts. A process the program
# forks (ssh's shared-connection master) does not inherit it.
_DIE_WITH_PARENT = (
    "import ctypes, os, signal, sys\n"
    "ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)\n"
    "if os.getppid() != int(sys.argv[1]):\n    sys.exit(1)\n"
    "os.execvp(sys.argv[2], sys.argv[2:])\n")


# Returns argv wrapped in _DIE_WITH_PARENT, run with this interpreter in isolated mode.
# Errors: FileNotFoundError when argv[0] is not on PATH (the wrapper would otherwise fail
#   after the start, where the caller cannot tell why).
def _dies_with_parent(argv: list[str]) -> list[str]:
    if not shutil.which(argv[0], path=_base_env()["PATH"]):
        raise FileNotFoundError(2, "No such file or directory", argv[0])
    return [sys.executable, "-I", "-S", "-c", _DIE_WITH_PARENT, str(os.getpid()), *argv]


# ------------------------------------------------------------------ validation

# Returns the places agents can read, where a host's key file must not be: the checkout,
# Haskap's data root, the managed clones, the target repository, and the working copies,
# worktrees, runs and snapshots roots of config.
def agent_roots(config) -> list[Path]:
    from harness.paths import clones_root, data_dir, harness_root

    return [harness_root(), data_dir(), clones_root(), Path(config.repo_path),
            config.resolved_copy_root, Path(config.worktree_root), Path(config.runs_root),
            config.resolved_snapshot_root]


# Checks the private key file text names.
# Inputs: text may start with ~; forbidden_roots are places the key must not be in.
# Returns: The path as given with ~ expanded, not resolved.
# Errors: HostError when the path is not absolute, does not exist, is not a file, does not
#   resolve under the home directory, resolves inside a forbidden root, ends in .pub, has
#   any group or other permission bit, cannot be read, has no "PRIVATE KEY" in its first
#   64 bytes, or ssh-keygen cannot derive its public key without a passphrase, cannot be
#   started (not installed, for one) or runs longer than 10 seconds.
# Side effects: Reads the whole file (only its first 64 bytes are inspected) and runs
#   ssh-keygen -y -P "" on it with the minimal environment; the derived public key is
#   discarded.
# All checks are on the resolved path, at this moment only.
def check_key_path(text: str, *, forbidden_roots: list[Path] = ()) -> Path:
    path = Path(os.path.expanduser((text or "").strip()))
    if not path.is_absolute():
        raise HostError("give the full path of the private key file, for example ~/.ssh/id_ed25519")
    try:
        real = path.resolve(strict=True)
    except OSError:
        raise HostError(f"{path} does not exist") from None
    if not real.is_file():
        raise HostError(f"{path} is not a file")
    home = Path.home().resolve()
    if home not in real.parents:
        raise HostError("the key must be under your home directory, which agents cannot see; "
                        f"{real} is outside it")
    for root in forbidden_roots:
        root = Path(root).resolve()
        if real == root or root in real.parents:
            raise HostError(f"the key must not be inside {root}, which agents can read")
    if real.suffix == ".pub":
        raise HostError("that is a public key; give the private key file beside it")
    mode = real.stat().st_mode & 0o777
    if mode & 0o077:
        raise HostError(f"{real} is readable by other users (mode {mode:o}); ssh refuses it. "
                        f"Run: chmod 600 {real}")
    try:
        head = real.read_bytes()[:64]
    except OSError as exc:
        raise HostError(f"{real} cannot be read: {exc.strerror}") from None
    if b"PRIVATE KEY" not in head:
        raise HostError(f"{real} does not look like a private key")
    # ssh-keygen reads it, not this process: with an empty passphrase it
    # derives the public key only when the private key has none.
    try:
        probe = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(real)], capture_output=True,
                               text=True, timeout=10, env=subprocess_env(base=_base_env()),
                               check=False)
    except OSError as exc:
        raise _cannot_run("ssh-keygen", exc) from None
    except subprocess.TimeoutExpired:
        raise HostError(f"ssh-keygen did not finish reading {real} in 10 seconds") from None
    if probe.returncode != 0:
        if "passphrase" in probe.stderr.lower():
            raise HostError("that key has a passphrase; hosts are checked without a prompt, so "
                            "use a key without one, kept only for this purpose")
        raise HostError(f"ssh-keygen cannot read {real} as a private key")
    return path


# Raises HostError unless host is a host name or dotted IPv4 address, port is an int from
# 1 to 65535, and user is a lowercase POSIX-style user name.
def _check_target(host: str, port: int, user: str) -> None:
    _check_address(host, port)
    if not _USER.match(user or ""):
        raise HostError(f"{user!r} is not a user name")


# Raises HostError unless host is a host name or dotted IPv4 address and port an int from
# 1 to 65535.
def _check_address(host: str, port: int) -> None:
    if not (isinstance(host, str) and (_HOST.match(host) or _IPV4.match(host))):
        raise HostError(f"{host!r} is not a host name or IPv4 address")
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        raise HostError("the port must be a number from 1 to 65535")


# ------------------------------------------------------------------ host keys

# Returns the host keys host offers now (ed25519, ecdsa, rsa) with their fingerprints.
# Returns: A list of {"type", "fingerprint", "line"}, line being the known-hosts line.
# Errors: HostError for a host or port _check_address refuses (a registry changed by hand
#   included), when ssh-keyscan or ssh-keygen cannot run or times out, or no key is offered.
# Side effects: Runs ssh-keyscan against host (after "--", so it is never read as an
#   option) and ssh-keygen -lf for each key.
# Not a verification: ssh-keyscan cannot tell this host from an impostor; that is why a
# person confirms the fingerprints.
def scan(host: str, port: int, timeout: int = 6) -> list[dict]:
    _check_address(host, port)
    try:
        out = subprocess.run(_dies_with_parent(["ssh-keyscan", "-p", str(port), "-T", str(timeout),
                                                "-t", "ed25519,ecdsa,rsa", "--", host]),
                             capture_output=True, text=True, timeout=timeout + 5, env=subprocess_env(base=_base_env()), check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HostError(f"could not scan {host}:{port}: {exc}") from None
    keys = []
    for line in out.stdout.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        try:
            fp = subprocess.run(["ssh-keygen", "-lf", "-"], input=line + "\n",
                                capture_output=True, text=True, timeout=10,
                                env=subprocess_env(base=_base_env()), check=False)
        except OSError as exc:
            raise _cannot_run("ssh-keygen", exc) from None
        except subprocess.TimeoutExpired:
            raise HostError(f"ssh-keygen did not read {host}:{port}'s key in 10 seconds") from None
        parts = fp.stdout.split()
        if fp.returncode == 0 and len(parts) >= 2:
            keys.append({"type": parts[-1].strip("()"), "fingerprint": parts[1], "line": line})
    if not keys:
        why = out.stderr.strip().splitlines()[-1:] or ["no keys were offered"]
        raise HostError(f"{host}:{port} offered no host key ({why[0]})")
    return keys


# Registers a host and scans its keys; nothing is trusted yet.
# Inputs: forbidden_roots as for check_key_path; label defaults to host, cut to 60
#   characters.
# Returns: describe() of the new entry.
# Errors: HostError through _check_target, check_key_path or scan.
# Side effects: Writes the registry and known-hosts file.
def add(label: str, host: str, port: int, user: str, key_path: str, *,
        forbidden_roots: list[Path] = ()) -> dict:
    _check_target(host, port, user)
    key = check_key_path(key_path, forbidden_roots=forbidden_roots)
    offered = scan(host, port)
    entry = {"id": "host-" + uuid.uuid4().hex[:8], "label": (label or host)[:60],
             "host": host, "port": port, "user": user, "key_path": str(key),
             "pinned": [], "offered": offered, "added_at": time.time(), "last": None}
    with _locked():
        _save([*load(), entry])
    return describe(entry)


# Applies change to host hid in the registry read now and writes it back, under the lock.
# Returns: describe() of the host after the change.
# Errors: HostError when there is no such host (it may have been removed meanwhile);
#   whatever change raises (nothing is written then).
def _update(hid: str, change) -> dict:
    with _locked():
        hosts = load()
        h = next((x for x in hosts if x["id"] == hid), None)
        if h is None:
            raise HostError(f"no host {hid!r}")
        change(h)
        _save(hosts)
        return describe(h)


# Pins the scanned keys whose fingerprints a person confirmed, and only those.
# Inputs: fingerprints must each be among the keys the last scan offered.
# Returns: describe() of the host.
# Errors: HostError for an unknown host, for an empty list, or when any fingerprint is not
#   one the scan found; through _close (nothing is pinned then).
# Side effects: Ends the host's shared connection, replaces every pinned key with the
#   chosen ones, clears the offered keys, and rewrites the registry and known-hosts file.
def trust(hid: str, fingerprints: list[str]) -> dict:
    # Pins the chosen keys on h, read under the lock.
    def pin(h: dict) -> None:
        offered = {k["fingerprint"]: k for k in h.get("offered") or []}
        chosen = [offered[f] for f in fingerprints if f in offered]
        if not chosen or len(chosen) != len(set(fingerprints)):
            raise HostError("confirm the fingerprints the scan showed; scan again if they "
                            "changed")
        _close(h)
        h["pinned"], h["offered"] = chosen, []
        h["pinned_at"] = time.time()

    return _update(hid, pin)


# Scans the host again, for a changed host key, and records what it offers now beside
# what is pinned; trusting a new key is a separate step (trust).
# Returns: describe() of the host.
# Inputs: forbidden_roots as for check_key_path (the UI server passes agent_roots).
# Errors: HostError for an unknown host, or when ssh-keygen cannot be started; through scan,
#   and through _close for a key file that fails.
# Side effects: Rewrites the registry. A key file that fails check_key_path now records
#   key_unusable (as test does) and nothing is scanned. The scan runs outside the lock;
#   its result is recorded only if the host is still registered with the same address.
def rescan(hid: str, *, forbidden_roots: list[Path] = ()) -> dict:
    h = get(hid)
    why, _ = _key_now(h, forbidden_roots)
    if why:
        return _key_refused(hid, h, why)
    offered = scan(h["host"], h["port"])

    # Records the offered keys on the host as it is now.
    def record(now: dict) -> None:
        if (now.get("host"), now.get("port")) != (h["host"], h["port"]):
            raise HostError("the host's address changed during the scan; scan again")
        now["offered"] = offered

    return _update(hid, record)


# Checks host h's key file again, as it is now (check_key_path).
# Returns: (None, the resolved path) when it passes, else (the reason, None).
# Errors: HostError when ssh-keygen cannot be started.
def _key_now(h: dict, forbidden_roots: list[Path]) -> tuple[str | None, Path | None]:
    try:
        return None, check_key_path(h["key_path"], forbidden_roots=forbidden_roots).resolve(strict=True)
    except _ToolMissing:
        raise
    except HostError as exc:
        return str(exc), None
    except OSError:
        return f"{h['key_path']} does not exist", None


# Ends host h's shared connection and records key_unusable with why as its last result.
# Returns: describe() of the host.
# Errors: HostError when the host was removed meanwhile; through _close (nothing is
#   recorded then).
def _key_refused(hid: str, h: dict, why: str) -> dict:
    _close(h)
    result = {"state": "key_unusable", "at": time.time(), "detail": "The key file cannot be used: " + why}

    # Records the refusal on the host as it is now.
    def record(now: dict) -> None:
        now["last"] = result

    return _update(hid, record)


# Ends every registered host's shared connection (ssh -O exit); the UI server calls it
# when it stops. A host whose ssh -O exit fails or runs past its limit is left to
# ControlPersist (5 seconds).
def close_all() -> None:
    for h in load():
        try:
            _close(h)
        except (OSError, HostError):
            pass


# Removes a host after ending its shared connection.
# Errors: HostError when the host is unknown; through _close (the host is kept then).
# Side effects: Runs ssh -O exit; rewrites the registry and known-hosts file.
def forget(hid: str) -> None:
    with _locked():
        hosts = load()
        h = next((x for x in hosts if x["id"] == hid), None)
        if h is None:
            raise HostError(f"no host {hid!r}")
        _close(h)
        _save([x for x in hosts if x["id"] != hid])


# ------------------------------------------------------------------ connecting

# Returns the ssh command line for host h running command.
# No config file, only this module's known-hosts file with strict checking and no host key
# updates, only the host's key file (IdentitiesOnly, no agent), BatchMode (no prompts), an
# 8 second connect timeout, keepalives every 3 seconds (2 missed end the connection), and
# a shared connection kept 5 seconds after its last use.
def _ssh_argv(h: dict, *command: str) -> list[str]:
    return ["ssh", "-F", "/dev/null", "-p", str(h["port"]), "-i", h["key_path"],
            "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts_path()}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none", "-o", "ServerAliveInterval=3",
            "-o", "ServerAliveCountMax=2", "-o", "ControlMaster=auto",
            "-o", f"ControlPath={control_dir()}/%C", "-o", "ControlPersist=5",
            # After "--", so a destination is never read as an option, even
            # from a registry changed by hand.
            "--", f"{h['user']}@{h['host']}", *command]


# Ends the host's shared ssh connection (ssh -O exit), so it cannot outlive a key change
# or a removal: host-key checks and authentication happen only when it starts.
# Does nothing when ssh is not installed; the exit status is not checked (no shared
# connection is not an error).
# Errors: HostError when ssh -O exit runs longer than CLOSE_SECONDS, so the caller changes
#   nothing while the old connection may still be open.
def _close(h: dict) -> None:
    if not shutil.which("ssh"):
        return
    try:
        subprocess.run(["ssh", "-F", "/dev/null", "-o", f"ControlPath={control_dir()}/%C",
                        "-p", str(h["port"]), "-O", "exit", "--", f"{h['user']}@{h['host']}"],
                       capture_output=True, timeout=CLOSE_SECONDS, env=subprocess_env(base=_base_env()),
                       check=False)
    except subprocess.TimeoutExpired:
        raise HostError(f"the shared ssh connection to {h['user']}@{h['host']} did not end within "
                        f"{CLOSE_SECONDS:g} seconds; nothing was changed. Try again") from None


# How long ssh -O exit may take before _close gives up.
CLOSE_SECONDS = 10.0


PROBE = ("printf 'os=%s\\n' \"$(uname -sr)\"; "
         "printf 'cpus=%s\\n' \"$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0)\"; "
         "printf 'memory_mb=%s\\n' \"$(awk '/^MemTotal:/{printf \"%d\", $2/1024}' /proc/meminfo 2>/dev/null)\"; "
         "if command -v nvidia-smi >/dev/null 2>&1; then "
         "printf 'gpu=%s\\n' \"$(nvidia-smi --query-gpu=name --format=csv,noheader | head -n1)\"; fi; "
         "for c in bwrap git python3 google-chrome google-chrome-stable docker node; do "
         "command -v \"$c\" >/dev/null 2>&1 && printf 'have=%s\\n' \"$c\"; done; "
         "python3 -c 'import playwright' >/dev/null 2>&1 && printf 'have=playwright\\n'; "
         "pgrep -f 'harness.cli (run|resume)' >/dev/null 2>&1 && printf 'busy=1\\n'; "
         "printf 'load=%s\\n' \"$(cut -d' ' -f1 /proc/loadavg 2>/dev/null)\"; true")


# Turns a failed connection's stderr into (state, sentence for the page).
# Returns: key_changed, not_trusted, auth_failed, unreachable, key_unusable, or failed with
#   the last stderr line (post-quantum warnings skipped), matched from OpenSSH's messages.
# A key file ssh could not load (removed, or made readable by others, after the host was
# added) is key_unusable even though the host then refuses the login: ssh had no key to
# offer, so adding a public key on the host would not help.
def classify(stderr: str, code: int) -> tuple[str, str]:
    e = stderr or ""
    unusable = ("Load key" in e or "bad permissions" in e or "UNPROTECTED PRIVATE KEY" in e
                or ("Identity file" in e and "not accessible" in e))
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in e or "has changed and you have requested strict checking" in e:
        m = re.search(r"The fingerprint for the (\S+) key sent by the remote host is\s+(\S+)", e)
        # ssh ends the sentence after the fingerprint with a period; a SHA256
        # fingerprint (unpadded base64) never ends in one.
        new = f" It now offers {m.group(1)} {m.group(2).rstrip('.')}." if m else ""
        return ("key_changed", "The host's key is not the one pinned, so nothing was sent." + new
                + " If you know why it changed, scan again and replace the pinned key.")
    if ("host key is known for" in e and "requested strict checking" in e) \
            or "Host key verification failed" in e:
        return ("not_trusted", "No pinned key matches this host. Scan it and confirm its fingerprint.")
    if "Permission denied" in e and not unusable:
        return ("auth_failed", ("The host refused the key. Add its public key to "
                                "~/.ssh/authorized_keys for that user on the host."))
    if "Connection refused" in e:
        return ("unreachable", "Nothing accepted SSH on that port (connection refused).")
    if "Could not resolve hostname" in e:
        return ("unreachable", "That host name does not resolve from the execution computer.")
    if "No route to host" in e or "Network is unreachable" in e:
        return ("unreachable", "There is no network route to that host.")
    if "timed out" in e or "not responding" in e:
        return ("unreachable", "The host did not answer in time.")
    if unusable:
        return ("key_unusable", "ssh could not use the key file; check that it exists and is mode 600.")
    last = [x for x in e.strip().splitlines() if x and "post-quantum" not in x.lower()][-1:] or [f"exit {code}"]
    return ("failed", f"The connection failed: {last[0][:200]}")


# Connects to a registered host with the pinned keys and runs PROBE.
# Inputs: needs are capabilities the page wants; missing ones are reported.
#   forbidden_roots as for check_key_path (the UI server passes agent_roots).
# Returns: describe() of the host with the result.
# Errors: HostError for an unknown host (one removed while the probe ran included), or when
#   ssh or ssh-keygen cannot be started (not installed, for one), or through _close for a
#   key file that fails; nothing is recorded then.
# Side effects: Checks the key file again first (_key_now): one that fails records
#   key_unusable, ends the shared connection and connects to nothing. Runs ssh (30 second
#   limit; a timeout counts as unreachable; killed if this process ends). Records the
#   result as the host's "last" (and "last_seen" when ready) and rewrites the registry
#   and known-hosts file. A host with no pinned key is not connected to.
def test(hid: str, needs: list[str] = (), *, forbidden_roots: list[Path] = ()) -> dict:
    h = get(hid)
    if not h.get("pinned"):
        result = {"state": "not_trusted", "at": time.time(),
                  "detail": "No key is pinned yet. Confirm the scanned fingerprints first."}
    else:
        why, key = _key_now(h, forbidden_roots)
        if why:
            return _key_refused(hid, h, why)
        try:
            p = subprocess.run(_dies_with_parent(_ssh_argv({**h, "key_path": str(key)}, PROBE)),
                               capture_output=True, text=True, timeout=30,
                               env=subprocess_env(base=_base_env()), check=False)
            code, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired:
            code, out, err = 255, "", "timed out"
        except OSError as exc:
            raise _cannot_run("ssh", exc) from None
        if code == 0 and "os=" in out:
            result = {"state": "ready", "at": time.time(), **_readiness(out, needs)}
        else:
            state, detail = classify(err, code)
            result = {"state": state, "at": time.time(), "detail": detail}

    # Records the result on the host as it is now (the probe ran outside the lock).
    def record(now: dict) -> None:
        if result["state"] == "ready":
            now["last_seen"] = result["at"]
        now["last"] = result

    return _update(hid, record)


# Reads PROBE's output into capabilities, the missing needs, the busy flag, the OS line and
# a detail sentence.
def _readiness(out: str, needs: list[str]) -> dict:
    have = {line.split("=", 1)[1] for line in out.splitlines() if line.startswith("have=")}
    caps = {c for c, progs in CAPABILITIES.items() if any(p in have for p in progs)}
    if "playwright" in have:
        caps.add("playwright")
    os_line = next((line.split("=", 1)[1] for line in out.splitlines() if line.startswith("os=")), "")
    busy = any(line == "busy=1" for line in out.splitlines())
    missing = [n for n in needs if n not in caps]
    hardware = {key: next((line.split("=", 1)[1] for line in out.splitlines()
                          if line.startswith(key + "=")), None)
                for key in ("cpus", "memory_mb", "gpu")}
    for key in ("cpus", "memory_mb"):
        if hardware[key] is not None and hardware[key].isdigit():
            hardware[key] = int(hardware[key])
    return {"capabilities": sorted(caps), "missing": missing, "busy": busy, "os": os_line,
            **hardware,
            "detail": ("Busy: a run is working on this host. " if busy else "")
                      + ("Missing: " + ", ".join(missing) + "." if missing else "Answered.")}


# Returns what the page shows for a registered host: no key material, only the key file's
# path and the type and fingerprint of pinned and offered keys.
# The state is the last result, shown as busy or missing when the host answered but a run
# is working there or needs are missing; unchecked or not_trusted when never tested.
def describe(h: dict) -> dict:
    last = h.get("last") or {}
    state = last.get("state") or ("not_trusted" if not h.get("pinned") else "unchecked")
    if state == "ready" and last.get("busy"):
        state = "busy"
    elif state == "ready" and last.get("missing"):
        state = "missing"
    return {"id": h["id"], "label": h["label"], "host": h["host"], "port": h["port"],
            "user": h["user"], "key_path": h["key_path"], "kind": "ssh",
            "pinned": [{k: p[k] for k in ("type", "fingerprint")} for p in h.get("pinned") or []],
            "offered": [{k: p[k] for k in ("type", "fingerprint")} for p in h.get("offered") or []],
            "state": state, "detail": last.get("detail", ""), "at": last.get("at"),
            "last_seen": h.get("last_seen"), "capabilities": last.get("capabilities", []),
            "missing": last.get("missing", []), "os": last.get("os", ""),
            "runs_here": True}


# ------------------------------------------------------------------ this computer

# Returns the CAPABILITIES this computer has: bubblewrap when the sandbox is available,
# git, python3 and docker on PATH, Google Chrome on PATH or at /opt/google/chrome/chrome
# (on a Mac: only the signature-verified Chrome, toolchain_install.resolve_chrome_app),
# the playwright package importable, Node from Haskap's toolchains, and the CAD tools and the
# document readers when their preflights (harness.cad.runtime, harness.documents.runtime,
# without starting them) say they are ready.
def local_capabilities() -> set[str]:
    import importlib.util

    from harness.runtime import sandbox

    caps = set()
    if sandbox.available()[0]:
        caps.add("bubblewrap")
    for c in ("git", "python3", "docker"):
        if shutil.which(c):
            caps.add(c)
    from harness.runtime import toolchains

    if toolchains.is_darwin():
        # A Mac: only a Chrome whose Developer ID signature, team, bundle id and notarization
        # pass now (toolchain_install.resolve_chrome_app); never a google-chrome on PATH.
        from harness.runtime import toolchain_install

        if toolchain_install.resolve_chrome_executable() is not None:
            caps.add("chrome")
    elif any(shutil.which(p) or Path("/opt/google/chrome/chrome").exists()
             for p in CAPABILITIES["chrome"]):
        caps.add("chrome")
    if importlib.util.find_spec("playwright") is not None:
        caps.add("playwright")
    if toolchains.node():
        caps.add("node")
    from harness.cad import runtime as cad_runtime

    try:
        ready = cad_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - unreadable CAD tools are missing ones
        ready = False
    if ready:
        caps.add("cad")
    from harness.documents import runtime as doc_runtime

    try:
        readers = doc_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - unreadable readers are missing ones
        readers = False
    if readers:
        caps.add("documents")
    from harness.writing import runtime as writing_runtime

    available = writing_runtime.preflight()
    if available["tectonic"]:
        caps.add("tectonic")
    if available["diagrams"]:
        caps.add("diagrams")
    return caps


# Returns this computer as the page shows it, in describe()'s shape, with setup hints
# (SETUP) for each capability in needs that it lacks.
def local(needs: list[str] = (), *, busy: bool = False) -> dict:
    caps = local_capabilities()
    missing = [n for n in needs if n not in caps]
    state = "busy" if busy else ("missing" if missing else "ready")
    import socket

    return {"id": "local", "label": "Execution computer", "hostname": socket.gethostname(),
            "kind": "local", "host": "", "port": 0,
            "user": "", "key_path": "", "pinned": [], "offered": [], "state": state,
            "detail": ("A run is working on it. " if busy else "")
                      + ("Missing: " + ", ".join(missing) + "." if missing else "Ready."),
            "at": time.time(), "last_seen": time.time(), "capabilities": sorted(caps),
            "missing": missing, "os": " ".join(os.uname()[0:3:2]), "runs_here": True,
            "setup": {m: _setup_hint(m) for m in missing}}


# Returns SETUP's hint for capability m ("" when none). Behind a desktop app
# (harness.desktop_host), whose user has no checkout or apt to run, a hint that names
# ./setup.sh or sudo apt says which app menu action installs m instead.
def _setup_hint(m: str) -> str:
    from harness import desktop_host

    text = SETUP.get(m, "")
    if desktop_host.kind() is None or not desktop_host.names_command(text):
        return text
    if desktop_host.kind() == desktop_host.NATIVE_MACOS:
        # "Choose Install" only where the Tools page has an Install for it
        # (app_install.APP_COMPONENTS); git comes from Apple's command-line tools.
        from harness.runtime import app_install

        if m == "git":
            return ("git is missing from this Mac: install Apple's command-line tools by "
                    "running xcode-select --install in Terminal (it needs no administrator "
                    "password), then check again.")
        if m not in app_install.APP_COMPONENTS:
            return f"{m} is missing from this Mac, and the Mac app cannot install it yet."
    return desktop_host.say(text, "install", f"{m} is missing from the backend")
