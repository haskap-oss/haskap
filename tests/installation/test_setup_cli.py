# tests/installation/test_setup_cli.py
# Purpose: Checks `harness setup` (what ./setup.sh hands over to) and ./setup.sh's
#   own checks, on this test's own configuration and state folders.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap is started for real in the background, found again by the next run rather
# than started twice, given a new setup link, and stopped. The checks that stop
# setup before it changes anything are covered too: a port another program holds,
# commands this computer lacks, and unknown options.

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import install, setup_cli
from harness.access import config as access_config
from harness.access import setup as access_setup

# setup.sh is bash's, run here by bash; Windows runs setup.ps1 instead (and its `bash` is WSL's).
_SETUP_SH = pytest.mark.skipif(sys.platform == "win32", reason="setup.sh is bash's; Windows runs "
                               "setup.ps1")
# The setup command as Haskap names it here (setup_cli._say: .\setup.ps1 on Windows).
_SETUP = ".\\setup.ps1" if sys.platform == "win32" else "./setup.sh"

ROOT = Path(__file__).resolve().parents[2]


# Returns a loopback port no server of this test session bound recently
# (tests/support/testroot.py).
def _free_port() -> int:
    from tests.support import testroot

    return testroot.free_port("127.0.0.1")


# Returns a bound, never-listening socket, so its port has no listener for as long
# as the socket stays open and nothing else can take it meanwhile.
def _quiet_port() -> socket.socket:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s


# Runs `python -m harness.cli setup <args>` from the checkout with no display.
# Returns: the completed process (no check of its exit code).
def _setup(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "DISPLAY": "", "WAYLAND_DISPLAY": ""}
    return subprocess.run([sys.executable, "-m", "harness.cli", "setup", *args], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=timeout, check=False)


# ./setup.sh is what the README and CONTRIBUTING tell people to run, and the desktop build
# runs stage_runtime.py the same way: Git records them executable (mode 100755), so a clone
# can run them. An edit saved by a tool that drops the bit (a 0644 rewrite, as the preflight
# change of 2026-12-13 did) fails here, not on a person's first ./setup.sh.
@pytest.mark.parametrize("name", ["setup.sh", "desktop/electron/stage_runtime.py"])
def test_the_scripts_people_run_stay_executable_in_git(name):
    if not (ROOT / ".git").exists():
        pytest.skip("not a Git checkout")
    staged = subprocess.run(["git", "ls-files", "-s", "--", name], cwd=ROOT, check=True,
                            capture_output=True, text=True).stdout.split()
    assert staged and staged[0] == "100755", f"{name} is {staged[:1]} in Git, not 100755"


# Checks that `setup run` starts Haskap once with a first-run setup link and saves
# the port, and, with no browser opened, says how to reach the link through an SSH
# tunnel on that port; that a second run finds it and replaces the link, that the
# link opens only the setup routes, and that status, link and stop work.
def test_run_starts_haskap_once_then_finds_it_and_stop_stops_it():
    port = _free_port()
    try:
        first = _setup("run", "--port", str(port), "--no-browser", "--required-only")
        assert first.returncode == 0, first.stdout + first.stderr
        assert f"Starting Haskap at http://127.0.0.1:{port}" in first.stdout
        # No owner yet: the link starts Haskap, with no account; nothing about Google.
        assert "choose Start on this computer: no account is needed" in first.stdout
        assert "Continue with Google" not in first.stdout
        # No browser was opened (--no-browser, no display): the tunnel to use instead.
        tunnel = f"ssh -L {port}:127.0.0.1:{port} <this computer>"
        assert "No browser was opened" in first.stdout and tunnel in first.stdout, first.stdout
        link = next(w for w in first.stdout.split() if "#setup=" in w)
        token = link.split("#setup=", 1)[1]
        assert access_setup.check(token) == access_setup.FIRST_RUN
        rec = install.running(port)
        assert rec is not None and install.healthy(port)
        assert install.saved_port() == port, "the next ./setup.sh uses the same port"
        # The background Haskap's log holds no setup link: only this terminal shows it.
        log = install.log_path(port).read_text(encoding="utf-8")
        assert "Haskap UI on" in log and "#setup=" not in log and token not in log, log

        # Again: the same Haskap, a new link that replaces the old one.
        again = _setup("run", "--port", str(port), "--no-browser", "--required-only")
        assert again.returncode == 0, again.stdout + again.stderr
        assert "already running" in again.stdout and "Starting" not in again.stdout
        assert tunnel in again.stdout, again.stdout
        assert install.running(port)["pid"] == rec["pid"]
        newer = next(w for w in again.stdout.split() if "#setup=" in w).split("#setup=", 1)[1]
        assert access_setup.check(newer) and not access_setup.check(token)
        # The link opens the setup routes of the Haskap that was started, and nothing else.
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/setup/status",
                                     headers={"X-Haskap-Setup": newer})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert json.loads(r.read())["mode"] == "first_run"

        status = _setup("status", "--json")
        data = json.loads(status.stdout)
        assert data["port"] == port and data["running"]["pid"] == rec["pid"]
        assert [s["id"] for s in data["steps"]] == ["mail", "owner"]

        link_out = _setup("link")
        assert link_out.returncode == 0 and "#setup=" in link_out.stdout

        stopped = _setup("stop")
        assert stopped.returncode == 0 and "Stopped" in stopped.stdout
        assert install.running(port) is None
    finally:
        install.stop(port)


