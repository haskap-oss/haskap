# tests/review_gate/test_dependency_files.py
# Purpose: Checks that pnpm lockfiles, pyproject.toml and Cargo.toml are read by their structure
#   (harness.runtime.dep_files, harness.checks.deps): pnpm-lock.yaml versions 5.x, 6.x and
#   9.x (single projects and workspaces) and pyproject.toml tables (PEP 621, 518 and 735,
#   Poetry, uv, PDM); unsupported or invalid files are said, never guessed; and the
#   candidate checks answer them with Haskap's own status (harness.checks.dependency_status).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A change's view compares both versions of each file (the candidate's whole file with
# the diff's hunks taken back off it) or reads a hunk on its own. Fixtures are
# synthetic (tests/fixtures/dependency_files), and real git makes the diffs.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.checks import dependency_status as ds
from harness.checks import deps
from harness.runtime import dep_files

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "dependency_files"
PNPM = FIX / "pnpm"
PY = FIX / "pyproject"


# Parses the fixture pnpm-lock.yaml of `name`. Returns: the PnpmLock.
def _lock(name: str) -> dep_files.PnpmLock:
    return dep_files.pnpm_lock((PNPM / name / "pnpm-lock.yaml").read_text(encoding="utf-8"))


# Returns the lock's direct dependencies as (importer, section, name, specifier,
# version).
def _direct(lock) -> set[tuple[str, str, str, str, str]]:
    return {(d.importer, d.section, d.name, d.specifier, d.version) for d in lock.importers}


# ------------------------------------------------------------------ pnpm-lock.yaml

# Checks that a 5.x lockfile gives its version, direct dependencies by section and
# its packages.
def test_a_5x_lockfile_gives_its_direct_dependencies_and_packages():
    lock = _lock("v5-single")
    assert (lock.version, lock.workspace) == ("5.4", False)
    assert _direct(lock) == {(".", "dependencies", "express", "^4.18.2", "4.18.2"),
                             (".", "dependencies", "ms", "^2.1.3", "2.1.3"),
                             (".", "devDependencies", "typescript", "~4.9.5", "4.9.5")}
    assert ("accepts", "1.3.8") in lock.packages and ("negotiator", "0.6.3") in lock.packages


# Checks that a 6.x lockfile strips peer suffixes, keeps optional dependencies, and
# reads settings and overrides as configuration, not dependencies.
def test_a_6x_lockfile_strips_peer_suffixes_and_keeps_optional_dependencies():
    lock = _lock("v6-single")
    assert lock.version == "6.0" and not lock.workspace
    assert (".", "dependencies", "react-dom", "^18.2.0", "18.2.0") in _direct(lock)
    assert (".", "optionalDependencies", "fsevents", "~2.3.3", "2.3.3") in _direct(lock)
    assert ("react-dom", "18.2.0") in lock.packages
    # settings and overrides are configuration, never a dependency.
    names = {d.name for d in lock.importers} | {n for n, _v in lock.packages}
    assert not names & {"autoInstallPeers", "excludeLinksFromLockfile", "semver"}
    assert lock.overridden == {"semver"}


# Checks that a workspace lockfile's importers are told apart, a workspace link is not
# a package, and a 9.x catalog specifier keeps the importer's resolved version.
@pytest.mark.parametrize("name,importers", [
    ("v6-workspace", (".", "packages/api", "packages/shared")),
    ("v9-workspace", (".", "apps/site", "packages/ui")),
])
def test_a_workspace_s_importers_are_told_apart_and_a_link_is_not_a_package(name, importers):
    lock = _lock(name)
    assert lock.workspace and lock.importer_paths == importers
    by = {(d.importer, d.name): d for d in lock.importers}
    link = next(d for d in lock.importers if d.version.startswith("link:"))
    assert link.specifier.startswith("workspace:") and link.importer != "."
    assert all(n != link.name for n, _v in lock.packages)
    if name == "v9-workspace":
        # The catalog is configuration: each importer's resolved version is
        # read from the importer, its specifier as package.json has it.
        assert by[("apps/site", "react")].specifier == "catalog:"
        assert by[("packages/ui", "react")].version == "18.3.1"
        assert ("@types/react", "18.3.3") in lock.packages


