# harness/extract/clone.py
# Purpose: The instrumented clone of a catalog entry, made at maintainer time for extraction:
#   the pinned upstream source (catalog_upstream/<id>/, checked unchanged by its tree hash) copied to a
#   temporary folder, the adapter's observe-only patches applied
#   (adapters/<id>_adapter/extraction/patches/), the copy verified to differ from upstream
#   only by exactly those patches, and the upstream test subset run on a plain copy and on
#   the clone to show its behaviour is unchanged. Also the adapter's extraction settings
#   (extraction.yaml). People only ever run the original; the clone exists to be observed.
# Used by: harness.extract.fidelity (runs the clone in the entry's jail),
#   scripts/extract_entry.py, tests/extract.
#
# catalog_upstream/<id>/ is only ever read here. The clone imports the recorder (injail/hx_observe.py)
# from a folder put on PYTHONPATH, so nothing is added to the copy but the patched lines.

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.entries import registry, upstream
from harness.extract import patches as patch_mod

# The recorder the patches import, as a folder to put on PYTHONPATH.
OBSERVE_DIR = Path(__file__).resolve().parent / "injail"
CONFIG_NAME = "extraction.yaml"
# The test runner's own packages, lent to an entry's Python for its upstream tests.
_PYTEST_PACKAGES = ("pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py.py")


class ExtractionError(ValueError):
    pass


@dataclass(frozen=True)
class ExtractionConfig:
    entry: registry.Entry
    folder: Path  # adapters/<id>_adapter/extraction
    patches_dir: Path
    test_paths: tuple[str, ...]
    minimum_passed: int
    spec: Path
    fidelity: Path
    builder: Path
    test_env: dict[str, str] = field(default_factory=dict)
    # "clone" (an instrumented clone is built and observed) or "wire" (none can be built;
    # the original's traffic is observed: harness.extract.wire).
    method: str = "clone"
    no_clone_because: str = ""
    capture: dict = field(default_factory=dict)  # wire: how the first requests are captured


