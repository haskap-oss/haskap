# tests/execution/test_pnpm_workspace.py
# Purpose: Checks pnpm workspaces: installs from the root's one lockfile with `workspace:` packages
#   linked in the application sandbox, refusal in words of shapes that would install otherwise,
#   and how the dependency check reads `workspace:` and `catalog:` dependencies.
# Used by: pytest (scripts/run_tests.py collects it).
# Installs run through the registry relay with the pinned pnpm only
# (tests/execution/test_pnpm_toolchain.py). What would install other than the lockfile and
# the packages declare, or reach outside the root, is refused before anything runs
# (dep_files.pnpm_install). The dependency check treats a `workspace:` package as the
# candidate's own code, a `catalog:` range as its catalog's, and holds each package's
# package.json to the root's lockfile.
#
# Behaviour of the pinned pnpm 10.34.9 these rules rest on (tried on these stand-in
# workspaces): installing in a package's directory installs the whole workspace from the
# root's lockfile; `--filter <pkg>` without `...`, and `recursiveInstall: false` at the
# root, leave packages without their dependencies and exit 0; a pnpm-workspace.yaml's
# `storeDir`, `virtualStoreDir` and `modulesDir` are honoured outside the root over the
# environment's; a `packageManager` of another pnpm major runs anyway.

# ruff: noqa: F811  (test_pnpm_toolchain.py's fixtures, taken by name)
from __future__ import annotations

import difflib
import json
from pathlib import Path

import pytest

from harness.decide.checks import deps as dep_check
from harness.runtime import dep_files
from harness.specialists import launch
from tests.execution.test_pnpm_toolchain import (  # noqa: F401  (fixtures)
    LEFT,
    PNPM,
    RIGHT,
    SCOPE,
    TARBALLS,
    _asked_relay,
    own_tmp,
    pnpm_ok,
    registry,
    standin_pnpm,
)

LOCK = f"""lockfileVersion: '9.0'

settings:
  autoInstallPeers: true
  excludeLinksFromLockfile: false

importers:

  .: {{}}

  packages/lib:
    dependencies:
      '{SCOPE}/pn-left':
        specifier: ^1.0.0
        version: 1.0.0

  packages/web:
    dependencies:
      '{SCOPE}/pn-right':
        specifier: ^2.0.0
        version: 2.0.0
      '@ws/lib':
        specifier: workspace:*
        version: link:../lib

packages:

  '{SCOPE}/pn-left@1.0.0':
    resolution: {{integrity: {LEFT}}}

  '{SCOPE}/pn-right@2.0.0':
    resolution: {{integrity: {RIGHT}}}

snapshots:

  '{SCOPE}/pn-left@1.0.0': {{}}

  '{SCOPE}/pn-right@2.0.0':
    dependencies:
      '{SCOPE}/pn-left': 1.0.0
"""
WORKSPACE = "packages:\n  - 'packages/*'\n"
WEB_SERVER = """const http = require('http');
const lib = require('@ws/lib');
const right = require('@haskap-fixture/pn-right');
http.createServer((req, res) => {
  res.setHeader('Content-Type', 'text/html');
  res.end('<p id="v">ws-ok:' + lib + '|' + right + '</p>');
}).listen(Number(process.env.PORT), '127.0.0.1');
"""


# Writes `data` to `tree/rel`, as text or as indented JSON, creating parent folders.
def _write(tree: Path, rel: str, data) -> None:
    p = tree / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data if isinstance(data, str) else json.dumps(data, indent=2) + "\n")


# Creates the stand-in workspace: web (the application) depends on the workspace's lib
# (`workspace:*`) and a registry package; lib on another registry package. One lockfile,
# at the root. Returns: the workspace root.
def _workspace(tmp: Path, name: str = "ws") -> Path:
    tree = tmp / name
    _write(tree, "package.json", {"name": "ws-root", "version": "1.0.0", "private": True,
                                  "packageManager": f"pnpm@{PNPM['version']}"})
    _write(tree, "pnpm-workspace.yaml", WORKSPACE)
    _write(tree, "pnpm-lock.yaml", LOCK)
    _write(tree, "packages/lib/package.json",
           {"name": "@ws/lib", "version": "1.0.0", "main": "index.js",
            "dependencies": {f"{SCOPE}/pn-left": "^1.0.0"}})
    _write(tree, "packages/lib/index.js",
           "module.exports = 'lib+' + require('@haskap-fixture/pn-left');\n")
    _write(tree, "packages/web/package.json",
           {"name": "@ws/web", "version": "1.0.0", "private": True,
            "scripts": {"start": "node server.js"},
            "dependencies": {"@ws/lib": "workspace:*", f"{SCOPE}/pn-right": "^2.0.0"}})
    _write(tree, "packages/web/server.js", WEB_SERVER)
    return tree


