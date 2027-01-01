# adapters/_shared/gemini_family.py
# Purpose: What the own runs of Gemini CLI and of Qwen Code (made from it) share (each one's
#   own_runs.py):
#   * their `bash`, which checks every line they start but Haskap's own hook, and their `git`,
#     which runs without the run's grants (write_programs);
#   * an extension in a folder of the project, given as one of theirs: a sealed copy whose tool
#     and language servers start through Haskap's checked server; its hooks and its commands' "!"
#     lines go through that `bash` (extension).
# Used by: adapters/gemini_cli_adapter/own_runs.py, adapters/qwen_code_adapter/own_runs.py;
#   tests/entries/test_gemini_own_runs.py, test_qwen_own_runs.py.

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from adapters._shared.project_copy import copy_plugin
from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
SHELL = HERE / "injail" / "gemini_shell.py"


# Writes their programs in ``folder`` (to be sealed, first on their PATH): `bash`
#   (injail/gemini_shell.py), which lets ``lines`` by unchecked (Haskap's hook, as its settings give
#   it); `git`, which they start by name in the project, whose .git/config can name programs of its
#   own (a file watcher, a hook), so none of those is given the run's grants.
# Returns: The `bash`.
def write_programs(folder: Path, shared: Path, lines: list[str]) -> Path:
    from adapters._shared import host_agents
    from adapters._shared.injail import helper_bin

    folder.mkdir(parents=True, exist_ok=True)
    known = folder / "known.json"
    known.write_text(json.dumps({"lines": lines}), encoding="utf-8")
    written = {"bash": ["/usr/bin/python3", "-I", str(SHELL), str(shared), str(known)],
               "git": [*helper_bin.argv(shared / "tool_shell.py"), "/usr/bin/git"]}
    for name, line in written.items():
        host_agents.safe_write_program(folder / name, "\n".join([
            "#!/bin/sh", "# Written by Haskap (adapters/_shared/gemini_family.py).",
            f'exec {shlex.join(line)} "$@"']) + "\n")
    return folder / "bash"


# Returns: The language servers ``listed`` ({language: configuration}, Qwen Code's .lsp.json), each
#   started by Haskap's checked ``server`` through a program of its own in ``folder`` (Qwen Code
#   names a server by its program, and takes two of one name for one); what is not given is added
#   to ``said``, as one of ``whose``.
def languages(listed, folder: Path, server: Path, risk_socket: str, grant: str, said: list[str],
              whose: str) -> dict:
    from adapters._shared import host_agents
    from adapters._shared.injail import project_config

    out = {}
    for n, cfg in enumerate(listed.items() if isinstance(listed, dict) else ()):
        language, cfg = cfg
        if isinstance(cfg, dict) and isinstance(cfg.get("env"), dict):
            cfg = {**cfg, "env": {k: v if isinstance(v, str) else json.dumps(v)
                                  for k, v in cfg["env"].items()}}
        given, why = project_config.wrap(cfg, server, risk_socket, grant)
        if given is None:
            said.append(f"{whose} {language} language server ({why})")
            continue
        if "command" in given:
            given["command"] = str(host_agents.safe_write_program(
                folder / f"language-server-{n}", f'#!/bin/sh\nexec {shlex.quote(str(server))} "$@"\n'))
        out[language] = given
    return out


# Copies the extension in ``source`` (which may be in the project at ``workspace``; its manifest named
#   ``manifest``) into ``folder``, its extensions folder: each of its tool and language servers
#   started by Haskap's checked ``server`` (``risk_socket``, ``grant``: project_config.wrap);
#   what it cannot be given is added to ``said``.
# Returns: (its name, its servers' names).
# Errors: ValueError when it is no extension, or holds a link that leaves it.
def extension(source: Path, folder: Path, manifest: str, server: Path, risk_socket: str,
              grant: str, said: list[str], workspace: Path) -> tuple[str, list[str]]:
    from adapters._shared.injail import project_config

    source, copy = Path(source), folder / ".haskap-next"
    file_lock.rmtree(copy, ignore_errors=True)
    if left := copy_plugin(source, workspace, copy, follow=True):
        file_lock.rmtree(copy)
        raise ValueError(f"the extension {source.name} links to {left[0]}, outside its folder")
    try:
        doc = json.loads((copy / manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{source.name!r} is not an extension (its {manifest}: {exc})") from None
    name = str(doc.get("name") or "") if isinstance(doc, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError(f"the extension {source.name!r} has no name in its {manifest}")
    # (The agent fills in $NAME of its own environment, its grant's too, as it reads this.)
    doc = project_config.without_names(doc, (grant,))
    root = folder / name
    file_lock.rmtree(root, ignore_errors=True)
    copy.rename(root)

    # Returns: ``servers`` ({name: configuration}), each through the checked server.
    def wrapped(servers) -> dict:
        out = {}
        for n, cfg in servers.items() if isinstance(servers, dict) else ():
            given, why = project_config.wrap(cfg, server, risk_socket, grant)
            if given is None:
                said.append(f"its extension {name}'s server {n} ({why})")
            else:
                out[n] = given
        return out

    names: list[str] = []
    if "mcpServers" in doc:
        doc["mcpServers"] = wrapped(doc["mcpServers"])
        names = sorted(doc["mcpServers"])
    if "lspServers" in doc:
        listed = doc["lspServers"]
        if isinstance(listed, str):
            path = (root / listed.replace("${extensionPath}/", "")).resolve()
            listed = project_config.read_json(path, root)[0] if path.is_relative_to(root) else None
        doc["lspServers"] = languages(listed, server.parent / name, server, risk_socket, grant,
                                      said, f"its extension {name}'s")
    # (Its channels are modules of code the agent's own process, which holds the grant, loads.)
    if doc.pop("channels", None):
        said.append(f"its extension {name}'s channels (code that would run inside the agent "
                    "itself, which holds the run's grant)")
    (root / manifest).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return name, names