# Returns: The extraction settings of entry ``entry_id`` (its adapter's extraction.yaml).
# Errors: ExtractionError when the entry, its upstream copy or the settings are missing.
def load_config(entry_id: str, base: Path | None = None) -> ExtractionConfig:
    entry = registry.get(entry_id, base)
    if entry is None:
        raise ExtractionError(f"no catalog entry {entry_id!r}")
    if entry.source_dir is None:
        raise ExtractionError(f"{entry_id} has no upstream source to extract from")
    folder = entry.adapter_dir / "extraction"
    try:
        data = yaml.safe_load((folder / CONFIG_NAME).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ExtractionError(f"{folder / CONFIG_NAME}: {exc}") from exc
    tests = data.get("upstream_tests") or {}
    return ExtractionConfig(
        entry=entry, folder=folder, patches_dir=folder / data.get("patches", "patches"),
        test_paths=tuple(tests.get("paths") or ()),
        minimum_passed=int(tests.get("minimum_passed", 1)),
        spec=folder / data["spec"], fidelity=folder / data["fidelity"],
        builder=folder / data.get("builder", "build_spec.py"),
        test_env={str(k): str(v) for k, v in (tests.get("env") or {}).items()},
        method=str(data.get("method") or "clone"),
        no_clone_because=str(data.get("no_clone_because") or "").strip(),
        capture=dict(data.get("capture") or {}))


@dataclass(frozen=True)
class Clone:
    root: Path
    # Each patched file (relative to root) and the patches applied to it, in order.
    patched: dict[str, tuple[patch_mod.FilePatch, ...]]
    patch_files: tuple[Path, ...]


# Copies the pinned upstream of ``cfg.entry`` to ``dest`` (which must not exist) and
# applies its observe-only patches there.
# Returns: The Clone.
# Errors: ExtractionError when upstream is not the pinned commit unchanged, a patch is not
#   observe-only, or a patch does not apply exactly.
def make_clone(cfg: ExtractionConfig, dest: Path) -> Clone:
    entry = cfg.entry
    why = entry.source_refusal()
    if why:
        raise ExtractionError(why)
    loaded = patch_mod.load_folder(cfg.patches_dir)
    if not loaded:
        raise ExtractionError(f"{cfg.patches_dir}: no observe-only patches")
    problems = [p for _, fps in loaded for fp in fps for p in patch_mod.observe_only_problems(fp)]
    if problems:
        raise ExtractionError("patches are not observe-only:\n" + "\n".join(problems))
    shutil.copytree(entry.source_dir, dest, symlinks=True)
    patched: dict[str, list[patch_mod.FilePatch]] = {}
    for path, fps in loaded:
        for fp in fps:
            target = _inside(dest, fp.path)
            try:
                # As bytes, as verify_clone compares them: text mode would write CRLF on Windows.
                target.write_bytes(patch_mod.apply(target.read_bytes().decode("utf-8"), fp)
                                   .encode("utf-8"))
            except (OSError, patch_mod.PatchError) as exc:
                raise ExtractionError(f"{path.name}: {exc}") from exc
            patched.setdefault(fp.path, []).append(fp)
    return Clone(root=dest, patched={k: tuple(v) for k, v in patched.items()},
                 patch_files=tuple(p for p, _ in loaded))


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise ExtractionError(f"{rel}: outside the copy")
    if not p.is_file():
        raise ExtractionError(f"{rel}: no such file upstream")
    return p


# Returns: Why ``clone`` is not upstream plus exactly its patches (one line each), or [].
#   Every file must be the same as upstream except the patched ones, and each patched file
#   must be upstream's with its patches applied, and differ from upstream.
def verify_clone(cfg: ExtractionConfig, clone: Clone) -> list[str]:
    up = _files(cfg.entry.source_dir)
    co = _files(clone.root)
    problems = [f"{rel}: only in the clone" for rel in sorted(co.keys() - up.keys())]
    problems += [f"{rel}: missing from the clone" for rel in sorted(up.keys() - co.keys())]
    for rel in sorted(up.keys() & co.keys()):
        a, b = up[rel], co[rel]
        if rel in clone.patched:
            want = a.decode("utf-8")
            for fp in clone.patched[rel]:
                want = patch_mod.apply(want, fp)
            if b != want.encode("utf-8"):
                problems.append(f"{rel}: differs from upstream plus its patches")
            if a == b:
                problems.append(f"{rel}: patched but unchanged")
        elif a != b:
            problems.append(f"{rel}: changed, but no patch names it")
    return problems


def _files(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            p = Path(dirpath) / name
            out[p.relative_to(root).as_posix()] = (
                os.fsencode(os.readlink(p)) if p.is_symlink() else p.read_bytes())
    return out


# Returns: The Python of ``entry``'s installation (its own environment), or None when it is
#   not installed as pinned.
def entry_python(entry: registry.Entry) -> Path | None:
    from harness.entries import install

    found = install.installed(entry)
    if found is None:
        return None
    py = install.venv_python(found / "venv")
    return py if py.exists() else None


# Returns: A folder of links to the test runner's packages from Haskap's environment, made
#   under ``parent``, so the entry's Python can run its own tests without installing anything.
def _pytest_overlay(parent: Path) -> Path:
    import pytest

    site = Path(pytest.__file__).resolve().parent.parent
    overlay = parent / "pytest-overlay"
    overlay.mkdir(parents=True, exist_ok=True)
    for name in _PYTEST_PACKAGES:
        if (site / name).exists() and not (overlay / name).exists():
            (overlay / name).symlink_to(site / name)
    return overlay


# Runs the upstream tests ``paths`` in the tree ``root`` with ``python``.
# Returns: Each test's outcome by its id ("passed", "failed", "error" or "skipped").
# Errors: ExtractionError when pytest produced no report.
def run_upstream_tests(root: Path, python: Path, paths: tuple[str, ...], scratch: Path, *,
                       observe_file: Path | None = None, extra_env: dict | None = None,
                       timeout: int = 900) -> dict[str, str]:
    scratch.mkdir(parents=True, exist_ok=True)
    report = scratch / "junit.xml"
    home = scratch / "home"
    home.mkdir(exist_ok=True)
    from harness.runtime.run_env import subprocess_env

    path = os.environ.get("PATH", "/usr/bin:/bin")
    env = subprocess_env({
        "PATH": path, "HOME": str(home),
        "TMPDIR": str(scratch), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join([str(root / "src"), str(OBSERVE_DIR),
                                       str(_pytest_overlay(scratch))]),
        "MSWEA_GLOBAL_CONFIG_DIR": str(scratch / "global-config"), "MSWEA_CONFIGURED": "1",
        "MSWEA_SILENT_STARTUP": "1", **(extra_env or {}),
        **({"HX_OBSERVE_FILE": str(observe_file)} if observe_file else {}),
    }, harness_tools=False)
    subprocess.run([str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    f"--junitxml={report}", *paths], cwd=root, env=env, capture_output=True,
                   timeout=timeout, check=False)
    if not report.is_file():
        raise ExtractionError(f"the upstream tests in {root} produced no report")
    return _junit_outcomes(report)


def _junit_outcomes(report: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        key = f"{case.get('classname')}::{case.get('name')}"
        tags = {child.tag for child in case}
        out[key] = ("failed" if "failure" in tags else "error" if "error" in tags
                    else "skipped" if "skipped" in tags else "passed")
    return out


@dataclass(frozen=True)
class BehaviourReport:
    upstream: dict[str, str]
    clone: dict[str, str]
    problems: tuple[str, ...]
    observed_sites: tuple[str, ...]  # recorder sites the upstream tests reached in the clone

    @property
    def passed(self) -> int:
        return sum(1 for v in self.upstream.values() if v == "passed")


# Runs the upstream test subset on a plain copy of upstream and on ``clone`` (recording to a
# file, so recording itself is under test) and compares every test's outcome.
# Returns: The BehaviourReport; its problems are empty when the clone behaves identically.
def behaviour_check(cfg: ExtractionConfig, clone: Clone, workdir: Path) -> BehaviourReport:
    python = entry_python(cfg.entry)
    if python is None:
        raise ExtractionError(f"{cfg.entry.id} is not installed as pinned")
    plain = workdir / "upstream-copy"
    shutil.copytree(cfg.entry.source_dir, plain, symlinks=True)
    a = run_upstream_tests(plain, python, cfg.test_paths, workdir / "tests-upstream",
                           extra_env=cfg.test_env)
    observe = workdir / "tests-observe.jsonl"
    b = run_upstream_tests(clone.root, python, cfg.test_paths, workdir / "tests-clone",
                           observe_file=observe, extra_env=cfg.test_env)
    problems = [f"{t}: {a.get(t, 'absent')} upstream, {b.get(t, 'absent')} in the clone"
                for t in sorted(a.keys() | b.keys()) if a.get(t) != b.get(t)]
    passed = sum(1 for v in a.values() if v == "passed")
    if passed < cfg.minimum_passed:
        problems.append(f"only {passed} upstream tests passed (at least {cfg.minimum_passed} "
                        "are expected)")
    from harness.extract import recorder

    sites = sorted({f"{e['site']}:{e['arm']}" for e in recorder.read(observe)
                    if e.get("ev") == "arm"})
    return BehaviourReport(upstream=a, clone=b, problems=tuple(problems),
                           observed_sites=tuple(sites))


# Returns: A new temporary folder for one extraction's working files.
def workdir(prefix: str = "hx-extract-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


# Returns: Why catalog_upstream/<id> is no longer the pinned commit unchanged, or "" (checked after an
#   extraction, which only ever reads it).
def upstream_untouched(cfg: ExtractionConfig) -> str:
    return upstream.refusal(cfg.entry.source_dir, cfg.entry.manifest.upstream.commit)
