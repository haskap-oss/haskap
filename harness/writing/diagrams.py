# harness/writing/diagrams.py
# Purpose: Renders Graphviz and Mermaid sources offline and maps nodes and edges to source lines.
# Used by: harness.loop.engine's declared diagram check and Illustrator acceptance tests.

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env
from harness.writing import runtime


class RenderError(ValueError):
    pass


def _source_kind(source: Path) -> str:
    if source.suffix == ".dot":
        return "dot"
    if source.suffix == ".mmd":
        return "mmd"
    raise RenderError("diagram source must end in .dot or .mmd")


def _elements(text: str, kind: str) -> list[dict]:
    found = []
    for line, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("//", "#", "%%")):
            continue
        arrow = re.search(r"([\w.-]+)\s*(?:->|-->|--)\s*([\w.-]+)", stripped)
        if arrow:
            source, target = arrow.groups()
            found.extend([(source, "node", line, raw), (target, "node", line, raw),
                          (f"{source}->{target}", "edge", line, raw)])
            continue
        match = re.match(r"([\w.-]+)\s*(?:\[|:)", stripped)
        if match and match.group(1) not in ("graph", "digraph", "subgraph", "node", "edge",
                                            "flowchart", "sequenceDiagram", "classDiagram"):
            found.append((match.group(1), "node", line, raw))
    out = []
    seen = set()
    for label, kind_of, line, source_line in found:
        key = (label, kind_of, line)
        if key in seen:
            continue
        seen.add(key)
        col, row = len(out) % 4, len(out) // 4
        out.append({"id": label, "label": label, "kind": kind_of, "source_line": line,
                    "source": source_line.strip(),
                    "box": {"x": round(0.04 + col * 0.24, 4), "y": round(0.06 + row * 0.16, 4),
                            "width": 0.2, "height": 0.1}})
    return out


def render(source: Path, *, out_dir: Path) -> dict:
    source = Path(source)
    if not source.is_file():
        raise RenderError(f"diagram source does not exist: {source}")
    kind = _source_kind(source)
    program = runtime.tool("dot" if kind == "dot" else "mmdc")
    if program is None:
        raise RenderError(f"the pinned offline {kind} renderer is not installed")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    node = toolchains.node()
    path = (str(node["home"] / "bin") + ":" if node is not None else "") + "/usr/local/bin:/usr/bin:/bin"
    from harness.runtime import toolchain_install

    chrome = toolchain_install.resolve_chrome_executable() if toolchains.is_darwin() else None
    environment = {"HOME": str(out_dir), "PATH": path,
                   "PUPPETEER_EXECUTABLE_PATH": str(chrome or "/usr/bin/google-chrome")}
    converter = shutil.which("ps2pdf", path=path) if kind == "dot" else None
    if kind == "dot" and converter is None:
        raise RenderError("offline dot PDF rendering needs the ps2pdf converter")
    outputs = {}
    for fmt in ("svg", "pdf"):
        target = out_dir / f"{source.stem}.{fmt}"
        postscript = out_dir / f"{source.stem}.ps"
        commands = ([[str(program), "-Tps2", str(source), "-o", str(postscript)],
                     [converter, str(postscript), str(target)]] if kind == "dot" and fmt == "pdf"
                    else [[str(program), f"-T{fmt}", str(source), "-o", str(target)]] if kind == "dot"
                    else [[str(program), "-i", str(source), "-o", str(target)]])
        for argv in commands:
            produced = postscript if kind == "dot" and argv is commands[0] and fmt == "pdf" else target
            done = subprocess.run(argv, cwd=source.parent, capture_output=True, text=True,
                                  timeout=180, check=False,
                                  env=subprocess_env(environment, harness_tools=False))
            if done.returncode != 0 or not produced.is_file():
                detail = (done.stderr or done.stdout).strip().splitlines()
                raise RenderError(f"offline {kind} render failed: "
                                  + (detail[-1] if detail else "no output"))
        if kind == "dot" and fmt == "pdf":
            postscript.unlink()
        outputs[fmt] = target
    text = source.read_text(encoding="utf-8")
    elements = _elements(text, kind)
    if not elements:
        raise RenderError("the diagram source declares no nodes or edges")
    return {**outputs, "elements": elements,
            "provenance": {"source": source.name, "engine": kind,
                           "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}