# Builds a launch record with one node service `web` in `cwd` and the given preparation steps.
def _rec(prepare: list[str], cwd: str = "packages/web", argv=("node", "server.js")) -> dict:
    svc = launch._service("web", "node", list(argv), cwd=cwd or ".", prepare=prepare)
    return {"services": [svc], "open": {"service": "web", "path": "/"}}


FROZEN = ["pnpm", "install", "--frozen-lockfile"]
# How the web service is prepared: in its own directory (pnpm installs the
# whole workspace from the root), or at the root, filtered to it and what it
# depends on.
WAYS = {"in-package": _rec(FROZEN),
        "filtered": _rec([*FROZEN, "--filter", "@ws/web..."], cwd="",
                         argv=("node", "packages/web/server.js"))}


# Updates the JSON file `tree/rel`: a None value removes a key, a dict merges into a dict,
# anything else replaces it.
def _json(tree: Path, rel: str, **changes) -> None:
    pkg = json.loads((tree / rel).read_text())
    for k, v in changes.items():
        if v is None:
            pkg.pop(k, None)
        elif isinstance(v, dict) and isinstance(pkg.get(k), dict):
            pkg[k] = {**pkg[k], **v}
        else:
            pkg[k] = v
    _write(tree, rel, pkg)


# Returns: a change that appends the line `line` to `where` in a tree (creating the file).
def _setting(line: str, where: str = "pnpm-workspace.yaml"):
    # Appends the setting line to the file in `tree`.
    def change(tree: Path) -> None:
        p = tree / where
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text((p.read_text() if p.is_file() else "") + line + "\n")
    return change


# Returns: a change that replaces `old` (which must be present) by `new` in the tree's
# pnpm-lock.yaml.
def _lock(old: str, new: str):
    # Applies the replacement to `tree`'s pnpm-lock.yaml.
    def change(tree: Path) -> None:
        text = (tree / "pnpm-lock.yaml").read_text()
        assert old in text
        (tree / "pnpm-lock.yaml").write_text(text.replace(old, new))
    return change


# Leaves only the packages in the tree, so the web package's workspace root is outside it.
def _outside_repository(tree: Path) -> None:
    # The repository is the web package alone; its workspace is above it.
    for rel in ("pnpm-workspace.yaml", "pnpm-lock.yaml", "package.json"):
        (tree / rel).unlink()


# Replaces packages/lib by a symbolic link to a folder outside the tree.
def _linked_out(tree: Path) -> None:
    out = tree.parent / "elsewhere"
    out.mkdir()
    _write(out, "package.json", {"name": "@ws/lib", "version": "1.0.0"})
    lib = tree / "packages/lib"
    for p in sorted(lib.iterdir()):
        p.unlink()
    lib.rmdir()
    lib.symlink_to(out, target_is_directory=True)