# Checks that a port held by another program stops setup with exit 1 naming the
# port, before any link or service file is made.
def test_a_port_another_program_holds_stops_setup_before_it_starts_anything():
    with socket.create_server(("127.0.0.1", 0)) as held:
        port = held.getsockname()[1]
        out = _setup("run", "--port", str(port), "--no-browser", "--required-only")
    assert out.returncode == 1
    assert str(port) in out.stdout, "names the port it could not have"
    assert "#setup=" not in out.stdout and not install.service_path(port).exists()


# Checks that install.listener finds a port's holder from the socket table without
# connecting to it.
def test_the_port_check_makes_no_connection_to_the_port(monkeypatch):
    # Stand-in for socket.create_connection that fails the test if called.
    def refuse(*a, **k):
        raise AssertionError("setup connected to the port it checks")

    with socket.create_server(("127.0.0.1", 0)) as held:
        port = held.getsockname()[1]
        monkeypatch.setattr(socket, "create_connection", refuse)
        assert install.listener(port) == os.getpid()
    with _quiet_port() as quiet:
        assert install.listener(quiet.getsockname()[1]) is None


# Checks that when the saved port is held by another program setup moves to a free
# port and says both ports.
def test_the_saved_port_taken_by_another_program(monkeypatch):
    monkeypatch.setattr(install, "listener", lambda port: 4242)
    monkeypatch.setattr(install, "is_haskap_ui", lambda pid, port: False)
    monkeypatch.setattr(install, "free_port", lambda wanted: 8781)
    install.save_port(8770)
    args = SimpleNamespace(port=None)
    port, why = setup_cli._choose_port(args)
    assert port == 8781 and "8770" in why and "8781" in why, why


# Checks that a Haskap UI already running on another port is used there, and that
# a port asked for by number but held by another program is refused, naming the
# port and process.
def test_a_haskap_already_running_for_this_checkout_is_used_wherever_it_is(monkeypatch):
    monkeypatch.setattr(install, "listener", lambda port: {8765: 111, 8766: 222}.get(port))
    monkeypatch.setattr(install, "is_haskap_ui", lambda pid, port: pid == 222)
    assert setup_cli._choose_port(SimpleNamespace(port=None)) == (8766, "")
    # Asked for a port by number, that one is used (and here refused: another program has it).
    port, why = setup_cli._choose_port(SimpleNamespace(port=8765))
    assert port == -1 and "8765" in why and "111" in why, "the port and the process that has it"


# Checks that once an owner exists the link is the sign-in page, recovery gives a
# setup link, and `recover-owner` with no UI running prints no link and exits 1.
def test_a_link_when_setup_is_complete_is_the_sign_in_page_unless_recovery_is_asked(monkeypatch):
    from tests.support import signin

    signin.enroll()
    url, mode = setup_cli._link(8770)
    assert (url, mode) == ("http://127.0.0.1:8770/", "")
    url, mode = setup_cli._link(8770, recover=True)
    assert mode == access_setup.RECOVER and "#setup=" in url
    with _quiet_port() as quiet:
        out = _setup("recover-owner", "--port", str(quiet.getsockname()[1]))
    assert out.returncode == 1 and "#setup=" not in out.stdout, "no recovery link to a UI that is not there"


