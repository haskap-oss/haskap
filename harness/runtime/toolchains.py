# harness/runtime/toolchains.py
# Purpose: The toolchains config/toolchains.yaml declares (Node, pnpm, uv, Codex, Kimi Code, Claude Code) and where they are installed.
# Used by: harness.install, harness.runtime.sandbox, harness.runtime.run_python, harness.providers.availability,
#   harness.decide.environment, and 16 other modules.
# The toolchains declared in config/toolchains.yaml and where they are installed on this
# host: under install_root() ($HASKAP_TOOLCHAINS, else the data root's toolchains folder),
# which the sandboxes hide with the rest of Haskap's data. bind mounts installed toolchains
# read-only into a sandbox and path_entries puts them on PATH.
# A toolchain counts as installed only when its directory for the declared version holds
# the expected file and its .haskap-sha256 marker equals the declared digest. The marker is
# written by harness.runtime.toolchain_install after the download was verified; the files are
# not hashed again here, except by verify_binary for a pinned executable digest. uv() alone
# falls back to an unverified uv found on PATH.

from __future__ import annotations

import os
from pathlib import Path

from harness.paths import env, harness_root

DECLARED = "config/toolchains.yaml"

# The Linux machines the pins cover, each with the platform tag of its toolchain directories'
# names (the publishers' own: node-v24-linux-arm64, claude-code-linux-arm64). A declaration's
# own keys are x86_64's; an "aarch64:" mapping inside it replaces them on aarch64.
PLATFORMS = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}


# Returns this computer's machine name as the kernel reports it, with AMD64 and arm64 (the
# names other systems use) given as x86_64 and aarch64.
def machine() -> str:
    m = os.uname().machine
    return {"AMD64": "x86_64", "amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


# Returns the platform tag of this machine's toolchain directories (PLATFORMS); linux-x64 on a
# machine the pins do not cover, whose installs harness.install refuses before any download.
def platform_tag() -> str:
    return PLATFORMS.get(machine(), PLATFORMS["x86_64"])


# Reads config/toolchains.yaml from the checkout with yaml.safe_load, each declaration resolved
# for this machine: on aarch64 its "aarch64:" mapping replaces the keys it names; every
# machine's mapping is then removed.
# Returns: The resolved mapping, or {} when the file cannot be read, is not valid YAML, is empty
# or is not a mapping. The file is read again on every call.
def declared() -> dict:
    import yaml

    try:
        doc = yaml.safe_load((harness_root() / DECLARED).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    if not isinstance(doc, dict):
        return {}
    here = machine()
    for key, decl in list(doc.items()):
        if isinstance(decl, dict) and any(m in decl for m in PLATFORMS):
            own = decl.get(here) if here != "x86_64" else None
            decl = {k: v for k, v in decl.items() if k not in PLATFORMS}
            if isinstance(own, dict):
                decl.update(own)
            doc[key] = decl
    return doc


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
        return (home / MARKER).read_text().strip()
    except OSError:
        return None


# Returns the first search_roots() / name for which ok(directory) holds, else install_root() / name.
def _home(name: str, ok) -> Path:
    for r in search_roots():
        if ok(r / name):
            return r / name
    return install_root() / name


# Returns {key: (directory name, check function)} for each of node, codex, kimi_code,
# claude_code and pnpm that config/toolchains.yaml declares with a version. uv is not included.
def _checks() -> dict:
    d = declared()
    out = {}
    for key, name in (("node", _node_name), ("codex", _codex_name),
                      ("kimi_code", _kimi_name), ("claude_code", _claude_name),
                      ("pnpm", _pnpm_name)):
        decl = d.get(key) or {}
        if decl.get("version"):
            out[key] = (name(decl), _VALID[key](decl))
    return out


# Returns the Node directory name for a declaration: node-v<version>-<platform_tag()>.
def _node_name(decl: dict) -> str:
    return f"node-v{decl.get('version', '')}-{platform_tag()}"


# Returns the Codex directory name for a declaration: codex-<version>-<platform_tag()>.
def _codex_name(decl: dict) -> str:
    return f"codex-{decl.get('version', '')}-{platform_tag()}"


# Returns the Kimi Code CLI directory name for a declaration: kimi-code-<version>.
def _kimi_name(decl: dict) -> str:
    return f"kimi-code-{decl.get('version', '')}"


# Returns the Claude Code directory name for a declaration: claude-code-<version>-<platform_tag()>.
def _claude_name(decl: dict) -> str:
    return f"claude-code-{decl.get('version', '')}-{platform_tag()}"


# Returns the pnpm directory name for a declaration: pnpm-<version>.
def _pnpm_name(decl: dict) -> str:
    return f"pnpm-{decl.get('version', '')}"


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
    "node": lambda decl: _binary_ok(decl, "bin/node"),
    "codex": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
    "kimi_code": lambda decl: _binary_ok(decl, str(decl.get("entry") or ""), "lockfile_sha256"),
    "claude_code": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
    "pnpm": lambda decl: _binary_ok(decl, str(decl.get("binary") or "")),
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
    if not node_decl.get("version") or not (home / "bin" / "node").is_file():
        return None
    if _marker(home) != node_decl.get("sha256", ""):
        return None
    return {"version": node_decl["version"], "npm": node_decl.get("npm", ""), "home": home,
            "bin": home / "bin"}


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
            "node": n["bin"] / "node", "node_home": n["home"]}


# Returns the directory of the declared pnpm (the given declaration, else the declared one).
def pnpm_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("pnpm") or {})
    return _home(_pnpm_name(decl), _VALID["pnpm"](decl))


