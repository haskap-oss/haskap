# harness/runtime/toolchains.py
# Purpose: The toolchains config/toolchains.yaml declares (Node, uv, Codex, Kimi Code, Claude Code, Copilot CLI) and where they are installed.
# Used by: adapters._shared.injail.package_install, adapters.claude_code_adapter.runner,
#   adapters.codex_adapter.runner, adapters.copilot_cli_adapter.runner,
#   adapters.hermes_agent_adapter.runner, adapters.pi_adapter.runner and 59 other modules.
# The toolchains declared in config/toolchains.yaml and where they are installed on this
# host: under install_root() ($HASKAP_TOOLCHAINS, else the data root's toolchains folder),
# which the sandboxes hide with the rest of Haskap's data.
# A toolchain counts as installed only when its directory for the declared version holds
# the expected file and its .haskap-sha256 marker equals the declared digest. The marker is
# written by harness.runtime.toolchain_install after the download was verified; the files are
# not hashed again here, except by verify_binary for a pinned executable digest. uv() alone
# falls back to an unverified uv found on PATH.

from __future__ import annotations

import contextlib
import json
import os
import platform
import sys
import time
from functools import lru_cache
from pathlib import Path

from harness.paths import env, harness_root, state_dir
from harness.platform import native
from harness.runtime import file_lock, once
from harness.runtime.data_copy import deepcopy

DECLARED = "config/toolchains.yaml"

# The machines the pins cover, (system, machine) to the platform tag of its toolchain
# directories' names (the publishers' own: node-v26-linux-arm64, claude-code-darwin-arm64).
PLATFORMS = {("Linux", "x86_64"): "linux-x64", ("Linux", "aarch64"): "linux-arm64",
             ("Darwin", "aarch64"): "darwin-arm64", ("Darwin", "x86_64"): "darwin-x64",
             ("Windows", "x86_64"): "win32-x64", ("Windows", "aarch64"): "win32-arm64"}

# The key of each platform's block inside a declaration in config/toolchains.yaml. A
# declaration's own keys are x86_64 Linux's, so linux-x64 has no block; ARM64 Linux's block
# keeps its original name "aarch64". Windows blocks pin what runs natively there (today the
# desktop installer's python_runtime).
BLOCKS = {"linux-arm64": "aarch64", "darwin-arm64": "darwin-arm64", "darwin-x64": "darwin-x64",
          "win32-x64": "win32-x64", "win32-arm64": "win32-arm64"}
BLOCK_KEYS = frozenset(BLOCKS.values())

# The keys a declaration without a block for this Mac or Windows PC loses there: its base keys
# name x86_64 Linux artifacts, which must never be installed on either.
_PER_MACHINE_KEYS = ("url", "sha256", "sha512", "shasum", "binary", "binary_sha256", "package")


# Returns this computer's machine name as the kernel reports it, with AMD64 and arm64 (the
# names other systems use, Windows' among them) given as x86_64 and aarch64.
def machine() -> str:
    m = os.uname().machine if hasattr(os, "uname") else platform.machine()
    return {"AMD64": "x86_64", "amd64": "x86_64", "arm64": "aarch64",
            "ARM64": "aarch64"}.get(m, m)


# Returns this computer's operating system as the kernel names it (Linux, Darwin, Windows).
def system() -> str:
    return os.uname().sysname if hasattr(os, "uname") else platform.system()


# Returns whether this is macOS.
def is_darwin() -> bool:
    return system() == "Darwin"


# Returns the platform tag of this machine's toolchain directories (PLATFORMS); linux-x64 on a
# machine the pins do not cover, whose installs harness.install refuses before any download.
def platform_tag() -> str:
    return PLATFORMS.get((system(), machine()), "linux-x64")


# Resolves one declaration for a platform tag: the platform's block (BLOCKS) replaces the keys
# it names, and every block is removed. linux-x64 keeps the base keys; so does ARM64 Linux
# without a block (as before). On macOS and Windows, a declaration that has per-machine blocks
# but none for this computer keeps none of its per-machine keys and gets "unavailable" saying
# so (a declaration with no blocks at all is the same everywhere); a block
# may also set "unavailable" itself. The installers refuse such a declaration.
def resolve(decl, tag: str):
    if not isinstance(decl, dict) or not BLOCK_KEYS & set(decl):
        return decl
    own = decl.get(BLOCKS.get(tag, ""))
    out = {k: v for k, v in decl.items() if k not in BLOCK_KEYS}
    if isinstance(own, dict):
        out.update(own)
    elif tag.startswith(("darwin-", "win32-")):
        for k in _PER_MACHINE_KEYS:
            out.pop(k, None)
        out["unavailable"] = f"config/toolchains.yaml pins no {tag} build of this"
    return out


# Reads config/toolchains.yaml from the checkout with PyYAML's safe reader (the compiled one where
# it has one), each declaration resolved for this machine (resolve): on ARM64 Linux its "aarch64:"
# mapping replaces the keys it names, on macOS its "darwin-arm64:" or "darwin-x64:" mapping; every
# machine's mapping is then removed.
# Returns: The resolved mapping, or {} when the file cannot be read, is not valid YAML, is empty
# or is not a mapping. The file is read again when it changes (its size and times; on Windows,
# whose stat gives the file's creation and not its last change, its contents too); only parsing
# identical contents is cached. Each caller owns its result, including nested declarations.
def declared() -> dict:
    return deepcopy(once.of(_declared))