# Checks that a second link replaces the first and keeps its draft, and that once
# an owner exists the link is the sign-in page, with no grant or draft left.
def test_setup_again_continues_an_unfinished_owner_setup_and_never_after_it(capsys):
    first = access_setup.begin()
    access_setup.save_draft(first.token, email="owner@gmail.com", password="scrypt$x")
    assert access_setup.resumable()
    url, mode = setup_cli._link(8770)
    token = url.split("#setup=", 1)[1]
    assert mode == access_setup.FIRST_RUN and access_setup.check(first.token) == ""
    assert access_setup.draft(token)["email"] == "owner@gmail.com"
    # Configured: the sign-in page; no grant made, and the unfinished
    # first run's link and entries are gone.
    from tests.support import signin

    signin.enroll()
    assert setup_cli._link(8770) == ("http://127.0.0.1:8770/", "")
    assert access_setup.check(token) == ""
    assert not access_setup.grant_path().exists() and not access_setup.draft_path().exists()


# Checks that the Landlock component reports the found and the minimum ABI, ready
# or unavailable.
def test_the_landlock_line_shows_what_was_found_and_what_is_needed(monkeypatch):
    from harness.record.events import MIN_CONFINEMENT
    from harness.runtime import confine

    # The Linux row (on macOS the row is the native Seatbelt check, tested below).
    if sys.platform == "win32":
        pytest.skip("the Linux row; Windows shows its AppContainer check there")
    monkeypatch.setattr(install.platform, "system", lambda: "Linux")
    monkeypatch.setattr(confine, "abi", lambda: MIN_CONFINEMENT + 2)
    c = next(x for x in install.components() if x.id == "landlock")
    assert c.state == "ready" and c.version == str(MIN_CONFINEMENT + 2)
    line = install.report([c])
    assert str(MIN_CONFINEMENT + 2) in line and str(MIN_CONFINEMENT) in line
    monkeypatch.setattr(confine, "abi", lambda: MIN_CONFINEMENT - 1)
    c = next(x for x in install.components() if x.id == "landlock")
    assert c.state == "unavailable" and str(MIN_CONFINEMENT - 1) in install.report([c])


# Checks that on macOS the confinement row is the native check's own answer: ready only when it
# reports no problem, unavailable with its problems or when it cannot run; never Landlock's ABI.
def test_the_macos_confinement_line_is_the_native_check(monkeypatch):
    from harness.runtime import confine_check

    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(confine_check, "problems", lambda site: [])
    c = next(x for x in install.components() if x.id == "landlock")
    assert c.state == "ready" and "Seatbelt" in c.name and "Landlock" not in c.name
    monkeypatch.setattr(confine_check, "problems", lambda site: ["process arguments are visible"])
    c = next(x for x in install.components() if x.id == "landlock")
    assert c.state == "unavailable" and "process arguments are visible" in c.detail

    def broken(site):
        raise OSError("probe failed")

    monkeypatch.setattr(confine_check, "problems", broken)
    c = next(x for x in install.components() if x.id == "landlock")
    assert c.state == "unavailable" and "OSError" in c.detail
    assert "apt" not in next(x for x in install.components() if x.id == "bubblewrap").detail


# Checks that `setup status` lists the mail and owner steps as todo, then mail as
# done once configured, and never prints the mail password.
def test_status_shows_what_is_left_and_no_secret():
    quiet = _quiet_port()
    port = str(quiet.getsockname()[1])
    out = _setup("status", "--port", port)
    js = _setup("status", "--json", "--port", port).stdout
    steps = {s["id"]: s["state"] for s in json.loads(js)["steps"]}
    assert steps == {"mail": "todo", "owner": "todo"}
    assert f"{_SETUP} opens the owner's setup" in out.stdout
    access_config.configure_mail(sender="me@example.org", host="smtp.example.org", port=465,
                                 security="tls", username="me@example.org",
                                 password="hidden-app-password")
    out = _setup("status", "--port", port)
    assert out.returncode == 0
    js = _setup("status", "--json", "--port", port).stdout
    quiet.close()
    steps = {s["id"]: s["state"] for s in json.loads(js)["steps"]}
    assert steps == {"mail": "done", "owner": "todo"}
    assert "hidden-app-password" not in out.stdout + js


# ------------------------------------------------------------------ ./setup.sh

# Returns a folder holding only setup.sh and config/toolchains.yaml, what setup.sh
# reads before it changes anything.
def _bare_checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    (root / "config").mkdir(parents=True)
    shutil.copy(ROOT / "setup.sh", root / "setup.sh")
    shutil.copy(ROOT / "config/toolchains.yaml", root / "config/toolchains.yaml")
    return root


