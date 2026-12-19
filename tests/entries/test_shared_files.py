# tests/entries/test_shared_files.py
# Purpose: Checks that a file two installations hold byte for byte is kept on disk once
#   (harness.entries.shared_files): a clone or, on Linux without clones, a hard link to the
#   store's file; and the conditions that make that safe: only inside finished installations and
#   pinned toolchain folders, never a file that differs, changed, is another user's, has a
#   special mode or another mode, is already linked or is one Haskap writes; removing one
#   installation leaves the other whole, and the store keeps nothing nothing uses (a clone
#   where clones work, never a link to an installation's file); no jail (bubblewrap), build
#   sandbox or confinement (Landlock, Seatbelt) may make anything under the toolchains' root
#   writable but an entry's cache and staging folders, nor a jail a folder holding it once files
#   were shared; a machine's kit carries the check; and a new installation is shared as it is
#   installed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every installation here is a test's own (a test toolchains folder): nothing installed on this
# computer is touched.

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys

import pytest
import yaml

from harness.entries import install, registry, shared_files, upstream
from harness.runtime import confine, confine_check, toolchains
from tests.entries.test_manifest_and_registry import COMMIT, _m

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="hard links are made on Linux only")

TORCH = b"\x7fELF torch kernels " * 4096
NUMPY = b"numpy core " * 1000


# The files these tests make get the modes their names in the store say (0644), whatever umask
# the person running them has (Ubuntu gives each user 002, which makes them 0664).
@pytest.fixture(autouse=True)
def _umask_022():
    old = os.umask(0o022)
    yield
    os.umask(old)