# Every shape Haskap refuses, with the words that say so. Each is one change
# of the workspace above, which installs and starts as it is.
REFUSED = {
    "hoisted": (_setting("nodeLinker: hoisted"), "sets nodeLinker hoisted"),
    "pnp": (_setting("nodeLinker: pnp"), "sets nodeLinker pnp"),
    "hoisted-npmrc": (_setting("node-linker=hoisted", ".npmrc"), ".npmrc sets nodeLinker hoisted"),
    "shamefully": (_setting("shamefullyHoist: true"), "sets shamefullyHoist"),
    "shamefully-package-npmrc": (_setting("shamefully-hoist=true", "packages/web/.npmrc"),
                                 "packages/web/.npmrc sets shamefullyHoist"),
    "public-hoist": (_setting("publicHoistPattern: ['*']"), "sets publicHoistPattern"),
    "inject-all": (_setting("injectWorkspacePackages: true"), "sets injectWorkspacePackages"),
    "injected": (lambda t: _json(t, "packages/web/package.json",
                                 dependenciesMeta={"@ws/lib": {"injected": True}}),
                 "packages/web/package.json injects @ws/lib"),
    "lockfile-per-package": (_setting("sharedWorkspaceLockfile: false"),
                             "sets sharedWorkspaceLockfile false"),
    "root-only": (_setting("recursiveInstall: false"), ("sets recursiveInstall false, so pnpm "
                                                        "install at the root would install the "
                                                        "root alone")),
    "ignore-workspace": (_setting("ignore-workspace=true", ".npmrc"), "sets ignoreWorkspace"),
    "store-outside": (_setting("storeDir: ../store"), "sets storeDir '../store', outside"),
    "virtual-store-abs": (_setting("virtualStoreDir: /tmp/vs"), "sets virtualStoreDir '/tmp/vs'"),
    "modules-outside": (_setting("modules-dir=../nm", ".npmrc"), "sets modulesDir '../nm'"),
    "packages-outside": (_setting("  - '../shared/*'"), "takes packages from '../shared/*'"),
    "importer-outside": (_lock("  packages/web:\n", "  ../shared:\n    dependencies: {}\n\n"
                                                    "  packages/web:\n"),
                         "installs the package ../shared, outside the workspace root"),
    "link-outside": (_lock("version: link:../lib", "version: link:../../../elsewhere"),
                     "links @ws/lib of packages/web to link:../../../elsewhere, outside"),
    "file-outside": (lambda t: _json(t, "packages/web/package.json",
                                     dependencies={"x": "file:../../../x.tgz"}),
                     "takes x from 'file:../../../x.tgz', outside the workspace root"),
    "package-linked-out": (_linked_out, "packages/lib leaves the repository by a symbolic link"),
    "other-manager": (lambda t: _json(t, "package.json", packageManager="yarn@4.1.0"),
                      "says the project uses yarn 4.1.0 (packageManager)"),
    "other-pnpm-major": (lambda t: _json(t, "package.json", packageManager="pnpm@9.15.9"),
                         (f"pins pnpm 9.15.9 (packageManager), and the pinned pnpm is "
                          f"{PNPM['version']}, another major version")),
    "strict-version": (lambda t: (_json(t, "package.json", packageManager="pnpm@10.0.0"),
                                  _setting("packageManagerStrictVersion: true")(t)),
                       "with packageManagerStrictVersion on"),
    "root-outside": (_outside_repository, "the workspace's root is outside the repository"),
    "own-lockfile": (lambda t: _write(t, "packages/web/pnpm-lock.yaml", LOCK),
                     "packages/web/pnpm-lock.yaml: a package of the workspace"),
    # An empty pnpm-workspace.yaml makes a workspace root as any does.
    "workspace-in-package": (lambda t: (t / "packages/web/pnpm-workspace.yaml").write_text(""),
                             "the workspace at packages/web has no pnpm-lock.yaml at its root"),
    "not-a-package": (lambda t: (t / "packages/web").rename(t / "web"),
                      "the service's directory web is not one of the packages"),
    "lockfile-above": (lambda t: ((t / "pnpm-workspace.yaml").unlink(), _write(
        t, "packages/web/package.json", {"name": "web", "version": "1.0.0", "dependencies": {
            f"{SCOPE}/pn-right": "^2.0.0"}})),
                       "pnpm-lock.yaml is in the repository's top, above the service's directory"),
}
# Preparations of the web package Haskap does not run, on the workspace as it is.
REFUSED_PREPARE = {
    "filter-alone": ([*FROZEN, "--filter", "@ws/web"],
                     "installs packages/web without the workspace package packages/lib"),
    "filter-other": ([*FROZEN, "--filter", "@ws/lib..."],
                     "does not install the service's own package (packages/web)"),
    "filter-dir": ([*FROZEN, "--filter", "./packages/web"],
                   "--filter './packages/web' is not a package of the workspace by its name"),
    "filter-unknown": ([*FROZEN, "--filter", "@ws/nope..."],
                       "--filter '@ws/nope...' is not a package of the workspace by its name"),
    "unfrozen-too": ([*FROZEN, "--no-frozen-lockfile"],
                     "gives pnpm install '--no-frozen-lockfile'"),
    "hoist-flag": ([*FROZEN, "--shamefully-hoist"], "gives pnpm install '--shamefully-hoist'"),
    "store-flag": ([*FROZEN, "--store-dir", "/x"], "gives pnpm install '--store-dir'"),
}
# What is installed as declared, accepted as it is.
ACCEPTED = {
    "isolated": _setting("nodeLinker: isolated"),
    "store-inside": _setting("storeDir: .pnpm-store"),
    "same-major": lambda t: _json(t, "package.json", packageManager="pnpm@10.0.0+sha512.abc"),
    "no-package-manager": lambda t: _json(t, "package.json", packageManager=None),
    "shared-lockfile": _setting("sharedWorkspaceLockfile: true"),
    "settings-only-workspace": lambda t: (t / "pnpm-workspace.yaml").write_text(
        WORKSPACE + "onlyBuiltDependencies: []\n"),
}