# Checks that a 9.x lockfile reads importers, packages and snapshot-only packages as
# packages (not direct dependencies), and no patch entries.
def test_a_9x_lockfile_reads_importers_packages_and_snapshots_not_patches():
    lock = _lock("v9-single")
    assert lock.version == "9.0" and not lock.workspace
    assert (".", "dependencies", "commander", "^12.1.0", "12.1.0") in _direct(lock)
    # tinyspy is only in snapshots' dependency edges and packages: a package,
    # not a direct dependency.
    assert ("tinyspy", "3.0.0") in lock.packages
    assert "tinyspy" not in {d.name for d in lock.importers}
    assert not any("patch" in v for _n, v in lock.packages)


# Checks that unsupported lockfile versions raise Unreadable with words naming the
# version and status undetermined.
@pytest.mark.parametrize("version", ["7.0", "4.0", "10.0", "'9.0-pre'", "3"])
def test_an_unsupported_lockfile_version_is_said_never_guessed(version):
    text = (PNPM / "v9-single" / "pnpm-lock.yaml").read_text(encoding="utf-8").replace(
        "lockfileVersion: '9.0'", f"lockfileVersion: {version}")
    with pytest.raises(dep_files.Unreadable) as got:
        dep_files.pnpm_lock(text)
    shown = version.strip("'")
    assert got.value.words.startswith(f"pnpm lockfile version {shown} isn't supported")
    assert got.value.status == dep_files.UNDETERMINED


# Checks that the v7-unsupported fixture is refused as version 7.0.
def test_the_fixture_with_pnpm_9_s_prerelease_format_is_unsupported():
    with pytest.raises(dep_files.Unreadable, match="pnpm lockfile version 7.0 isn't supported"):
        _lock("v7-unsupported")


# Checks that invalid YAML or a lockfile without a version is a failed (the change's)
# error.
def test_a_lockfile_that_is_not_yaml_or_has_no_version_is_the_change_s_error():
    for text in ("lockfileVersion: '9.0'\nimporters: [\n", "importers: {}\n"):
        with pytest.raises(dep_files.Unreadable) as got:
            dep_files.pnpm_lock(text)
        assert got.value.status == dep_files.FAILED


# Returns a reader of the text of each path in tree: "" for an empty regular file, None for
# none (as the candidate checks read a tree).
def _text_reader(tree: Path):
    root = Path(tree)

    # Returns the text of path in the tree.
    def read(path: str) -> str | None:
        p = root / path
        if not p.is_file() or p.is_symlink():
            return None
        return p.read_bytes().decode("utf-8", "replace")
    return read


# Checks that every supported fixture lockfile agrees with its package.json files.
@pytest.mark.parametrize("name", ["v5-single", "v6-single", "v6-workspace", "v9-single",
                                  "v9-workspace"])
def test_each_fixture_is_in_sync_with_its_package_json(name):
    assert dep_files.contradictions(_text_reader(PNPM / name)) == []


# Checks that a package.json declaring a dependency or specifier the lockfile does not
# match is reported as a failed contradiction with the words pnpm would refuse with.
def test_a_lockfile_out_of_sync_with_package_json_is_said():
    tree = PNPM / "v9-workspace"

    # Reads the fixture tree, with packages/ui/package.json changed.
    def read(path):
        text = _text_reader(tree)(path)
        if path == "packages/ui/package.json":
            pkg = json.loads(text)
            pkg["dependencies"]["zod"] = "^3.23.8"
            pkg["devDependencies"]["@types/react"] = "^18.3.5"
            return json.dumps(pkg)
        return text
    [p] = dep_files.contradictions(read)
    assert (p.file, p.status, p.kind) == ("pnpm-lock.yaml", "failed", "contradiction")
    assert "packages/ui/package.json declares zod ^3.23.8 in dependencies" in p.words
    assert "asks for @types/react ^18.3.5, the lockfile was made for ^18.3.3" in p.words
    assert p.words.endswith("pnpm install --frozen-lockfile refuses it")


# ------------------------------------------------------------------ pyproject.toml

