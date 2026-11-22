# tests/installation/test_runtime_staging.py
# Purpose: Checks the Mac app's bundled Python runtime staging (desktop/electron/stage_runtime.py):
#   its YAML-free pin reader agrees with harness.runtime.toolchains, downloads are refused unless
#   their sha256 is the pinned one, and a staged runtime's manifest catches any changed, added or
#   removed file, in Python and in the Electron app's own JavaScript check.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No network is used by default. HASKAP_STAGE_RUNTIME_TEST=1 on a Mac also stages the real
# pinned runtime into a temporary folder (downloads about 50 MB and the locked packages).

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harness.runtime import toolchains

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "config/toolchains.yaml").read_text()
RAW = yaml.safe_load(TEXT)
_spec = importlib.util.spec_from_file_location("haskap_stage_runtime",
                                               ROOT / "desktop/electron/stage_runtime.py")
stage_runtime = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stage_runtime)


# The scalar keys of a resolved declaration (what read_pin reads; lists and maps are skipped).
def _scalars(decl: dict) -> dict:
    return {k: str(v) for k, v in decl.items() if not isinstance(v, (dict, list))}


# Checks that the build's own pin reader resolves every declaration as declared() does, for
# both Macs.
@pytest.mark.parametrize("tag", stage_runtime.TAGS)
def test_read_pin_matches_toolchains_resolve(tag):
    for section, decl in RAW.items():
        if not isinstance(decl, dict):
            continue
        assert stage_runtime.read_pin(section, tag, TEXT) == _scalars(toolchains.resolve(decl, tag)), section


# Checks the python_runtime pins: python-build-standalone's CPython 3.12 for each Mac, one
# release, and no download at all on Linux.
def test_python_runtime_pins():
    decl = RAW["python_runtime"]
    assert decl["version"].startswith("3.12.")
    for tag, triple in (("darwin-arm64", "aarch64-apple-darwin"), ("darwin-x64", "x86_64-apple-darwin")):
        pin = stage_runtime.read_pin("python_runtime", tag, TEXT)
        assert pin["url"] == ("https://github.com/astral-sh/python-build-standalone/releases/download/"
                              f"{decl['release']}/cpython-{decl['version']}%2B{decl['release']}-"
                              f"{triple}-install_only_stripped.tar.gz")
        assert len(pin["sha256"]) == 64 and pin["binary"] == "python/bin/python3.12"
    assert "url" not in toolchains.resolve(decl, "linux-x64")
    assert "url" not in toolchains.resolve(decl, "linux-arm64")


# Checks that a download is refused, and removed, unless it has the pinned sha256, and that only
# https addresses with a pinned digest are fetched at all.
def test_fetch_verified_refuses_other_bytes(monkeypatch, tmp_path):
    body = b"pinned archive"

    def fake_curl(argv, **_kw):
        Path(argv[argv.index("--output") + 1]).write_bytes(body)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(stage_runtime.subprocess, "run", fake_curl)
    good = hashlib.sha256(body).hexdigest()
    got = stage_runtime.fetch_verified("https://example.invalid/a%2Bb.tar.gz", good, tmp_path)
    assert got.name == "a+b.tar.gz" and got.read_bytes() == body
    with pytest.raises(ValueError, match="not the pinned"):
        stage_runtime.fetch_verified("https://example.invalid/c.tar.gz", "0" * 64, tmp_path)
    assert not (tmp_path / "c.tar.gz").exists()
    for url, digest in (("http://example.invalid/d.tgz", good), ("https://example.invalid/d.tgz", "")):
        with pytest.raises(ValueError, match="Refused"):
            stage_runtime.fetch_verified(url, digest, tmp_path)