# Returns: One declaration of config/toolchains.yaml by name ({} when none), resolved for
#   this machine, as declared() gives it. Only that declaration is copied: declared()
#   copies the whole file (every toolchain's every platform), and the catalog asks for
#   one declaration at a time hundreds of times an answer (each entry's pinned Python,
#   build tools and model section), which was most of what was left of its cost.
def declared_one(name: str) -> dict:
    got = once.of(_declared).get(name)
    return deepcopy(got) if isinstance(got, dict) else {}


# Returns: declared()'s mapping itself, kept until the file changes; never handed out
#   (declared and declared_one copy what they give), so no caller can change another's.
def _declared() -> dict:
    path = harness_root() / DECLARED
    try:
        st = path.stat()
        # Resolved again only when the file changed (it is asked for on every poll of the
        # pickers), then handed out as a copy.
        text = path.read_text(encoding="utf-8") if sys.platform == "win32" else None
        stamp = (str(path), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, platform_tag(), text)
        hit = _DECLARED.get("hit")
        if hit is not None and hit[0] == stamp:
            return hit[1]
        doc = deepcopy(_parsed(path.read_text(encoding="utf-8") if text is None else text))
    except (OSError, ValueError, native.yaml_error()):
        return {}
    if not isinstance(doc, dict):
        return {}
    tag = platform_tag()
    out = {key: resolve(decl, tag) for key, decl in doc.items()}
    _DECLARED["hit"] = (stamp, out)
    return out


# declared()'s last answer, with what it was read from.
_DECLARED: dict = {}


# (By PyYAML while setup has not built the native library yet.)
@lru_cache(maxsize=1)
def _parsed(content: str):
    try:
        return native.yaml(content) or {}
    except ImportError:
        import yaml

    return yaml.load(content, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}


# Returns why a resolved declaration cannot be installed on this machine ("" when it can).
def unavailable(decl: dict | None) -> str:
    return str((decl or {}).get("unavailable") or "")


# Returns where toolchains are installed: $HASKAP_TOOLCHAINS (~ expanded) when set and not
# blank, else harness.paths.resolve("toolchains").
def install_root() -> Path:
    override = (env("TOOLCHAINS") or "").strip()
    if override:
        return Path(override).expanduser()
    from harness import paths

    return paths.resolve("toolchains")


# Returns the folders installed toolchains are looked for in: only install_root().
def search_roots() -> list[Path]:
    return [install_root()]


# Returns the first of search_roots() holding a declared toolchain whose marker matches its
# pin, else install_root(). With one search root this is always install_root().
def root() -> Path:
    for r in search_roots():
        if any(check(r / name) for name, check in _checks().values()):
            return r
    return install_root()


MARKER = ".haskap-sha256"


