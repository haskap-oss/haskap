# harness/writing/runtime.py
# Purpose: Finds Haskap's pinned offline writing and diagram toolchains and template registry.
# Used by: harness.writing.install, harness.writing.renderers, harness.machines.capabilities.

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from harness.runtime import toolchains

PREFIX = "writing-"
LAYOUT = 1
MARKER_INFO = "runtime.json"


def declared() -> dict:
    return toolchains.declared().get("writing") or {}


def digest(decl: dict | None = None) -> str:
    decl = declared() if decl is None else decl
    from harness.paths import harness_root

    body = {"layout": LAYOUT, "writing": decl}
    for name in ("templates",):
        target = decl.get(name)
        if target:
            body[name] = hashlib.sha256((harness_root() / str(target)).read_bytes()).hexdigest()
    lock = (decl.get("mermaid") or {}).get("lockfile")
    if lock:
        body["mermaid_lockfile"] = hashlib.sha256((harness_root() / str(lock)).read_bytes()).hexdigest()
    for name, tool in decl.items():
        if isinstance(tool, dict) and tool.get("compatibility_patch"):
            try:
                content = (harness_root() / tool["compatibility_patch"]).read_bytes()
            except OSError:
                content = b""
            body[f"{name}_patch"] = hashlib.sha256(content).hexdigest()
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


def _marker(home: Path) -> str:
    try:
        return (home / toolchains.MARKER).read_text().strip()
    except OSError:
        return ""


def installed() -> bool:
    home = home_dir()
    return bool(declared() and _marker(home) == digest() and (home / MARKER_INFO).is_file())


def tool(name: str) -> Path | None:
    if not installed():
        return None
    home = home_dir()
    paths = {
        "tectonic": home / "bin" / "tectonic",
        "dot": home / "bin" / "dot_builtins",
        "mmdc": home / "mermaid" / "node_modules" / ".bin" / "mmdc",
    }
    target = paths.get(name)
    if name == "dot" and not target.is_file():
        target = home / "bin" / "dot"
    return target if target is not None and target.is_file() else None


def templates() -> list[dict]:
    import yaml

    from harness.paths import harness_root

    decl = declared()
    registry = decl.get("templates") or "config/writing/templates/registry.yaml"
    try:
        rows = yaml.safe_load((harness_root() / registry).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return []
    return [dict(row) for row in rows or [] if isinstance(row, dict)]


def template(tid: str) -> dict | None:
    return next((row for row in templates() if row.get("id") == tid), None)


def preflight() -> dict:
    # Linux makes PDF through Ghostscript's ps2pdf; a Mac build writes PDF itself (Quartz).
    graphviz = tool("dot") is not None and (toolchains.is_darwin()
                                             or shutil.which("ps2pdf") is not None)
    return {"tectonic": tool("tectonic") is not None and len(templates()) >= 5,
            "diagrams": graphviz or tool("mmdc") is not None}


def bind(add_ro) -> None:
    home = home_dir()
    if installed():
        add_ro(home)
