# adapters/godot_ai_adapter/upgrade.py
# Purpose: What Godot AI's own update changes when the person approves it in Haskap (the generic part
#   is harness.entries.local_pins): its newest release, and what of its manifest that release
#   changes, read from that release's own source:
#   * its server's packages: Godot AI ships no lockfile, so they are resolved as the shipped
#     requirements.lock was (its header): from its pyproject.toml, which pins each one its
#     server insists on, with the pinned uv, from PyPI alone, no newer than the release's own
#     dependency_cutoff, wheels only, every one by its sha256 (harness.entries.local_pins locks);
#   * its tools: the offered ones the release still has, and each one it adds, whose arguments
#     Haskap's command check sees before every call, as Haskap has not reviewed them.
#   The Godot editor stays the pinned one: Godot AI's update never replaces it.
# Used by: harness.entries.local_pins (latest, plan, starts), adapters/godot_ai_adapter/sender.py,
#   tests/entries/test_godot_ai_setup.py.

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

from harness.runtime import file_lock

REPO = "https://github.com/hi-godot/godot-ai"
# uv's names of the platforms Godot AI is offered on, by Haskap's.
UV_PLATFORMS = {"linux-x64": "x86_64-manylinux_2_28", "linux-arm64": "aarch64-manylinux_2_28",
                "windows-x64": "x86_64-pc-windows-msvc"}
PLUGIN_CFG = "plugin/addons/godot_ai/plugin.cfg"
# Offered by Haskap's own server (shim/haskap_setup_mcp.py), not by the editor's.
OWN = ("client_manage",)
# The argument a tool Haskap has not reviewed is checked by: the first of these it takes.
CHECKED_ARGS = ("code", "script", "content", "new_text", "source", "commands", "params")


# Returns: (version tuple, tag) of tag ``t`` when it is a release tag (v1.2.3), else None.
def _version(t: str):
    m = re.fullmatch(r"v(\d+(?:\.\d+)*)", t)
    return (tuple(int(x) for x in m.group(1).split(".")), t) if m else None


# Returns: Godot AI's newest release: {"tag", "commit"} (the highest v-numbered tag and the commit
#   it points to), read from its repository.
# Errors: ValueError when no release tag can be read; what git raises when it cannot be reached.
def latest(repo: str = REPO) -> dict:
    from harness.runtime.run_env import subprocess_env

    out = subprocess.run(["git", "ls-remote", "--tags", repo], check=True, capture_output=True,
                         text=True, timeout=60,
                         env={**subprocess_env(harness_tools=False), "GIT_TERMINAL_PROMPT": "0"}
                         ).stdout
    tags: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            tags[name[:-3]] = sha              # an annotated tag's commit
        else:
            tags.setdefault(name, sha)
    found = sorted(v for v in map(_version, tags) if v)
    if not found:
        raise ValueError(f"{repo} has no release tags")
    tag = found[-1][1]
    return {"tag": tag, "commit": tags[tag]}


# Returns: Whether release ``a`` ({"tag"}) is newer than ``b``.
def newer(a: dict, b: dict) -> bool:
    va, vb = _version(a.get("tag") or ""), _version(b.get("tag") or "")
    return bool(va and vb and va[0] > vb[0])


