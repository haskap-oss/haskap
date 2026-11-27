# adapters/copilot_cli_adapter/plugins.py
# Purpose: A working copy's own GitHub Copilot CLI plugins from a marketplace, given through
#   Haskap's controls for a run whose task trusts the folder (`copilot: --trust-folder`), as the
#   pinned 1.0.112 gives them in a folder it trusts: its repository settings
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
#     (its front matter's mcp-servers) through the checked server too. Its extensions
#     (in-process code) stay off, as every extension is in Haskap's run (extensions.mode
#     "disabled"), named. One whose files cannot be read as Copilot CLI reads them is not given.
#   What is not given is named in the outcome.
# Used by: adapters/copilot_cli_adapter/runner.py (prepare), tests/entries.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# Its built-in marketplace (`copilot plugin marketplace --help`).
BUILT_IN = {"awesome-copilot": {"source": "github", "repo": "github/awesome-copilot"}}
# The repository settings files it reads enabledPlugins and extraKnownMarketplaces from, the
# later over the earlier.
SETTINGS = (Path(".claude") / "settings.json", Path(".claude") / "settings.local.json",
            Path(".github") / "copilot" / "settings.json",
            Path(".github") / "copilot" / "settings.local.json")
# Where it looks for a marketplace's catalog and a plugin's manifest, in its order.
CATALOGS = (".plugin/marketplace.json", ".github/plugin/marketplace.json",
            ".claude-plugin/marketplace.json")
MANIFESTS = (".plugin/plugin.json", "plugin.json", ".github/plugin/plugin.json",
             ".claude-plugin/plugin.json")
# A plugin's files it reads when its manifest names none of a kind.
HOOK_FILES = ("hooks.json", "hooks/hooks.json")
MCP_FILES = (".mcp.json",)
LSP_FILES = (".lsp.json", "lsp.json")
AGENT_DIRS = ("agents",)
# The marketplace and plugin repositories Haskap fetches (each over https, as published).
SCHEMES = ("https://",)
# Where the run's copies are (its scratch), and Haskap's pins and fetched trees.
COPY_DIR = "copilot-plugins"
PINS = "pins.json"
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Withheld(ValueError):
    pass


# Returns: (Haskap's file of pins, the folder of fetched trees): its data's and its cache's.
def store() -> tuple[Path, Path]:
    from harness import paths

    return (paths.data_dir() / "copilot-plugins" / PINS,
            paths.cache_dir() / "copilot-plugins" / "trees")


def _read(path: Path):
    if path.is_symlink():
        raise Withheld(f"{path.name} is a link, which Haskap does not follow")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Withheld(f"{path.name} is not JSON Copilot CLI would read ({exc})") from None


# Returns: ([(plugin, marketplace)] the project's repository settings in ``workspace`` turn on,
#   {marketplace: its source} they add, what is not given, each said).
def wanted(workspace) -> tuple[list[tuple[str, str]], dict, list[str]]:
    enabled: dict = {}
    markets: dict = {}
    said: list[str] = []
    for rel in SETTINGS:
        path = Path(workspace) / rel
        if not (path.exists() or path.is_symlink()):
            continue
        try:
            doc = _read(path)
        except Withheld as exc:
            said.append(f"its {rel}'s plugins ({exc})")
            continue
        if not isinstance(doc, dict):
            continue
        if isinstance(doc.get("enabledPlugins"), dict):
            enabled.update(doc["enabledPlugins"])
        if isinstance(doc.get("extraKnownMarketplaces"), dict):
            markets.update(doc["extraKnownMarketplaces"])
    out: list[tuple[str, str]] = []
    for spec, on in enabled.items():
        if on is not True:
            continue
        name, _, market = str(spec).partition("@")
        if not market or not _NAME.fullmatch(name) or not _NAME.fullmatch(market):
            said.append(f"its plugin {spec} (not name@marketplace)")
            continue
        out.append((name, market))
    sources = {m: (v.get("source") if isinstance(v, dict) else None) for m, v in markets.items()}
    return out, sources, said