# Returns the digest recorded in a toolchain directory's marker file (stripped), or None when it cannot be read.
def _marker(home: Path) -> str | None:
    try:
        return (home / MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return None


# Returns the first search_roots() / name for which ok(directory) holds, else install_root() / name.
def _home(name: str, ok) -> Path:
    for r in search_roots():
        if ok(r / name):
            return r / name
    return install_root() / name


# Returns {key: (directory name, check function)} for each of node, codex, kimi_code,
# claude_code, copilot and antigravity that config/toolchains.yaml declares with a version. uv is
# not included.
def _checks() -> dict:
    d = declared()
    out = {}
    for key, name in (("node", _node_name), ("codex", _codex_name),
                      ("kimi_code", _kimi_name), ("claude_code", _claude_name),
                      ("copilot", _copilot_name), ("antigravity", _antigravity_name)):
        decl = d.get(key) or {}
        if decl.get("version"):
            out[key] = (name(decl), _VALID[key](decl))
    return out


# Returns the Node directory name for a declaration: node-v<version>-<platform_tag()>, as Node's
# own archives name it (on Windows "win-x64" and "win-arm64", not the win32-* tags).
def _node_name(decl: dict) -> str:
    return f"node-v{decl.get('version', '')}-{platform_tag().replace('win32-', 'win-')}"


# The Node program inside its directory: bin/node, or node.exe at the top on Windows.
NODE_PROGRAM = "node.exe" if sys.platform == "win32" else "bin/node"


# Returns: The command that runs the npm of the Node whose programs are in ``node_bin`` (node()'s
#   "bin"): its npm script, or on Windows node.exe with npm's own entry point, never npm.cmd
#   (Windows runs a batch file through cmd.exe, which reads its own metacharacters in the
#   arguments however they are quoted).
def npm_argv(node_bin: Path | str) -> list[str]:
    node_bin = Path(node_bin)
    if sys.platform == "win32":
        return [str(node_bin / "node.exe"),
                str(node_bin / "node_modules" / "npm" / "bin" / "npm-cli.js")]
    return [str(node_bin / "npm")]


# Returns the Codex directory name for a declaration: codex-<version>-<platform_tag()>.
def _codex_name(decl: dict) -> str:
    return f"codex-{decl.get('version', '')}-{platform_tag()}"


# Returns the Kimi Code CLI directory name for a declaration: kimi-code-<version>.
def _kimi_name(decl: dict) -> str:
    return f"kimi-code-{decl.get('version', '')}"


# Returns the Claude Code directory name for a declaration: claude-code-<version>-<platform_tag()>.
def _claude_name(decl: dict) -> str:
    return f"claude-code-{decl.get('version', '')}-{platform_tag()}"


# Returns the GitHub Copilot CLI directory name for a declaration:
# copilot-<version>-<platform_tag()>.
def _copilot_name(decl: dict) -> str:
    return f"copilot-{decl.get('version', '')}-{platform_tag()}"


# Returns the Antigravity CLI directory name for a declaration: antigravity-<version>-<platform_tag()>.
def _antigravity_name(decl: dict) -> str:
    return f"antigravity-{decl.get('version', '')}-{platform_tag()}"


# Returns the marker a package toolchain installed from its declaration carries
# (harness.runtime.toolchain_install._install_package writes it): the pinned sha256, or
# "sha1:<shasum>" for a declaration that pins the sha1 and no sha256; "" when it pins neither.
def package_marker(decl: dict) -> str:
    if decl.get("sha256"):
        return str(decl["sha256"])
    return f"sha1:{decl['shasum']}" if decl.get("shasum") else ""


# Makes the check that a directory holds the declared toolchain.
# Inputs: binary is the expected file relative to the directory; digest names the declaration
# key the marker must equal ("sha256", whose marker is package_marker's, so a pin by shasum
# alone counts; or "lockfile_sha256" for the Kimi Code CLI).
# Returns: ok(home), true when a version is declared, binary is non-empty, home/binary is a
# regular file, and a digest is pinned and the marker equals it.
def _binary_ok(decl: dict, binary: str, digest: str = "sha256"):
    expected = package_marker(decl) if digest == "sha256" else str(decl.get(digest) or "")

    # Returns whether home holds the declared toolchain (file present and marker equal to the pin).
    def ok(home: Path) -> bool:
        return bool(decl.get("version") and binary and expected and (home / binary).is_file()
                    and _marker(home) == expected)
    return ok


# The check per toolchain key: the file that must be present and the declared digest the
# marker must equal.
_VALID = {
    "node": lambda decl: _binary_ok(decl, NODE_PROGRAM),
    "codex": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
    "kimi_code": lambda decl: _binary_ok(decl, str(decl.get("entry") or ""), "lockfile_sha256"),
    "claude_code": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
    "copilot": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
    "antigravity": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
}


# Returns the directory of the declared Node (the given declaration, else config/toolchains.yaml's).
def node_home(node_decl: dict | None = None) -> Path:
    node_decl = node_decl if node_decl is not None else (declared().get("node") or {})
    return _home(_node_name(node_decl), _VALID["node"](node_decl))


# Returns the declared Node when it is installed and its marker equals the pinned sha256:
# {version, npm, home, bin}; None otherwise.
def node() -> dict | None:
    node_decl = declared().get("node") or {}
    home = node_home(node_decl)
    if not node_decl.get("version") or not (home / NODE_PROGRAM).is_file():
        return None
    if _marker(home) != node_decl.get("sha256", ""):
        return None
    return {"version": node_decl["version"], "npm": node_decl.get("npm", ""), "home": home,
            "bin": (home / NODE_PROGRAM).parent}


# Returns the directory of the declared Codex runtime (the given declaration, else the declared one).
def codex_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("codex") or {})
    return _home(_codex_name(decl), _VALID["codex"](decl))


# Returns the declared Codex runtime when its binary is present and its marker equals the
# pin (package_marker): {version, home, binary}; None otherwise. Not bound into a sandbox here.
def codex() -> dict | None:
    decl = declared().get("codex") or {}
    home = codex_home_dir(decl)
    binary = home / decl.get("binary", "")
    if not decl.get("version") or not binary.is_file():
        return None
    if not package_marker(decl) or _marker(home) != package_marker(decl):
        return None
    return {"version": decl["version"], "home": home, "binary": binary}


# Returns the directory of the declared Kimi Code CLI (the given declaration, else the declared one).
def kimi_code_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("kimi_code") or {})
    return _home(_kimi_name(decl), _VALID["kimi_code"](decl))


# Returns the declared Kimi Code CLI when its entry script is present, its marker equals the
# pinned lockfile_sha256 and the declared Node is installed: {version, home, entry, node,
# node_home}; None otherwise. It runs in its own sandbox (harness.subscription.kimi_server),
# not in an agent's.
def kimi_code() -> dict | None:
    decl = declared().get("kimi_code") or {}
    home = kimi_code_home_dir(decl)
    entry = home / decl.get("entry", "")
    n = node()
    if not decl.get("version") or not decl.get("entry") or not entry.is_file() or n is None:
        return None
    if _marker(home) != decl.get("lockfile_sha256", ""):
        return None
    return {"version": decl["version"], "home": home, "entry": entry,
            "node": n["home"] / NODE_PROGRAM, "node_home": n["home"]}


