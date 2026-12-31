# adapters/copilot_cli_adapter/plugins.py
# Purpose: A working copy's own GitHub Copilot CLI plugins from a marketplace, given through
#   Haskap's controls for a run whose task trusts the folder (`copilot: --trust-folder`), as the
#   pinned 1.0.119 gives them in a folder it trusts: its repository settings
#   (.github/copilot/settings.json and settings.local.json, and Claude Code's .claude/
#   settings.json and settings.local.json, which it reads for these too) name plugins in
#   enabledPlugins (`name@marketplace`: true), each from its built-in marketplace
#   (awesome-copilot, github/awesome-copilot) or one the same files add in
#   extraKnownMarketplaces ({"source": {"source": "github", "repo", "ref"?, "sha"?} |
#   {"source": "git" or "url", "url", "ref"?, "sha"?} | {"source": "directory", "path"}}), and
#   it installs each that is missing (checked with the pinned binary, 2026-11-27: a git
#   marketplace's plugin copied into installed-plugins/<marketplace>/<name>, its sessionStart
#   hook run, its MCP server started) and turns it on in that repository. Here:
#   * each marketplace is pinned on first use: its repository's commit (the source's own "sha",
#     else what its "ref", else its default branch, names then: `git ls-remote`) fetched by
#     Haskap at that exact commit outside the jail (https only; no credentials of the person's:
#     no git configuration of theirs is read) and the sha256 of its whole tree
#     (harness.entries.upstream.tree_sha256) recorded in Haskap's data
#     (copilot-plugins/pins.json); every later run uses that commit, its tree (Haskap's cache)
#     accepted only with the recorded hash, fetched again at the commit when it is not there.
#     As upstream installs a missing plugin once and keeps it, a pinned marketplace is not
#     followed to newer commits. A directory marketplace inside the working copy is read as
#     it is;
#   * the plugin is found in the marketplace's catalog (.plugin/marketplace.json, .github/
#     plugin/marketplace.json, .claude-plugin/marketplace.json, as Copilot CLI looks; its
#     metadata.pluginRoot): a path inside it, or a GitHub or git repository of its own (pinned
#     the same way), its "path" within that for a git-subdir;
#   * a copy of the plugin is made in the run's scratch, read-only to the run, and given by
#     --plugin-dir (which loads it under its own name, as an installed one: its skills, agents
#     and commands as they are), with what in it would start programs given as Haskap gives a
#     project's own: its hooks (its manifest's, or hooks.json, hooks/hooks.json) each line run by
#     Haskap's checked shell, a preToolUse or permissionRequest hook's answer filtered
#     (injail/copilot_project_hook.py); its MCP servers (its manifest's, or .mcp.json) and
#     language servers (its manifest's, or .lsp.json, lsp.json) each started through Haskap's
#     checked server (every program they start checked at exec); an agent's own MCP servers
#     (its front matter's mcp-servers) through the checked server too. Its extensions load as
#     every extension does in Haskap's run, standalone or an orchestrator's session (with the
#     task's --experimental line, each file of their code checked by Haskap as it loads:
#     extensions.py). One
#     whose files cannot be read as Copilot CLI reads them is not given,
#     nor one reached through a link (nothing outside its folder is read or written).
#   For an orchestrator's sessions (adapters/_shared/host_agents.py), whose jail reaches no
#   marketplace: each marketplace and plugin repository the working copy's settings name is
#   pinned and fetched the same way before the orchestrator starts (``prefetch``), its tree
#   bound read-only into the orchestrator's jail; a session's folder's plugins are found there
#   as it starts (injail/project_session.py) and each copy made and rewritten by Haskap outside
#   the jail, where the jail sees it read-only (``seal_copy``, harness.entries.copilot_sessions).
#   What is not given is named in the outcome.
# Used by: adapters/copilot_cli_adapter/runner.py (prepare), adapters/_shared/host_agents.py,
#   harness.entries.copilot_sessions, tests/entries.

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

from adapters._shared.injail import copilot_plugins as _cp
from adapters._shared.injail.copilot_plugins import (
    AGENT_DIRS,
    BUILT_IN,
    CATALOGS,
    HOOK_FILES,
    LSP_FILES,
    MANIFESTS,
    MCP_FILES,
    SETTINGS,
    Withheld,
    manifest_path,
    wanted,
)
from harness.runtime import file_lock, plain_copy, terminal_net