@pytest.fixture
def two(tmp_path, monkeypatch):
    tc = tmp_path / "toolchains"
    monkeypatch.setattr(toolchains, "install_root", lambda: tc)
    monkeypatch.delenv("HASKAP_SHARE_FILES", raising=False)
    # No clones on this test's file system: a hard link is what is checked (a clone is below).
    monkeypatch.setattr(shared_files, "_clone", lambda src, dst: False)
    co = tmp_path / "co"
    adapters = co / "adapters"
    adapters.mkdir(parents=True)
    ids = ["echo-agent", "talk-agent"]
    (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ids}), encoding="utf-8")
    for i in ids:
        a = adapters / (i.replace("-", "_") + "_adapter")
        a.mkdir()
        (a / "manifest.yaml").write_text(yaml.safe_dump(
            _m(id=i, name=i.capitalize(), source={"path": f"catalog_upstream/{i}"})), encoding="utf-8")
        (a / "requirements.lock").write_text(f"{i}==1.0 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
        src = co / "catalog_upstream" / i
        src.mkdir(parents=True)
        (src / "main.py").write_text("print('hi')\n", encoding="utf-8")
        upstream.write_record(src, repo=f"https://github.com/example/{i}", commit=COMMIT,
                              tag="v1", licence="MIT", imported="2026-11-13")
    found = registry.entries(co)
    dests = {}
    for i in ids:
        dest = install.install_dir(found[i])
        site = dest / "venv" / "lib" / "python3.12" / "site-packages"
        (site / "torch").mkdir(parents=True)
        (site / "torch" / "_C.so").write_bytes(TORCH)
        (site / "torch" / "_C.so").chmod(0o755)
        (site / "numpy.py").write_bytes(NUMPY)
        (site / "own.py").write_text(f"NAME = {i!r}\n", encoding="utf-8")
        (site / "_haskap_layer_x.pth").write_text("../envs/x\n", encoding="utf-8")
        install._write_marker(found[i], dest, {})
        dests[i] = dest
    assert all(install.installed(found[i]) is not None for i in ids)
    return {"entries": found, "echo": dests["echo-agent"], "talk": dests["talk-agent"],
            "toolchains": tc}


def test_its_marker_is_the_installer_s():
    assert shared_files.ENTRY_MARKER == install.MARKER


def _site(dest):
    return dest / "venv" / "lib" / "python3.12" / "site-packages"


def _ino(p):
    return os.lstat(p).st_ino


def test_a_file_two_installations_hold_is_kept_once(two):
    first = shared_files.share(two["echo"])
    assert first.linked == 0 and first.files >= 3
    second = shared_files.share(two["talk"])
    a, b = _site(two["echo"]), _site(two["talk"])
    for rel in ("torch/_C.so", "numpy.py"):
        assert _ino(a / rel) == _ino(b / rel)
        assert (b / rel).read_bytes() == (a / rel).read_bytes()
    assert second.linked == 2 and second.saved >= len(TORCH)
    # Its mode is kept as it was (nothing made read-only): a program that copies its own files
    # gets the copies it always got.
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(os.lstat(b / "torch" / "_C.so").st_mode) == 0o755
    # What differs stays its own; so do the files Haskap writes itself (markers, .pth files).
    assert _ino(a / "own.py") != _ino(b / "own.py")
    assert _ino(a / "_haskap_layer_x.pth") != _ino(b / "_haskap_layer_x.pth")
    assert _ino(two["echo"] / install.MARKER) != _ino(two["talk"] / install.MARKER)
    # Both are still installed as pinned, and sharing again changes nothing.
    assert all(install.installed(e) is not None for e in two["entries"].values())
    # The store holds the third name of each shared file, under its content and mode.
    obj = shared_files._object(hashlib.sha256(NUMPY).hexdigest(), 0o644)
    assert obj.name.endswith("-644") and _ino(obj) == _ino(a / "numpy.py")
    again = shared_files.share(two["talk"])
    assert again.linked == 0 and again.left.get("already linked") == again.files


def test_disk_use_drops_by_what_was_shared(two):
    from harness.entries import sizes

    before = sizes.usage([two["echo"], two["talk"]])
    shared_files.share_all()
    after = sizes.usage([two["echo"], two["talk"]])
    assert before - after >= len(TORCH) + len(NUMPY) - 8192


def test_removing_one_installation_leaves_the_other_whole(two):
    shared_files.share_all()
    talk = _site(two["talk"])
    assert os.lstat(talk / "torch" / "_C.so").st_nlink == 3
    install.uninstall(two["entries"]["echo-agent"])
    assert not two["echo"].exists()
    assert (talk / "torch" / "_C.so").read_bytes() == TORCH
    assert (talk / "numpy.py").read_bytes() == NUMPY
    assert os.lstat(talk / "torch" / "_C.so").st_nlink == 2
    assert install.installed(two["entries"]["talk-agent"]) is not None
    # The store kept what the other still names; echo-agent's own file went with it.
    objects = two["toolchains"] / shared_files.FOLDER / shared_files.OBJECTS
    names = {f.name.split("-")[0] for f in objects.rglob("*") if f.is_file()}
    assert hashlib.sha256(TORCH).hexdigest() in names
    assert hashlib.sha256(b"NAME = 'echo-agent'\n").hexdigest() not in names


def test_installed_again_it_shares_with_what_stayed(two):
    shared_files.share_all()
    echo = two["entries"]["echo-agent"]
    install.uninstall(echo)
    # The same installation made again (new files): shared with talk-agent's through the store,
    # though the file first kept was in the one removed.
    dest = install.install_dir(echo)
    (_site(dest) / "torch").mkdir(parents=True)
    (_site(dest) / "torch" / "_C.so").write_bytes(TORCH)
    (_site(dest) / "torch" / "_C.so").chmod(0o755)
    install._write_marker(echo, dest, {})
    assert shared_files.share(dest).linked == 1
    assert _ino(_site(dest) / "torch" / "_C.so") == _ino(_site(two["talk"]) / "torch" / "_C.so")


def test_the_store_keeps_nothing_once_every_installation_is_gone(two):
    shared_files.share_all()
    objects = two["toolchains"] / shared_files.FOLDER / shared_files.OBJECTS
    assert any(f.is_file() for f in objects.rglob("*"))
    for e in two["entries"].values():
        install.uninstall(e)
    assert not any(f.is_file() for f in objects.rglob("*"))


def test_a_file_that_differs_is_never_linked(two):
    (_site(two["talk"]) / "numpy.py").write_bytes(NUMPY[:-1] + b"!")
    shared_files.share_all()
    assert _ino(_site(two["echo"]) / "numpy.py") != _ino(_site(two["talk"]) / "numpy.py")
    assert (_site(two["talk"]) / "numpy.py").read_bytes().endswith(b"!")


def test_a_store_file_changed_since_it_was_kept_is_not_linked_to(two):
    shared_files.share(two["echo"])
    kept = _site(two["echo"]) / "numpy.py"
    obj = shared_files._object(hashlib.sha256(NUMPY).hexdigest(), 0o644)
    assert _ino(obj) == _ino(kept)
    # Other bytes of the same size and time under the content's name: the byte comparison
    # catches what the name cannot.
    st = os.lstat(kept)
    kept.write_bytes(b"X" * len(NUMPY))
    os.utime(kept, ns=(st.st_atime_ns, st.st_mtime_ns))
    report = shared_files.share(two["talk"])
    other = _site(two["talk"]) / "numpy.py"
    assert _ino(kept) != _ino(other) and other.read_bytes() == NUMPY
    assert report.left.get("differs") == 1
    # The unchanged one is the store's from then on.
    assert _ino(obj) == _ino(other)


def test_a_store_name_that_is_a_link_is_never_followed(two, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_bytes(NUMPY)
    obj = shared_files._object(hashlib.sha256(NUMPY).hexdigest(), 0o644)
    obj.parent.mkdir(parents=True)
    obj.symlink_to(outside)
    shared_files.share(two["echo"])
    site = _site(two["echo"])
    assert _ino(site / "numpy.py") != _ino(outside) and not obj.is_symlink()
    assert _ino(obj) == _ino(site / "numpy.py") and outside.read_bytes() == NUMPY


def test_a_file_of_another_mode_is_not_linked(two):
    (_site(two["talk"]) / "numpy.py").chmod(0o755)
    shared_files.share_all()
    assert _ino(_site(two["echo"]) / "numpy.py") != _ino(_site(two["talk"]) / "numpy.py")


def test_special_or_already_linked_files_are_left(two, tmp_path):
    a, b = _site(two["echo"]), _site(two["talk"])
    for site in (a, b):
        (site / "setuid").write_bytes(NUMPY)
        (site / "setuid").chmod(0o4755)
    # A file the installer already linked (the shared data store's) is left as it is.
    store = tmp_path / "store-file"
    store.write_bytes(TORCH)
    os.link(store, b / "data.bin")
    (a / "data.bin").write_bytes(TORCH)
    report = shared_files.share_all()
    assert _ino(a / "setuid") != _ino(b / "setuid")
    assert _ino(b / "data.bin") == _ino(store) and os.lstat(store).st_nlink == 2
    assert report.left.get("special mode") == 2 and report.left.get("already linked") == 1


def test_a_file_with_extended_attributes_is_left(two, monkeypatch):
    real = shared_files._has_xattrs
    monkeypatch.setattr(shared_files, "_has_xattrs",
                        lambda p: p.endswith("numpy.py") or real(p))
    shared_files.share_all()
    assert _ino(_site(two["echo"]) / "numpy.py") != _ino(_site(two["talk"]) / "numpy.py")
    assert _ino(_site(two["echo"]) / "torch" / "_C.so") == \
        _ino(_site(two["talk"]) / "torch" / "_C.so")


def test_nothing_outside_a_finished_installation_is_shared(two, tmp_path):
    # A staging folder (no marker yet), an entry's cache beside its installations and a folder
    # elsewhere hold the same bytes: none is read or linked.
    entries = two["toolchains"] / "entries"
    places = [entries / "echo-agent" / "tmpabc" / "env", entries / "echo-agent" / "cache",
              tmp_path / "elsewhere"]
    for p in places:
        p.mkdir(parents=True)
        (p / "numpy.py").write_bytes(NUMPY)
    shared_files.share(two["echo"])
    for p in places:
        report = shared_files.share(p)
        assert report.left == {"not an installation": 1}
        assert os.lstat(p / "numpy.py").st_nlink == 1
    # An installation whose marker is gone is not one either.
    (two["talk"] / install.MARKER).unlink()
    assert shared_files.share(two["talk"]).left == {"not an installation": 1}
    assert shared_files.places() == [two["echo"]]


def test_a_marker_in_a_folder_a_process_may_write_does_not_make_an_installation(two):
    # A sandbox given an entry's cache or a GPU build folder could plant a marker there; the
    # folders writable_refusal allows are never places, whatever they hold.
    entries = two["toolchains"] / "entries"
    planted = [entries / "echo-agent" / "cache", entries / "echo-agent" / "haskap-gpu-x",
               entries / "echo-agent" / "tmpabc"]
    for p in planted:
        (p / "sub").mkdir(parents=True)
        (p / "sub" / "numpy.py").write_bytes(NUMPY)
        (p / install.MARKER).write_text("{}", encoding="utf-8")
        assert shared_files.writable_refusal(p) == ""
        assert shared_files.place_of(p / "sub" / "numpy.py") is None
        assert shared_files.share(p).left == {"not an installation": 1}
    assert shared_files.places() == [two["echo"], two["talk"]]
    shared_files.share_all()
    for p in planted:
        assert os.lstat(p / "sub" / "numpy.py").st_nlink == 1


def test_a_file_with_only_the_selinux_label_is_shared(two, monkeypatch):
    # SELinux labels every file (security.selinux); that alone must not keep it from being shared.
    monkeypatch.setattr(os, "listxattr", lambda p, **kw: ["security.selinux"], raising=False)
    monkeypatch.setattr(shared_files, "IGNORED_XATTRS", frozenset({"security.selinux"}))
    assert not shared_files._has_xattrs(str(_site(two["echo"]) / "numpy.py"))
    shared_files.share_all()
    assert _ino(_site(two["echo"]) / "numpy.py") == _ino(_site(two["talk"]) / "numpy.py")
    monkeypatch.setattr(os, "listxattr", lambda p, **kw: ["security.selinux", "user.x"])
    assert shared_files._has_xattrs(str(_site(two["echo"]) / "numpy.py"))


def test_turned_off_it_shares_nothing(two, monkeypatch):
    monkeypatch.setenv("HASKAP_SHARE_FILES", "0")
    assert shared_files.share_all().linked == 0
    assert _ino(_site(two["echo"]) / "numpy.py") != _ino(_site(two["talk"]) / "numpy.py")


def test_where_hard_links_are_not_allowed_nothing_is_linked(two, monkeypatch):
    monkeypatch.setattr(shared_files, "_links_allowed", lambda: False)
    report = shared_files.share_all()
    # (Nor is any file kept in the store: each of the six files is left.)
    assert report.linked == 0 and report.left.get("no clones here") == 6
    assert _ino(_site(two["echo"]) / "numpy.py") != _ino(_site(two["talk"]) / "numpy.py")


def test_a_clone_is_a_file_of_its_own_with_its_own_mode_and_times(two, monkeypatch):
    monkeypatch.setattr(shared_files, "_clone", lambda src, dst: _copy_clone(src, dst))
    b = _site(two["talk"]) / "numpy.py"
    os.utime(b, ns=(1_000_000_000, 2_000_000_000))
    shared_files.share(two["echo"])
    report = shared_files.share(two["talk"])
    assert report.cloned == 2 and report.linked == 0
    a = _site(two["echo"]) / "numpy.py"
    assert _ino(a) != _ino(b) and b.read_bytes() == NUMPY
    assert os.lstat(b).st_mtime_ns == 2_000_000_000
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(os.lstat(_site(two["talk"]) / "torch" / "_C.so").st_mode) == 0o755


def _copy_clone(src, dst):
    # A stand-in for a copy-on-write clone (FICLONE, clonefile): a new file with the same bytes.
    shutil.copyfile(src, dst)
    return True


def test_where_clones_work_the_store_s_file_is_a_clone_not_a_link(two, monkeypatch):
    monkeypatch.setattr(shared_files, "_clone", _copy_clone)
    shared_files.share_all()
    a, b = _site(two["echo"]) / "numpy.py", _site(two["talk"]) / "numpy.py"
    objects = two["toolchains"] / shared_files.FOLDER / shared_files.OBJECTS
    stored = {_ino(f) for f in objects.glob("*/*")}
    # (torch, numpy and each installation's own.py.)
    assert len(stored) == 4
    # No installation's file shares an inode with the store's, or with another's.
    for f in (a, b, _site(two["echo"]) / "torch" / "_C.so"):
        assert os.lstat(f).st_nlink == 1 and _ino(f) not in stored
    assert a.read_bytes() == b.read_bytes() == NUMPY
    # The store keeps its clones while an installation that uses them is there.
    assert shared_files.prune() == 0
    # (Once one is removed, only its own.py, which nothing else uses, goes.)
    shutil.rmtree(two["talk"])
    assert shared_files.prune() == 1
    assert a.read_bytes() == NUMPY and len(list(objects.glob("*/*"))) == 3
    shutil.rmtree(two["echo"])
    assert shared_files.prune() == 3
    assert not list(objects.glob("*/*"))


def test_on_macos_without_clones_nothing_is_kept_in_the_store(two, monkeypatch):
    monkeypatch.setattr(shared_files, "_links_allowed", lambda: False)
    report = shared_files.share(two["echo"])
    assert report.left.get("no clones here") == 3
    assert not list((two["toolchains"] / shared_files.FOLDER / shared_files.OBJECTS).glob("*/*"))


def test_a_store_file_whose_mode_changed_is_dropped(two):
    shared_files.share_all()
    objects = two["toolchains"] / shared_files.FOLDER / shared_files.OBJECTS
    torch = next(objects.glob("*/*-755"))
    # A chmod through an installation's name (Landlock does not refuse one).
    (_site(two["echo"]) / "torch" / "_C.so").chmod(0o644)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(torch.lstat().st_mode) == 0o644
    assert shared_files.prune() == 1
    assert not torch.exists() and len(list(objects.glob("*/*"))) == 3


def test_a_real_clone_where_the_file_system_has_them(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(NUMPY)
    if not shared_files._clone(str(src), str(dst)):
        assert not dst.exists()
        pytest.skip("this file system makes no clones")
    assert dst.read_bytes() == NUMPY and _ino(src) != _ino(dst)


def test_a_pinned_toolchain_s_files_are_shared_with_an_installation(two):
    tc = two["toolchains"]
    decl = toolchains.declared()["node"]
    home = toolchains.node_home(decl)
    (home / "lib").mkdir(parents=True)
    (home / "lib" / "numpy.py").write_bytes(NUMPY)
    (home / toolchains.MARKER).write_text(decl["sha256"] + "\n", encoding="utf-8")
    assert home in shared_files.toolchain_homes() and tc in home.parents
    shared_files.share_all()
    assert _ino(home / "lib" / "numpy.py") == _ino(_site(two["echo"]) / "numpy.py") == \
        _ino(_site(two["talk"]) / "numpy.py")
    # A folder of the toolchains' root that is no pinned toolchain's (container images, a
    # model) is never read.
    other = tc / "images" / "abc"
    other.mkdir(parents=True)
    (other / "numpy.py").write_bytes(NUMPY)
    assert shared_files.share(other).left == {"not an installation": 1}


def test_the_file_is_replaced_only_when_unchanged_since_it_was_read(two, monkeypatch):
    shared_files.share(two["echo"])
    target = _site(two["talk"]) / "numpy.py"
    real = shared_files._same_bytes

    def change_it(kept, path):
        ok = real(kept, path)
        if path == str(target):
            target.write_bytes(b"changed while being compared")
        return ok

    monkeypatch.setattr(shared_files, "_same_bytes", change_it)
    report = shared_files.share(two["talk"])
    assert target.read_bytes() == b"changed while being compared"
    assert report.left.get("changed") == 1
    assert not list(target.parent.glob(shared_files.TEMP_PREFIX + "*"))


# ------------------------------------------------------------------ never writable


def test_an_installation_or_a_folder_holding_one_is_never_writable(two, tmp_path):
    tc, entries = two["toolchains"], two["toolchains"] / "entries"
    store = tc / shared_files.FOLDER
    node = toolchains.node_home(toolchains.declared()["node"])
    inside = [two["echo"], _site(two["echo"]), _site(two["echo"]) / "torch", entries,
              entries / "echo-agent", entries / ".data", tc, tc / "images", node,
              node / "lib", store, store / "objects"]
    # Whether or not anything was shared yet: nothing under the toolchains' root is writable.
    for p in inside:
        assert shared_files.writable_refusal(p), p
        assert shared_files.writable_refusal(p, ancestors=False), p
    # A folder holding the root: a jail's bind of it is refused once files were shared (a
    # link's other names would stay writable under the installations it binds read-only); a
    # Landlock or Seatbelt grant of it makes all of it writable anyway (ancestors=False).
    assert shared_files.writable_refusal(tmp_path) == ""
    shared_files.share_all()
    assert shared_files.writable_refusal(tmp_path)
    assert shared_files.writable_refusal(tmp_path, ancestors=False) == ""
    for p in inside:
        assert shared_files.writable_refusal(p), p
    # What an install or a run writes beside them: a staging folder (and the builds in it), a
    # GPU environment's temporary folder, the entry's cache, the data root's own places.
    for d in ("tmpabc/build-x", "haskap-gpu-echo-agent-1x2/build-y", "cache/files"):
        (entries / "echo-agent" / d).mkdir(parents=True)
    allowed = [entries / "echo-agent" / "tmpabc", entries / "echo-agent" / "tmpabc" / "build-x",
               entries / "echo-agent" / "haskap-gpu-echo-agent-1x2" / "build-y",
               entries / "echo-agent" / "cache", entries / "echo-agent" / "cache" / "files",
               tmp_path / "runs" / "r1", tmp_path / "entry-homes" / "echo-agent"]
    for p in allowed:
        assert shared_files.writable_refusal(p) == "", p


def test_without_a_toolchains_module_nothing_is_refused(monkeypatch):
    # A machine's copy of Haskap (harness.entries.remote's kit) has no harness.runtime.toolchains.
    def gone():
        raise ModuleNotFoundError("No module named 'harness.runtime.toolchains'")

    monkeypatch.setattr(shared_files, "_root", gone)
    assert shared_files.writable_refusal("/anything") == ""


def test_a_machine_s_kit_holds_it_and_its_jails_are_checked(tmp_path):
    import subprocess
    import textwrap

    from harness.entries import remote

    assert ("harness/entries/shared_files.py", "harness/entries/shared_files.py") in remote._KIT
    kit = remote.build_kit(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    # Only the kit is importable (-I, the kit alone on the path), as on the machine.
    code = textwrap.dedent(f"""
        import os, sys
        sys.path[:0] = [{str(kit)!r}]
        from harness.runtime import confine_check
        assert "harness.runtime.toolchains" not in sys.modules
        home = os.path.expanduser("~")
        argv = ["bwrap", "--unshare-pid", "--unshare-ipc", "--die-with-parent",
                "--tmpfs", home, "--bind", {str(work)!r}, {str(work)!r}, "--", "true"]
        assert confine_check.jailed(argv) == argv
        try:
            confine_check.jailed(argv[:4] + ["--", "true"])
        except confine_check.ConfinementRefused:
            print("OK")
        """)
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                         cwd=str(tmp_path), timeout=60, check=False)
    assert out.returncode == 0 and out.stdout.strip() == "OK", out.stderr


def test_a_link_to_an_installation_is_refused_as_the_installation(two, tmp_path):
    shared_files.share_all()
    link = tmp_path / "innocent"
    link.symlink_to(_site(two["echo"]), target_is_directory=True)
    assert shared_files.writable_refusal(link)


def test_a_jail_that_binds_an_installation_writable_is_refused(two):
    shared_files.share_all()
    base = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc",
            "--tmpfs", os.path.expanduser("~")]
    ro = [*base, "--ro-bind", str(two["echo"]), str(two["echo"]), "--", "/bin/true"]
    assert confine_check.jailed(ro) == ro
    for op in ("--bind", "--bind-try", "--dev-bind"):
        rw = [*base, "--ro-bind", str(two["echo"]), str(two["echo"]),
              op, str(_site(two["echo"])), "/x", "--", "/bin/true"]
        with pytest.raises(confine_check.ConfinementRefused, match="never writable"):
            confine_check.jailed(rw)


def test_a_confined_process_may_not_write_an_installation(two, tmp_path):
    ok = confine.command(["/bin/true"], [tmp_path / "work"])
    assert ok[-1] == "/bin/true"
    for p in (_site(two["echo"]), two["toolchains"]):
        with pytest.raises(ValueError, match="never writable"):
            confine.command(["/bin/true"], [tmp_path / "work", p])
    shared_files.share_all()
    with pytest.raises(ValueError, match="never writable"):
        confine.command(["/bin/true"], [tmp_path / "work", _site(two["echo"])])
    # A folder holding the toolchains' root (a repository that holds Haskap's data, which a
    # check or git is given): Landlock makes all of it writable whatever is shared, so it is
    # not refused.
    assert confine.command(["/bin/true"], [tmp_path])[-1] == "/bin/true"


def test_a_jail_s_overlay_may_not_write_under_the_toolchains(two, tmp_path):
    base = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc",
            "--tmpfs", os.path.expanduser("~")]
    for upper, work in ((tmp_path / "u", tmp_path / "w"),
                        (two["toolchains"] / "images" / "u", tmp_path / "w"),
                        (tmp_path / "u", two["toolchains"] / "w")):
        argv = [*base, "--overlay-src", str(tmp_path / "lower"), "--overlay", str(upper),
                str(work), "/", "--", "/bin/true"]
        if two["toolchains"] in (*upper.parents, *work.parents):
            with pytest.raises(confine_check.ConfinementRefused, match="never writable"):
                confine_check.jailed(argv)
        else:
            assert confine_check.jailed(argv) == argv


def test_a_build_sandbox_may_not_write_an_installation(two, tmp_path):
    from harness.runtime import sandbox

    private = tmp_path / "jail-tmp"
    private.mkdir()
    binds = sandbox.Binds(read_only=[two["echo"]], writable=[tmp_path / "build"])
    assert sandbox.bwrap_argv(["true"], binds, private_tmp=private, cwd=tmp_path,
                              network=False)[-1] == "true"
    for bad in (sandbox.Binds(writable=[_site(two["echo"])]),
                sandbox.Binds(writable=[two["toolchains"] / "node-v1"])):
        with pytest.raises(ValueError, match="never writable"):
            sandbox.bwrap_argv(["true"], bad, private_tmp=private, cwd=tmp_path, network=False)
    # An install's own build folder, in its staging folder, is the build's to write.
    build = two["toolchains"] / "entries" / "echo-agent" / "tmpx" / "build-1"
    build.mkdir(parents=True)
    ok = sandbox.Binds(writable=[build])
    assert sandbox.bwrap_argv(["true"], ok, private_tmp=private, cwd=tmp_path,
                              network=False)[-1] == "true"


def test_a_seatbelt_policy_may_not_write_an_installation(two, tmp_path):
    from harness.runtime import macos_seatbelt

    with pytest.raises(ValueError, match="never writable"):
        macos_seatbelt.profile([tmp_path / "work", _site(two["echo"])])


# ------------------------------------------------------------------ as installed


def test_a_new_installation_is_shared_as_it_is_installed(two, monkeypatch):
    entries = two["entries"]
    shared_files.share(two["echo"])
    dest = install.install_dir(entries["talk-agent"])

    # The pip-venv method stand-in: the installation as the installer leaves it.
    def made(entry, **_kw):
        (_site(dest) / "torch").mkdir(parents=True)
        (_site(dest) / "numpy.py").write_bytes(NUMPY)
        install._write_marker(entry, dest, {})
        return "installed"

    shutil.rmtree(dest)
    monkeypatch.setattr(install, "METHODS", {**install.METHODS, "pip-venv": made})
    install.install(entries["talk-agent"])
    assert install.installed(entries["talk-agent"]) == dest
    assert _ino(_site(dest) / "numpy.py") == _ino(_site(two["echo"]) / "numpy.py")
    assert str(dest.resolve()) in shared_files._done()


def test_a_failure_while_sharing_never_fails_the_install(two, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(shared_files, "share", broken)
    assert shared_files.after_install(two["talk"]) is None


def test_the_cli_shares_what_is_installed(two, capsys):
    from harness import cli

    assert cli.cmd_entries(type("A", (), {"action": "share", "entry": ""})()) == 0
    out = capsys.readouterr().out
    assert "2 linked" in out, out
    assert _ino(_site(two["echo"]) / "numpy.py") == _ino(_site(two["talk"]) / "numpy.py")


def test_the_store_is_kept_beside_the_installations(two):
    shared_files.share_all()
    store = two["toolchains"] / shared_files.FOLDER
    assert (store / shared_files.PLACES).is_file()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(store.stat().st_mode) == 0o700
    # And it is not taken for an entry left behind (harness.entries.leftovers).
    from harness.entries import leftovers

    assert shared_files.FOLDER not in [x["id"] for x in leftovers.found()]
    # A second pass reads only what changed since: nothing.
    assert shared_files.share_all().files == 0


def test_a_pass_stopped_between_link_and_rename_leaves_nothing_behind(two):
    stray = _site(two["echo"]) / (shared_files.TEMP_PREFIX + "abc")
    stray.write_bytes(NUMPY)
    shared_files.share(two["echo"])
    assert not stray.exists()


def _ro_namespace() -> bool:
    import subprocess

    try:
        return subprocess.run(["unshare", "-rm", "true"], capture_output=True,
                              timeout=10, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def test_the_kernel_refuses_a_write_through_a_read_only_bind_of_a_linked_file(two):
    import subprocess

    if not _ro_namespace():
        pytest.skip("no user and mount namespaces here")
    shared_files.share_all()
    mine, theirs = _site(two["talk"]) / "numpy.py", _site(two["echo"]) / "numpy.py"
    assert _ino(mine) == _ino(theirs)
    # As a jail binds an installation (bubblewrap's --ro-bind is this read-only bind): a write,
    # a chmod and a truncate of the linked file are each refused, and the other installation's
    # file is as it was.
    inst = str(two["talk"])
    script = (f"mount --bind {inst} {inst} || exit 3; "
              f"mount -o remount,bind,ro {inst} || exit 4; "
              f"for c in 'echo x >> {mine}' 'chmod 666 {mine}' 'truncate -s0 {mine}'; do "
              "sh -c \"$c\" 2>/dev/null && echo WROTE; done; true")
    out = subprocess.run(["unshare", "-rm", "sh", "-c", script], capture_output=True,
                         text=True, timeout=30, check=False)
    assert out.returncode == 0 and "WROTE" not in out.stdout, out
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert theirs.read_bytes() == NUMPY and stat.S_IMODE(os.lstat(theirs).st_mode) == 0o644


def test_the_pinned_node_is_copied_into_a_run_s_scratch_never_linked(tmp_path, monkeypatch):
    from adapters._shared.injail import package_install

    home = tmp_path / "node-home"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "node").write_bytes(TORCH)
    (home / "lib" / "node_modules" / "npm" / "bin").mkdir(parents=True)
    (home / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js").write_text("//\n", encoding="utf-8")
    monkeypatch.setattr(toolchains, "node", lambda: {"home": str(home)})
    node, _cli = package_install.npm_tool(tmp_path / "scratch" / "npm-tool")
    # The run writes its scratch: a link there would make the pinned Node (and every
    # installation sharing its file) one write away.
    assert node.read_bytes() == TORCH and _ino(node) != _ino(home / "bin" / "node")
    assert os.lstat(home / "bin" / "node").st_nlink == 1
