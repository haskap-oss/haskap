# tests/entries/test_cuda_toolchain.py
# Purpose: Checks the pinned CUDA build toolchains of Python source builds
#   (harness.entries.cuda_toolchain, install.environments cuda) without downloading them:
#   config/cuda-toolchains.yaml's pins (conda-forge's GCC 11.4 packages and NVIDIA's CUDA 11.7
#   ones, each an https conda URL with its sha256 and size); a conda package unpacked as conda
#   does (.conda and .tar.bz2, conda's prefix rewritten in text files and in binary ones
#   NUL-padded to their own length, "only" taking a library's headers alone, a member outside
#   the folder refused), GCC's RPATH to its own prefix dropped from its specs, NVIDIA's
#   targets/x86_64-linux files linked beside bin/, the folder marked with its pin and found
#   only when whole; a build given the toolchain gets GCC, binutils and nvcc by their plain
#   names with CUDA_HOME, never Zig; the manifest takes `cuda` only for a GPU environment's
#   builds, it pins the environment, and DiffDock's ESMFold environment declares it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import os
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from harness.entries import cuda_toolchain, install, manifest, py_source_build, registry

linux_only = pytest.mark.skipif(sys.platform == "win32", reason=(
    "a CUDA build toolchain is pinned for Linux x86-64 only, and its builds run in a "
    "Linux sandbox"))

PLACEHOLDER = "/home/conda/feedstock_root/build_artifacts/gcc_" + "placehold_" * 20


def _tar(files: dict[str, bytes], mode: str = "w") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if name.startswith("bin/") else 0o644
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _paths(entries) -> bytes:
    return json.dumps({"paths": [
        {"_path": p, "path_type": "hardlink", "prefix_placeholder": PLACEHOLDER,
         "file_mode": mode} for p, mode in entries]}).encode()


# A .conda package (a zip of zstd tars) holding ``files``, its info/paths.json naming ``prefixed``.
def _conda(path: Path, files: dict[str, bytes], prefixed=()) -> Path:
    import zstandard

    z = zstandard.ZstdCompressor()
    with zipfile.ZipFile(path, "w") as out:
        out.writestr("metadata.json", '{"conda_pkg_format_version": 2}')
        out.writestr("pkg-x.tar.zst", z.compress(_tar(files)))
        out.writestr("info-x.tar.zst", z.compress(_tar({"info/paths.json": _paths(prefixed)})))
    return path


def test_the_pins_are_conda_packages_by_sha256_and_size():
    t = cuda_toolchain.declared()["11.7"]
    names = [p["url"].rsplit("/", 1)[-1] for p in t["packages"]]
    assert t["gcc"] == "11.4.0" and names[0] == "gcc_impl_linux-64-11.4.0-h00c12a0_13.conda"
    for want in ("gxx_impl_linux-64-11.4.0", "binutils_impl_linux-64-2.40", "sysroot_linux-64-2.17",
                 "kernel-headers_linux-64-3.10.0", "libstdcxx-devel_linux-64-11.4.0",
                 "cuda-nvcc-11.7.99", "cuda-cudart-dev-11.7.99", "cuda-cccl-11.7.91",
                 "libcublas-dev-11.10.3.66", "libcusparse-dev-11.7.4.91"):
        assert any(n.startswith(want) for n in names), want
    nvcc = next(p for p in t["packages"] if "cuda-nvcc" in p["url"])
    assert nvcc["sha256"] == "c9ac06edf6ed997a2505fb4c246be512c569c6c1a3ea343a11395c21120a61a3"
    assert nvcc["size"] == 44780162
    # The libraries PyTorch's wheels hold: their headers alone.
    assert next(p for p in t["packages"] if "libcublas-dev" in p["url"])["only"] == ["include"]
    assert len(cuda_toolchain.pin("11.7")) == 64
    with pytest.raises(cuda_toolchain.ToolchainError):
        cuda_toolchain.pin("9.9")


def test_a_conda_package_is_unpacked_with_its_prefix_rewritten(tmp_path):
    prefix = tmp_path / "final"
    binary = b"\x7fELF" + PLACEHOLDER.encode() + b"/lib\0next\0"
    pkg = _conda(tmp_path / "gcc_impl_linux-64-11.4.0-h_1.conda", {
        "bin/x86_64-conda-linux-gnu-gcc": binary,
        f"lib/gcc/{cuda_toolchain.TRIPLE}/11.4.0/specs":
            f"*link: %(linker) %{{!static:-rpath {PLACEHOLDER}/lib}}\n".encode(),
        "share/notes.txt": f"prefix={PLACEHOLDER}\n".encode()},
        prefixed=[("bin/x86_64-conda-linux-gnu-gcc", "binary"),
                  (f"lib/gcc/{cuda_toolchain.TRIPLE}/11.4.0/specs", "text"),
                  ("share/notes.txt", "text")])
    dest = tmp_path / "partial"
    cuda_toolchain.unpack(pkg, dest, prefix)
    assert (dest / "share/notes.txt").read_text(encoding="utf-8") == f"prefix={prefix}\n"
    out = (dest / "bin/x86_64-conda-linux-gnu-gcc").read_bytes()
    # The same length, the C string the new prefix plus its rest, NUL-padded; the next intact.
    assert len(out) == len(binary) and out.startswith(b"\x7fELF" + str(prefix).encode() + b"/lib\0")
    assert out.endswith(b"\0next\0")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (dest / "bin/x86_64-conda-linux-gnu-gcc").stat().st_mode & 0o111
    cuda_toolchain._finish(dest)
    specs = (dest / f"lib/gcc/{cuda_toolchain.TRIPLE}/11.4.0/specs").read_text(encoding="utf-8")
    assert "-rpath" not in specs and specs.startswith("*link: %(linker)")