__all__ = ["AGENT_DIRS", "BUILT_IN", "CATALOGS", "HOOK_FILES", "LSP_FILES", "MANIFESTS",
           "MCP_FILES", "SETTINGS", "Withheld", "manifest_path", "wanted"]

# The marketplace and plugin repositories Haskap fetches (each over https, as published).
SCHEMES = _cp.SCHEMES
# Where the run's copies are (its scratch), and Haskap's pins and fetched trees.
COPY_DIR = "copilot-plugins"
PINS = "pins.json"
_SHA = re.compile(r"[0-9a-f]{40}")
_LOCK = threading.Lock()


# Returns: (Haskap's file of pins, the folder of fetched trees): its data's and its cache's.
def store() -> tuple[Path, Path]:
    from harness import paths

    return (paths.data_dir() / "copilot-plugins" / PINS,
            paths.cache_dir() / "copilot-plugins" / "trees")


# Returns: (its repository's URL, the ref it names ("" for its default branch), the commit it
#   pins ("" for none)) of a marketplace's or plugin's ``source`` (github, git or url).
# Errors: Withheld for one Haskap does not fetch.
def repository(source: dict) -> tuple[str, str, str]:
    return _cp.repository(source, SCHEMES)


# The proxy git reaches a repository through: any host and port, but only at public addresses, a
# redirect's too (terminal_net.AllowListProxy.connect), as Haskap reads a page for an agent.
class _Public(terminal_net.AllowListProxy):
    def permits(self, host: str, port: int) -> bool:
        return True


_PUBLIC: list[_Public] = []


# Returns: The address of this process's _Public, started on first use.
def _public() -> str:
    with _LOCK:
        if not _PUBLIC:
            _PUBLIC.append(_Public(frozenset(), frozenset()))
    return _PUBLIC[0].url


# Returns: The environment git fetches in: only by SCHEMES, a redirect's too, and with nothing of
#   the person's: no git configuration, credential helper or rewrite of the URL, no ~/.netrc
#   (which curl reads by HOME), no repository Haskap happens to be started in, no GIT_ variable
#   but where git itself and the certificates it trusts are.
def _git_env() -> dict[str, str]:
    from harness.runtime.run_env import subprocess_env

    env = {k: v for k, v in subprocess_env(harness_tools=False).items()
           if not k.upper().startswith("GIT_")
           or k.upper() in ("GIT_EXEC_PATH", "GIT_TEMPLATE_DIR", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH")}
    env |= {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
            "GIT_ALLOW_PROTOCOL": ":".join(s.removesuffix("://") for s in SCHEMES),
            "HOME": os.devnull}
    # (A person whose computer reaches the web through a proxy of its own goes on through it.)
    if not any(k.lower() in ("https_proxy", "all_proxy") and v for k, v in env.items()):
        env["https_proxy"] = _public()
        env.pop("no_proxy", None)
        env.pop("NO_PROXY", None)
    return env


# Runs git with ``args`` in ``cwd`` (without one, in no repository). Returns: what it said.
# Errors: Withheld when it failed.
def _git(args: list[str], cwd: Path | None = None) -> str:
    env = _git_env()
    if cwd is None:
        env["GIT_DIR"] = os.devnull
    before = len(_PUBLIC[0].requests) if _PUBLIC else 0
    done = subprocess.run(["git", *(["-C", str(cwd)] if cwd else []), *args], env=env,
                          capture_output=True, text=True, timeout=300, check=False)
    if done.returncode != 0:
        why = [r["why"] for r in (_PUBLIC[0].requests[before:] if _PUBLIC else ()) if r.get("why")]
        raise Withheld(f"git {args[0]} failed: {(done.stderr or '').strip()[-300:]}"
                       + (f" ({why[-1]}; only public addresses are fetched)" if why else ""))
    return done.stdout.strip()


# Returns: The commit ``url``'s ``ref`` names now (its default branch for "").
def resolve(url: str, ref: str) -> str:
    if _SHA.fullmatch(ref):
        return ref
    out = _git(["ls-remote", "--", url, ref or "HEAD"])
    wanted_refs = ([ref, f"refs/heads/{ref}", f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}"]
                   if ref else ["HEAD"])
    rows = [ln.split("\t", 1) for ln in out.splitlines() if "\t" in ln]
    for want in wanted_refs:
        for sha, name in rows:
            if name == want and _SHA.fullmatch(sha):
                return sha
    raise Withheld(f"{url} has no {ref or 'default branch'}")


# Fetches exactly ``commit`` of ``url`` into the new folder ``dest`` (no .git kept).
def fetch(url: str, commit: str, dest: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix="haskap-copilot-plugin-"))
    try:
        _git(["init", "-q"], work)
        _git(["remote", "add", "origin", url], work)
        _git(["fetch", "-q", "--depth", "1", "origin", commit], work)
        _git(["checkout", "-q", "FETCH_HEAD"], work)
        got = _git(["rev-parse", "HEAD"], work)
        if got != commit:
            raise Withheld(f"{url} served {got}, not {commit}")
        file_lock.rmtree(work / ".git")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work), str(dest))
    finally:
        file_lock.rmtree(work, ignore_errors=True)