# Makes a small runtime folder with a manifest as stage_python writes it.
def _runtime(root: Path, tag: str = "darwin-arm64") -> Path:
    runtime = root / "runtime"
    for rel, data in (("python/bin/python3.12", b"interpreter"), ("python/lib/libpython3.12.dylib", b"lib"),
                      ("python/lib/python3.12/site-packages/yaml/__init__.py", b"x = 1\n")):
        (runtime / rel).parent.mkdir(parents=True, exist_ok=True)
        (runtime / rel).write_bytes(data)
    (runtime / "python/bin/python3").symlink_to("python3.12")
    pin = stage_runtime.read_pin("python_runtime", tag, TEXT)
    files, links = stage_runtime._files(runtime)
    manifest = {"format": 1, "platform": tag,
                "python": {"version": pin["version"], "url": pin["url"], "sha256": pin["sha256"],
                           "binary": pin["binary"]},
                "requirements_lock_sha256": stage_runtime._sha256(ROOT / "requirements.lock"),
                "files": files, "symlinks": links, "digest": stage_runtime._tree_digest(files, links)}
    (runtime / stage_runtime.MANIFEST).write_text(json.dumps(manifest))
    return runtime


# Checks that an intact runtime verifies and that each kind of change is refused.
def test_verify_runtime_catches_changes(tmp_path):
    runtime = _runtime(tmp_path / "a")
    assert stage_runtime.verify_runtime(runtime) == {
        "platform": "darwin-arm64", "files": 3, "symlinks": 1, "python": RAW["python_runtime"]["version"],
        "digest": json.loads((runtime / stage_runtime.MANIFEST).read_text())["digest"]}
    changes = [lambda r: (r / "python/lib/python3.12/site-packages/yaml/__init__.py").write_bytes(b"x = 2\n"),
               lambda r: (r / "python/lib/python3.12/site-packages/evil.pth").write_text("import os"),
               lambda r: (r / "python/lib/libpython3.12.dylib").unlink(),
               lambda r: ((r / "python/bin/python3").unlink(), (r / "python/bin/python3").symlink_to("/usr/bin/python3"))]
    for n, change in enumerate(changes):
        runtime = _runtime(tmp_path / f"c{n}")
        change(runtime)
        with pytest.raises(ValueError, match="differ"):
            stage_runtime.verify_runtime(runtime)


# Checks that a runtime staged from another pin or another requirements.lock is refused.
def test_verify_runtime_checks_the_current_pins(tmp_path):
    runtime = _runtime(tmp_path / "a")
    manifest = json.loads((runtime / stage_runtime.MANIFEST).read_text())
    for key, value, message in ((("python", "sha256"), "0" * 64, "not the one"),
                                (("requirements_lock_sha256",), "0" * 64, "another requirements.lock")):
        changed = json.loads(json.dumps(manifest))
        target = changed
        for part in key[:-1]:
            target = target[part]
        target[key[-1]] = value
        (runtime / stage_runtime.MANIFEST).write_text(json.dumps(changed))
        with pytest.raises(ValueError, match=message):
            stage_runtime.verify_runtime(runtime)
        assert stage_runtime.verify_runtime(runtime, source=None)["files"] == 3


# Checks that the Electron app's own check (runtime_manifest.cjs, used after packing and at
# start) accepts the manifest Python wrote and refuses the same change Python refuses.
@pytest.mark.skipif(shutil.which("node") is None, reason="node is needed")
def test_javascript_check_agrees_with_python(tmp_path):
    runtime = _runtime(tmp_path / "a")
    script = ("const m=require(process.argv[1]);try{console.log(JSON.stringify(m.verifyRuntime(process.argv[2])))}"
              "catch(e){console.log(JSON.stringify({error:e.message}))}")
    module = str(ROOT / "desktop/electron/runtime_manifest.cjs")

    def check() -> dict:
        out = subprocess.run(["node", "-e", script, module, str(runtime)], capture_output=True,
                             text=True, check=True)
        return json.loads(out.stdout)

    assert check()["digest"] == stage_runtime.verify_runtime(runtime)["digest"]
    (runtime / "python/lib/python3.12/site-packages/yaml/__init__.py").write_bytes(b"changed")
    assert "differs" in check()["error"]