def test_a_tar_bz2_package_gives_only_what_it_names(tmp_path):
    pkg = tmp_path / "libcublas-dev-11.10.3.66-0.tar.bz2"
    pkg.write_bytes(_tar({"include/cublas_v2.h": b"// cublas\n", "lib/libcublas_static.a": b"!<arch>",
                          "info/paths.json": _paths([])}, mode="w:bz2"))
    cuda_toolchain.unpack(pkg, tmp_path / "p", tmp_path / "p", ("include",))
    assert (tmp_path / "p/include/cublas_v2.h").read_text(encoding="utf-8") == "// cublas\n"
    assert not (tmp_path / "p/lib").exists() and not (tmp_path / "p/info").exists()


def test_a_member_outside_its_folder_is_refused(tmp_path):
    pkg = tmp_path / "bad-1.0-0.tar.bz2"
    pkg.write_bytes(_tar({"../outside.txt": b"x"}, mode="w:bz2"))
    with pytest.raises(cuda_toolchain.ToolchainError):
        cuda_toolchain.unpack(pkg, tmp_path / "p", tmp_path / "p")
    assert not (tmp_path / "outside.txt").exists()


def test_nvidias_target_folder_is_linked_beside_bin(tmp_path):
    root = tmp_path / "p"
    (root / "targets/x86_64-linux/include/crt").mkdir(parents=True)
    (root / "targets/x86_64-linux/include/crt/host_config.h").write_text("//\n", encoding="utf-8")
    (root / "include").mkdir()
    (root / "include/cublas_v2.h").write_text("own\n", encoding="utf-8")
    (root / "targets/x86_64-linux/include/cublas_v2.h").write_text("target\n", encoding="utf-8")
    cuda_toolchain._finish(root)
    assert (root / "include/crt/host_config.h").read_text(encoding="utf-8") == "//\n"
    assert (root / "include/crt/host_config.h").is_symlink()
    # A file of the prefix's own is kept.
    assert (root / "include/cublas_v2.h").read_text(encoding="utf-8") == "own\n"