# The shapes refused for a preparation at the root (the service starting
# one of its packages): in a package's directory they install as declared.
AT_ROOT = {"root-only": _rec(FROZEN, cwd="", argv=("node", "packages/web/server.js"))}


# Returns: the launch record a refused shape is checked with: the root preparation for
# AT_ROOT shapes, the refused preparation for REFUSED_PREPARE ones, else the in-package one
# (or one in `web` when the shape moved the package there).
def _shape_rec(tree: Path, shape: str) -> dict:
    if shape in AT_ROOT:
        return AT_ROOT[shape]
    if shape in REFUSED_PREPARE:
        return _rec(REFUSED_PREPARE[shape][0])
    return WAYS["in-package"] if (tree / "packages/web").is_dir() else _rec(FROZEN, cwd="web")


# Returns: launch.validate's refusals for `rec` on `tree`, without requiring readiness.
def _said(tree: Path, rec: dict) -> list[str]:
    return launch.validate(rec, tree, require_ready=False)


# The workspace, and each accepted variant, validates with no refusal for both ways of
# preparing it; an AT_ROOT shape is accepted when prepared in the package's directory.
@pytest.mark.parametrize("way", list(WAYS))
def test_a_workspace_is_launched_as_it_is(tmp_path, standin_pnpm, way):
    tree = _workspace(tmp_path)
    assert _said(tree, WAYS[way]) == []
    for name, change in ACCEPTED.items():
        tree = _workspace(tmp_path, f"ok-{name}")
        change(tree)
        assert _said(tree, WAYS[way]) == [], name
    for shape in AT_ROOT:
        tree = _workspace(tmp_path, f"in-package-{shape}")
        REFUSED[shape][0](tree)
        assert _said(tree, WAYS["in-package"]) == [], shape


# Every refused workspace shape and preparation gets a refusal containing its expected words.
@pytest.mark.parametrize("shape", list(REFUSED) + list(REFUSED_PREPARE))
def test_an_unsupported_workspace_is_refused_with_words(tmp_path, standin_pnpm, shape):
    tree = _workspace(tmp_path)
    change, words = REFUSED[shape] if shape in REFUSED else (lambda t: None,
                                                              REFUSED_PREPARE[shape][1])
    change(tree)
    said = _said(tree, _shape_rec(tree, shape))
    assert any(words in s for s in said), said


# Opens a browser session on the launched application and reads `#v` from its page.
# Returns: the session's phases and the text read.
def _page(tree: Path, art: Path, rec: dict) -> tuple[list[dict], str]:
    from harness.specialists import browser

    s = browser.open_session(tree, art, rec, seconds=300)
    try:
        phases = list(s.phases)
        s.request({"op": "goto", "path": "/"})
        text = s.request({"op": "read", "selector": "#v"})["result"]
    finally:
        s.close()
    return phases, text


# The two-package workspace installs from the root's lockfile in the sandbox with the pinned
# pnpm through the relay, and the application serves both packages' dependencies.
@pytest.mark.browser
@pytest.mark.parametrize("way", list(WAYS))
def test_a_two_package_workspace_installs_in_the_sandbox_and_its_application_starts(
        tmp_path, pnpm_ok, registry, own_tmp, way):
    tree = _workspace(tmp_path)
    art = tmp_path / "art"
    phases, text = _page(tree, art, WAYS[way])
    prep = phases[0]
    assert prep["phase"] == "prepare" and prep["exit_code"] == 0, prep
    assert prep["command"].endswith("--ignore-scripts --ignore-pnpmfile "
                                    "--config.manage-package-manager-versions=false")
    assert prep["toolchain"]["pnpm"] == PNPM["version"] and prep["network"] == "registry"
    # The root's lockfile, whichever directory it was prepared in.
    assert {k: prep["lockfile"].get(k) for k in ("file", "lockfile_version", "importers")} == {
        "file": "pnpm-lock.yaml", "lockfile_version": "9.0", "importers": 3}
    # web's own dependency, and lib's (through the workspace link) installed.
    assert text == "ws-ok:lib+left|right+left"
    assert sorted(registry) == sorted(TARBALLS)
    assert {r["path"] for r in _asked_relay(art)} == set(TARBALLS)