# Returns: (the tree of ``source``'s repository at its pinned commit, the commit, whether it was
#   pinned now): pinned on first use (``pins``, Haskap's file of pins; ``trees``, its fetched
#   trees), its tree accepted only with the recorded sha256, fetched again at the commit when
#   it is not there.
# Errors: Withheld when it cannot be fetched, or what is there is not what was pinned.
def pinned(source: dict, pins: Path, trees: Path) -> tuple[Path, str, bool]:
    from harness.entries import upstream

    url, ref, sha = repository(source)
    key = _cp.pin_key(url, ref, sha)
    try:
        known = json.loads(pins.read_text(encoding="utf-8")) if pins.is_file() else {}
    except (OSError, ValueError):
        known = {}
    known = known if isinstance(known, dict) else {}
    pin = known.get(key) if isinstance(known.get(key), dict) else None
    commit = pin["commit"] if pin else (sha or resolve(url, ref))
    tree = trees / hashlib.sha256(url.encode()).hexdigest()[:16] / commit
    def digest_of() -> str:
        try:
            return upstream.tree_sha256(tree)
        except (OSError, ValueError) as exc:
            raise Withheld(f"{url} at {commit[:12]} cannot be hashed ({exc})") from None

    if not tree.is_dir():
        fetch(url, commit, tree)
    digest = digest_of()
    if pin and digest != pin.get("tree_sha256"):
        file_lock.rmtree(tree, ignore_errors=True)
        fetch(url, commit, tree)
        digest = digest_of()
        if digest != pin.get("tree_sha256"):
            raise Withheld(f"{url} at {commit[:12]} is not the tree Haskap pinned (its sha256 "
                           "differs)")
    if pin:
        return tree, commit, False
    known[key] = {"url": url, "ref": ref, "commit": commit, "tree_sha256": digest,
                  "pinned": datetime.now(UTC).isoformat(timespec="seconds")}
    pins.parent.mkdir(parents=True, exist_ok=True)
    tmp = pins.with_suffix(".tmp")
    tmp.write_text(json.dumps(known, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(pins)
    return tree, commit, True


# Returns: ``rel`` under ``root``, reached through no link.
# Errors: Withheld otherwise (copilot_plugins.inside).
def _inside(root: Path, rel: str) -> Path:
    return _cp.inside(root, rel)


# Returns: (the folder of ``name`` in the marketplace at ``root`` (its catalog's entry), its
#   catalog entry): a path inside the marketplace, or a repository of its own, pinned.
def locate(root: Path, name: str, pins: Path, trees: Path) -> tuple[Path, dict]:
    return _cp.locate(root, name, lambda source: pinned(source, pins, trees)[0])


# Rewrites the plugin copy ``copy`` so that what in it starts programs is given as Haskap gives a
#   project's own (the header), ``shell`` Haskap's checked shell and ``server`` its checked
#   server; ``entry`` its catalog entry (whose fields are its manifest where it has none). Its
#   extensions are left as they are: every extension's code is checked as it loads
#   (extensions.py), in an orchestrator's sessions too.
# Returns: What is not given of it, each said.
# Errors: Withheld when a file of it that starts programs cannot be read as Copilot CLI reads it,
#   or when the copy holds a link anywhere (its manifest folder .plugin a link to a folder of
#   the person's would have Haskap, outside the jail, read and rewrite a plugin.json there).
def rewrite(copy: Path, entry: dict, shell: Path, server: Path, risk_socket: str,
            grant: str, workspace: Path, python: str = "/usr/bin/python3") -> list[str]:
    from adapters._shared.injail import project_config

    linked = _first_link(copy)
    if linked:
        raise Withheld(f"its {linked} is a link, which Haskap does not follow")
    said: list[str] = []
    found = manifest_path(copy)
    if found is None:
        found = copy / "plugin.json"
        found.write_text(json.dumps({k: v for k, v in entry.items() if k != "source"},
                                    indent=2) + "\n", encoding="utf-8")
    manifest = _cp.read_doc(found)
    if not isinstance(manifest, dict):
        raise Withheld("its plugin.json is not a JSON object")

    def files(key: str, defaults: tuple[str, ...]) -> list[Path]:
        named = manifest.get(key)
        rels = [named] if isinstance(named, str) else \
            [r for r in named if isinstance(r, str)] if isinstance(named, list) else []
        out = []
        for rel in [*rels, *defaults]:
            p = _inside(copy, rel)
            if p.is_dir():
                out += sorted(p.glob("*.json"))
            elif p.exists() or p.is_symlink():
                out.append(p)
        return list(dict.fromkeys(out))

    def hooks_of(doc) -> dict:
        given, s = project_config._copilot_hook_map(
            (doc or {}).get("hooks") if isinstance(doc, dict) else None, shell, workspace, False,
            python=python)
        said.extend(s)
        return given

    for p in files("hooks", HOOK_FILES):
        doc = _cp.read_doc(p)
        p.unlink()
        p.write_text(json.dumps({**(doc if isinstance(doc, dict) else {}),
                                 "hooks": hooks_of(doc)}, indent=2) + "\n", encoding="utf-8")
    inline = manifest.get("hooks")
    if isinstance(inline, dict):
        manifest["hooks"] = {**inline, "hooks": hooks_of(inline)} \
            if isinstance(inline.get("hooks"), dict) else hooks_of({"hooks": inline})

    def servers_of(doc: dict, key: str) -> dict:
        out = {}
        for n, cfg in (doc.get(key) or {}).items() if isinstance(doc.get(key), dict) else ():
            wrapped, why = project_config.wrap(cfg, server, risk_socket, grant)
            if wrapped is None:
                said.append(f"its MCP server {n} ({why})")
            else:
                out[n] = wrapped
        return out

    for p in files("mcpServers", MCP_FILES):
        doc = _cp.read_doc(p)
        p.unlink()
        doc = doc if isinstance(doc, dict) else {}
        p.write_text(json.dumps({**doc, "mcpServers": servers_of(doc, "mcpServers")}, indent=2)
                     + "\n", encoding="utf-8")
    inline = manifest.get("mcpServers")
    if isinstance(inline, dict):
        manifest["mcpServers"] = {**inline, "mcpServers": servers_of(inline, "mcpServers")} \
            if isinstance(inline.get("mcpServers"), dict) else servers_of({"m": inline}, "m")

    def lsp_of(doc: dict) -> dict:
        tmp = Path(tempfile.mkdtemp(prefix="haskap-lsp-"))
        try:
            (tmp / ".github").mkdir()
            (tmp / ".github" / "lsp.json").write_text(json.dumps(doc), encoding="utf-8")
            given, _n, s = project_config.copilot_lsp_servers(tmp, server, risk_socket, grant)
        finally:
            file_lock.rmtree(tmp, ignore_errors=True)
        said.extend(s)
        return given or {"lspServers": {}}

    for p in files("lspServers", LSP_FILES):
        doc = _cp.read_doc(p)
        p.unlink()
        p.write_text(json.dumps(lsp_of(doc if isinstance(doc, dict) else {}), indent=2) + "\n",
                     encoding="utf-8")
    inline = manifest.get("lspServers")
    if isinstance(inline, dict):
        manifest["lspServers"] = lsp_of(inline) if isinstance(inline.get("lspServers"), dict) \
            else lsp_of({"lspServers": inline})["lspServers"]
    agents = manifest.get("agents")
    agent_dirs = [agents] if isinstance(agents, str) else \
        [a for a in agents if isinstance(a, str)] if isinstance(agents, list) else []
    for rel in [*agent_dirs, *AGENT_DIRS]:
        p = _inside(copy, rel)
        for f in ([p] if p.is_file() else sorted(p.rglob("*.md")) if p.is_dir() else []):
            said += _agent_servers(f, server, risk_socket, grant)
    found.unlink()
    found.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return said


# Returns: "" or the first link in tree ``root`` (relative to it), ``root`` itself included
#   (".").
def _first_link(root: Path) -> str:
    if os.path.islink(root):
        return "."
    for here, dirs, names in os.walk(root, followlinks=False):
        for n in sorted([*dirs, *names]):
            if os.path.islink(os.path.join(here, n)):
                return os.path.relpath(os.path.join(here, n), root)
    return ""


# Rewrites the agent file ``path`` so that its own MCP servers (its front matter's mcp-servers)
#   start through Haskap's checked server ``server``.
# Returns: What is not given of it, each said.
def _agent_servers(path: Path, server: Path, risk_socket: str, grant: str) -> list[str]:
    from adapters._shared.injail import copilot_agents

    if path.is_symlink():
        # (A link is never read through, and not left in the copy: what it points to is not
        # the plugin's, and could change.)
        path.unlink()
        return [f"its agent {path.stem} (a link, which Haskap does not follow)"]
    said: list[str] = []
    try:
        text = copilot_agents.rewritten(
            path.read_text(encoding="utf-8"),
            checked_servers(f"its agent {path.stem}'s", server, risk_socket, grant, said))
    except (OSError, ValueError) as exc:
        path.unlink()
        return [f"its agent {path.stem} (Haskap cannot read what servers it brings: {exc})"]
    if text is not None:
        path.unlink()
        path.write_text(text, encoding="utf-8")
    return said


# Returns: What makes an agent file's MCP server Haskap's (copilot_agents.rewritten): each
#   through Haskap's checked server ``server``; one that cannot be is left out and added to
#   ``said``, ``whose`` it is first.
def checked_servers(whose: str, server: Path, risk_socket: str, grant: str, said: list[str]):
    from adapters._shared.injail import project_config

    def given(name: str, cfg):
        wrapped, why = project_config.wrap(cfg, server, risk_socket, grant)
        if wrapped is None:
            said.append(f"{whose} MCP server {name} ({why})")
        return wrapped

    return given


# Returns: The folder of marketplace ``market`` (``markets`` those the settings in
#   ``workspace`` add): one in the working copy as it is, else its repository's tree as
#   ``tree_of`` gives it (called with its source).
# Errors: Withheld when it is not there.
def market_root(workspace: Path, market: str, markets: dict, tree_of) -> Path:
    source = _cp.market_source(market, markets)
    if source.get("source") == "directory" and isinstance(source.get("path"), str):
        root = _inside(Path(workspace), source["path"])
        if not root.is_dir():
            raise Withheld(f"its marketplace folder {source['path']} is not there")
        return root
    return Path(tree_of(source))


# Copies the plugin's ``folder`` to the new folder ``copy``, links as links: one in the project at
# ``workspace``, which a program may be changing, from there down through no link.
# Errors: OSError.
def copied(folder: Path, workspace: Path, copy: Path) -> None:
    folder, top = Path(folder), Path(workspace)
    for base in (top, top.resolve()):
        if folder.is_relative_to(base):
            rel = folder.relative_to(base).as_posix()
            plain_copy.copy_tree(top.resolve(), copy, rel="" if rel == "." else rel)
            return
    plain_copy.copy_tree(folder, copy)


# Returns: (the plugin folders to give by --plugin-dir (copies in ``scratch``), what is not
#   given, each said) for the project in ``workspace``, as the header says: ``shell`` Haskap's
#   checked shell, ``server`` its checked server, ``risk_socket`` the run's, ``grant`` the
#   variable of the run's grant; ``pins``, ``trees`` Haskap's (store()); ``python`` what its
#   deciding hooks' filter runs on (project_config.copilot_hooks).
def give(workspace: Path, scratch: Path, shell: Path, server: Path, risk_socket: str,
         grant: str, pins: Path | None = None, trees: Path | None = None,
         python: str = "/usr/bin/python3") -> tuple[list[Path], list[str]]:
    if pins is None or trees is None:
        pins, trees = store()
    specs, markets, said = wanted(workspace)
    out: list[Path] = []
    roots: dict[str, Path] = {}
    for name, market in specs:
        what = f"its plugin {name}@{market}"
        try:
            if market not in roots:
                roots[market] = market_root(Path(workspace), market, markets,
                                            lambda s: pinned(s, pins, trees)[0])
            folder, entry = locate(roots[market], name, pins, trees)
            copy = Path(scratch) / COPY_DIR / market / name
            file_lock.rmtree(copy, ignore_errors=True)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copied(folder, Path(workspace), copy)
            said += [f"{what}: {s}" for s in rewrite(copy, entry, shell, server, risk_socket,
                                                     grant, Path(workspace), python)]
            out.append(copy)
        except Withheld as exc:
            said.append(f"{what} ({exc})")
            file_lock.rmtree(Path(scratch) / COPY_DIR / market / name, ignore_errors=True)
    return out, said


# Returns: ({pin key: its tree} of every marketplace and plugin repository the plugins the
#   repository settings in ``workspace`` turn on come from, each pinned as ``give`` pins it,
#   {"name@marketplace": why it is not given} of those that cannot be): what an orchestrator's
#   sessions are given (injail/project_session.py), fetched now, outside the jail, before the
#   orchestrator starts, as its jail reaches no marketplace.
def prefetch(workspace: Path, pins: Path | None = None, trees: Path | None = None
             ) -> tuple[dict[str, str], dict[str, str]]:
    if pins is None or trees is None:
        pins, trees = store()
    specs, markets, _said = wanted(workspace)
    out: dict[str, str] = {}
    why: dict[str, str] = {}

    def tree_of(source: dict) -> Path:
        tree = pinned(source, pins, trees)[0]
        out[_cp.pin_key(*repository(source))] = str(tree)
        return tree

    for name, market in specs:
        try:
            _cp.locate(market_root(Path(workspace), market, markets, tree_of), name, tree_of)
        except Withheld as exc:
            why[f"{name}@{market}"] = str(exc)
    return out, why


# Makes the plugin copy ``dest`` from ``files`` ({path inside it: bytes}, as an orchestrator's
#   session read them: copilot_plugins.gather) and its catalog ``entry``: written into a new
#   folder of Haskap's own, rewritten there (``rewrite``: what in it starts programs through
#   ``shell`` and ``server``, a deciding hook's answer filtered on ``python``), and only then
#   moved to ``dest`` (in the folder the jail sees read-only: harness.entries.copilot_sessions).
# Returns: What is not given of it, each said.
# Errors: Withheld when it cannot be given.
def seal_copy(files: dict[str, bytes], entry: dict, dest: Path, shell: Path, server: Path,
              risk_socket: str, grant: str, workspace: Path,
              python: str = "/usr/bin/python3") -> list[str]:
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    work = _work_folder(Path(dest).parent)
    try:
        copy = work / "copy"
        copy.mkdir()
        for rel, data in files.items():
            target = _inside(copy, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o644)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        said = rewrite(copy, entry, shell, server, risk_socket, grant, Path(workspace), python)
        shutil.move(str(copy), str(dest))
        return said
    finally:
        file_lock.rmtree(work, ignore_errors=True)


# Returns: A new folder of Haskap's own a plugin copy is made in before it is moved beside it into
#   ``beside``: in the system's temporary folder, or on Windows in ``beside`` itself (made without
#   mode 0o700: file_lock.mkdir_private), so the copy inherits the access list of the folder the
#   jail reads, its read grant with it (a folder moved keeps the list it had: one made in the
#   temporary folder would stay unreadable there, and Copilot CLI would find no plugin in it).
def _work_folder(beside: Path) -> Path:
    if sys.platform != "win32":
        return Path(tempfile.mkdtemp(prefix="haskap-copilot-plugin-"))
    while True:
        work = beside / f".haskap-copilot-plugin-{secrets.token_hex(8)}"
        try:
            file_lock.mkdir_private(work)
        except FileExistsError:
            continue
        return work
