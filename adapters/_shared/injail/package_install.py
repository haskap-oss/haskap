# adapters/_shared/injail/package_install.py
# Purpose: Haskap's install of a project's own agent packages inside the jail, before the agent
#   starts, through the run's one way out (its proxy, "proxy"), as the agent itself would
#   install them but with no install script ever run:
#   * OpenCode's plugin packages (an opencode.json "plugins" entry naming an npm package or a
#     git repository, which OpenCode installs itself with npm's own installer, Arborist, scripts
#     off: packages/util/src/npm.ts): each by the pinned npm into a folder of its own (as
#     OpenCode keeps each in a folder of its own), saved as OpenCode saves it, so the folder's
#     package.json names it; a git one over https only (npm fetching it as OpenCode's installer
#     does: the commit its entry names, else the one upstream resolves);
#   * pi's packages (a .pi/settings.json "packages" entry): an npm one by the pinned npm into
#     one prefix (pi's own `npm install <specs> --prefix <root> --legacy-peer-deps`, scripts off);
#     a git one cloned over https only (pi's own `git clone <repo> <root>/<host>/<path>`, then
#     `git checkout <ref>` when its entry names one) and its dependencies installed in it as pi
#     installs them (`npm install --omit=dev`, scripts off).
#   Each install is kept (a folder per package, made once and reused, one install at a time per
#   folder), so a later session naming the same package has it at once, as the agent's own
#   cache would. What failed is said, never left out.
#   Usage: package_install.py SPEC (JSON {"kind": "opencode" | "pi", "node", "npm" (the pinned
#   npm's npm-cli.js), "root", "proxy", and "packages" (OpenCode's: [spec], pi's: {"npm":
#   [spec], "git": [{"repo", "host", "path", "ref"}]})}); prints JSON {"dirs": {spec: folder},
#   "failed": {spec: why}}. package_install.py SPEC --opencode-sh (SPEC with OpenCode's
#   "entries", "plugin", "preload", "preload_spec", "said") prints the sh that gives OpenCode
#   its installed plugin packages (opencode_sh).
# Used by: adapters/opencode_adapter/runner.py, adapters/pi_adapter/runner.py (in the entry's
#   jail, before the agent starts) and injail/project_session.py (as a hosted session starts).
#   Standard library only.

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: msvcrt's lock on the file's first byte in its place
    fcntl = None
    import msvcrt

# How long one package's install may take.
TIMEOUT = 600
REGISTRY = "https://registry.npmjs.org/"
# git's only protocol here: https (its way out is a proxy for port 443 alone).
GIT_ONLY_HTTPS = (("protocol.allow", "never"), ("protocol.https.allow", "always"))


# Returns: The environment npm and git run in for ``spec`` under ``root``: npm's cache and its
#   settings files the run's own (empty), its update check off, the run's way out as their
#   proxy, git told https alone and never to ask for a password.
def environment(spec: dict, root: Path) -> dict:
    for f in ("npmrc", "npmrc-global"):
        p = root / f
        if not p.exists():
            p.write_text("", encoding="utf-8")
    (root / "home").mkdir(exist_ok=True)
    # (On Windows the agent's own PATH, which names the system's folders and git's, and what
    # every program needs there.)
    windows = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "PATHEXT", "ComSpec",
                                          "PATH") if k in os.environ} \
        if sys.platform == "win32" else {}
    path = os.pathsep.join([str(Path(spec["node"]).parent), windows.get("PATH")
                            or "/usr/bin:/bin"])
    env = {**windows, "PATH": path, "HOME": str(root / "home"),
           **({"USERPROFILE": str(root / "home")} if windows else {}),
           "LANG": "C.UTF-8", "npm_config_cache": str(root / "cache"),
           "npm_config_userconfig": str(root / "npmrc"),
           "npm_config_globalconfig": str(root / "npmrc-global"),
           "npm_config_update_notifier": "false", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_COUNT": str(len(GIT_ONLY_HTTPS)),
           **{f"GIT_CONFIG_KEY_{i}": k for i, (k, _v) in enumerate(GIT_ONLY_HTTPS)},
           **{f"GIT_CONFIG_VALUE_{i}": v for i, (_k, v) in enumerate(GIT_ONLY_HTTPS)}}
    if spec.get("proxy"):
        # (Plain http too, for a tarball by an http:// address: the way out relays it only to
        # the hosts the run was given for that, on port 80.)
        env.update({k: spec["proxy"] for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY",
                                                "http_proxy")})
        env.update({k: "127.0.0.1,localhost" for k in ("NO_PROXY", "no_proxy")})
    return env


# Runs ``argv`` (in ``cwd``); Returns: "" when it succeeded, else why not.
def run(argv: list[str], env: dict, cwd: Path | None = None) -> str:
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if done.returncode == 0:
        return ""
    last = [ln for ln in (done.stderr or done.stdout).strip().splitlines() if ln.strip()]
    return " | ".join(last[-3:]) or f"exit {done.returncode}"