@linux_only
def test_prepare_marks_it_last_and_ready_finds_it_whole(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    pkg = _conda(tmp_path / "src.conda", {"bin/x86_64-conda-linux-gnu-gcc": b"#!/bin/sh\n"})
    fake = {"compiler": "gcc-11.4", "cuda": "11.7", "gcc": "11.4.0", "packages": [
        {"url": "https://conda.anaconda.org/conda-forge/linux-64/src.conda",
         "sha256": "0" * 64, "size": pkg.stat().st_size}]}
    monkeypatch.setattr(cuda_toolchain, "declared", lambda: {"11.7": fake})
    fetched = []
    monkeypatch.setattr(cuda_toolchain, "_download",
                        lambda p, dest, url: (fetched.append(p["url"]),
                                              dest.write_bytes(pkg.read_bytes())))
    assert cuda_toolchain.ready("11.7") is None
    where = cuda_toolchain.prepare("11.7")
    assert where == cuda_toolchain.home("11.7") and cuda_toolchain.ready("11.7") == where
    assert (where / "bin/x86_64-conda-linux-gnu-gcc").is_file()
    assert not where.with_name(where.name + ".partial").exists()
    # Prepared once: a second call downloads nothing.
    cuda_toolchain.prepare("11.7")
    assert len(fetched) == 1
    # A pin that moved is another folder, not ready until it is made.
    fake["packages"][0]["sha256"] = "1" * 64
    assert cuda_toolchain.ready("11.7") is None


@linux_only
def test_a_cuda_build_is_given_gcc_and_nvcc_never_zig(tmp_path):
    prefix = tmp_path / "cuda"
    folders, env = cuda_toolchain.build_env(prefix, tmp_path / "build")
    assert folders == [str(tmp_path / "build/bin"), str(prefix / "bin")]
    assert env["CUDA_HOME"] == str(prefix) and env["CUDACXX"] == str(prefix / "bin/nvcc")
    gcc = (tmp_path / "build/bin/gcc").read_text(encoding="utf-8")
    assert f"{prefix}/bin/x86_64-conda-linux-gnu-gcc" in gcc and "zig" not in gcc
    assert "x86_64-conda-linux-gnu-g++" in (tmp_path / "build/bin/c++").read_text(encoding="utf-8")
    assert env["LDCXXSHARED"].endswith("g++ -pthread -shared")


@linux_only
def test_build_into_gives_a_cuda_build_its_toolchain(tmp_path, monkeypatch):
    seen = {}

    real = py_source_build.subprocess.run

    def run(argv, env=None, **kw):
        if "--out-dir" not in argv:
            return real(argv, env=env, **kw)
        seen.update(argv=argv, env=env)
        out = Path(argv[argv.index("--out-dir") + 1])
        (out / "openfold-1.0.0-cp310-cp310-linux_x86_64.whl").write_bytes(b"w")
        return type("P", (), {"returncode": 0, "stderr": "", "stdout": ""})()

    homes = {t: tmp_path / t for t in py_source_build.TOOLS}
    for h in homes.values():
        (h / "bin").mkdir(parents=True)
    monkeypatch.setattr(py_source_build, "tool_homes", lambda: homes)
    monkeypatch.setattr(py_source_build.subprocess, "run", run)
    monkeypatch.setattr(py_source_build, "_install", lambda *a: None)
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (tmp_path / "cuda" / "bin").mkdir(parents=True)
    (tmp_path / "sources").mkdir()
    a = py_source_build.Archive("https://github.com/x/openfold.tar.gz#openfold-1.0.0.tar.gz",
                                "0" * 64)
    py_source_build.build_into(venv, [a], tmp_path / "sources", uv=tmp_path / "uv",
                               interpreter=None, tmp=tmp_path, cuda=tmp_path / "cuda")
    env = seen["env"]
    assert env["CUDA_HOME"] == str(tmp_path / "cuda") and env["CC"].endswith("/bin/gcc")
    assert not any(k.startswith("ZIG_") for k in env)
    assert env["PATH"].split(":")[1] == str(tmp_path / "cuda/bin")
    # The toolchain read-only in the jail; no clang left that would be Zig's.
    argv = seen["argv"]
    assert any(argv[i] == "--ro-bind" and argv[i + 1] == str(tmp_path / "cuda")
               for i in range(len(argv) - 1))
    build = Path(env["CC"]).parent
    assert not (build / "clang").exists() and "zig" not in (build / "cc").read_text(encoding="utf-8")


def test_cuda_is_only_for_a_gpu_environments_builds():
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="a.lock", builds="a.builds", cuda="11.7")
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="a.lock", gpu="nvidia", cuda="11.7")
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="a.lock", builds="a.builds", gpu="nvidia", cuda="11")
    env = manifest.PyEnvironment(lockfile="a.lock", builds="a.builds", gpu="nvidia", cuda="11.7")
    assert env.cuda == "11.7"
    # Or for one installed with an optional data set whose builds need GCC itself (Kimodo's).
    env = manifest.PyEnvironment(lockfile="a.lock", builds="a.builds", with_data="parts",
                                 cuda="12.4")
    assert env.cuda == "12.4"


# CUDA 12.4: conda-forge's split packages of the 12.4.1 release, nvcc 12.4.131 with GCC 11.4 as
# its host compiler, the libraries' headers alone.
def test_cuda_12_4_is_declared_with_its_nvcc_and_gcc():
    from harness.entries import cuda_toolchain

    t = cuda_toolchain.declared()["12.4"]
    assert t["gcc"] == "11.4.0"
    names = [p["url"].rsplit("/", 1)[-1] for p in t["packages"]]
    assert "cuda-nvcc-tools-12.4.131-hd3aeb46_1.conda" in names
    assert any(n.startswith("cuda-driver-dev_linux-64-12.4.127") for n in names)
    heads = [p for p in t["packages"] if "/libcublas-dev-" in p["url"]]
    assert heads and heads[0]["only"] == ["targets/x86_64-linux/include"]
    assert all(p["url"].startswith("https://conda.anaconda.org/conda-forge/")
               for p in t["packages"])


def test_diffdock_esmfold_declares_it_and_it_pins_the_environment():
    e = registry.load_one("scientific-skills")
    env = e.manifest.install.environments["diffdock-cuda"]
    assert (env.gpu, env.cuda, env.python) == ("nvidia", "11.7", "3.10")
    assert env.preload == ("{site}/nvidia/cuda_runtime/lib/libcudart.so.11.0",)
    pin = install._environments_pin(e)["diffdock-cuda"]
    assert pin["cuda_toolchain"] == {"11.7": cuda_toolchain.pin("11.7")}
    archives = py_source_build.read_builds(e.adapter_dir / env.builds)
    assert [a.filename for a in archives][-1] == "openfold-1.0.0.tar.gz"
    weights = e.manifest.install.optional_data["esmfold"]
    assert weights.first_use and weights.gpu == "nvidia" and not weights.terms
    assert {f.to for f in weights.files} >= {"hub/checkpoints/esmfold_3B_v1.pt",
                                             "hub/checkpoints/esm2_t36_3B_UR50D.pt"}
    assert e.manifest.pack.env["DIFFDOCK_ESMFOLD_TORCH_HOME"] == "{optional:esmfold}"