# Returns the directory of the declared Claude Code (the given declaration, else the declared one).
def claude_code_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("claude_code") or {})
    return _home(_claude_name(decl), _VALID["claude_code"](decl))


# Returns the declared Claude Code when its binary is present and its marker equals the
# pin (package_marker): {version, home, binary}; None otherwise. It runs in its own sandbox
# (harness.subscription.claude_code), not in an agent's.
def claude_code() -> dict | None:
    decl = declared().get("claude_code") or {}
    home = claude_code_home_dir(decl)
    binary = home / decl.get("binary", "")
    if not decl.get("version") or not decl.get("binary") or not binary.is_file():
        return None
    if not package_marker(decl) or _marker(home) != package_marker(decl):
        return None
    return {"version": decl["version"], "home": home, "binary": binary}


# Returns the directory of the declared GitHub Copilot CLI (the given declaration, else the
# declared one).
def copilot_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("copilot") or {})
    return _home(_copilot_name(decl), _VALID["copilot"](decl))


# Returns the directory of the declared Antigravity CLI (the given declaration, else the declared
# one).
def antigravity_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("antigravity") or {})
    return _home(_antigravity_name(decl), _VALID["antigravity"](decl))


# Returns the folder of the pinned BusyBox (Windows only: the shell of workspace commands).
def busybox_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("busybox") or {})
    return install_root() / f"busybox-{decl.get('version', '')}-{platform_tag()}"


# The pinned BusyBox under the names a POSIX system's /bin gives its shell (sh, bash), in its
# folder POSIX_FOLDER: each a copy of busybox.exe (which acts as the applet it is named), so a
# Windows jail's PATH finds them as a Linux jail's finds /bin/sh and /bin/bash
# (adapters/_shared/jail_path.system_folders): a skill's `bash script.sh` runs from PowerShell too.
# Copies, not hard links: a hard link's one access list is changed by every launch given either name.
POSIX_FOLDER = "posix"
POSIX_NAMES = ("sh", "bash")


# Returns the pinned BusyBox's program when it is installed (with its python3, PYTHON3_SHIM, and its
# POSIX names) and its marker is the pinned sha256, else None (and always None where it is not
# pinned: Linux and macOS).
def busybox() -> Path | None:
    decl = declared().get("busybox") or {}
    if not decl.get("version") or unavailable(decl):
        return None
    home = busybox_home_dir(decl)
    exe = home / "busybox.exe"
    if exe.is_file() and (home / "python3").is_file() and _marker(home) == decl.get("sha256", "") \
            and all((home / POSIX_FOLDER / f"{n}.exe").is_file() for n in POSIX_NAMES):
        return exe
    return None


# Returns the folder of the pinned BusyBox's POSIX names (POSIX_FOLDER) when it is installed, else
# None (always None on Linux and macOS, whose /bin has them).
def busybox_posix() -> Path | None:
    exe = busybox()
    return exe.parent / POSIX_FOLDER if exe is not None else None


# Returns the folder of the pinned ttyd (Linux: a terminal served as a web page).
def ttyd_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else declared_one("ttyd")
    return install_root() / f"ttyd-{decl.get('version', '')}-{platform_tag()}"


# Returns the pinned ttyd's program when it is installed and its marker is the pinned sha256, else
# None (always None where it is not pinned: macOS and Windows).
def ttyd() -> Path | None:
    decl = declared_one("ttyd")
    if not decl.get("version") or unavailable(decl):
        return None
    exe = ttyd_home_dir(decl) / "ttyd"
    return exe if exe.is_file() and _marker(exe.parent) == decl.get("sha256", "") else None


# Returns the folder of the pinned Windows launcher (config/toolchains.yaml windows_launcher).
def windows_launcher_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("windows_launcher") or {})
    return install_root() / f"windows-launcher-{decl.get('version', '')}-{platform_tag()}"


# Returns the pinned Windows launcher (distlib's t64.exe) when it is installed and its own sha256
# is the pinned one, else None (always None where it is not pinned: Linux and macOS).
def windows_launcher() -> Path | None:
    decl = declared().get("windows_launcher") or {}
    if not decl.get("version") or unavailable(decl) or not decl.get("binary_sha256"):
        return None
    exe = windows_launcher_home_dir(decl) / "launcher.exe"
    try:
        if exe.is_file() and file_sha256(exe) == decl["binary_sha256"]:
            return exe
    except OSError:
        pass


# Returns the folder of the pinned PowerShell 7 (Windows only: GitHub Copilot CLI's shell there).
def pwsh_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("pwsh") or {})
    return install_root() / f"pwsh-{decl.get('version', '')}-{platform_tag()}"