# Checks that each pyproject.toml section's requirements are read, an include-group
# entry is not a package, and metadata keys and the version are not dependencies.
def test_pyproject_sections_are_told_apart_and_the_version_is_not_a_dependency():
    pp = dep_files.pyproject((PY / "base.toml").read_text(encoding="utf-8"))
    assert pp.version == "0.3.0"
    got = {(r.section, r.name, r.spec) for r in pp.requirements}
    assert got == {("project.dependencies", "httpx", ">=0.27"),
                   ("project.dependencies", "pydantic", ">=2.6,<3"),
                   ("project.optional-dependencies.cli", "rich", ">=13.7"),
                   ("build-system.requires", "hatchling", ">=1.21"),
                   ("dependency-groups.test", "pytest", ">=8.0"),
                   ("dependency-groups.test", "pytest-cov", ">=5.0"),
                   # {include-group = "test"} names a group, not a package.
                   ("dependency-groups.dev", "ruff", ">=0.5"),
                   ("tool.uv.dev-dependencies", "mypy", ">=1.10")}
    assert not {r.name for r in pp.requirements} & {"version", "name", "ledger-tools", "ledger",
                                                     "line-length", "Programming", "License"}


# Checks that Poetry and PDM tables declare packages (including a git source) and
# `python` is not a package.
def test_poetry_and_pdm_tables_declare_packages_and_python_is_not_one():
    poetry = dep_files.pyproject((PY / "poetry.toml").read_text(encoding="utf-8"))
    assert poetry.version == "1.2.0"
    got = {(r.section, r.name, r.spec) for r in poetry.requirements}
    assert ("tool.poetry.dependencies", "sqlalchemy", "^2.0.30") in got
    assert ("tool.poetry.dependencies", "ledger-core",
            "git https://example.org/ledger/ledger-core.git") in got
    assert ("tool.poetry.group.test.dependencies", "pytest", "^8.2.0") in got
    assert ("tool.poetry.dev-dependencies", "black", "^24.4.2") in got
    assert "python" not in {r.name for r in poetry.requirements}
    pdm = dep_files.pyproject((PY / "pdm.toml").read_text(encoding="utf-8"))
    assert {(r.section, r.name) for r in pdm.requirements} >= {
        ("tool.pdm.dev-dependencies.lint", "flake8"), ("project.dependencies", "click")}