# Returns: {tool: its arguments} of every tool release ``source`` registers (src/godot_ai/tools): a
#   function under @mcp.tool, and each register_manage_tool's (op and params).
def tools(source: Path) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for f in sorted((Path(source) / "src" / "godot_ai" / "tools").glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                marks = [d.func if isinstance(d, ast.Call) else d for d in node.decorator_list]
                if any(isinstance(m, ast.Attribute) and m.attr == "tool" for m in marks):
                    out[node.name] = tuple(a.arg for a in (*node.args.args, *node.args.kwonlyargs))
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == \
                    "register_manage_tool":
                name = next((k.value.value for k in node.keywords if k.arg == "tool_name"
                             and isinstance(k.value, ast.Constant)), "")
                if name:
                    out[name] = ("op", "params")
    return out


# Returns: The cutoff release ``source``'s plugin resolves its server's packages by.
# Errors: ValueError when it names none.
def cutoff(source: Path) -> str:
    text = (Path(source) / PLUGIN_CFG).read_text(encoding="utf-8")
    m = re.search(r'^dependency_cutoff="([0-9TZ:+.-]+)"', text, re.MULTILINE)
    if not m:
        raise ValueError(f"this Godot AI release's {PLUGIN_CFG} names no dependency_cutoff")
    return m.group(1)


# Returns: The hash-locked packages of release ``source``'s server for this computer, for the
#   Python ``python`` (requirements.lock's text).
# Errors: ValueError with uv's words when they cannot be resolved.
def lock(source: Path, python: str) -> str:
    from harness.entries import install
    from harness.runtime.run_env import subprocess_env

    here = install.platform_key()
    if here not in UV_PLATFORMS:
        raise ValueError(f"Godot AI is not offered on {here}")
    uv = install._pinned_uv()
    if uv is None:
        raise ValueError("the pinned uv is not installed (./setup.sh installs it)")
    with file_lock.temporary_folder(prefix="haskap-godot-ai-lock-") as tmp:
        out = Path(tmp) / "requirements.lock"
        got = subprocess.run(
            [str(uv), "pip", "compile", str(Path(source) / "pyproject.toml"),
             "--python-version", python, "--python-platform", UV_PLATFORMS[here],
             "--exclude-newer", cutoff(source), "--generate-hashes", "--only-binary", ":all:",
             "--index-url", "https://pypi.org/simple", "--no-header", "--no-annotate", "--quiet",
             "--output-file", str(out)],
            cwd=tmp, capture_output=True, text=True, timeout=600, check=False,
            env=subprocess_env({"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                                "UV_CACHE_DIR": str(Path(tmp) / "uv-cache"), "UV_NO_CONFIG": "1",
                                "UV_PYTHON_DOWNLOADS": "never", **install._uv_network_env()},
                               harness_tools=False))
        if got.returncode != 0 or not out.is_file():
            raise ValueError("its server's packages could not be resolved: "
                             + got.stderr.strip()[-600:])
        return out.read_text(encoding="utf-8")


# Returns: What release ``source`` (Godot AI's source at its commit) changes of ``entry``'s manifest,
#   as {dotted field: value} (harness.entries.local_pins.patched), for this computer; its own
#   lockfile under "locks" ({name: text}), which harness.entries.local_pins keeps beside it.
def plan(entry, source: Path) -> dict:
    from adapters.godot_ai_adapter.shim.serve import default_ports

    default_ports(source)               # its shim starts the server at them
    m = entry.manifest
    server = m.pack.mcp["godot"]
    has = tools(source)
    missing = [t for t in ("editor_state", "scene_save", "node_create") if t not in has]
    if missing:
        raise ValueError(f"this Godot AI release no longer has {', '.join(missing)}, which Haskap "
                         "works through: wait for a Haskap that knows it")
    added = [t for t in has if t not in server.tools and t not in OWN]
    code = {t: a for t, a in server.code_tools.items() if t in has}
    for t in added:
        arg = next((a for a in CHECKED_ARGS if a in has[t]), "")
        if arg:
            code[t] = arg
    return {"pack.mcp.godot.tools": [*(t for t in server.tools if t in has), *added],
            "pack.mcp.godot.code_tools": code,
            "locks": {m.install.lockfile: lock(source, m.install.python)}}


# Starts ``entry``'s installed release as a run does (shim/serve.py): its server, the Godot editor on
# a display with its plugin connected, and its bridge answering; the editor is asked its state.
# Errors: ValueError with why when it does not.
def starts(entry) -> None:
    from harness.entries import start_check

    start_check.mcp(entry, "godot", "editor_state")