# Returns the pinned PowerShell 7's program (pwsh.exe) when it is installed and its marker is
# the pinned sha256, else None (and always None where it is not pinned: Linux and macOS).
def pwsh() -> Path | None:
    decl = declared().get("pwsh") or {}
    if not decl.get("version") or unavailable(decl):
        return None
    home = pwsh_home_dir(decl)
    exe = home / str(decl.get("binary") or "pwsh.exe")
    if exe.is_file() and _marker(home) == decl.get("sha256", ""):
        return exe
    return None


# What `python3` runs in a workspace command on Windows, where Python has no python3.exe: the
# `python` first on the command's PATH (Haskap's own). BusyBox's sh runs a file with a #! line.
PYTHON3_SHIM = '#!/bin/sh\nexec python "$@"\n'


# Returns the declared GitHub Copilot CLI when its binary is present and its marker equals the
# pin (package_marker): {version, home, binary}; None otherwise (also where this platform has no
# pin). It runs in its own sandbox (harness.subscription.copilot_cli), not in an agent's.
def copilot() -> dict | None:
    decl = declared().get("copilot") or {}
    if unavailable(decl):
        return None
    home = copilot_home_dir(decl)
    binary = home / decl.get("binary", "")
    if not decl.get("version") or not decl.get("binary") or not binary.is_file():
        return None
    if not package_marker(decl) or _marker(home) != package_marker(decl):
        return None
    return {"version": decl["version"], "home": home, "binary": binary}


# Returns the declared Antigravity CLI when its binary is present and its marker equals the pin
# (package_marker): {version, home, binary}; None otherwise (also where this platform has no pin).
# It runs in its own sandbox (harness.subscription.antigravity_cli), not in an agent's.
def antigravity() -> dict | None:
    decl = declared().get("antigravity") or {}
    if unavailable(decl):
        return None
    home = antigravity_home_dir(decl)
    binary = home / decl.get("binary", "")
    if not decl.get("version") or not decl.get("binary") or not binary.is_file():
        return None
    if not package_marker(decl) or _marker(home) != package_marker(decl):
        return None
    return {"version": decl["version"], "home": home, "binary": binary}


# The installed file's own digest, by its identity on disk: a 250 MB binary is hashed again only when
# the file is replaced or changed, and once a day. {path: [identity, digest, when it was hashed, when a run last
# asked for it, the computer's id from when it was last switched on (_boot)]}.
_DIGESTS: dict = {}
# Those of large files are kept in this file of Haskap's state folder for the next process: each run is
# one of its own. No sandbox can write there.
DIGESTS = "hashed-programs.json"
_KEPT_FROM_BYTES = 8 * 1024 * 1024
_KEPT_SECONDS = 24 * 3600
# The longest one process waits for another that is hashing the same file, before it hashes it itself.
_WAIT_SECONDS = 60


# Returns a file's sha256 hex digest, hashed again when its device, inode, size, time of writing or time
# of change is another one, or it was hashed over a day ago. So a file that was written, replaced or given
# another time in the usual ways is seen at once. One way is not: a program of this account that already holds
# the file as writable shared memory (mmap) moves its times with the first byte it changes and not with those
# that follow, until the system has written them to the disk. Such a change made after the file was hashed can go
# unseen for up to a day. (No sandbox can write a program Haskap installed; whoever can is this account itself,
# which could as well change Haskap.) ``ahead``: no run asks for it yet (due).
# Errors: OSError from stat or open.
# Side effects: Updates the module-level _DIGESTS cache and, for a large file, DIGESTS.
def file_sha256(path: Path, *, ahead: bool = False) -> str:
    # (Windows gives the time the file was made in place of its last change: nothing is kept there.)
    keeps = os.name == "posix" and _identity(path)[2] >= _KEPT_FROM_BYTES
    row = _known(path, keeps, ahead)
    if row is None:
        with _alone(path) if keeps else contextlib.nullcontext():
            # (Another process may just have hashed it.)
            row = (_known(path, keeps, ahead) if keeps else None) or _hashed(path, keeps, ahead)
    if not ahead and row[3] < row[2]:
        # (Hashed ahead, and now asked for: kept, so that it is hashed ahead the next day too.)
        row = [*row[:3], max(time.time(), row[2]), row[4]]
        _DIGESTS[str(path)] = row
        if keeps:
            _keep_digest(str(path), row)
    return row[1]


# Returns: What is known of the file as it is now (a row of _DIGESTS); None when it must be hashed: for ``ahead`` also when
# the computer was switched on since it was.
def _known(path: Path, keeps: bool, ahead: bool = False) -> list | None:
    name, now, ident = str(path), time.time(), _identity(path)
    rows = [_DIGESTS.get(name)]
    if keeps and not _fresh(rows[0], ident, now):
        rows.append(_kept_digests().get(name))
    for row in rows:
        if _fresh(row, ident, now) and not (ahead and _before_this_start(row)):
            _DIGESTS[name] = row
            return row
    return None


# Returns: Whether ``row`` tells of a file that is ``ident`` now, and was hashed less than a day before ``now``.
def _fresh(row: list | None, ident: list[int], now: float) -> bool:
    return row is not None and row[0] == ident and 0 <= now - row[2] < _KEPT_SECONDS


# Returns: The id Linux gives the time since this computer was switched on; "" where there is none.
@lru_cache(maxsize=1)
def _boot() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