# Returns: (its repository's URL, the ref it names ("" for its default branch), the commit it
#   pins ("" for none)) of a marketplace's or plugin's ``source`` (github, git or url).
# Errors: Withheld for one Haskap does not fetch.
def repository(source: dict) -> tuple[str, str, str]:
    kind = source.get("source")
    if kind == "github" and isinstance(source.get("repo"), str) \
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source["repo"]):
        url = f"https://github.com/{source['repo']}.git"
    elif kind in ("git", "url", "git-subdir") and isinstance(source.get("url"), str):
        url = source["url"]
    else:
        raise Withheld(f"its source {json.dumps(source)[:200]} is not one Haskap fetches")
    if not url.startswith(SCHEMES) or any(c in url for c in "\n\r\t ") or "@" in url.split(
            "/", 3)[2]:
        raise Withheld(f"{url} is not a public https repository (Haskap fetches only those, "
                       "with no credentials)")
    ref = source.get("ref") if isinstance(source.get("ref"), str) else ""
    sha = source.get("sha") if isinstance(source.get("sha"), str) else ""
    if sha and not _SHA.fullmatch(sha):
        raise Withheld(f"its sha {sha!r} is not a commit")
    return url, ref, sha


def _git(args: list[str], cwd: Path | None = None) -> str:
    from harness.runtime.run_env import subprocess_env

    # (No git configuration of the person's: no credential helper, no rewrite of the URL.)
    env = {**subprocess_env(harness_tools=False), "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false"}
    done = subprocess.run(["git", *(["-C", str(cwd)] if cwd else []), *args], env=env,
                          capture_output=True, text=True, timeout=300, check=False)
    if done.returncode != 0:
        raise Withheld(f"git {args[0]} failed: {(done.stderr or '').strip()[-300:]}")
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
        shutil.rmtree(work / ".git")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work), str(dest))
    finally:
        shutil.rmtree(work, ignore_errors=True)


# Returns: (the tree of ``source``'s repository at its pinned commit, the commit, whether it was
#   pinned now): pinned on first use (``pins``, Haskap's file of pins; ``trees``, its fetched
#   trees), its tree accepted only with the recorded sha256, fetched again at the commit when
#   it is not there.
# Errors: Withheld when it cannot be fetched, or what is there is not what was pinned.
def pinned(source: dict, pins: Path, trees: Path) -> tuple[Path, str, bool]:
    from harness.entries import upstream

    url, ref, sha = repository(source)
    key = f"{url}#{sha or ref or 'HEAD'}"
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
        shutil.rmtree(tree, ignore_errors=True)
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


def _inside(root: Path, rel: str) -> Path:
    path = Path(os.path.normpath(Path(root) / rel))
    if path != Path(root) and Path(root) not in path.parents:
        raise Withheld(f"{rel} is outside its folder")
    return path


# Returns: (the folder of ``name`` in the marketplace at ``root`` (its catalog's entry), its
#   catalog entry): a path inside the marketplace, or a repository of its own, pinned.
def locate(root: Path, name: str, pins: Path, trees: Path) -> tuple[Path, dict]:
    catalog = next((root / c for c in CATALOGS if (root / c).exists()), None)
    if catalog is None:
        raise Withheld("its marketplace has no marketplace.json")
    doc = _read(catalog)
    entries = doc.get("plugins") if isinstance(doc, dict) else None
    entry = next((e for e in entries or [] if isinstance(e, dict) and e.get("name") == name),
                 None)
    if entry is None:
        raise Withheld("its marketplace does not list it")
    source = entry.get("source")
    base = (doc.get("metadata") or {}).get("pluginRoot") if isinstance(doc.get("metadata"),
                                                                       dict) else None
    if isinstance(source, str) or source is None:
        rel = source or name
        if base and not rel.startswith("./"):
            rel = str(Path(base) / rel)
        folder = _inside(root, rel)
    elif isinstance(source, dict) and source.get("source") in ("local", "directory") \
            and isinstance(source.get("path"), str):
        folder = _inside(root, source["path"])
    elif isinstance(source, dict):
        tree, _commit, _new = pinned(source, pins, trees)
        folder = _inside(tree, source["path"]) if isinstance(source.get("path"), str) else tree
    else:
        raise Withheld("its catalog entry's source is not one Copilot CLI reads")
    if folder.is_symlink() or not folder.is_dir():
        raise Withheld("its folder is not in its marketplace")
    return folder, entry


# Returns: The plugin manifest Copilot CLI reads in ``folder`` (the first of MANIFESTS), or None.
def manifest_path(folder: Path) -> Path | None:
    return next((folder / m for m in MANIFESTS if (folder / m).is_file()), None)


