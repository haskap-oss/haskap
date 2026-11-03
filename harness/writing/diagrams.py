# harness/writing/diagrams.py
# Purpose: Renders Graphviz and Mermaid sources offline and maps nodes and edges to source lines.
# Used by: harness.loop.engine's declared diagram check and Illustrator acceptance tests.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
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
    if toolchains.is_darwin():
        outputs = _render_mac(program, source, out_dir, kind, path)
    else:
        outputs = _render_linux(program, source, out_dir, kind, path)
    text = source.read_text(encoding="utf-8")
    elements = _elements(text, kind)
    if not elements:
        raise RenderError("the diagram source declares no nodes or edges")
    return {**outputs, "elements": elements,
            "provenance": {"source": source.name, "engine": kind,
                           "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}


# Linux: the renderers run as before (inside the run's own bubblewrap sandbox, Chrome from
# /usr/bin/google-chrome). Returns {"svg": path, "pdf": path}.
def _render_linux(program: Path, source: Path, out_dir: Path, kind: str, path: str) -> dict:
    environment = {"HOME": str(out_dir), "PATH": path,
                   "PUPPETEER_EXECUTABLE_PATH": "/usr/bin/google-chrome"}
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
    return outputs


# A short name (a link in the system's /tmp) for folder when its path is too long for Chrome's
# ProcessSingleton socket (Unix socket paths hold 104 bytes; Chrome adds about 45), else folder.
# Side effects: makes the link; the caller removes it.
def _short(folder: Path) -> Path:
    if len(str(folder)) <= 56:
        return folder
    try:
        link = Path("/tmp") / f"hkdia-{secrets.token_hex(4)}"
        os.symlink(folder, link)
    except OSError:
        return folder
    return link


# macOS: each renderer runs confined by the native sandbox (confine.command: no network,
# writable only out_dir, readable the source's folder, the writing and Node toolchains and,
# for Mermaid, the signature-verified Chrome with the Chrome tool policy,
# macos_seatbelt.chrome_rules, after confine_check.chrome_problems passes). Mermaid's
# Puppeteer drives that Chrome over a pipe with --no-sandbox (Seatbelt does not nest; the
# policy confines every Chrome process) and MAC_CHROMIUM_TMPDIR in out_dir's scratch folder.
# Returns {"svg": path, "pdf": path}.
# Errors: RenderError when it cannot be confined, Chrome is missing or a render fails.
def _render_mac(program: Path, source: Path, out_dir: Path, kind: str, path: str) -> dict:
    from harness.runtime import confine, confine_check, host_view, toolchain_install

    chrome = kind == "mmd"
    found = confine_check.chrome_problems() if chrome else confine_check.problems("check")
    if found:
        raise RenderError("the offline renderer cannot be confined here: " + "; ".join(found))
    readable = [source.parent, runtime.home_dir()]
    node = toolchains.node()
    if node is not None:
        readable.append(Path(node["home"]))
    work = out_dir / f".render-{secrets.token_hex(4)}"
    scratch = work / "tmp"
    scratch.mkdir(parents=True)
    link = None
    try:
        prefix: list[str] = []
        extra: list[str] = []
        if chrome:
            exe = toolchain_install.resolve_chrome_executable()
            places = host_view.mac_chrome()
            if exe is None or not places:
                raise RenderError("Mermaid needs Google Chrome on this Mac (one that passes its "
                                  "Developer ID signature and notarization checks)")
            readable += places
            config = work / "puppeteer.json"
            config.write_text(json.dumps({"executablePath": str(exe), "pipe": True,
                                          "args": ["--no-sandbox"]}))
            link = _short(scratch)
            prefix = ["/usr/bin/env", f"MAC_CHROMIUM_TMPDIR={link}"]
            extra = ["-p", str(config)]
        outputs = {}
        for fmt in ("svg", "pdf"):
            target = out_dir / f"{source.stem}.{fmt}"
            argv = ([str(program), *extra, "-i", str(source), "-o", str(target)] if kind == "mmd"
                    else [str(program), f"-T{fmt}", str(source), "-o", str(target)])
            command = confine.command([*prefix, *argv], [out_dir], net=confine.NONE,
                                      parent=os.getpid(), readable=readable, chrome=chrome)
            env = confine.environment({"PATH": path, "LANG": "C.UTF-8"}, scratch)
            done = subprocess.run(command, cwd=out_dir, capture_output=True, text=True,
                                  timeout=180, check=False, env=env)
            if done.returncode != 0 or not target.is_file():
                detail = (done.stderr or done.stdout).strip().splitlines()
                raise RenderError(f"offline {kind} render failed: "
                                  + (detail[-1] if detail else "no output"))
            outputs[fmt] = target
        return outputs
    finally:
        if link is not None and link != scratch:
            with contextlib.suppress(OSError):
                link.unlink()
        shutil.rmtree(work, ignore_errors=True)