# Builds a PATH folder with the usual commands except `missing`; a command this
# computer lacks is a do-nothing stand-in, so only `missing` is missing.
# Returns: the folder's path as a string.
def _path_without(tmp_path: Path, *missing: str) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "uname", "id", "dirname", "cat", "cut", "sort", "head", "awk", "git",
                 "curl", "tar", "sha256sum", "ss", "bwrap", "python3", "mktemp", "mkdir",
                 "mv", "rm", "printf", "env", "apt-get", "gpgv", "cc", "c++", "tr", "grep",
                 "true", "realpath", "dpkg-query", "sg"):
        if name in missing:
            continue
        found = shutil.which(name)
        if found:
            (bin_dir / name).symlink_to(found)
        else:
            (bin_dir / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (bin_dir / name).chmod(0o755)
    return str(bin_dir)


# Checks on Debian and Ubuntu that setup.sh installs missing packages with sudo and
# apt; a stand-in sudo records what it was asked and fails at apt, and nothing else
# changes.
@_SETUP_SH
def test_setup_sh_installs_missing_system_packages_with_apt_and_sudo(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    before = sorted(p.name for p in root.rglob("*"))
    path = _path_without(tmp_path, "bwrap", "ss")
    asked = tmp_path / "sudo-asked"
    sudo = Path(path) / "sudo"
    sudo.write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\n[ \"$1\" = -v ] && exit 0\nexit 1\n", encoding="utf-8")
    sudo.chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh")], cwd=tmp_path, stdin=subprocess.DEVNULL,
                         env={"PATH": path, "HOME": str(tmp_path / "home"),
                              "TMPDIR": str(tmp_path)},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 1
    assert "iproute2" in out.stdout and "bubblewrap" in out.stdout, "names what it installs"
    assert asked.read_text(encoding="utf-8").splitlines() == ["-v", "apt-get -o DPkg::Lock::Timeout=120 update -qq"], "it stops when apt does"
    assert "Check the connection" in out.stderr
    assert sorted(p.name for p in root.rglob("*")) == before, "nothing else changed"
    assert not (tmp_path / "home").exists()


# Checks that setup.sh keeps apt's progress output (dpkg's unpacking lines) off the terminal
# when apt succeeds and removes its log, and that when apt fails it shows apt's error and
# keeps the whole log. A stand-in sudo plays apt.
@_SETUP_SH
def test_setup_sh_shows_apt_output_only_when_apt_fails(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    path = _path_without(tmp_path, "bwrap", "ss")
    asked, failing = tmp_path / "sudo-asked", tmp_path / "apt-fails"
    sudo = Path(path) / "sudo"
    sudo.write_text(
        f"#!/bin/sh\necho \"$*\" >> {asked}\n[ \"$1\" = -v ] && exit 0\n"
        "case \"$*\" in\n"
        "*update*) echo 'Hit:1 http://archive.ubuntu.com/ubuntu noble InRelease'; exit 0;;\n"
        "esac\n"
        "echo 'Selecting previously unselected package bubblewrap.'\n"
        "echo 'Unpacking bubblewrap (0.9.0-1ubuntu0.1) ...'\n"
        f"[ -e {failing} ] && {{ echo 'E: Unable to locate package iproute2' >&2; exit 100; }}\n"
        "echo 'Setting up bubblewrap (0.9.0-1ubuntu0.1) ...'\nexit 0\n", encoding="utf-8")
    sudo.chmod(0o755)
    logs = tmp_path / "tmp"
    logs.mkdir()

    # Runs setup.sh; returns its completed process.
    def setup():
        return subprocess.run(["bash", str(root / "setup.sh")], cwd=tmp_path,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=60, check=False,
                              env={"PATH": path, "HOME": str(tmp_path / "home"),
                                   "TMPDIR": str(logs)})

    out = setup()
    said = out.stdout + out.stderr
    assert any("apt-get -o DPkg::Lock::Timeout=120 install" in a
               for a in asked.read_text(encoding="utf-8").splitlines()), said
    assert "Installing" in out.stdout and "bubblewrap" in out.stdout
    for noise in ("Hit:1", "Selecting previously", "Unpacking", "Setting up bubblewrap"):
        assert noise not in said, noise
    assert "apt could not" not in said and not list(logs.iterdir()), "the log is removed"

    failing.touch()
    out = setup()
    assert out.returncode == 1
    assert "E: Unable to locate package iproute2" in out.stderr
    assert "apt could not install" in out.stderr and "Unpacking bubblewrap" in out.stderr
    kept = list(logs.iterdir())
    assert len(kept) == 1 and f"All of apt's output: {kept[0]}" in out.stderr
    assert "E: Unable to locate package iproute2" in kept[0].read_text(encoding="utf-8")
    assert "Setting up" not in out.stdout


# Checks that when sudo refuses, setup.sh says so with the root command to run and
# never asks apt.
@_SETUP_SH
def test_setup_sh_says_when_sudo_refuses_rather_than_blaming_the_connection(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    path = _path_without(tmp_path, "git")
    asked = tmp_path / "sudo-asked"
    sudo = Path(path) / "sudo"
    sudo.write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\nexit 1\n", encoding="utf-8")
    sudo.chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh")], cwd=tmp_path, stdin=subprocess.DEVNULL,
                         env={"PATH": path, "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 1
    assert asked.read_text(encoding="utf-8").splitlines() == ["-v"], "apt is not asked once sudo refused"
    assert "sudo did not accept" in out.stderr and "apt-get install -y git" in out.stderr
    assert "Check the connection" not in out.stderr


# Checks that unknown or malformed options stop setup.sh with exit 1 before its
# computer checks, changing nothing.
@pytest.mark.parametrize("args", [["--bogus"], ["-y"], ["--port"], ["--port", "x"],
                                  ["--no-browser", "frob"]])
@_SETUP_SH
def test_setup_sh_refuses_an_unknown_option_before_it_changes_anything(tmp_path, args):
    root = _bare_checkout(tmp_path)
    before = sorted(p.name for p in root.rglob("*"))
    out = subprocess.run(["bash", str(root / "setup.sh"), *args], cwd=tmp_path,
                         stdin=subprocess.DEVNULL,
                         env={"PATH": _path_without(tmp_path, "curl"),
                              "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 1
    assert "Unknown option" in out.stderr or "--port needs a port number" in out.stderr
    assert "Checking this computer" not in out.stdout
    assert sorted(p.name for p in root.rglob("*")) == before and not (tmp_path / "home").exists()


# Checks that the documented options are accepted and setup.sh reaches its
# computer checks.
@pytest.mark.parametrize("args", [["--port", "8800", "--no-browser"], ["--port=8800"],
                                  ["run", "--no-start", "--required-only", "--restart"]])
@_SETUP_SH
def test_setup_sh_takes_its_documented_options(tmp_path, args):
    root = _bare_checkout(tmp_path)
    out = subprocess.run(["bash", str(root / "setup.sh"), *args], cwd=tmp_path,
                         stdin=subprocess.DEVNULL,
                         env={"PATH": _path_without(tmp_path, "curl"),
                              "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert "Checking this computer" in out.stdout, out.stderr
    assert "Unknown option" not in out.stderr and "needs a port number" not in out.stderr


# True when this computer's own archive has Incus (Debian 13+, Ubuntu 24.04+), as setup.sh asks.
def _incus_packaged() -> bool:
    try:
        facts = dict(line.split("=", 1) for line in
                     Path("/etc/os-release").read_text(encoding="utf-8").splitlines() if "=" in line)
    except OSError:
        return False
    name = facts.get("ID", "").strip('"')
    major = facts.get("VERSION_ID", "0").strip('"').split(".")[0]
    return major.isdigit() and ((name == "debian" and int(major) >= 13)
                                or (name == "ubuntu" and int(major) >= 24))
# Runs setup.sh with a stand-in sudo that records what it is asked and succeeds, no incus
# command, and no curl (so it stops at the uv download, before installing anything of Haskap's).
# Returns: (the completed process, the sudo calls in order).
def _setup_with_sudo(tmp_path: Path, *args: str):
    root = _bare_checkout(tmp_path)
    path = _path_without(tmp_path, "curl")
    asked = tmp_path / "sudo-asked"
    sudo = Path(path) / "sudo"
    sudo.write_text(f"#!/bin/sh\necho \"$*\" >> {asked}\nexit 0\n", encoding="utf-8")
    sudo.chmod(0o755)
    out = subprocess.run(["bash", str(root / "setup.sh"), *args], cwd=tmp_path,
                         stdin=subprocess.DEVNULL,
                         env={"PATH": path, "HOME": str(tmp_path / "home"), "USER": "nobody-here",
                              "TMPDIR": str(tmp_path)},
                         capture_output=True, text=True, timeout=60, check=False)
    return out, (asked.read_text(encoding="utf-8").splitlines() if asked.exists() else [])


# Checks that where the system packages Incus, setup.sh installs it with apt, initialises it
# once, and adds the person to the incus group (their own restricted project, never
# incus-admin), all through sudo: the person runs nothing themselves.
def test_setup_sh_installs_and_sets_up_incus_itself(tmp_path):
    if shutil.which("incus") or not _incus_packaged() or not shutil.which("apt-get"):
        pytest.skip("needs a Debian 13+ or Ubuntu 24.04+ without Incus installed")
    out, asked = _setup_with_sudo(tmp_path)
    said = out.stdout + out.stderr
    assert any(a.startswith("env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install") and
               a.split()[-1] == "incus" for a in asked), (asked, said)
    assert "incus admin init --minimal" in asked, asked
    assert "usermod -aG incus nobody-here" in asked, asked
    assert not any("incus-admin" in a for a in asked)
    assert "Incus:" in out.stdout and "sign in again" not in said and "sign out" not in said


# Checks that --required-only leaves Incus alone: nothing about it is asked of sudo.
def test_setup_sh_required_only_skips_incus(tmp_path):
    if not _incus_packaged() or not shutil.which("apt-get"):
        pytest.skip("needs a Debian 13+ or Ubuntu 24.04+")
    out, asked = _setup_with_sudo(tmp_path, "--required-only")
    assert not any("incus" in a for a in asked), asked
    assert "Incus:" not in out.stdout


# Checks that without sudo setup.sh exits 1 with the apt-get command to run as
# root.
@_SETUP_SH
def test_setup_sh_without_sudo_says_what_to_run_as_root(tmp_path):
    if not Path("/etc/debian_version").exists():
        pytest.skip("setup installs system packages on Debian and Ubuntu")
    root = _bare_checkout(tmp_path)
    out = subprocess.run(["bash", str(root / "setup.sh")], cwd=tmp_path, stdin=subprocess.DEVNULL,
                         env={"PATH": _path_without(tmp_path, "bwrap"),
                              "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 1 and "apt-get install -y bubblewrap" in out.stderr


# Checks that `setup.sh status` before installation says to run ./setup.sh and
# creates no .venv.
@_SETUP_SH
def test_setup_sh_status_before_install_says_to_run_setup(tmp_path):
    root = _bare_checkout(tmp_path)
    out = subprocess.run(["bash", str(root / "setup.sh"), "status"], capture_output=True,
                         text=True, timeout=60, check=False)
    assert out.returncode == 1 and "not installed" in out.stderr and "./setup.sh" in out.stderr
    assert not (root / ".venv").exists()


# Checks that `setup.sh --help` works with nothing installed and lists its
# commands.
@_SETUP_SH
def test_setup_sh_help_needs_nothing_installed(tmp_path):
    root = _bare_checkout(tmp_path)
    out = subprocess.run(["bash", str(root / "setup.sh"), "--help"], capture_output=True,
                         text=True, timeout=60, check=False)
    assert out.returncode == 0
    for command in ("status", "stop", "link", "recover-owner", "install", "--no-browser"):
        assert command in out.stdout


# On Windows `harness setup check` (what .\setup.ps1 check runs) reports Haskap's components
# itself (there is no setup.sh to hand over to): 0 when every required one is ready, 1 when one
# is not; an optional one not ready is said and fails nothing.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' setup check")
def test_windows_setup_check_reports_the_components(monkeypatch, capsys):
    import argparse

    ok = install.Component("git", "git", True, "", "ready")
    optional = install.Component("claude-code", "Claude Code", False, "", "unavailable",
                                 "not installed; run setup install claude-code")
    monkeypatch.setattr(install, "components", lambda: [ok, optional])
    assert setup_cli.cmd_check(argparse.Namespace(json=False)) == 0
    out = capsys.readouterr().out
    assert "Claude Code" in out and "not installed" in out
    missing = install.Component("bubblewrap", "Windows sandbox", True, "", "unavailable", "no")
    monkeypatch.setattr(install, "components", lambda: [ok, missing])
    assert setup_cli.cmd_check(argparse.Namespace(json=True)) == 1
