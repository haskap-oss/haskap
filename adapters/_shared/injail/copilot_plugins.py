# adapters/_shared/injail/copilot_plugins.py
# Purpose: How GitHub Copilot CLI's plugins from a marketplace are found, kept in one place for
#   both callers: Copilot CLI's adapter, before a run (adapters/copilot_cli_adapter/plugins.py,
#   which fetches and pins each marketplace outside the jail, makes each plugin's copy and
#   gives what in it starts programs through Haskap's controls), and Haskap's session-start
#   step inside an orchestrator's jail (injail/project_session.py), which reads the folder
#   each hosted session works in as the session starts:
#   * the plugins a folder's repository settings turn on (enabledPlugins, `name@marketplace`:
#     true) and the marketplaces they add (extraKnownMarketplaces), as the pinned 1.0.119
#     reads them (``wanted``); its built-in marketplace (``BUILT_IN``);
#   * a marketplace's or plugin's repository as Haskap fetches it (``repository``: https only,
#     no credentials) and the key its pin is kept under (``pin_key``);
#   * a plugin's folder in a marketplace's tree (``locate``: its catalog's entry, a path inside
#     the tree, or a repository of its own found by the caller), every path reached through no
#     link (``inside``), so nothing outside the tree is read;
#   * a plugin's files as Haskap sends them to be copied (``gather``: plain files only, a link
#     or a special file named, within limits).
# Used by: adapters/copilot_cli_adapter/plugins.py, injail/project_session.py. Standard library
#   only (it runs on the jail's /usr/bin/python3, beside the other in-jail helpers).

from __future__ import annotations

import base64
import json
import os
import re
import stat
from pathlib import Path

try:
    from . import plain_file
except ImportError:  # (run beside it in a jail, not as a package)
    import plain_file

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
# The most of one plugin Haskap copies for a session (its files, their bytes).
MAX_FILES = 2000
MAX_BYTES = 64 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Withheld(ValueError):
    pass


# Returns: The JSON document at ``path``, a file of ``within`` when given.
# Errors: Withheld for a link, or what Copilot CLI would not read as JSON.
def read_doc(path: Path, within=None):
    if path.is_symlink() or within is not None and plain_file.leads_out(path, within):
        raise Withheld(f"{path.name} is a link, which Haskap does not follow")
    try:
        return json.loads(plain_file.read_text(path, within=within))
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
            doc = read_doc(path, workspace)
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
        if not market or not NAME.fullmatch(name) or not NAME.fullmatch(market):
            said.append(f"its plugin {spec} (not name@marketplace)")
            continue
        out.append((name, market))
    sources = {m: (v.get("source") if isinstance(v, dict) else None) for m, v in markets.items()}
    return out, sources, said


# Returns: The source of marketplace ``market`` (``markets`` those the settings add, over the
#   built-in one).
# Errors: Withheld when none is named.
def market_source(market: str, markets: dict) -> dict:
    source = markets.get(market) or BUILT_IN.get(market)
    if not isinstance(source, dict):
        raise Withheld(f"no marketplace {market} is named in its settings")
    return source


# Returns: (its repository's URL, the ref it names ("" for its default branch), the commit it
#   pins ("" for none)) of a marketplace's or plugin's ``source`` (github, git or url), fetched
#   only by one of ``schemes``.
# Errors: Withheld for one Haskap does not fetch.
def repository(source: dict, schemes=SCHEMES) -> tuple[str, str, str]:
    kind = source.get("source")
    if kind == "github" and isinstance(source.get("repo"), str) \
            and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source["repo"]):
        url = f"https://github.com/{source['repo']}.git"
    elif kind in ("git", "url", "git-subdir") and isinstance(source.get("url"), str):
        url = source["url"]
    else:
        raise Withheld(f"its source {json.dumps(source)[:200]} is not one Haskap fetches")
    if not url.startswith(tuple(schemes)) or any(c in url for c in "\n\r\t ") \
            or "@" in url.split("/", 3)[2]:
        raise Withheld(f"{url} is not a public https repository (Haskap fetches only those, "
                       "with no credentials)")
    ref = source.get("ref") if isinstance(source.get("ref"), str) else ""
    sha = source.get("sha") if isinstance(source.get("sha"), str) else ""
    if sha and not _SHA.fullmatch(sha):
        raise Withheld(f"its sha {sha!r} is not a commit")
    return url, ref, sha