# Returns: Whether the file of ``row`` was hashed before the computer was last switched on: none of it is in memory then.
def _before_this_start(row: list) -> bool:
    return bool(row[4] and _boot()) and row[4] != _boot()


# Hashes the file and keeps its digest. Returns: its row of _DIGESTS. Errors: OSError.
def _hashed(path: Path, keeps: bool, ahead: bool) -> list:
    import hashlib

    name, now, ident = str(path), time.time(), _identity(path)
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    row = [ident, h.hexdigest(), now, 0.0 if ahead else now, _boot()]
    # (Changed while it was read: not known yet.)
    if _identity(path) == ident:
        _DIGESTS[name] = row
        if keeps:
            _keep_digest(name, row)
    return row


# While it lasts no other process hashes this file: one that wants to waits, at most _WAIT_SECONDS, and then finds what
# this one kept. (Its lock is one of sixteen files beside DIGESTS, where no sandbox can hold it.)
@contextlib.contextmanager
def _alone(path: Path):
    import zlib

    fd = -1
    with contextlib.suppress(OSError):
        folder = state_dir()
        folder.mkdir(parents=True, exist_ok=True)
        lock = folder / f"{DIGESTS}.{zlib.crc32(os.fsencode(path)) % 16:x}.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW | file_lock.CLOEXEC, 0o600)
        until = time.monotonic() + _WAIT_SECONDS
        while True:
            try:
                file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    break
                time.sleep(0.05)
    try:
        yield
    finally:
        if fd >= 0:
            os.close(fd)


# Returns: The programs worth hashing before a run asks: a run used them since they last were, and either they must be
# hashed again, or the computer was switched on since, so that a run would read them from the disk anyway. Each path with
# its size. (One that is another file now is left to the run that starts it.)
def due() -> dict[Path, int]:
    out, now = {}, time.time()
    for name, row in _kept_digests().items():
        ident, _digest, at, asked, _started = row
        with contextlib.suppress(OSError):
            if (asked >= at and _identity(Path(name)) == ident
                    and (not _fresh(row, ident, now) or _before_this_start(row))):
                out[Path(name)] = ident[2]
    return out


# Returns what tells one state of a file from another: [device, inode, size, written, changed].
def _identity(path: Path) -> list[int]:
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


# Returns the digests earlier processes kept (DIGESTS), as _DIGESTS has them; {} when there are none, or
# when the file is not this account's own.
def _kept_digests() -> dict:

    try:
        fd = os.open(state_dir() / DIGESTS, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fd)
            if st.st_uid != os.getuid() or st.st_mode & 0o022:
                return {}
            doc = json.loads(fh.read(1 << 20))
        # (Haskap once kept three things of each: a run had asked for them all.)
        return {str(k): [[int(n) for n in ident], str(digest), float(at), float(asked), str(started)]
                for k, row in doc.items()
                for ident, digest, at, asked, started in [row if len(row) == 5 else [*row, row[2], ""]]}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


# Keeps the digest ``row`` of the file ``name`` for later processes, and those of the files still there. One that
# cannot be kept, or whose file had changed less than two seconds before, is hashed again.
def _keep_digest(name: str, row: list) -> None:
    import tempfile

    if not 0 <= row[0][4] / 1e9 < row[2] - 2:
        return
    kept = {k: v for k, v in _kept_digests().items() if k != name and os.path.exists(k)}
    with contextlib.suppress(OSError):
        folder = state_dir()
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{DIGESTS}.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({**kept, name: row}, fh)
            file_lock.replace(tmp, folder / DIGESTS)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


# Checks the installed executable of claude_code, codex, copilot or antigravity against its pinned binary_sha256
# (the publisher's digest of the file itself, not of the package archive).
# Returns: {path, sha256, expected, ok}; ok is None when no binary_sha256 is pinned. None when
# the toolchain is not installed.
# Errors: KeyError for another key; OSError through file_sha256.
def verify_binary(key: str = "claude_code") -> dict | None:
    found = {"claude_code": claude_code, "codex": codex, "copilot": copilot,
             "antigravity": antigravity}[key]()
    if found is None:
        return None
    expected = str((declared().get(key) or {}).get("binary_sha256") or "")
    got = file_sha256(Path(found["binary"]))
    return {"path": str(found["binary"]), "sha256": got, "expected": expected,
            "ok": (got == expected) if expected else None}


# Returns a sort key for a dotted version (non-numeric parts count as 0).
def _version_key(v: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))


# Lists installed Claude Code versions other than the declared one, newest first.
# Returns: [{version, home}] for each claude-code-*-<platform_tag()> directory in search_roots() that
# has a marker (its value is not checked). An upgrade installs beside these; they are not
# used to run anything.
def earlier_claude_code() -> list[dict]:
    want = _claude_name(declared().get("claude_code") or {})
    tag = "-" + platform_tag()
    out, seen = [], set()
    for r in search_roots():
        for d in r.glob("claude-code-*" + tag):
            version = d.name[len("claude-code-"):-len(tag)]
            if d.name == want or version in seen or not d.is_dir() or _marker(d) is None:
                continue
            seen.add(version)
            out.append({"version": version, "home": d})
    return sorted(out, key=lambda e: _version_key(e["version"]), reverse=True)