# Checks that invalid TOML raises Unreadable saying so.
def test_invalid_toml_is_said():
    with pytest.raises(dep_files.Unreadable, match=r"^pyproject.toml is not valid TOML \("):
        dep_files.pyproject((PY / "invalid.toml").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ the change's view

# Runs `git -C repo args...`. Returns: stdout. Errors: CalledProcessError on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout


# Commits `before` in a new repository, stages `after` (None deletes a file).
# Returns: (the staged diff from HEAD, a reader of the candidate's files).
def _change(tmp: Path, before: dict[str, str], after: dict[str, str | None]):
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    for rel, text in before.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.org", "-c", "user.name=t", "commit", "-qm", "base")
    for rel, text in after.items():
        if text is None:
            (repo / rel).unlink()
        else:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    patch = _git(repo, "diff", "--cached", "--no-color", "--no-renames", "HEAD")
    return patch, _text_reader(repo)


# Returns a view's changes as ("+" or "-", name, spec).
def _rows(view) -> list[tuple[str, str, str]]:
    return [("+" if c.added else "-", c.name, c.spec) for c in view.changes]


BASE = (PY / "base.toml").read_text(encoding="utf-8")


# Clears the dependency view cache before and after every test in this module
# (autouse).
@pytest.fixture(autouse=True)
def _fresh_views():
    deps._VIEWS.clear()
    yield
    deps._VIEWS.clear()


# Checks that a version bump alone gives no dependency change, with or without the
# candidate's file.
@pytest.mark.parametrize("with_file", [True, False], ids=["whole-file", "hunk-only"])
def test_a_version_bump_alone_is_no_dependency_change(tmp_path, with_file):
    patch, read = _change(tmp_path, {"pyproject.toml": BASE},
                          {"pyproject.toml": BASE.replace('version = "0.3.0"',
                                                          'version = "0.4.0"')})
    assert '+version = "0.4.0"' in patch
    view = deps.dependency_view(patch, read if with_file else None)
    assert view == deps.DependencyView((), ())


EDITS = [
    ("dependencies", ('    "httpx>=0.27",\n', '    "httpx>=0.28",\n    "anyio>=4",\n'),
     [("-", "httpx", ">=0.27"), ("+", "httpx", ">=0.28"), ("+", "anyio", ">=4")]),
    ("optional", ('cli = ["rich>=13.7"]', 'cli = ["rich>=13.7", "typer>=0.12"]'),
     [("+", "typer", ">=0.12")]),
    ("build-system", ('requires = ["hatchling>=1.21"]', 'requires = ["hatchling>=1.25"]'),
     [("-", "hatchling", ">=1.21"), ("+", "hatchling", ">=1.25")]),
    ("dependency-groups", ('test = ["pytest>=8.0", "pytest-cov>=5.0"]',
                           'test = ["pytest>=8.0", "pytest-cov>=5.0", "hypothesis>=6.100"]'),
     [("+", "hypothesis", ">=6.100")]),
    ("uv-dev", ('dev-dependencies = ["mypy>=1.10"]', 'dev-dependencies = ["mypy>=1.11"]'),
     [("-", "mypy", ">=1.10"), ("+", "mypy", ">=1.11")]),
    ("tool-metadata", ("line-length = 100", "line-length = 110"), []),
    ("classifiers", ('    "License :: OSI Approved :: MIT License",\n',
                     ('    "License :: OSI Approved :: MIT License",\n'
                      '    "Typing :: Typed",\n')), []),
]


# Checks, per pyproject.toml section edit, the changes read by its table with or
# without the candidate's file, and none for metadata or classifier edits.
@pytest.mark.parametrize("with_file", [True, False], ids=["whole-file", "hunk-only"])
@pytest.mark.parametrize("name,edit,want", EDITS, ids=[e[0] for e in EDITS])
def test_each_section_s_change_is_read_by_its_table(tmp_path, with_file, name, edit, want):
    after = BASE.replace(*edit, 1)
    assert after != BASE
    patch, read = _change(tmp_path, {"pyproject.toml": BASE}, {"pyproject.toml": after})
    view = deps.dependency_view(patch, read if with_file else None)
    assert sorted(_rows(view)) == sorted(want) and view.problems == ()


# Checks that a Poetry dependency added beside a version bump is the only change.
def test_a_poetry_change_and_its_version_bump(tmp_path):
    text = (PY / "poetry.toml").read_text(encoding="utf-8")
    after = text.replace('version = "1.2.0"', 'version = "1.3.0"').replace(
        'fastapi = "^0.111.0"', 'fastapi = "^0.111.0"\nhttpx = "^0.27.0"')
    patch, read = _change(tmp_path, {"pyproject.toml": text}, {"pyproject.toml": after})
    for r in (read, None):
        deps._VIEWS.clear()
        assert _rows(deps.dependency_view(patch, r)) == [("+", "httpx", "^0.27.0")]


# Checks that a new pyproject.toml and a deleted one are read whole from the diff without a
# reader: the new one's dependencies are added, the deleted one's are removed.
def test_a_new_and_a_deleted_pyproject_are_read_whole_from_the_diff(tmp_path):
    patch, _read = _change(tmp_path, {"README.md": "x\n"}, {"pyproject.toml": BASE})
    view = deps.dependency_view(patch)        # no reader: the diff has the whole file
    assert ("+", "httpx", ">=0.27") in _rows(view) and ("+", "mypy", ">=1.10") in _rows(view)
    assert not any(n in ("version", "name") for _m, n, _s in _rows(view))
    deps._VIEWS.clear()
    gone, _read = _change(tmp_path / "deleted", {"pyproject.toml": BASE}, {"pyproject.toml": None})
    removed = deps.dependency_view(gone)
    assert sorted(_rows(removed)) == sorted(("-", n, spec) for _m, n, spec in _rows(view))
    assert removed.problems == ()


CRATE = """[package]
name = "slug"
version = "0.1.0"
edition = "2021"
description = "Names for web addresses"

[lib]
path = "src/lib.rs"

[features]
default = []

[dependencies]
"""


# Checks that what a crate says of itself is no dependency: a new Cargo.toml that names none, and one
# whose version alone changes, change none.
def test_a_crate_s_own_name_and_version_are_no_dependencies(tmp_path):
    patch, read = _change(tmp_path, {"app.py": "x = 1\n"}, {"rust/Cargo.toml": CRATE})
    assert deps.dependency_view(patch, read) == deps.DependencyView(())
    patch, read = _change(tmp_path / "bump", {"Cargo.toml": CRATE},
                          {"Cargo.toml": CRATE.replace("0.1.0", "0.2.0")})
    assert deps.dependency_view(patch, read) == deps.DependencyView(())


# Checks that each place a Cargo.toml names a crate in is read, and that a change of where a crate
# comes from is one.
def test_each_table_of_a_cargo_toml_that_names_crates_is_read(tmp_path):
    named = CRATE + """serde = "1.0"
local = { path = "../local" }

[dependencies.tokio]
version = "1.40"
features = ["full"]

[dev-dependencies]
proptest = "1.5"

[build-dependencies]
cc = "1.1"

[target.'cfg(windows)'.dependencies]
winapi = "0.3"

[workspace.dependencies]
rand = "0.8"

[patch.crates-io]
serde = { git = "https://example.org/serde.git" }
"""
    patch, read = _change(tmp_path, {"app.py": "x = 1\n"}, {"Cargo.toml": named})
    view = deps.dependency_view(patch, read)
    assert view.problems == () and sorted(n for _m, n, _s in _rows(view)) == [
        "cc", "local", "proptest", "rand", "serde", "serde", "tokio", "winapi"]
    assert ("+", "serde", "1.0") in _rows(view)
    moved = named.replace('path = "../local"', 'git = "https://example.org/local.git"')
    patch, read = _change(tmp_path / "moved", {"Cargo.toml": named}, {"Cargo.toml": moved})
    assert _rows(deps.dependency_view(patch, read)) == [
        ("-", "local", '{"path": "../local"}'),
        ("+", "local", '{"git": "https://example.org/local.git"}')]


# Checks that a Cargo.toml that is not valid TOML is a problem, and that without the whole file a changed
# line that may name a crate is still asked about.
def test_a_cargo_toml_that_cannot_be_read_whole_hides_nothing(tmp_path):
    patch, read = _change(tmp_path, {"app.py": "x = 1\n"}, {"Cargo.toml": CRATE + "serde = \n"})
    [p] = deps.dependency_view(patch, read).problems
    assert (p.file, p.status) == ("Cargo.toml", "failed") and "not valid TOML" in p.words
    patch, _read = _change(tmp_path / "hunk", {"Cargo.toml": CRATE},
                           {"Cargo.toml": CRATE + 'serde = "1.0"\n'})
    assert "serde" in {c.name for c in deps.dependency_view(patch).changes}


# Checks that a candidate pyproject.toml that is not valid TOML is a failed problem
# naming its path, with no changes read.
def test_invalid_toml_in_the_candidate_is_a_problem_that_names_the_file(tmp_path):
    bad = (PY / "invalid.toml").read_text(encoding="utf-8")
    patch, read = _change(tmp_path, {"api/pyproject.toml": BASE}, {"api/pyproject.toml": bad})
    view = deps.dependency_view(patch, read)
    [p] = view.problems
    assert (p.file, p.status) == ("api/pyproject.toml", "failed") and view.changes == ()
    assert p.words.startswith("pyproject.toml is not valid TOML")


# Checks that a reader whose file does not match the diff is ignored and the hunk is
# read on its own.
def test_a_reader_whose_file_is_not_the_diff_s_is_never_trusted(tmp_path):
    after = BASE.replace('version = "0.3.0"', 'version = "0.4.0"')
    patch, _read = _change(tmp_path, {"pyproject.toml": BASE}, {"pyproject.toml": after})
    # Another file than the one the diff was taken to: the hunk is read alone.
    view = deps.dependency_view(patch, lambda p: 'dependencies = ["evil"]\n')
    assert view.changes == () and view.problems == ()
    after = BASE.replace('    "httpx>=0.27",\n', '    "httpx>=0.27",\n    "anyio>=4",\n')
    patch, _read = _change(tmp_path / "2", {"pyproject.toml": BASE}, {"pyproject.toml": after})
    other = after.replace('"pydantic>=2.6,<3"', '"evil>=1"')      # inside the hunk's lines
    deps._VIEWS.clear()
    assert _rows(deps.dependency_view(patch, lambda p: other)) == [("+", "anyio", ">=4")]


# Checks that a classifier line whose array and table are outside the hunk is not
# read as a requirement.
def test_a_classifier_out_of_view_of_its_array_is_not_a_requirement(tmp_path):
    many = LONG.replace('    "License :: OSI Approved :: MIT License",\n',
                        '    "License :: OSI Approved :: MIT License",\n'
                        '    "Operating System :: OS Independent",\n'
                        '    "Intended Audience :: Developers",\n'
                        '    "Topic :: Office/Business :: Financial :: Accounting",\n')
    after = many.replace('    "Topic :: Office/Business :: Financial :: Accounting",\n',
                         '    "Topic :: Office/Business :: Financial :: Accounting",\n'
                         '    "Typing :: Typed",\n')
    patch, read = _change(tmp_path, {"pyproject.toml": many}, {"pyproject.toml": after})
    # Neither the table nor the array's opening line is among the hunk's lines.
    assert "\n classifiers = [" not in patch and "[project]" not in patch
    for r in (read, None):
        deps._VIEWS.clear()
        assert deps.dependency_view(patch, r) == deps.DependencyView((), ())


# Checks that a lockfile changed to an unsupported version is an undetermined
# problem.
@pytest.mark.parametrize("with_file", [True, False], ids=["whole-file", "hunk-only"])
def test_a_lockfile_moved_to_an_unsupported_version_is_undetermined(tmp_path, with_file):
    files = _pnpm_tree("v9-single")
    lock = files["pnpm-lock.yaml"].replace("lockfileVersion: '9.0'", "lockfileVersion: '10.0'")
    patch, read = _change(tmp_path, files, {"pnpm-lock.yaml": lock})
    view = deps.dependency_view(patch, read if with_file else None)
    [p] = view.problems
    assert (p.file, p.status) == ("pnpm-lock.yaml", "undetermined") and view.changes == ()
    assert p.words.startswith("pnpm lockfile version 10.0 isn't supported")


# A [project] whose metadata keys sit far from its table header: a hunk shows
# neither the header nor the array a line is in.
LONG = BASE.replace('keywords = ["ledger", "accounting"]',
                    'keywords = [\n    "ledger",\n    "accounting",\n    "reconciliation",\n'
                    '    "bookkeeping",\n]').replace(
    'version = "0.3.0"\n', "").replace('license = {text = "MIT"}\n',
                                         'license = {text = "MIT"}\nversion = "0.3.0"\n')


# Checks that a version line whose table is outside the hunk is still not a package.
def test_a_version_out_of_the_hunk_s_view_of_its_table_is_still_not_a_package(tmp_path):
    after = LONG.replace('version = "0.3.0"', 'version = "0.3.1"')
    patch, read = _change(tmp_path, {"pyproject.toml": LONG}, {"pyproject.toml": after})
    assert "[project]" not in patch
    for r in (read, None):
        deps._VIEWS.clear()
        assert deps.dependency_view(patch, r) == deps.DependencyView((), ())


# Checks that a new workspace link in the lockfile is not a package change.
def test_a_new_workspace_link_is_not_a_package_change(tmp_path):
    files = _pnpm_tree("v6-workspace")
    lock = files["pnpm-lock.yaml"].replace(
        "  packages/shared:\n    dependencies:\n",
        "  packages/shared:\n    dependencies:\n      '@ledger/api':\n"
        "        specifier: workspace:*\n        version: link:../api\n")
    patch, read = _change(tmp_path, files, {"pnpm-lock.yaml": lock})
    assert deps.dependency_view(patch, read).changes == ()


# Returns every file of the pnpm fixture `name` as {relative path: text}.
def _pnpm_tree(name: str) -> dict[str, str]:
    root = PNPM / name
    return {str(p.relative_to(root)): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}


# Checks, per lockfile version, that a lockfile-only bump is its version changes.
@pytest.mark.parametrize("with_file", [True, False], ids=["whole-file", "hunk-only"])
@pytest.mark.parametrize("name,old,new,want", [
    ("v6-single", ("  vite:\n    specifier: ^4.5.0\n    version: 4.5.0",
                   "  /vite@4.5.0:"),
     ("  vite:\n    specifier: ^4.5.0\n    version: 4.5.3", "  /vite@4.5.3:"),
     [("-", "vite", "4.5.0"), ("+", "vite", "4.5.3")]),
    ("v9-single", ("        specifier: ^2.0.5\n        version: 2.0.5", "  vitest@2.0.5:"),
     ("        specifier: ^2.0.5\n        version: 2.0.6", "  vitest@2.0.6:"),
     [("-", "vitest", "2.0.5"), ("+", "vitest", "2.0.6")]),
    ("v5-single", ("  typescript: 4.9.5\n", "  /typescript/4.9.5:"),
     ("  typescript: 4.9.6\n", "  /typescript/4.9.6:"),
     [("-", "typescript", "4.9.5"), ("+", "typescript", "4.9.6")]),
])
def test_a_pnpm_lockfile_only_bump_is_its_versions(tmp_path, with_file, name, old, new, want):
    files = _pnpm_tree(name)
    lock = files["pnpm-lock.yaml"]
    for a, b in zip(old, new, strict=True):
        assert a in lock
        lock = lock.replace(a, b)
    patch, read = _change(tmp_path, files, {"pnpm-lock.yaml": lock})
    view = deps.dependency_view(patch, read if with_file else None)
    assert sorted(set(_rows(view))) == sorted(want) and view.problems == ()
    assert {c.manifest for c in view.changes} == {"pnpm-lock.yaml"}


# Checks that a workspace importer's bump is its versions and a settings change is
# nothing.
def test_a_workspace_importer_s_bump_and_a_settings_change(tmp_path):
    files = _pnpm_tree("v9-workspace")
    lock = files["pnpm-lock.yaml"].replace(
        "        specifier: ^18.3.3\n        version: 18.3.3",
        "        specifier: ^18.3.3\n        version: 18.3.4").replace(
        "  '@types/react@18.3.3':", "  '@types/react@18.3.4':")
    patch, read = _change(tmp_path, files, {"pnpm-lock.yaml": lock})
    assert sorted(set(_rows(deps.dependency_view(patch, read)))) == [
        ("+", "@types/react", "18.3.4"), ("-", "@types/react", "18.3.3")]
    deps._VIEWS.clear()
    flipped = files["pnpm-lock.yaml"].replace("autoInstallPeers: true", "autoInstallPeers: false")
    patch, read = _change(tmp_path / "s", files, {"pnpm-lock.yaml": flipped})
    for r in (read, None):
        deps._VIEWS.clear()
        assert deps.dependency_view(patch, r) == deps.DependencyView((), ())


# Checks that a changed unsupported-version lockfile is undetermined, or read as its
# version lines when the hunk does not show the version.
def test_a_changed_lockfile_of_an_unsupported_version_is_undetermined(tmp_path):
    files = _pnpm_tree("v7-unsupported")
    lock = files["pnpm-lock.yaml"].replace("version: 2.1.3", "version: 2.1.4")
    patch, read = _change(tmp_path, files, {"pnpm-lock.yaml": lock})
    for r in (read, None):
        deps._VIEWS.clear()
        view = deps.dependency_view(patch, r)
        if r is None and not view.problems:
            # Hunk-only: the version line is outside the hunk, so the change is
            # read as its version lines (as any lockfile).
            assert ("+", "ms", "2.1.4") in _rows(view)
            continue
        [p] = view.problems
        assert p.status == "undetermined" and "pnpm lockfile version 7.0 isn't supported" in p.words


# Checks that adding a package.json dependency without the lockfile is a change plus a
# failed contradiction.
def test_a_package_json_change_without_its_lockfile_is_out_of_sync(tmp_path):
    files = _pnpm_tree("v6-single")
    pkg = json.loads(files["package.json"])
    pkg["dependencies"]["zod"] = "^3.22.4"
    patch, read = _change(tmp_path, files, {"package.json": json.dumps(pkg, indent=2) + "\n"})
    view = deps.dependency_view(patch, read)
    assert ("+", "zod", "^3.22.4") in _rows(view)
    [p] = view.problems
    assert (p.status, p.kind) == ("failed", "contradiction")
    assert "package.json declares zod ^3.22.4 in dependencies, which the lockfile does not lock" \
        in p.words


# Checks that a contradiction already present before the change is not the change's
# problem.
def test_a_contradiction_the_change_did_not_make_is_not_its_problem(tmp_path):
    files = _pnpm_tree("v6-single")
    pkg = json.loads(files["package.json"])
    pkg["dependencies"]["zod"] = "^3.22.4"           # out of sync before the change
    files["package.json"] = json.dumps(pkg, indent=2) + "\n"
    pkg["scripts"]["lint"] = "eslint ."
    patch, read = _change(tmp_path, files, {"package.json": json.dumps(pkg, indent=2) + "\n"})
    assert deps.dependency_view(patch, read).problems == ()


# Checks that a pyproject.toml dependency its uv.lock does not lock is a problem on
# uv.lock, and the base files agree.
def test_a_pyproject_dependency_its_uv_lock_does_not_lock(tmp_path):
    lock = (PY / "uv.lock").read_text(encoding="utf-8")
    after = BASE.replace('    "httpx>=0.27",\n', '    "httpx>=0.27",\n    "orjson>=3.10",\n')
    patch, read = _change(tmp_path, {"pyproject.toml": BASE, "uv.lock": lock},
                          {"pyproject.toml": after})
    view = deps.dependency_view(patch, read)
    assert _rows(view) == [("+", "orjson", ">=3.10")]
    [p] = view.problems
    assert p.file == "uv.lock" and p.words.startswith(
        "pyproject.toml declares orjson, which uv.lock does not lock")
    # The base pyproject and its uv.lock agree.
    assert dep_files.contradictions(lambda f: {"pyproject.toml": BASE, "uv.lock": lock}.get(f)) \
        == []


# ------------------------------------------------------------------ Haskap's own status

# Checks Haskap's own answer and gate entry for a failed and an undetermined problem,
# and none without problems.
def test_haskap_s_own_answer_for_each_problem_kind():
    failed = ds.of_problems([dep_files.Problem("api/pyproject.toml", "failed",
                                               "pyproject.toml is not valid TOML (x)")])
    assert ds.of_answer(failed) == ds.FAILED
    value, said = ds.gate_entry(failed)
    assert value is False and said == "refused: api/pyproject.toml is not valid TOML (x)"
    undecided = ds.of_problems([dep_files.Problem(
        "pnpm-lock.yaml", "undetermined", "pnpm lockfile version 7.0 isn't supported (y)")])
    assert ds.of_answer(undecided) == ds.UNDETERMINED
    value, said = ds.gate_entry(undecided)
    assert value is None and said == ("the dependency check could not complete: could not "
                                      "assess pnpm-lock.yaml: pnpm lockfile version 7.0 isn't "
                                      "supported (y)")
    assert ds.of_problems([]) is None



V5_PEERS = """lockfileVersion: 5.4

specifiers:
  react: ^18.2.0
  react-dom: ^18.2.0

dependencies:
  react: 18.2.0
  react-dom: 18.2.0_react@18.2.0

packages:

  /react-dom/18.2.0_react@18.2.0:
    resolution: {integrity: sha512-c3ludGhldGljOnJlYWN0LWRvbUAxOC4yLjA=}
    peerDependencies:
      react: ^18.2.0
    dependencies:
      react: 18.2.0
    dev: false

  /react/18.2.0:
    resolution: {integrity: sha512-c3ludGhldGljOnJlYWN0QDE4LjIuMA==}
    engines: {node: '>=0.10.0'}
    dev: false
"""


# Checks that a 5.x peer-suffixed package bump is named without its peer suffix.
@pytest.mark.parametrize("with_file", [True, False], ids=["whole-file", "hunk-only"])
def test_a_5x_peer_suffixed_package_is_named_without_its_peers(tmp_path, with_file):
    after = V5_PEERS.replace("18.2.0_react@18.2.0", "18.3.1_react@18.2.0")
    patch, read = _change(tmp_path, {"pnpm-lock.yaml": V5_PEERS, "package.json": json.dumps(
        {"dependencies": {"react": "^18.2.0", "react-dom": "^18.2.0"}})},
                          {"pnpm-lock.yaml": after})
    view = deps.dependency_view(patch, read if with_file else None)
    assert sorted(set(_rows(view))) == [("+", "react-dom", "18.3.1"), ("-", "react-dom", "18.2.0")]


# Checks that a requirement given by an address, an editable install and a gem from Git are changes that
# say where they come from.
def test_a_package_given_by_an_address_is_a_change_that_says_so(tmp_path):
    patch, read = _change(tmp_path, {"requirements.txt": "", "Gemfile": ""}, {
        "requirements.txt": ("flask @ https://example.org/flask.whl\ngit+https://example.org/x.git\n"
                             "-e ../y\nhttpx ; python_version > '3.8'\n"),
        "Gemfile": "gem 'rake', git: 'https://example.org/rake.git'\ngem 'thor', '~> 1.0'\n"})
    rows = _rows(deps.dependency_view(patch, read))
    assert ("+", "flask", "@ https://example.org/flask.whl") in rows
    assert ("+", "x.git", "@ git+https://example.org/x.git") in rows and ("+", "y", "@ ../y") in rows
    assert "httpx" in {n for _m, n, _s in rows} and ("+", "thor", "~> 1.0") in rows
    assert ("+", "rake", "git: 'https://example.org/rake.git'") in rows