# Returns: The folder of its own a package ``spec`` is installed in under ``root``.
def folder_of(root: Path, spec: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", spec).strip("-")[:48] or "package"
    return root / "packages" / f"{safe}-{hashlib.sha256(spec.encode()).hexdigest()[:12]}"


# A file lock held while ``path`` is made (one install at a time per folder).
class _Lock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.f = open(self.path, "a")
        if fcntl is not None:
            fcntl.flock(self.f, fcntl.LOCK_EX)
            return self
        self.f.seek(0)
        while True:
            # (LK_LOCK gives up after 10 seconds; another install may take minutes.)
            try:
                msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)
                return self
            except OSError:
                continue

    def __exit__(self, *a):
        if fcntl is not None:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        else:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        self.f.close()


# Returns: (the folder OpenCode loads plugin package ``spec`` from, "" or why it failed):
#   installed by the pinned npm into a folder of its own, saved there as OpenCode's installer
#   saves it (so its package.json names it), no install script run.
def opencode_one(spec: dict, root: Path, env: dict, pkg: str) -> tuple[str, str]:
    # (A git repository named by ssh or git:// on a host that serves https too is installed
    # from its https form, which Haskap's parse of the entry gave: its "from".)
    source = next((e.get("from") for e in spec.get("entries") or []
                   if e.get("spec") == pkg and isinstance(e.get("from"), str)), pkg)
    where = folder_of(root, pkg)
    done = where / ".haskap-installed"
    where.mkdir(parents=True, exist_ok=True)
    with _Lock(where.parent / f"{where.name}.lock"):
        if not done.is_file():
            (where / "package.json").write_text("{}\n", encoding="utf-8")
            why = run([spec["node"], spec["npm"], "install", "--prefix", str(where),
                       "--ignore-scripts", "--no-audit", "--no-fund", "--save", "--save-prod",
                       "--save-prefix=", "--loglevel=warn", f"--registry={REGISTRY}", "--", source],
                      env)
            if why:
                return "", why
            try:
                deps = json.loads((where / "package.json").read_text(encoding="utf-8")).get(
                    "dependencies") or {}
                name = next(iter(deps))
            except (OSError, ValueError, StopIteration, AttributeError):
                return "", "npm installed it under no name"
            done.write_text(name, encoding="utf-8")
        name = done.read_text(encoding="utf-8").strip()
    found = where / "node_modules" / name
    return (str(found), "") if found.is_dir() else ("", "it is not where npm installed it")


# Returns: (the folder pi loads git package ``source`` ({"repo", "host", "path", "ref"}) from,
#   "" or why it failed): cloned over https, its ref checked out, its dependencies installed in
#   it as pi installs them, no install script run.
def pi_git(spec: dict, root: Path, env: dict, source: dict) -> tuple[str, str]:
    where = root / "git" / source["host"] / source["path"]
    done = where.parent / f".{where.name}.haskap-installed"
    where.parent.mkdir(parents=True, exist_ok=True)
    with _Lock(where.parent / f".{where.name}.lock"):
        if not done.is_file():
            if where.exists():
                import shutil

                shutil.rmtree(where, ignore_errors=True)
            why = run(["git", "clone", "--quiet", source["repo"], str(where)], env)
            if not why and source.get("ref"):
                why = run(["git", "checkout", "--quiet", source["ref"]], env, cwd=where)
            if not why and (where / "package.json").is_file():
                why = run([spec["node"], spec["npm"], "install", "--omit=dev", "--ignore-scripts",
                           "--no-audit", "--no-fund", "--loglevel=warn",
                           f"--registry={REGISTRY}"], env, cwd=where)
            if why:
                return "", why
            done.write_text(source["repo"], encoding="utf-8")
    return str(where), ""


# Returns: {"dirs": {spec: folder}, "failed": {spec: why}} for ``spec``'s packages.
def install(spec: dict) -> dict:
    root = Path(spec["root"])
    root.mkdir(parents=True, exist_ok=True)
    env = environment(spec, root)
    dirs: dict = {}
    failed: dict = {}
    if spec.get("kind") == "opencode":
        for pkg in spec.get("packages") or []:
            found, why = opencode_one(spec, root, env, pkg)
            (dirs.__setitem__(pkg, found) if found else failed.__setitem__(pkg, why))
        return {"dirs": dirs, "failed": failed}
    packages = spec.get("packages") or {}
    npm = list(packages.get("npm") or [])
    if npm:
        prefix = Path(spec.get("prefix") or root / "npm")
        prefix.mkdir(exist_ok=True)
        with _Lock(root / ".npm.lock"):
            why = run([spec["node"], spec["npm"], "install", "--prefix", str(prefix),
                       "--ignore-scripts", "--legacy-peer-deps", "--no-audit", "--no-fund",
                       "--no-save", "--no-package-lock", "--loglevel=warn",
                       f"--registry={REGISTRY}", "--", *npm], env)
        for s in npm:
            name = re.sub(r"(?<=.)@.*$", "", s)
            found = prefix / "node_modules" / name
            if not why and found.is_dir():
                dirs[s] = str(found)
            else:
                failed[s] = why or "it is not where npm installed it"
    for source in packages.get("git") or []:
        found, why = pi_git(spec, root, env, source)
        key = source.get("source") or source["repo"]
        (dirs.__setitem__(key, found) if found else failed.__setitem__(key, why))
    return {"dirs": dirs, "failed": failed}