# Lists running Claude Code processes started from a directory under search_roots().
# Returns: [{pid, version}] for each process (other than this one) with a command-line
# argument that starts with a search root and contains claude-code-<version>-<platform_tag()>.
# A Claude Code installed elsewhere is not counted. Unreadable /proc entries are skipped.
def running_claude_code() -> list[dict]:
    import re

    roots = [r.as_posix() for r in search_roots()]       # (_processes' arguments use "/")
    pattern = re.compile(r"/claude-code-([0-9][0-9A-Za-z.\-]*)-" + re.escape(platform_tag()) + r"(?:/|$)")
    out = []
    for pid, args in _processes("/claude-code-"):
        if pid == os.getpid():
            continue
        for text in args:
            m = pattern.search(text)
            if m and any(text.startswith(root.rstrip("/") + "/") for root in roots):
                out.append({"pid": pid, "version": m.group(1)})
                break
    return out


# The versioned toolchain folders Haskap installs beside one another, by the key of
# config/toolchains.yaml: (the folder-name function, the pattern its name has: the version is the
# first group). uv, ffmpeg, the entry Pythons and the voice, tool search and document runtimes
# are named by their pin's digest or replace themselves, so they are not listed.
_FAMILIES = {
    "node": (_node_name, r"node-v(\d[0-9A-Za-z.\-+]*)-{tag}"),
    "codex": (_codex_name, r"codex-(\d[0-9A-Za-z.\-+]*)-{tag}"),
    "kimi_code": (_kimi_name, r"kimi-code-(\d[0-9A-Za-z.\-+]*)"),
    "claude_code": (_claude_name, r"claude-code-(\d[0-9A-Za-z.\-+]*)-{tag}"),
    "copilot": (_copilot_name, r"copilot-(\d[0-9A-Za-z.\-+]*)-{tag}"),
    "antigravity": (_antigravity_name, r"antigravity-(\d[0-9A-Za-z.\-+]*)-{tag}"),
}


# Lists the folders of earlier versions of Node, Codex, the Kimi Code CLI, Claude Code and the
# GitHub Copilot CLI that Haskap installed and no pin names any more.
# Returns: [{key, version, home}] for each folder in install_root() whose name is one of the
# families' names for another version and that carries Haskap's marker (a folder Haskap did not
# install has none), is a real directory (not a link), and whose family's declared version is
# installed and valid now (while the pinned one is not, an earlier one stays: it is all there is).
def superseded() -> list[dict]:
    import re

    root = install_root()
    checks = _checks()
    out = []
    if not root.is_dir():
        return out
    for key, (name_of, pattern) in _FAMILIES.items():
        if key not in checks or not checks[key][1](root / checks[key][0]):
            continue
        tag = platform_tag().replace("win32-", "win-") if key == "node" else platform_tag()
        rx = re.compile(pattern.format(tag=re.escape(tag)))
        for d in sorted(root.iterdir()):
            m = rx.fullmatch(d.name)
            if m and d.name != checks[key][0] and d.is_dir() and not d.is_symlink() \
                    and _marker(d) is not None:
                out.append({"key": key, "version": m.group(1), "home": d})
    return out


# Returns: The pids of the processes (other than this one) with a command-line argument inside
# folder ``home`` (the toolchain's own binary or a script of it).
def running_from(home: Path) -> list[int]:
    prefix = home.as_posix().rstrip("/") + "/"          # (_processes' arguments use "/")
    if Path("/proc").is_dir():
        # (Where /proc says which file a process runs, one started by its bare name through PATH
        # counts too.)
        from harness.platform import native

        return native.part("processes").running_from(prefix)
    return [pid for pid, args in _processes(prefix)
            if pid != os.getpid() and any(prefix in a for a in args)]


# Removes the toolchain folders ``homes`` that no process runs from (running_from); one that
# cannot be removed stays too.
# Returns: The names of the folders removed.
def remove_idle(homes) -> list[str]:

    gone = []
    for home in homes:
        if running_from(home):
            continue
        try:
            file_lock.rmtree(home)
        except OSError:
            continue
        gone.append(home.name)
    return gone


# Lists the processes this user can see that have ``part`` in an argument (elsewhere than on Linux:
# all of them), as (pid, arguments): from /proc on Linux; where there
# is no /proc (macOS) from `/bin/ps -axww -o pid=,command=`, whose command line is one string
# (the arguments joined by spaces), given as a one-item list; on Windows from each process's
# command line (harness.platform.windows.windows_process), its backslashes made "/" as the callers'
# paths are. [] when none can be read.
def _processes(part: str) -> list[tuple[int, list[str]]]:
    out: list[tuple[int, list[str]]] = []
    if Path("/proc").is_dir():
        from harness.platform import native

        return native.part("processes").with_argument(part)
    if sys.platform == "win32":
        from harness.platform.windows import windows_process

        for pid in windows_process.pids():
            args = windows_process.argv(pid)
            if args:
                out.append((pid, [a.replace("\\", "/") for a in args]))
        return out
    import subprocess

    from harness.runtime.run_env import subprocess_env

    try:
        listing = subprocess.run(["/bin/ps", "-axww", "-o", "pid=,command="],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
                                 env=subprocess_env()).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit():
            out.append((int(pid), [command.strip()]))
    return out


