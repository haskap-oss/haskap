# tests/platform/test_native_library.py
# Purpose: The part of Haskap that is Rust: where it is looked for and what Haskap says without it
#   (harness/platform/native.py), how a checkout builds it, with a pinned Rust of Haskap's own where
#   the computer's is missing (harness/platform/native_build.py), that it reads an address and follows
#   links as Python does, whose reading the rest of Haskap acts on, and when it forgets a folder.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import ipaddress
import itertools
import os
import subprocess
import sys
import tarfile
import tomllib
import types
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from harness.entries import kinds, target
from harness.platform import native, native_build
from tests.support.turns import waited


# Gives the loader a harness/platform of its own.
# Returns: (where a staged library would be, where a checkout's would be), neither there.
@pytest.fixture
def places(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "PLATFORM", tmp_path)
    monkeypatch.setattr(native, "PROJECT", tmp_path / "shared" / "native")
    staged, *_, built = native.candidates()
    staged.parent.mkdir()
    built.parent.mkdir(parents=True)
    return staged, built


def test_a_staged_library_comes_before_a_checkouts(places):
    staged, built = places
    built.touch()
    assert native.library() == built
    staged.touch()
    assert native.library() == staged


# The Windows package carries Linux's library, for the Linux guests that get their copy of Haskap from it.
def test_a_linux_guest_loads_the_library_its_copy_of_haskap_carries(places, monkeypatch):
    staged, built = places
    monkeypatch.setattr(native.sys, "platform", "linux")
    monkeypatch.setattr(native, "FILE", native.file_of(native.NAME))
    built.touch()
    for machine, tag in native.CARRIED.items():
        assert not native.carried_for_linux()
        carried = staged.parent / tag / "libhaskap_native.so"
        carried.parent.mkdir()
        carried.touch()
        monkeypatch.setattr(native.platform, "machine", lambda m=machine: m)
        assert native.library() == carried
    assert native.carried_for_linux()
    # Only Linux looks there, and a computer it is not carried for builds its own.
    monkeypatch.setattr(native.platform, "machine", lambda: "riscv64")
    assert native.library() == built.with_name("libhaskap_native.so")
    monkeypatch.setattr(native.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(native.sys, "platform", "win32")
    assert native.staged() == [staged.with_name("libhaskap_native.so")]


def test_without_the_library_haskap_says_how_to_build_it(places):
    with pytest.raises(ImportError, match=r"not built. Run ./setup.sh, or, in .*: cargo build --release --locked"):
        native.library()


def test_a_library_older_than_its_source_is_refused(places, tmp_path):
    _, built = places
    built.touch()
    source = tmp_path / "a folder" / "kinds.rs"
    source.parent.mkdir()
    source.touch()
    noted = str(source).replace(" ", "\\ ")
    built.with_suffix(".d").write_text(f"/x/{native.FILE}: {noted}\n", encoding="utf-8")
    os.utime(built, (1000, 1000))
    os.utime(source, (999, 999))
    assert native.library() == built
    os.utime(source, (1001, 1001))
    with pytest.raises(ImportError, match=r"older than its source"):
        native.library()
    source.unlink()
    with pytest.raises(ImportError, match=r"older than its source"):
        native.library()


# (By what cargo itself noted, where this checkout built the library.)
@pytest.mark.skipif(not native.candidates()[-1].with_suffix(".d").is_file(), reason="the library was not built here")
def test_the_age_is_told_from_every_file_the_library_is_made_from(monkeypatch):
    seen = []
    monkeypatch.setattr(native.os, "stat", lambda f, *a, real=os.stat, **k: seen.append(Path(f).name) or real(f, *a, **k))
    assert not native._is_old(native.candidates()[-1])
    assert {"Cargo.lock", "Cargo.toml", "lib.rs", "kinds.rs", "overlaps.rs", "target.rs"} <= set(seen)


# (What is compiled in goes out with the desktop app: each crate's licence goes with it.)
def test_every_crate_in_the_library_has_its_licence_told():
    locked = tomllib.loads((native.PROJECT / "Cargo.lock").read_text(encoding="utf-8"))["package"]
    crates = {f"{p['name']} {p['version']}" for p in locked if "source" in p}
    listed = (native.PROJECT / "CRATE-LICENCES.txt").read_text(encoding="utf-8").partition("=" * 78)[0].split("\n\n")[1]
    assert {" ".join(line.split()[:2]) for line in listed.splitlines()} == crates


@pytest.mark.parametrize(("system", "file"), [("linux", "libx.so"), ("darwin", "libx.dylib"), ("win32", "x.dll")])
def test_each_system_has_its_own_name_for_it(monkeypatch, system, file):
    monkeypatch.setattr(native.sys, "platform", system)
    assert native.file_of("x") == file


def test_only_the_library_is_needed():
    by = {p.folder.name: p for p in native_build.projects()}
    assert by["native"].needed and by["native"].file == native.FILE
    assert not by["sandbox-helpers"].needed and by["sandbox-helpers"].file.startswith("haskap-helper")


# Returns: A part of a Rust release as its publisher packs it: two leading folders, one file named
#   twice (a hard link), and a list that is not part of it.
def _part(top: str, name: str) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz") as tar:
        for path, data in ((f"{top}/version", b"1"), (f"{top}/{name}/manifest.in", b"x"), (f"{top}/{name}/bin/{name}", b"#!/bin/sh\n")):
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(f"{top}/{name}/lib/{name}.so")
        link.type, link.linkname = tarfile.LNKTYPE, f"{top}/{name}/bin/{name}"
        tar.addfile(link)
    return out.getvalue()


# A computer with no Rust and a publisher that serves one.
# Returns: (the pins of its three parts, the addresses asked for).
@pytest.fixture
def publisher(tmp_path, monkeypatch):
    packed = {f"https://rust.example.com/{name}-9.9.9.tar.xz": _part(f"{name}-9.9.9-x", name) for name in ("rustc", "rust-std", "cargo")}
    pin = [{"version": "9.9.9", "url": url, "sha256": hashlib.sha256(data).hexdigest()} for url, data in packed.items()]
    pin[0]["build_packages"] = ["gcc"]
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        return io.BytesIO(packed[url])

    monkeypatch.setattr(native_build.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(native_build.toolchains, "install_root", lambda: tmp_path / "tools")
    monkeypatch.setattr(native_build, "_pinned", lambda: pin)
    monkeypatch.setattr(native_build, "_cargo_here", lambda: None)
    monkeypatch.setattr(native_build, "_wanted", native_build.projects)
    return pin, asked


def test_haskaps_own_rust_is_checked_and_put_together_once(publisher):
    pin, asked = publisher
    home = native_build._own_rust(pin)
    assert sorted(p.name for p in (home / "bin").iterdir()) == ["cargo", "rust-std", "rustc"]
    assert (home / "lib" / "rustc.so").read_bytes() == b"#!/bin/sh\n"
    assert not (home / "manifest.in").exists() and not (home / "version").exists()
    assert native_build._own_rust(pin) == home and len(asked) == 3
    assert [p.name for p in home.parent.iterdir()] == [home.name]


def test_a_rust_that_is_not_the_pinned_one_is_not_used(publisher):
    pin, _ = publisher
    pin[2]["sha256"] = "0" * 64
    with pytest.raises(native_build.BuildError, match="not the pinned"):
        native_build._own_rust(pin)
    assert not native_build.rust_home(pin).exists()


# Runs the build with a cargo that ends with ``codes`` by project folder. Returns: The folders it built in.
def _build(monkeypatch, codes: dict, **kw) -> list[str]:
    ran = []

    def run(argv, cwd, **_kw):
        ran.append(cwd.name)
        return types.SimpleNamespace(returncode=codes.get(cwd.name, 0), stderr="error: it is broken")

    monkeypatch.setattr(native_build.subprocess, "run", run)
    native_build.build(**kw)
    return ran


def test_a_program_that_does_not_build_is_passed_over_and_the_library_is_not(publisher, monkeypatch, capsys):
    assert "native" in _build(monkeypatch, {"sandbox-helpers": 101})
    said = capsys.readouterr().out
    assert "shared/native: built" in said and "shared/sandbox-helpers: did not build; its Python equivalent is used" in said
    with pytest.raises(native_build.BuildError, match=r"(?s)it is broken.*cannot start without it"):
        _build(monkeypatch, {"native": 101})


def test_a_guest_builds_only_what_haskap_cannot_start_without(publisher, monkeypatch):
    assert _build(monkeypatch, {}, only_needed=True) == ["native"]
    monkeypatch.setattr(native_build, "packages", lambda: ["gcc", "libc6-dev"])
    with pytest.raises(native_build.BuildError, match=r"lacks a C compiler \(gcc libc6-dev\)"):
        _build(monkeypatch, {"native": 101}, only_needed=True)


def test_a_library_that_was_brought_is_not_built(monkeypatch, tmp_path):
    for project in native_build.projects():
        (tmp_path / project.file).touch()
    monkeypatch.setattr(native, "staged", lambda: [tmp_path / native.FILE])
    assert native_build._wanted() == []


def test_only_a_computer_without_a_compiler_is_asked_for_packages(publisher, monkeypatch):
    monkeypatch.setattr(native_build, "SYSTEM", "linux")
    monkeypatch.setattr(native_build.shutil, "which", lambda name: "/usr/bin/" + name)
    assert native_build.packages() == []
    monkeypatch.setattr(native_build.shutil, "which", lambda name: None)
    assert native_build.packages() == ["gcc"]


def test_the_three_parts_of_haskaps_rust_are_one_version_for_each_machine():
    raw = yaml.safe_load((native.PLATFORM.parents[1] / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    parts = [raw[name] for name in native_build.PARTS]
    assert len({p["version"] for p in parts}) == 1
    for machine, pins in (("x86_64", parts), ("aarch64", [p["aarch64"] for p in parts])):
        assert all(f"-{parts[0]['version']}-{machine}-" in p["url"] for p in pins) and len({p["sha256"] for p in pins}) == 3


def test_the_oldest_rust_is_what_the_libraries_it_is_made_from_need():
    assert native_build._numbers("1.89.0-nightly") == (1, 89, 0)
    assert native_build._numbers(native_build._oldest()) <= native_build._numbers(
        native_build.toolchains.declared_one("rust")["version"])


HOSTS = ["localhost", "App.LOCALHOST", "10.0.0.1", "8.8.8.8", "999.1.1.1", "example.com", "a_b.example.com", "ex\u00e4mple.com",
         "ex\u2100mple.com", "\uff0fexample.com", "[::1]", "[FE80::1%eth0]", "[fe80::1%]", "[::ffff:10.0.0.1]", "[127.0.0.1]",
         "[v1.x]", "a[::1]", "[::1]b", "[::1", "::1]", "u:p@example.com", "[x]@example.com", "a@b@example.com", "", "%41.example.com"]
PORTS = ["", ":", ":80", ":0", ":000080", ":65536", ":x", ":\u0663000", ":80:90", ":+80", ":8 0"]
# (None ends as a sentence might: that is taken off first.)
TAILS = ["/", "/x?y#z", "?a@b", "#f", "\\@evil.example.com", "/@b"]


# An address a run may open is read by Rust here and by Python's urlsplit where the way out is made
# (harness.entries.broker): both must see one host, or a run would be let out to another.
def test_an_address_is_read_as_python_reads_it():
    for scheme, host, port, tail in itertools.product(["http://", "HTTPS://", "ftp://", "http:/"], HOSTS, PORTS, TAILS):
        url = scheme + host + port + tail
        try:
            u = urlsplit(url)
            good = u.scheme in ("http", "https") and bool(u.hostname) and u.port != 0
        except ValueError:
            good = False
        assert bool(target._RULES.web(url)) == good, url


# An address of the person's own network is chosen before a public one, as Python tells them apart.
def test_a_private_address_is_told_as_python_tells_it():
    first = "https://example.com/x"
    for host in ["10.1.1.1", "100.64.0.1", "100.128.0.1", "172.31.0.1", "172.32.0.1", "192.0.0.9", "192.0.0.11", "192.88.99.1",
                 "198.19.0.1", "224.0.0.1", "240.0.0.1", "::1", "::ffff:8.8.8.8", "::ffff:10.0.0.1", "64:ff9b::1", "64:ff9b:1::1",
                 "100::1", "2001::1", "2001:1::1", "2001:3::1", "2001:20::1", "2001:db8::1", "2002::1", "2606:4700::1", "3fff::1",
                 "fc00::1", "fe80::1", "ff02::1"]:
        ip = ipaddress.ip_address(host)
        url = f"http://[{host}]/" if ip.version == 6 else f"http://{host}/"
        assert target._RULES.address("required", f"{first} {url}") == (first if ip.is_global else url), host


# (JSON may carry half of an emoji, which Rust's text cannot.)
def test_half_an_emoji_in_the_persons_words_stops_nothing():
    half = "\ud83d"
    assert kinds.satisfies(half, half) and not kinds.viewable(half)
    assert target.of_step({"entry": "no-such-entry", "does": half}, half) == ""
    wf = {"nodes": [{"type": "entry", "entry": "no-such-entry", "task": half}]}
    assert target.fill(wf, half) is wf and "target" not in wf["nodes"][0]


def test_what_the_system_refuses_is_raised_as_python_raises_it(tmp_path):
    long = tmp_path / ("x" * 300 + ".png")
    with pytest.raises(OSError, match="File name too long|cannot find") as refused:
        kinds.check_file("image", long)
    assert refused.value.filename == str(long)


def test_a_deeply_nested_file_does_not_end_haskap(tmp_path):
    deep = Path(tmp_path / "deep.json")
    deep.write_text("[" * 2_000_000, encoding="utf-8")
    with pytest.raises(RuntimeError):
        kinds.check_file("data", deep)


# A folder of Haskap's is given again only while nothing it follows from has changed: a variable of the
# environment, the program running, or a test begun. In a process of its own: under a test none is kept.
def test_a_kept_folder_is_forgotten_when_what_it_follows_from_changes():
    told = subprocess.run([sys.executable, "-c", """
import os, sys, types
from harness.platform import native
main, kept = sys.modules["__main__"], native.part("paths").Folders(("HASKAP_HOME", "XDG_DATA_HOME"))
assert kept.get("config") is None
def told_after(change):
    kept.keep("config", "/a/config", kept.now())
    assert kept.get("config") == "/a/config" and kept.get("state") is None
    change()
    return kept.get("config")
assert told_after(lambda: os.environ.update(HASKAP_HOME="/b")) is None
assert told_after(lambda: os.environ.update(HASKAP_HOME="")) is None
assert told_after(lambda: os.environ.pop("HASKAP_HOME")) is None
assert told_after(lambda: os.environ.update(OTHER="1")) == "/a/config"
assert told_after(lambda: setattr(main, "__file__", "/elsewhere.py")) is None
assert told_after(lambda: sys.modules.update(pytest=types.ModuleType("pytest"))) is None
print("done")
"""], capture_output=True, text=True, check=False, cwd=native.PLATFORM.parents[1])
    assert told.stdout == "done\n", told.stderr


# Links are followed as Python follows them, through what is not there and links that lead round.
def test_links_are_followed_as_python_follows_them(tmp_path):
    realpath = native.part("paths").realpath
    (tmp_path / "a" / "b").mkdir(parents=True)
    for name, leads in {"up": "a/b/../..", "far": str(tmp_path / "a"), "deep": "far/b", "gone": "no/such",
                         "one": "two/x", "two": "one/../a", "self": "self", "\udce9": "a"}.items():
        (tmp_path / name).symlink_to(leads)
    names = [p.name for p in tmp_path.iterdir()]
    for parts in itertools.product(names, ["", "/b", "/../up/a", "/no/../b"]):
        path = f"{tmp_path}/{''.join(parts)}"
        assert realpath(path) == os.path.realpath(path), path
    with pytest.raises(ValueError, match="null character"):
        realpath("/a\0b")


# Two threads that meet a character past ASCII at once, just after a start, both get their answer: what the
# library works out once is never worked out by Python code while a second thread waits for it (Python would
# then stand still, and Haskap with it).
def test_two_threads_that_need_a_letters_table_at_once_do_not_stand_still():
    code = """
import sys, threading
from harness.checks import efficacy
from harness.runtime import text_words
from harness.voice import speech_filter
sys.setswitchinterval(1e-5)
start = threading.Barrier(6)
def one(work, text):
    start.wait()
    work(text)
all = [threading.Thread(target=one, args=a) for a in (
    (text_words.words, "configuración del proyecto"), (text_words.words, "où est le café"),
    (speech_filter.sounds_removed, "(abc é) hello"), (speech_filter.sounds_removed, "(où ça) hello"),
    (efficacy.is_test_file, "tests/é.py"), (efficacy.is_test_file, "tests/ü.py"))]
for t in all: t.start()
for t in all: t.join()
print("done")
"""
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert ran.stdout == "done\n", ran.stderr


# While a file is read, Haskap's other threads go on: a disk that does not answer holds up who asked, not the whole server.
def test_reading_a_file_lets_the_rest_of_haskap_go_on(tmp_path):
    (tmp_path / "SKILL.md").write_text("---\nname: a\ndescription: b\n---\n" + "Words.\n" * 200_000, encoding="utf-8")
    untold = native.part("pack_parts").untold
    assert untold(tmp_path) is None
    assert waited(lambda: [untold(tmp_path) for _ in range(20)]) >= 10