# Returns the declared pnpm when installed and checked: its marker equals the pin, the declared
# Node is installed, and bin/<command> is a symbolic link resolving to the declared binary.
# Returns: {version, home, bin, binary, lockfiles (the lockfile versions declared for it)}, or
# None. bind mounts it read-only into the application sandbox when asked.
def pnpm() -> dict | None:
    decl = declared().get("pnpm") or {}
    home = pnpm_home_dir(decl)
    if not decl.get("version") or not _VALID["pnpm"](decl)(home) or node() is None:
        return None
    command = home / "bin" / str(decl.get("command") or "pnpm")
    if not command.is_symlink() or command.resolve() != (home / decl["binary"]).resolve():
        return None
    return {"version": decl["version"], "home": home, "bin": command.parent,
            "binary": home / decl["binary"],
            "lockfiles": [str(v) for v in decl.get("lockfiles") or []]}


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


# The installed file's own digest, by its identity on disk: a 250 MB binary is
# hashed once per process, and again only when the file is replaced or changed.
_DIGESTS: dict = {}


# Returns a file's sha256 hex digest, cached per path while device, inode, size and mtime
# stay the same (a rewrite that keeps all four is not noticed).
# Errors: OSError from stat or open.
# Side effects: Updates the module-level _DIGESTS cache.
def file_sha256(path: Path) -> str:
    import hashlib

    st = path.stat()
    ident = (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if _DIGESTS.get(str(path), (None,))[0] != ident:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        _DIGESTS[str(path)] = (ident, h.hexdigest())
    return _DIGESTS[str(path)][1]


# Checks the installed executable of claude_code or codex against its pinned binary_sha256
# (the publisher's digest of the file itself, not of the package archive).
# Returns: {path, sha256, expected, ok}; ok is None when no binary_sha256 is pinned. None when
# the toolchain is not installed.
# Errors: KeyError for another key; OSError through file_sha256.
def verify_binary(key: str = "claude_code") -> dict | None:
    found = {"claude_code": claude_code, "codex": codex}[key]()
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

    roots = [str(r) for r in search_roots()]
    pattern = re.compile(r"/claude-code-([0-9][0-9A-Za-z.\-]*)-" + re.escape(platform_tag()) + r"(?:/|$)")
    out = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        for a in args:
            text = a.decode("utf-8", "replace")
            m = pattern.search(text)
            if m and any(text.startswith(root.rstrip("/") + "/") for root in roots):
                out.append({"pid": int(proc.name), "version": m.group(1)})
                break
    return out


# Returns the directory of the pinned uv (uv-<version>-<machine()>-linux) for the given or declared declaration.
def uv_home_dir(decl: dict | None = None) -> Path:
    decl = decl if decl is not None else (declared().get("uv") or {})
    return _home(f"uv-{decl.get('version', '')}-{machine()}-linux",
                 _binary_ok(decl, str(decl.get("binary") or "uv")))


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


# Returns the installed toolchain folders for the front of PATH: Node's bin when node() is
# installed, pnpm's bin when pnpm_too and pnpm() (pinned pnpm only), and the pinned uv's
# folder. A uv found only on the host's PATH is not added (its folder would put every other
# program there ahead of the environment's own).
def path_entries(pnpm_too: bool = False) -> list[str]:
    n = node()
    out = [str(n["bin"])] if n else []
    p = pnpm() if n and pnpm_too else None
    # pnpm, for a pnpm project's install from its lockfile, in the
    # application sandbox only (``pnpm_too``: harness.specialists.browser);
    # an agent's terminal has npm only.
    if p:
        out.append(str(p["bin"]))
    u = pinned_uv()
    # uv, for the run's own Python environment (harness.runtime.run_python).
    if u is not None and str(u.parent) not in out:
        out.append(str(u.parent))
    return out


# Returns env with path_entries() (without pnpm) put before its PATH. An empty or missing PATH
# adds no entry: an empty entry would make the working directory a place programs are found.
def on_path(env: dict[str, str]) -> dict[str, str]:
    rest = [env["PATH"]] if env.get("PATH") else []
    return {**env, "PATH": os.pathsep.join([*path_entries(), *rest])}


# Mounts the installed toolchains read-only in a sandbox through binds.add_ro.
# Side effects: Adds Node's home when node() is installed, pnpm's home when pnpm_too and
# pnpm() (only with Node), uv: the pinned uv's whole folder, or else the uv found on PATH
# as that one file, the CAD tools' folder when installed (harness.cad.runtime.bind), the
# document readers' folder when installed (harness.documents.runtime.bind) and Haskap's own
# git's folder when setup built one (harness.runtime.own_git).
# Codex, Claude Code and the Kimi Code CLI are never bound here.
def bind(binds, pnpm_too: bool = False) -> None:
    n = node()
    if n:
        binds.add_ro(n["home"])
        p = pnpm() if pnpm_too else None
        if p:
            binds.add_ro(p["home"])
    u = uv()
    if u is not None:
        decl = declared().get("uv") or {}
        home = uv_home_dir(decl)
        binds.add_ro(home if u.is_relative_to(home) else u)
    # The CAD tools, when installed: their own Python runs a model's source (harness.cad).
    from harness.cad import runtime as cad_runtime

    cad_runtime.bind(binds)
    # The document readers, when installed: the Documents tools read PDF and Excel files with
    # them (harness.documents).
    from harness.documents import runtime as doc_runtime

    doc_runtime.bind(binds)
    # The offline writing and diagram tools, when installed (harness.writing).
    from harness.writing import runtime as writing_runtime

    writing_runtime.bind(binds.add_ro)
    # Haskap's own git, when setup built one (harness.runtime.own_git): Haskap's git calls in
    # the sandbox run it.
    from harness.runtime import own_git

    git = own_git.binary()
    if git is not None:
        binds.add_ro(git.parent.parent)


# Returns declared against installed for node, codex, kimi_code, claude_code and pnpm
# ({declared, installed, home}; installed is "" when not installed and checked), plus the
# browser declaration, for the setup page and ./setup.sh.
def describe() -> dict:
    decl = declared()
    n = node()
    c = codex()
    k = kimi_code()
    cc = claude_code()
    pn = pnpm()
    return {"node": {"declared": (decl.get("node") or {}).get("version", ""),
                     "installed": n["version"] if n else "", "home": str(node_home())},
            "codex": {"declared": (decl.get("codex") or {}).get("version", ""),
                      "installed": c["version"] if c else "", "home": str(codex_home_dir())},
            "kimi_code": {"declared": (decl.get("kimi_code") or {}).get("version", ""),
                          "installed": k["version"] if k else "",
                          "home": str(kimi_code_home_dir())},
            "claude_code": {"declared": (decl.get("claude_code") or {}).get("version", ""),
                            "installed": cc["version"] if cc else "",
                            "home": str(claude_code_home_dir())},
            "pnpm": {"declared": (decl.get("pnpm") or {}).get("version", ""),
                     "installed": pn["version"] if pn else "", "home": str(pnpm_home_dir())},
            "browser": decl.get("browser") or {}}