# A package's npm run scripts that call pnpm run the pinned pnpm, not the pnpm 10.0.0 the
# root's packageManager names (which pnpm would fetch and, with no network after the
# preparation, fail on).
@pytest.mark.browser
def test_a_package_s_steps_running_pnpm_inside_npm_run_the_pinned_one(tmp_path, pnpm_ok, registry,
                                                                       own_tmp):
    tree = _workspace(tmp_path)
    _json(tree, "package.json", packageManager="pnpm@10.0.0")
    _json(tree, "packages/web/package.json", scripts={
        "build": "pnpm --version", "start": "pnpm --version && node server.js"})
    rec = WAYS["in-package"]
    rec = {**rec, "services": [{**rec["services"][0], "build": ["npm", "run", "build"],
                                "argv": ["npm", "run", "start"]}]}
    phases, text = _page(tree, tmp_path / "art", rec)
    assert phases[1]["phase"] == "build" and phases[1]["exit_code"] == 0, phases[1]
    assert PNPM["version"] in (tmp_path / "art" / "build-web.log").read_text()
    assert text == "ws-ok:lib+left|right+left"


# A package whose package.json does not match the root's lockfile fails in prepare as a
# lockfile_mismatch with pnpm's ERR_PNPM_OUTDATED_LOCKFILE naming the package.
@pytest.mark.browser
def test_a_package_out_of_sync_with_the_root_lockfile_is_pnpm_s_refusal(
        tmp_path, pnpm_ok, registry, own_tmp):
    from harness.specialists import browser

    tree = _workspace(tmp_path)
    _json(tree, "packages/lib/package.json", dependencies={f"{SCOPE}/pn-left": "^1.1.0"})
    got = browser.check_launch(tree, tmp_path / "art", WAYS["in-package"])
    assert not got["ready"] and got["failure"]["phase"] == "prepare"
    assert "ERR_PNPM_OUTDATED_LOCKFILE" in got["failure"]["log"]
    assert "packages/lib/package.json" in got["failure"]["log"]
    assert got["failure"]["kind"] == "lockfile_mismatch"


# check_launch refuses unsupported shapes at the launch phase with their words, before any
# preparation runs, any registry request is made or a store is written.
@pytest.mark.browser
@pytest.mark.parametrize("shape", ["hoisted", "store-outside", "other-pnpm-major", "root-only",
                                   "link-outside", "filter-alone"])
def test_an_unsupported_workspace_is_refused_before_anything_runs(
        tmp_path, pnpm_ok, registry, own_tmp, shape):
    from harness.specialists import browser

    tree = _workspace(tmp_path)
    if shape in REFUSED:
        REFUSED[shape][0](tree)
    words = (REFUSED.get(shape) or REFUSED_PREPARE[shape])[1]
    got = browser.check_launch(tree, tmp_path / "art", _shape_rec(tree, shape))
    assert not got["ready"] and got["failure"]["phase"] == "launch", got
    assert words in got["error"]
    assert registry == [] and not (tmp_path / "art" / "prepare-web.log").exists()
    assert not (tmp_path / "store").exists()


# Why root-only and filter-alone are refused: with launch.validate's refusal taken out of the
# way, pnpm's install succeeds and the application cannot load a package's dependency.
@pytest.mark.browser
@pytest.mark.parametrize("shape", ["root-only", "filter-alone"])
def test_what_the_pinned_pnpm_leaves_out_without_a_word(tmp_path, pnpm_ok, registry, own_tmp,
                                                         shape, monkeypatch):
    from harness.specialists import browser

    tree = _workspace(tmp_path)
    if shape in REFUSED:
        REFUSED[shape][0](tree)
    monkeypatch.setattr(launch, "validate", lambda *a, **k: [])
    got = browser.check_launch(tree, tmp_path / "art", _shape_rec(tree, shape), start_seconds=20)
    assert not got["ready"] and got["failure"]["phase"] != "prepare", got
    assert "ERR_PNPM" not in (tmp_path / "art" / "prepare-web.log").read_text()
    assert "Cannot find module '@" in json.dumps(got), got


# ------------------------------------------------------------------ the dependency check

# Returns: a unified diff of one file from `old` to `new` (None for absent), in git's form.
def _diff(path: str, old: str | None, new: str | None) -> str:
    a = (old or "").splitlines(keepends=True)
    b = (new or "").splitlines(keepends=True)
    head = [f"--- {'a/' + path if old is not None else '/dev/null'}\n",
            f"+++ {'b/' + path if new is not None else '/dev/null'}\n"]
    body = list(difflib.unified_diff(a, b, n=3))[2:]
    return "".join(head + [x if x.endswith("\n") else x + "\n" for x in body])