# (Haskap's side, before a launch.) Returns: (the pinned Node's node and the pinned npm's
#   npm-cli.js (the Node toolchain's, config/toolchains.yaml) in ``dest``, for a jail that reads
#   only what is the run's: node and npm copied), or None where
#   the pinned Node toolchain is not installed.
def npm_tool(dest: Path) -> tuple[Path, Path] | None:
    import shutil

    from harness.runtime import toolchains

    found = toolchains.node()
    if not found:
        return None
    # (Windows' Node has its program and its npm at the top of its folder.)
    home = Path(found["home"])
    program = home / toolchains.NODE_PROGRAM
    npm = (home if sys.platform == "win32" else home / "lib") / "node_modules" / "npm"
    if not program.is_file() or not (npm / "bin" / "npm-cli.js").is_file():
        return None
    dest = Path(dest)
    shutil.rmtree(dest, ignore_errors=True)
    (dest / "bin").mkdir(parents=True)
    node = dest / "bin" / program.name
    # A copy, never a link: ``dest`` is in the run's own scratch, which the run writes (it is
    # sealed read-only only in the jail that uses it), and a link would make the pinned Node,
    # and every installation sharing its file (harness.entries.shared_files), one write away.
    shutil.copy2(program, node)
    shutil.copytree(npm, dest / "npm", symlinks=True)
    return node, dest / "npm" / "bin" / "npm-cli.js"


# Returns: (OpenCode's "plugins" entries for ``spec``'s plugin packages as installed (``out``):
#   each entry as the project wrote it, its package the folder it was installed in; the entries
#   Haskap's preload checks as they load ({"rel", "path"}); what is not given, each said).
def opencode_plugins(spec: dict, out: dict) -> tuple[list, list[dict], list[str]]:
    plugins: list = []
    entries: list[dict] = []
    said: list[str] = []
    for item in spec.get("entries") or []:
        found = out["dirs"].get(item["spec"])
        if not found:
            said.append(f"its plugin {item['spec']} (npm could not install it: "
                        f"{out['failed'].get(item['spec']) or 'no reason given'})")
            continue
        e = item.get("entry")
        plugins.append({**e, "package": found} if isinstance(e, dict) else found)
        entries.append({"rel": item["spec"], "path": found})
    return plugins, entries, said


# Returns: {variable: value} that gives an OpenCode launch ``spec``'s plugin packages installed: a
#   configuration of its own naming each package's folder before Haskap's own plugin
#   (OPENCODE_CONFIG_CONTENT, so Haskap's hooks run last), and Haskap's preload told to check
#   each as it loads, every file again as it loads (HASKAP_OC_PLUGINS, the run's own entries
#   kept). What is not given is added to ``spec``'s "said" file.
def opencode_env(spec: dict) -> dict[str, str]:
    plugins, entries, said = opencode_plugins(spec, install(spec))
    told = dict(spec.get("preload_spec") or {})
    try:
        told.update(json.loads(os.environ.get("HASKAP_OC_PLUGINS") or "{}"))
    except ValueError:
        pass
    told["entries"] = [*(told.get("entries") or []), *entries]
    told["recheck"] = True
    if said and spec.get("said"):
        try:
            have = json.loads(Path(spec["said"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            have = []
        Path(spec["said"]).write_text(json.dumps([*have, *said]) + "\n", encoding="utf-8")
    content = {"plugins": [*plugins, spec["plugin"]]}
    return {"OPENCODE_CONFIG_CONTENT": json.dumps(content), "HASKAP_OC_PLUGINS": json.dumps(told),
            "BUN_INSPECT_PRELOAD": str(spec["preload"])}


# Returns: The sh that sets opencode_env(``spec``)'s variables (for an OpenCode launch's eval).
def opencode_sh(spec: dict) -> str:
    import shlex

    return "".join(f"export {k}={shlex.quote(v)}\n" for k, v in opencode_env(spec).items())


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 2) or (len(argv) == 2 and argv[1] != "--opencode-sh"):
        sys.stderr.write("package_install.py SPEC [--opencode-sh]\n")
        return 64
    try:
        spec = json.loads(argv[0])
        if len(argv) == 2:
            sys.stdout.write(opencode_sh(spec))
            return 0
        out = install(spec)
    except Exception as exc:  # noqa: BLE001 - said, never hidden
        sys.stderr.write(f"Haskap could not install the project's packages ({exc})\n")
        return 65
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
