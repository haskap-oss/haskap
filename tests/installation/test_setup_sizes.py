# tests/installation/test_setup_sizes.py
# Purpose: Checks the install sizes the desktop app's first start offers (./setup.sh --size
#   light|medium|full, harness.setup_sizes): which parts and catalog entries each installs,
#   config/install_sizes.json matching what Haskap computes now, the progress file setup writes
#   for the app (harness.setup_progress), and `./setup.sh check --json`, which works before
#   anything is installed and never runs sudo.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded: components and entries are stand-ins that record what they were
# asked to install, and ./setup.sh runs in a bare copy with stand-in commands on PATH, in the
# style of tests/installation/test_setup_cli.py.

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness import install, setup_cli, setup_progress, setup_sizes
from harness.entries import registry, stars

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ the sizes

# Checks that config/install_sizes.json is exactly what scripts/install_sizes.py writes from
# harness.entries.sizes and harness.entries.stars now (run it after either changes).
def test_install_sizes_json_matches_what_haskap_computes_now():
    import importlib.util

    spec = importlib.util.spec_from_file_location("install_sizes", ROOT / "scripts/install_sizes.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    have = (ROOT / "config/install_sizes.json").read_text(encoding="utf-8")
    assert have == script.text(setup_sizes.build()), \
        "config/install_sizes.json is out of date: run python scripts/install_sizes.py"


# Checks which entries each size installs: Light the 10 most-starred (stars.order), Medium
# those and the popular ones (stars.defaults), Full every entry; each size only adds to the one
# before, and the default is Medium.
def test_each_size_installs_its_entries_and_only_adds():
    listed = registry.entries()
    light = setup_sizes.entry_ids("light")
    medium = setup_sizes.entry_ids("medium")
    full = setup_sizes.entry_ids("full")
    assert light == stars.order(list(listed))[:10]
    assert set(medium) == set(light) | set(stars.defaults(listed))
    assert full == list(listed)
    assert set(light) <= set(medium) <= set(full)
    assert setup_sizes.DEFAULT == "medium"
    with pytest.raises(ValueError):
        setup_sizes.entry_ids("huge")


# Checks which parts each size installs: Light the model clients and what they run on, Medium
# also the document readers and tool search, Full also the CAD and writing tools; Google
# Chrome (installed with sudo) only where sudo may be asked; and that the sizes grow.
def test_each_size_installs_its_parts():
    clients = ["node", "codex", "kimi-code", "claude-code", "pnpm", "copilot"]
    assert setup_sizes.components("light", sudo=False) == clients
    assert setup_sizes.components("medium", sudo=False) == [*clients, "documents", "tool-search"]
    assert setup_sizes.components("full", sudo=False) == [*clients, "documents", "tool-search",
                                                          "cad", "writing"]
    assert "chrome" in setup_sizes.components("light") and \
        "chrome" not in setup_sizes.components("full", sudo=False)
    data = json.loads((ROOT / "config/install_sizes.json").read_text())
    light, medium, full = (data["sizes"][s] for s in setup_sizes.SIZES)
    assert light["bytes"] < medium["bytes"] < full["bytes"]
    assert all(s["needs_bytes"] > s["bytes"] for s in (light, medium, full))
    assert data["min_needs_bytes"] == light["needs_bytes"]
    assert [p["id"] for p in light["parts"]] == ["haskap", "clients", "entries"]
    assert [p["id"] for p in full["parts"]][-1] == "entries"
    assert sum(p["bytes"] for p in medium["parts"]) == medium["bytes"]
    assert medium["default"] and not light["default"]
    assert full["parts"][-1]["name"] == f"Catalog entries ({len(full['entries'])})"
    assert {e["area"] for e in full["entries"]} <= {"main", "contrib", "non-free"}


# ------------------------------------------------------------------ run --size

# A component as harness.install reports it, installable.
def _component(cid: str, state: str = "missing") -> install.Component:
    return install.Component(cid, cid, False, "a test component", state, installable=True)


# Runs `harness setup run --size SIZE --no-start` with stand-in components (``ready`` are
# installed already) and a stand-in entry installer.
# Returns: (the components asked to install, the entry names asked to install, the progress
#   file's last content).
def _run_size(tmp_path, monkeypatch, size, *, ready=(), desktop=False):
    every = ["platform", *install.TOOLCHAINS, "chrome", "cad", "documents", "writing",
             "tool-search"]
    found = [_component(c, "ready" if c in ready or c == "platform" else "missing")
             for c in every]
    asked: list[str] = []
    entries: list[list[str]] = []
    monkeypatch.setattr(install, "components", lambda: found)
    monkeypatch.setattr(install, "missing_required", lambda found=None: [])
    monkeypatch.setattr(install, "install_component",
                        lambda cid, **kw: (asked.append(cid), (True, f"{cid} installed"))[1])

    # Stands in for install_entries: records the names and tells the progress of each.
    def fake_entries(names, *, size=None, progress=None):
        entries.append(list(names))
        for _ in names:
            progress.begin_item("entries", 1000)
            progress.end_item("entries", True)
        return 0

    monkeypatch.setattr(setup_cli, "install_entries", fake_entries)
    monkeypatch.setattr(setup_cli, "entries_note", lambda required_only=False, size=None: "")
    where = tmp_path / "state" / setup_progress.PROGRESS
    monkeypatch.setattr(setup_progress, "path", lambda: where)
    monkeypatch.setattr(setup_progress, "SAMPLE_SECONDS", 0)
    if desktop:
        monkeypatch.setenv("HASKAP_LINUX_DESKTOP", "1")
    else:
        monkeypatch.delenv("HASKAP_LINUX_DESKTOP", raising=False)
    args = argparse.Namespace(required_only=False, no_start=True, port=None, no_browser=True,
                              restart=False, size=size)
    assert setup_cli._run(args) == 0
    return asked, entries, json.loads(where.read_text())


# Checks that --size light installs the model clients (and Google Chrome from a terminal) and
# Light's 10 entries, and nothing of Medium's or Full's further parts.
def test_run_size_light_installs_exactly_light(tmp_path, monkeypatch):
    asked, entries, prog = _run_size(tmp_path, monkeypatch, "light")
    assert asked == [*install.TOOLCHAINS, "chrome"]
    assert entries == [["entry:" + i for i in setup_sizes.entry_ids("light")]]
    assert prog["size"] == "light" and prog["state"] == "done" and prog["percent"] == 100
    assert [p["id"] for p in prog["parts"]] == ["haskap", "clients", "entries"]
    assert all(p["state"] == "done" for p in prog["parts"])


# Checks that --size full adds the document readers, tool search, the CAD and writing tools and
# every entry; a part already installed is kept (not installed again) and counts as done.
def test_run_size_full_adds_every_part_and_keeps_what_is_installed(tmp_path, monkeypatch):
    asked, entries, prog = _run_size(tmp_path, monkeypatch, "full", ready={"documents", "node"})
    assert "documents" not in asked and "node" not in asked
    assert {"tool-search", "cad", "writing", "codex"} <= set(asked)
    assert entries == [["entry:" + i for i in setup_sizes.entry_ids("full")]]
    parts = {p["id"]: p for p in prog["parts"]}
    assert parts["documents"]["state"] == "done" and parts["cad"]["state"] == "done"


# Checks that behind the Linux desktop app nothing installed with sudo is asked for: Google
# Chrome is left, with a line saying how to install it.
def test_run_size_behind_the_desktop_app_never_installs_with_sudo(tmp_path, monkeypatch, capsys):
    asked, _entries, _prog = _run_size(tmp_path, monkeypatch, "medium", desktop=True)
    assert "chrome" not in asked
    assert [*install.TOOLCHAINS, "documents", "tool-search"] == asked
    assert "google.com/chrome" in capsys.readouterr().out


# Checks that --size is refused with an unknown size and kept out of the default command.
def test_the_size_option_takes_three_sizes_only():
    from harness import cli

    parser = argparse.ArgumentParser()
    setup_cli.register(parser.add_subparsers())
    assert parser.parse_args(["setup", "run", "--size", "full"]).size == "full"
    assert parser.parse_args(["setup", "run"]).size is None, "no --size: the default, unchanged"
    with pytest.raises(SystemExit):
        parser.parse_args(["setup", "run", "--size", "huge"])
    assert cli  # the CLI module still imports with the option


# Checks that once installed, `harness setup check --json` gives ./setup.sh check's result.
def test_harness_setup_check_runs_the_same_check():
    out = subprocess.run([sys.executable, "-m", "harness.cli", "setup", "check", "--json"],
                         cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["checks"][0]["id"] == "system"


# Checks what setup says of the entries after a size: the size and how many it installs.
def test_the_entries_note_names_the_size():
    said = setup_cli.entries_note(size="light")
    assert "Light installs 10 of them" in said


# ------------------------------------------------------------------ the progress file

# Checks the progress file: real progress only (a part counts what free space it has taken,
# never more than 95% until it finishes, and nothing moves while the disk does not), the
# overall percent and bytes, and an interrupted run left "stopped" with no part active.
def test_the_progress_file_shows_real_progress(tmp_path):
    free = {"now": 100_000}
    where = tmp_path / "progress.json"
    prog = setup_progress.start("medium", [
        {"id": "haskap", "name": "Haskap", "bytes": 100},
        {"id": "clients", "name": "Model clients", "bytes": 1000},
        {"id": "entries", "name": "Catalog entries (2)", "bytes": 900}],
        where=where, free=lambda: free["now"], sample=0, root=None)
    data = setup_progress.read(where)
    assert data["parts"][0]["state"] == "done" and data["percent"] == 5
    prog.begin("clients")
    assert setup_progress.read(where)["parts"][1]["state"] == "active"
    prog.sample_once()
    prog.sample_once()
    assert setup_progress.read(where)["parts"][1]["done_bytes"] == 0, "no timer moves it"
    free["now"] -= 400
    prog.sample_once()
    assert setup_progress.read(where)["parts"][1]["done_bytes"] == 400
    free["now"] -= 5000
    prog.sample_once()
    assert setup_progress.read(where)["parts"][1]["done_bytes"] == 950, "at most 95% until done"
    prog.finish("clients")
    prog.begin("entries")
    prog.credit("entries", 300)
    prog.begin_item("entries", 600)
    data = setup_progress.read(where)
    assert data["parts"][2]["done_bytes"] == 300
    assert data["done_bytes"] == 1400 and data["total_bytes"] == 2000 and data["percent"] == 70
    prog.close("stopped")
    data = setup_progress.read(where)
    assert data["state"] == "stopped" and all(p["state"] != "active" for p in data["parts"])
    assert not [p for p in where.parent.iterdir() if p.name.startswith(".")], "no temporary left"


# Checks that an item counts the folders it makes in the install root (not other programs' disk
# writes, which move the free space), and that at its 95% ceiling, still writing, its part
# says "finishing" instead of standing still.
def test_progress_counts_the_items_own_folders_and_says_finishing(tmp_path):
    root = tmp_path / "toolchains"
    (root / "entries" / "old").mkdir(parents=True)
    (root / "node").mkdir()
    free = {"now": 10_000_000}
    prog = setup_progress.Progress("medium", [{"id": "tool-search", "name": "Tool search",
                                               "bytes": 1000}],
                                   where=tmp_path / "p.json", free=lambda: free["now"],
                                   sample=0, root=lambda: root)
    prog.begin("tool-search")
    free["now"] -= 900_000          # another program writes: not counted
    stage = root / ".tool-search-x"
    stage.mkdir()
    (stage / "a.bin").write_bytes(b"x" * 300)
    (stage / "link").symlink_to(stage / "a.bin")
    prog.sample_once()
    part = setup_progress.read(tmp_path / "p.json")["parts"][0]
    assert part["done_bytes"] == 300 and not part.get("finishing"), part
    (stage / "b.bin").write_bytes(b"x" * 700)
    prog.sample_once()                # past its ceiling and still writing: finishing
    part = setup_progress.read(tmp_path / "p.json")["parts"][0]
    assert part["done_bytes"] == 950 and part["finishing"] is True, part
    (stage / "c.bin").write_bytes(b"x" * 100)
    prog.sample_once()
    part = setup_progress.read(tmp_path / "p.json")["parts"][0]
    assert part["done_bytes"] == 950 and part["finishing"] is True, part
    prog.sample_once()                # nothing new written: not finishing, just at the ceiling
    assert not setup_progress.read(tmp_path / "p.json")["parts"][0]["finishing"]
    prog.finish("tool-search")
    assert "finishing" not in setup_progress.read(tmp_path / "p.json")["parts"][0]


# Checks that a catalog entry at its ceiling with others still to come does not make its part
# say "finishing": the part's bytes still have the rest to go.
def test_an_entry_with_others_to_come_is_not_finishing(tmp_path):
    root = tmp_path / "toolchains"
    (root / "entries").mkdir(parents=True)
    prog = setup_progress.Progress("light", [{"id": "entries", "name": "Entries", "bytes": 1000}],
                                   where=tmp_path / "p.json", free=lambda: None, sample=0,
                                   root=lambda: root)
    prog.begin_item("entries", 100)
    one = root / "entries" / "one"
    one.mkdir()
    (one / "a").write_bytes(b"x" * 200)
    prog.sample_once()
    (one / "b").write_bytes(b"x" * 50)
    prog.sample_once()
    part = setup_progress.read(tmp_path / "p.json")["parts"][0]
    assert part["done_bytes"] == 95 and not part["finishing"], part


# Checks that a failed entry counts nothing and is told in its part's "failed".
def test_a_failed_entry_counts_nothing(tmp_path):
    prog = setup_progress.Progress("light", [{"id": "entries", "name": "Entries", "bytes": 10}],
                                   where=tmp_path / "p.json", free=lambda: None, sample=0)
    prog.begin_item("entries", 4)
    prog.end_item("entries", False)
    prog.begin_item("entries", 6)
    prog.end_item("entries", True)
    data = setup_progress.read(tmp_path / "p.json")
    assert data["parts"][0]["done_bytes"] == 6 and data["parts"][0]["failed"] == 1


# ------------------------------------------------------------------ ./setup.sh

# Returns a folder holding only what setup.sh reads before it installs anything: setup.sh,
# config/toolchains.yaml and config/install_sizes.json.
def _bare_checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    (root / "config").mkdir(parents=True)
    for name in ("setup.sh", "config/toolchains.yaml", "config/install_sizes.json"):
        shutil.copy(ROOT / name, root / name)
    return root


# Builds a PATH folder with the usual commands except ``missing``, and a stand-in sudo that
# records every call in sudo-asked.
# Returns: (the folder, the record's path).
def _path_without(tmp_path: Path, *missing: str) -> tuple[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "uname", "id", "dirname", "cat", "cut", "sort", "head", "awk", "git",
                 "curl", "tar", "sha256sum", "ss", "bwrap", "python3", "mktemp", "mkdir",
                 "mv", "rm", "printf", "env", "apt-get", "gpgv", "tr", "grep", "true",
                 "realpath", "dpkg-query", "df", "du", "date"):
        if name in missing:
            continue
        found = shutil.which(name)
        if found:
            (bin_dir / name).symlink_to(found)
        else:
            (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
            (bin_dir / name).chmod(0o755)
    asked = tmp_path / "sudo-asked"
    (bin_dir / "sudo").write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\nexit 0\n")
    (bin_dir / "sudo").chmod(0o755)
    return str(bin_dir), asked


# Runs ./setup.sh in ``root`` with PATH ``path`` and ``env`` added.
def _setup_sh(root: Path, path: str, *args: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(root / "setup.sh"), *args], cwd=root.parent,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                          check=False, env={"PATH": path, "HOME": str(root.parent / "home"),
                                            "USER": "nobody-here", **env})


# Checks `./setup.sh check --json` on this computer's own commands: one JSON object with every
# check the first start shows, nothing installed or created, no .venv needed, no sudo.
def test_check_json_works_before_anything_is_installed(tmp_path):
    root = _bare_checkout(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    path, asked = _path_without(tmp_path)
    out = _setup_sh(root, path, "check", "--json")
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert [c["id"] for c in data["checks"]] == ["system", "sandbox", "packages", "chrome",
                                                 "memory", "disk", "incus", "logo"]
    incus = data["checks"][-2]
    # The logo renderer (resvg-py, in .venv) is not checked before .venv exists: said, optional.
    logo = data["checks"][-1]
    assert (logo["state"], logo["required"], logo["value"]) == ("warn", False, "not installed yet")
    assert incus["required"] is False and incus["state"] in ("ok", "warn")
    if incus["state"] == "warn":
        assert "sudo apt install incus" in incus["detail"] and "Optional" in incus["detail"]
    assert isinstance(data["free_bytes"], int) and data["memory_bytes"] > 0
    assert data["min_needs_bytes"] == json.loads(
        (ROOT / "config/install_sizes.json").read_text())["min_needs_bytes"]
    assert not asked.exists(), "check never runs sudo"
    after = sorted(p.name for p in tmp_path.rglob("*") if p.name != "bin" and
                   p.parent.name != "bin")
    assert [n for n in after if n not in before] == [], "nothing is created"
    assert not (root / ".venv").exists() and not (tmp_path / "home").exists()


# Checks that a missing system package fails the check, naming the package and the command to
# run in a terminal, and never running sudo; the sandbox line says bubblewrap is missing.
def test_check_names_a_missing_package_and_how_to_install_it(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("the apt command is said on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    path, asked = _path_without(tmp_path, "bwrap", "ss")
    data = json.loads(_setup_sh(root, path, "check", "--json").stdout)
    assert data["ok"] is False
    rows = {c["id"]: c for c in data["checks"]}
    assert rows["sandbox"]["state"] == "fail" and "bubblewrap" in rows["sandbox"]["detail"]
    assert rows["packages"]["state"] == "fail"
    assert "sudo apt install iproute2 bubblewrap" in rows["packages"]["detail"]
    assert data["missing_packages"][:2] == ["iproute2", "bubblewrap"]
    assert not asked.exists()
    text = _setup_sh(root, path, "check")
    assert text.returncode == 1
    assert any(line.startswith("!!") and "System packages: iproute2 bubblewrap missing" in line
               for line in text.stdout.splitlines()), text.stdout


# Checks that free space below what the smallest size needs fails the disk check.
def test_check_fails_when_the_smallest_size_does_not_fit(tmp_path):
    root = _bare_checkout(tmp_path)
    sizes = root / "config/install_sizes.json"
    data = json.loads(sizes.read_text())
    data["min_needs_bytes"] = 10 ** 18
    sizes.write_text(json.dumps(data, indent=1))
    path, _asked = _path_without(tmp_path)
    rows = {c["id"]: c for c in json.loads(_setup_sh(root, path, "check", "--json").stdout)["checks"]}
    assert rows["disk"]["state"] == "fail" and "Light" in rows["disk"]["detail"]


# Checks that --size takes light, medium or full, refuses anything else and --required-only
# with it, before the computer's checks, changing nothing; and --help says both new commands.
@pytest.mark.parametrize("args,said", [(["--size", "huge"], "--size needs one of"),
                                       (["--size"], "--size needs one of"),
                                       (["--size=medium", "--required-only"], "cannot be used together"),
                                       (["check", "--bogus"], "takes --json only")])
def test_setup_sh_refuses_a_bad_size(tmp_path, args, said):
    root = _bare_checkout(tmp_path)
    path, asked = _path_without(tmp_path, "curl")
    out = _setup_sh(root, path, *args)
    assert out.returncode == 1 and said in out.stderr, out.stderr
    assert "Checking this computer" not in out.stdout and not asked.exists()


def test_setup_sh_help_says_check_and_size(tmp_path):
    root = _bare_checkout(tmp_path)
    path, _asked = _path_without(tmp_path)
    out = _setup_sh(root, path, "--help")
    assert out.returncode == 0
    assert "check [--json]" in out.stdout and "--size SIZE" in out.stdout
    for size in ("light", "medium", "full"):
        assert size in out.stdout


# Checks that behind the desktop app (HASKAP_LINUX_DESKTOP=1) a missing system package stops
# setup with the command to run in a terminal, and sudo is never run.
def test_behind_the_desktop_app_setup_never_runs_sudo(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    path, asked = _path_without(tmp_path, "bwrap")
    out = _setup_sh(root, path, "--size", "light", "--no-browser", HASKAP_LINUX_DESKTOP="1")
    assert out.returncode == 1
    assert "sudo apt install bubblewrap" in out.stderr and "never asks for your password" in out.stderr
    assert not asked.exists(), "the app's setup never runs sudo"


# Checks that with --size setup writes the progress file for its own part before Python exists
# (here it stops at the uv download: curl fails), in the state folder of its data root.
def test_setup_sh_writes_its_first_progress_before_python(tmp_path):
    root = _bare_checkout(tmp_path)
    path, asked = _path_without(tmp_path, "curl")
    (Path(path) / "curl").write_text("#!/bin/sh\nexit 22\n")
    (Path(path) / "curl").chmod(0o755)
    data_home = tmp_path / "data"
    out = _setup_sh(root, path, "--size", "light", "--no-browser", HASKAP_LINUX_DESKTOP="1",
                    HASKAP_HOME=str(data_home))
    assert out.returncode != 0
    prog = json.loads((data_home / "state" / setup_progress.PROGRESS).read_text())
    assert prog["size"] == "light" and prog["state"] == "installing"
    assert prog["parts"] == [{"id": "haskap", "name": "Haskap and its Python environment",
                              "state": "active", "bytes": 0, "done_bytes": 0, "failed": 0}]
    assert not asked.exists()


# Checks that a size installs exactly its own entries (setup_sizes.entry_ids, passed as
# entry:<id>), never the popular list too: Light once installed Medium's 51 entries, its
# progress estimate meant for 10.
def test_a_size_installs_only_its_own_entries(monkeypatch):
    from types import SimpleNamespace

    from harness.entries import install as entry_install
    from harness.entries import registry, sizes, stars

    listed = {i: SimpleNamespace(manifest=SimpleNamespace(name=i.upper())) for i in "abcd"}
    monkeypatch.setattr(registry, "entries", lambda *a, **k: listed)
    monkeypatch.setattr(stars, "defaults", lambda _listed: ["c", "d"])
    monkeypatch.setattr(sizes, "estimate", lambda i: {"bytes": 10, "words": "10 B"})
    monkeypatch.setattr(sizes, "room_problem", lambda ids, names: "")
    monkeypatch.setattr(entry_install, "installed", lambda e: None)
    done = []
    monkeypatch.setattr(entry_install, "install", lambda e: done.append(e.manifest.name) or "ok")
    assert setup_cli.install_entries(["entry:a", "entry:b"], size="light") == 0
    assert done == ["A", "B"], done
    done.clear()
    assert setup_cli.install_entries(["entries:popular"]) == 0
    assert done == ["C", "D"], done