# Returns: the text of every package.json, pnpm-lock.yaml and pnpm-workspace.yaml under `tree`,
# by relative path.
def _tree_files(tree: Path) -> dict[str, str]:
    return {p.relative_to(tree).as_posix(): p.read_text() for p in sorted(tree.rglob("*"))
            if p.is_file() and p.name in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml")}


# Returns: dep_check.dependency_view of the patch from `before` to `after`.
def _view(before: dict[str, str], after: dict[str, str]):
    patch = "".join(_diff(p, before.get(p), after.get(p))
                    for p in sorted(set(before) | set(after)) if before.get(p) != after.get(p))
    return dep_check.dependency_view(patch, after.get)


# Adding the lib and web packages reports their registry dependencies as changes but not the
# `workspace:` package, which pnpm resolves only inside the workspace.
def test_a_workspace_package_is_the_candidate_s_own_code_not_a_dependency(tmp_path):
    after = _tree_files(_workspace(tmp_path))
    before = {k: v for k, v in after.items() if not k.startswith("packages/")}
    before["pnpm-lock.yaml"] = "lockfileVersion: '9.0'\n\nimporters:\n\n  .: {}\n"
    view = _view(before, after)
    assert {(c.name, c.spec) for c in view.changes} == {
        (f"{SCOPE}/pn-left", "^1.0.0"), (f"{SCOPE}/pn-right", "^2.0.0")}
    assert view.problems == ()


# A package's changed range that the root's lockfile does not satisfy is a lockfile contradiction.
def test_a_package_of_the_workspace_is_held_to_the_root_lockfile(tmp_path):
    before = _tree_files(_workspace(tmp_path))
    after = dict(before)
    after["packages/web/package.json"] = before["packages/web/package.json"].replace(
        '"^2.0.0"', '"^3.0.0"')
    view = _view(before, after)
    [problem] = view.problems
    assert problem.file == "pnpm-lock.yaml" and problem.kind == "contradiction"
    assert "packages/web/package.json asks for @haskap-fixture/pn-right ^3.0.0" in problem.words


# With a catalog: changing the catalog alone is a dependency change, a lockfile made for the old
# catalog contradicts it (pnpm: ERR_PNPM_LOCKFILE_CONFIG_MISMATCH), and a package's `catalog:`
# range is the catalog's.
def test_a_catalog_s_range_is_the_dependency_and_its_change_is_one(tmp_path):
    tree = _workspace(tmp_path)
    _write(tree, "pnpm-workspace.yaml", WORKSPACE + f"catalog:\n  '{SCOPE}/pn-right': ^2.0.0\n")
    _json(tree, "packages/web/package.json", dependencies={f"{SCOPE}/pn-right": "catalog:"})
    lock = LOCK.replace("importers:", f"catalogs:\n  default:\n    '{SCOPE}/pn-right':\n"
                                      "      specifier: ^2.0.0\n      version: 2.0.0\n\nimporters:")
    _write(tree, "pnpm-lock.yaml", lock.replace("specifier: ^2.0.0\n        version: 2.0.0",
                                                "specifier: 'catalog:'\n        version: 2.0.0"))
    before = _tree_files(tree)
    assert dep_files.contradictions(before.get) == []
    after = {**before, "pnpm-workspace.yaml": before["pnpm-workspace.yaml"].replace(
        "^2.0.0", "^2.1.0")}
    view = _view(before, after)
    assert {(c.manifest, c.name, c.spec, c.added) for c in view.changes} == {
        ("pnpm-workspace.yaml", f"{SCOPE}/pn-right", "^2.0.0", False),
        ("pnpm-workspace.yaml", f"{SCOPE}/pn-right", "^2.1.0", True)}
    [problem] = view.problems
    assert "the lockfile was made for @haskap-fixture/pn-right ^2.0.0 from catalog default" \
        in problem.words and "pnpm-workspace.yaml" in problem.words
    # A package newly taking a range from the catalog: the range is the catalog's.
    after = dict(before)
    after["packages/lib/package.json"] = before["packages/lib/package.json"].replace(
        '"dependencies": {', f'"dependencies": {{\n    "{SCOPE}/pn-right": "catalog:",')
    assert (f"{SCOPE}/pn-right", "^2.0.0 (catalog:)", True) in {
        (c.name, c.spec, c.added) for c in _view(before, after).changes}