# Checks that staging refuses an unknown platform and an existing folder before downloading.
def test_stage_python_refuses_before_downloading(monkeypatch, tmp_path):
    monkeypatch.setattr(stage_runtime, "fetch_verified", lambda *a: pytest.fail("no download"))
    with pytest.raises(ValueError, match="Unknown runtime platform"):
        stage_runtime.stage_python(tmp_path / "x", "linux-x64")
    (tmp_path / "exists").mkdir()
    with pytest.raises(ValueError, match="exists"):
        stage_runtime.stage_python(tmp_path / "exists", "darwin-arm64")


# Stages the real pinned runtime (opt-in, network): it imports the locked packages, passes the
# launcher's check from a moved location, and verifies against its manifest.
@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("HASKAP_STAGE_RUNTIME_TEST") != "1",
                    reason="set HASKAP_STAGE_RUNTIME_TEST=1 on a Mac (downloads the pinned runtime)")
def test_stage_real_runtime(tmp_path):
    # HASKAP_STAGE_RUNTIME_WORK: an empty folder outside the suite's test root to stage in (a
    # concurrent test session's stale-root cleanup can remove files under a long staging).
    if os.environ.get("HASKAP_STAGE_RUNTIME_WORK"):
        tmp_path = Path(os.environ["HASKAP_STAGE_RUNTIME_WORK"])
        assert not any(tmp_path.iterdir()), "HASKAP_STAGE_RUNTIME_WORK must be empty"
    staged = tmp_path / "runtime"
    # As build.cjs runs it: its own process, with a plain environment.
    runner = ("import importlib.util,json,sys\nfrom pathlib import Path\n"
              "s=importlib.util.spec_from_file_location('s',sys.argv[1]);m=importlib.util.module_from_spec(s)\n"
              "s.loader.exec_module(m);print(json.dumps(m.stage_python(Path(sys.argv[2]))))")
    work = tmp_path / "work"
    work.mkdir()
    done = subprocess.run([sys.executable, "-I", "-c", runner,
                           str(ROOT / "desktop/electron/stage_runtime.py"), str(staged)],
                          capture_output=True, text=True, timeout=3600,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["python"]["version"] == RAW["python_runtime"]["version"]
    moved = tmp_path / "moved with space" / "runtime"
    moved.parent.mkdir()
    shutil.move(staged, moved)
    assert stage_runtime.verify_runtime(moved)["digest"] == result["digest"]
    out = subprocess.run([str(moved / "python/bin/python3.12"),
                          str(ROOT / "desktop/native-macos/runtime/launcher.py"), "--check",
                          "--source-root", str(ROOT), "--data-root", str(tmp_path / "data")],
                         capture_output=True, text=True, env={"PATH": "/usr/bin:/bin",
                                                              "PYTHONDONTWRITEBYTECODE": "1"}, check=False)
    report = json.loads(out.stdout)
    assert out.returncode == 0 and report["ok"] and not report["missing_packages"]


def test_bytecode_is_hash_based_and_never_written_at_run_time(tmp_path):
    # A cache an earlier import left behind (timestamp-based) must not survive staging.
    lib = tmp_path / "lib"
    pkg = lib / "python3.12" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("VALUE = 1\n")
    subprocess.run([sys.executable, "-m", "compileall", "-q", str(lib)], check=True)
    assert stage_runtime.timestamp_bytecode(lib)
    stage_runtime._compile_bytecode(Path(sys.executable), lib, env=dict(os.environ), cwd=tmp_path)
    assert stage_runtime.timestamp_bytecode(lib) == []
    site = lib / "python3.12" / "sitecustomize.py"
    assert "sys.dont_write_bytecode = True" in site.read_text()
    assert list((lib / "python3.12" / "__pycache__").glob("sitecustomize.*.pyc"))


def test_unused_google_discovery_documents_are_pruned(tmp_path):
    documents = tmp_path / "lib/python3.12/site-packages/googleapiclient/discovery_cache/documents"
    documents.mkdir(parents=True)
    for name in ("gmail.v1.json", "drive.v3.json", "youtube.v3.json"):
        (documents / name).write_text("{}")
    (documents / "__init__.py").write_text("")
    assert stage_runtime._prune_unused(tmp_path / "lib") == 2
    assert sorted(p.name for p in documents.iterdir()) == ["__init__.py", "gmail.v1.json"]