# Rewrites the plugin copy ``copy`` so that what in it starts programs is given as Haskap gives a
#   project's own (the header), ``shell`` Haskap's checked shell and ``server`` its checked
#   server; ``entry`` its catalog entry (whose fields are its manifest where it has none).
# Returns: What is not given of it, each said.
# Errors: Withheld when a file of it that starts programs cannot be read as Copilot CLI reads it.
def rewrite(copy: Path, entry: dict, shell: Path, server: Path, risk_socket: str,
            grant: str, workspace: Path) -> list[str]:
    from adapters._shared.injail import project_config

    said: list[str] = []
    found = manifest_path(copy)
    if found is None:
        found = copy / "plugin.json"
        found.write_text(json.dumps({k: v for k, v in entry.items() if k != "source"},
                                    indent=2) + "\n", encoding="utf-8")
    manifest = _read(found)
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
            (doc or {}).get("hooks") if isinstance(doc, dict) else None, shell, workspace, False)
        said.extend(s)
        return given

    for p in files("hooks", HOOK_FILES):
        doc = _read(p)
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
        doc = _read(p)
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
            shutil.rmtree(tmp, ignore_errors=True)
        said.extend(s)
        return given or {"lspServers": {}}

    for p in files("lspServers", LSP_FILES):
        doc = _read(p)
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
    ext = manifest.get("extensions")
    if ext or (copy / "extensions").is_dir():
        said.append("its extensions (in-process code, off in Haskap's run as every extension "
                    "is)")
    found.unlink()
    found.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return said


# Rewrites the agent file ``path`` so that its own MCP servers (its front matter's mcp-servers)
#   start through Haskap's checked server ``server``.
# Returns: What is not given of it, each said.
def _agent_servers(path: Path, server: Path, risk_socket: str, grant: str) -> list[str]:
    import yaml

    from adapters._shared.injail import project_config

    try:
        text = path.read_text(encoding="utf-8")
        front, body = project_config.front_matter(text)
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    key = next((k for k in ("mcp-servers", "mcpServers") if isinstance(front.get(k), dict)), "")
    if not key:
        return []
    said: list[str] = []
    out = {}
    for n, cfg in front[key].items():
        wrapped, why = project_config.wrap(cfg, server, risk_socket, grant)
        if wrapped is None:
            said.append(f"its agent {path.stem}'s MCP server {n} ({why})")
        else:
            out[n] = wrapped
    path.unlink()
    path.write_text("---\n" + yaml.safe_dump({**front, key: out}, sort_keys=False)
                    + "---\n" + body, encoding="utf-8")
    return said


# Returns: (the plugin folders to give by --plugin-dir (copies in ``scratch``), what is not
#   given, each said) for the project in ``workspace``, as the header says: ``shell`` Haskap's
#   checked shell, ``server`` its checked server, ``risk_socket`` the run's, ``grant`` the
#   variable of the run's grant; ``pins``, ``trees`` Haskap's (store()).
def give(workspace: Path, scratch: Path, shell: Path, server: Path, risk_socket: str,
         grant: str, pins: Path | None = None, trees: Path | None = None
         ) -> tuple[list[Path], list[str]]:
    if pins is None or trees is None:
        pins, trees = store()
    specs, markets, said = wanted(workspace)
    out: list[Path] = []
    roots: dict[str, Path] = {}
    for name, market in specs:
        what = f"its plugin {name}@{market}"
        try:
            if market not in roots:
                source = markets.get(market) or BUILT_IN.get(market)
                if not isinstance(source, dict):
                    raise Withheld(f"no marketplace {market} is named in its settings")
                if source.get("source") == "directory" and isinstance(source.get("path"), str):
                    root = _inside(Path(workspace), source["path"])
                    if root.is_symlink() or not root.is_dir():
                        raise Withheld(f"its marketplace folder {source['path']} is not there")
                    roots[market] = root
                else:
                    roots[market] = pinned(source, pins, trees)[0]
            folder, entry = locate(roots[market], name, pins, trees)
            copy = Path(scratch) / COPY_DIR / market / name
            shutil.rmtree(copy, ignore_errors=True)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(folder, copy, symlinks=True)
            said += [f"{what}: {s}" for s in rewrite(copy, entry, shell, server, risk_socket,
                                                     grant, Path(workspace))]
            out.append(copy)
        except Withheld as exc:
            said.append(f"{what} ({exc})")
            shutil.rmtree(Path(scratch) / COPY_DIR / market / name, ignore_errors=True)
    return out, said