# Returns: The key a repository's pin is kept under (Haskap's pins, and the trees an
#   orchestrator's sessions are given): its URL and the commit or ref it names.
def pin_key(url: str, ref: str, sha: str) -> str:
    return f"{url}#{sha or ref or 'HEAD'}"


# Returns: ``rel`` under ``root``, reached through no link (so nothing outside ``root`` is read
#   or written through it).
# Errors: Withheld when it is outside ``root``, or a link is on the way.
def inside(root: Path, rel: str) -> Path:
    root = Path(root)
    path = Path(os.path.normpath(root / rel))
    if path != root and root not in path.parents:
        raise Withheld(f"{rel} is outside its folder")
    here = root
    for part in path.relative_to(root).parts:
        here = here / part
        if here.is_symlink():
            raise Withheld(f"{rel} is reached through a link, which Haskap does not follow")
    return path


# Returns: (the folder of ``name`` in the marketplace at ``root`` (its catalog's entry), its
#   catalog entry): a path inside the marketplace, or a repository of its own, whose tree
#   ``tree_of`` (called with its source) gives.
# Errors: Withheld when it cannot be found as Copilot CLI finds it.
def locate(root: Path, name: str, tree_of) -> tuple[Path, dict]:
    catalog = next((root / c for c in CATALOGS if (root / c).exists() or (root / c).is_symlink()),
                   None)
    if catalog is None:
        raise Withheld("its marketplace has no marketplace.json")
    doc = read_doc(inside(root, str(catalog.relative_to(root))), root)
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
        folder = inside(root, rel)
    elif isinstance(source, dict) and source.get("source") in ("local", "directory") \
            and isinstance(source.get("path"), str):
        folder = inside(root, source["path"])
    elif isinstance(source, dict):
        tree = Path(tree_of(source))
        folder = inside(tree, source["path"]) if isinstance(source.get("path"), str) else tree
    else:
        raise Withheld("its catalog entry's source is not one Copilot CLI reads")
    if not folder.is_dir():
        raise Withheld("its folder is not in its marketplace")
    return folder, entry


# Returns: The plugin manifest Copilot CLI reads in ``folder`` (the first of MANIFESTS), or None.
def manifest_path(folder: Path) -> Path | None:
    return next((folder / m for m in MANIFESTS if (folder / m).is_file()), None)


# Returns: (the plugin's files in ``folder`` ({path relative to it: base64}), what is not
#   copied, each said): plain files in plain folders only, read through no link.
# Errors: Withheld when it is larger than Haskap copies.
def gather(folder: Path) -> tuple[dict[str, str], list[str]]:
    files: dict[str, str] = {}
    said: list[str] = []
    total = 0
    for here, dirs, names in os.walk(folder, followlinks=False):
        for d in list(dirs):
            if os.path.islink(os.path.join(here, d)):
                said.append(f"its {os.path.relpath(os.path.join(here, d), folder)} (a link, "
                            "which Haskap does not copy)")
                dirs.remove(d)
        for n in sorted(names):
            p = os.path.join(here, n)
            rel = os.path.relpath(p, folder)
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode):
                said.append(f"its {rel} (a link or special file, which Haskap does not copy)")
                continue
            total += st.st_size
            if len(files) >= MAX_FILES or total > MAX_BYTES:
                raise Withheld("it is larger than Haskap copies for a session")
            files[rel] = base64.b64encode(plain_file.read_bytes(p, folder)).decode("ascii")
    return files, said