# Returns the directory of the pinned uv (uv-<version>-<machine()>-linux, -darwin on macOS)
# for the given or declared declaration.
def uv_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("uv") or {})
    kind = "darwin" if is_darwin() else "windows" if system() == "Windows" else "linux"
    return _home(f"uv-{decl.get('version', '')}-{machine()}-{kind}",
                 _binary_ok(decl, str(decl.get("binary") or "uv")))


# Returns the declaration of Haskap's own FFmpeg for this machine (its aarch64 build there).
def ffmpeg_decl() -> dict:
    decl = dict(declared().get("ffmpeg") or {})
    if machine() == "aarch64" and isinstance(decl.get("aarch64"), dict):
        decl.update(decl["aarch64"])
    return decl


# Returns the directory of Haskap's own FFmpeg for this machine.
def ffmpeg_home_dir() -> Path:
    decl = ffmpeg_decl()
    return install_root() / f"ffmpeg-{decl.get('version', '')}-{machine()}"


# Returns Haskap's own FFmpeg program (for reading video results, run confined) when it is
#   installed and its marker equals the pinned sha256, else None. Only on Linux.
def ffmpeg() -> Path | None:
    decl = ffmpeg_decl()
    home = ffmpeg_home_dir()
    binary = home / "ffmpeg"
    if is_darwin() or not decl.get("version") or not binary.is_file():
        return None
    return binary if _marker(home) == decl.get("sha256", "") else None


# Returns: The declaration of the pinned Python ``version`` ("3.14") a catalog entry's
#   environment is built from (config/toolchains.yaml entry_python_<major>_<minor>), resolved
#   for this machine, or {} when none is pinned for that version.
def entry_python_decl(version: str) -> dict:
    return declared_one("entry_python_" + version.replace(".", "_"))


# Returns: The folder of the pinned entry Python ``decl`` (cpython-<version>+<release>-<tag>).
def entry_python_home_dir(decl: dict) -> Path:
    return install_root() / (f"cpython-{decl.get('version', '')}+{decl.get('release', '')}-"
                             f"{platform_tag()}")


# Returns: The pinned entry Python ``version``'s interpreter when it is installed and its
#   marker equals the pinned sha256, else None.
def entry_python(version: str) -> Path | None:
    decl = entry_python_decl(version)
    if not decl.get("version") or not decl.get("sha256"):
        return None
    home = entry_python_home_dir(decl)
    binary = home / str(decl.get("binary") or "")
    if binary.is_file() and _marker(home) == decl["sha256"]:
        return binary
    return None


# The pinned single tools an entry's jail may be given (config/toolchains.yaml: a url, sha256,
# unpack ("zip", "tar.gz" or "tar.xz") and binary per platform): the browser relay's browser, the
# desktop driver of computer use, and the build toolchain of an entry's source builds (Zig as its
# C and C++ compiler, CMake, Ninja); the container daemon a run that builds and runs its own
# containers talks to (harness.runtime.podman_engine: rootless Podman with its pieces, the Docker
# CLI and kind given to the run); and what unpacks a Windows Installer package an entry pins
# (lessmsi: harness.entries.install._unmsi).
PINNED_TOOLS = ("relay_browser", "cua_driver", "zig", "cmake", "ninja", "podman", "docker_cli",
                "kind", "lessmsi")


# Returns: The folder of pinned tool ``name`` (<name>-<version>-<platform>).
def pinned_tool_home(name: str, decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get(name) or {})
    return install_root() / f"{name.replace('_', '-')}-{decl.get('version', '')}-{platform_tag()}"


# Returns: Pinned tool ``name``'s program when it is installed and its marker equals the
#   pinned sha256, else None.
def pinned_tool(name: str) -> Path | None:
    decl = declared().get(name) or {}
    if not decl.get("version") or not decl.get("sha256") or not decl.get("binary"):
        return None
    home = pinned_tool_home(name, decl)
    binary = home / str(decl["binary"])
    if binary.is_file() and _marker(home) == decl["sha256"]:
        return binary
    return None


# Returns the pinned uv binary when it is present and its marker equals the pinned sha256, else None.
def pinned_uv() -> Path | None:
    decl = declared().get("uv") or {}
    home = uv_home_dir(decl)
    binary = home / str(decl.get("binary") or "uv")
    if decl.get("version") and binary.is_file() and _marker(home) == decl.get("sha256", ""):
        return binary
    return None


# Returns the uv that installs Haskap's Python environments: the pinned one when installed and
# checked, else the first uv on PATH (not verified), else None.
def uv() -> Path | None:
    import shutil

    pinned = pinned_uv()
    if pinned is not None:
        return pinned
    found = shutil.which("uv")
    return Path(found) if found else None


