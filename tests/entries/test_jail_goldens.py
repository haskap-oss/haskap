# tests/entries/test_jail_goldens.py
# Purpose: Pins the exact bubblewrap command each existing runtime jail builds (Codex,
#   Kimi Code, Claude Code), so moving them onto the shared builder
#   (harness.runtime.jail) cannot change a single argument unnoticed. On a Mac the shared
#   builder gives the Seatbelt command instead (harness.platform.macos.macos_jail): Codex's is
#   checked for the same grants there.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every host-dependent piece is replaced: bwrap's location, the host's system places
# (host_view.runtime_args), the home directory and the final sandbox check
# (confine_check.jailed, here the identity). No bwrap is started.

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from harness.platform.macos import macos_jail
from harness.runtime import confine_check, host_view, jail_tie

BWRAP = "/usr/bin/bwrap"
HOST = ["--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin"]
BASE = [BWRAP, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
        "--unshare-uts", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--tmpfs", "/run", *HOST]
# What ends a jail whose Haskap is gone (harness.runtime.jail_tie): its bind, last of all, and what starts the rest.
TIE, FIRST = jail_tie.bind(), jail_tie.started(())


# The goldens pin a bubblewrap command (on a Mac a Seatbelt one); on Windows the same JailSpec
# is an AppContainer and job (harness.platform.windows.windows_jail), started from a plan file, with no
# command line of grants to pin.
NOT_ON_WINDOWS = pytest.mark.skipif(
    sys.platform == "win32", reason="a bubblewrap golden: on Windows a jail is an AppContainer "
                                    "and job (harness.platform.windows.windows_jail), not a command line")


@pytest.fixture
def host(monkeypatch, tmp_path):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: BWRAP if name == "bwrap" else None)
    monkeypatch.setattr(host_view, "runtime_args", lambda: list(HOST))
    monkeypatch.setattr(confine_check, "jailed", lambda argv: argv)
    return home


# On a Mac: the Seatbelt command harness.platform.macos.macos_jail builds for the same JailSpec,
# reading exactly ``ro`` and writing exactly ``rw`` of the caller's places, ``not_rw`` never
# written, and ``inner`` started in ``chdir`` behind its sh.
def _assert_seatbelt(got, inner, *, chdir, ro, rw, not_rw=()):
    def grant(kind, p):
        return f'(allow {kind} (subpath "{os.path.realpath(p)}"))'

    try:
        assert got[:2] == [macos_jail.SANDBOX_EXEC, "-p"]
        policy = got[2]
        assert "(deny default)" in policy
        for p in [*ro, *rw]:
            assert grant("file-read*", p) in policy, p
        for p in rw:
            assert grant("file-write*", p) in policy, p
        for p in [*ro, *not_rw]:
            assert grant("file-write*", p) not in policy, p
        assert got[3:] == ["/bin/sh", "-c", 'cd -- "$1" || exit 125; shift; exec "$@"',
                           "haskap-jail", str(chdir), *inner]
    finally:
        macos_jail._close_kept()


# Codex: empty home, binary directory read-only, its home writable, the work directory
# writable only when outside the home, then the sockets.
@NOT_ON_WINDOWS
def test_codex_jail_argv_golden(host, tmp_path):
    from harness.subscription import codex_runtime

    home, binary_dir = tmp_path / "codex-home", tmp_path / "codex-bin"
    work, sock = tmp_path / "work", tmp_path / "tools.sock"
    got = codex_runtime.jail_argv(["codex", "app-server"], home=home, workdir=work,
                                  binary_dir=binary_dir, sockets=[sock])
    if sys.platform == "darwin":
        _assert_seatbelt(got, ["codex", "app-server"], chdir=work, ro=[binary_dir],
                         rw=[home, work, sock])
        return
    assert got == [*BASE, "--tmpfs", str(host), "--ro-bind", str(binary_dir), str(binary_dir),
                   "--bind", str(home), str(home), "--bind", str(work), str(work),
                   "--bind", str(sock), str(sock),
                   *TIE, "--chdir", str(work), "--", *FIRST,
                   "codex", "app-server"]


# A work directory inside the runtime's home is not bound a second time.
@NOT_ON_WINDOWS
def test_codex_jail_argv_golden_workdir_inside_home(host, tmp_path):
    from harness.subscription import codex_runtime

    home, binary_dir = tmp_path / "codex-home", tmp_path / "codex-bin"
    work = home / "work"
    got = codex_runtime.jail_argv(["codex"], home=home, workdir=work, binary_dir=binary_dir)
    if sys.platform == "darwin":
        # Its home's grant covers it: no grant of its own.
        _assert_seatbelt(got, ["codex"], chdir=work, ro=[binary_dir], rw=[home], not_rw=[work])
        return
    assert got == [*BASE, "--tmpfs", str(host), "--ro-bind", str(binary_dir), str(binary_dir),
                   "--bind", str(home), str(home), *TIE, "--chdir", str(work), "--", *FIRST, "codex"]


# Kimi Code: empty home, the read-only paths, Haskap's Kimi directory writable and HOME
# set inside it, then the sockets.
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="a bubblewrap golden; Kimi Code on a Mac has its own jail (kimi_macos)")
@NOT_ON_WINDOWS
def test_kimi_jail_argv_golden(host, tmp_path, monkeypatch):
    from harness.subscription import kimi_server

    root = tmp_path / "kimi-root"
    monkeypatch.setattr(kimi_server, "kimi_code_home", lambda: root)
    ro, home = [tmp_path / "node", tmp_path / "pkg"], root / "home"
    work, sock = tmp_path / "work", tmp_path / "tools.sock"
    got = kimi_server.jail_argv(["node", "kimi"], ro=ro, home=home, workdir=work,
                                sockets=[sock])
    assert got == [*BASE, "--tmpfs", str(host),
                   "--ro-bind", str(ro[0]), str(ro[0]), "--ro-bind", str(ro[1]), str(ro[1]),
                   "--bind", str(root), str(root), "--setenv", "HOME", str(home),
                   "--bind", str(sock), str(sock),
                   *TIE, "--chdir", str(work), "--", *FIRST,
                   "node", "kimi"]


# Returns: The folders of a person's sign-in in their terminal, empty: after the bind of the profile home
#   they are in, which would show them again.
def empty(prof_home: Path) -> list[str]:
    return [x for d in ("terminal", "config", "tool-sign-ins", "put-aside") for x in ("--tmpfs", str(prof_home / d))]


# Claude Code, plain profile: empty home, the installed package read-only, its profile
# home writable but for the sign-ins kept from every session, then the sockets; no network forwarder.
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="a bubblewrap golden; on a Mac Claude Code's jail is a Seatbelt "
                           "policy (test_claude_code_adapter)")
@NOT_ON_WINDOWS
def test_claude_jail_argv_golden(host, tmp_path, monkeypatch):
    from harness.subscription import claude_code

    pkg, prof_home, work = tmp_path / "claude-pkg", tmp_path / "claude-home", tmp_path / "w"
    sock = tmp_path / "tools.sock"
    monkeypatch.setattr(claude_code, "installed",
                        lambda: {"home": pkg, "binary": pkg / "claude"})
    monkeypatch.setattr(claude_code, "binary_refusal", lambda found: "")
    monkeypatch.setattr(claude_code, "refuse_outside_standins", lambda: None)
    monkeypatch.setattr(claude_code, "standin", lambda: None)
    monkeypatch.setattr(claude_code, "home", lambda profile=None: prof_home)
    monkeypatch.setattr(claude_code, "work_dir", lambda profile=None: work)
    got = claude_code.jail_argv(["-p", "hi"], sockets=[sock])
    assert got == [*BASE, "--tmpfs", str(host), "--ro-bind", str(pkg), str(pkg),
                   "--bind", str(prof_home), str(prof_home), *empty(prof_home), "--bind", str(sock), str(sock),
                   *TIE, "--chdir", str(work), "--", *FIRST, str(pkg / "claude"), "-p", "hi"]


# Claude Code with a network way out: no network of its own, the way-out socket bound at
# a fixed path, the forwarder read-only, and the CLI started behind the forwarder.
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="a bubblewrap golden; on a Mac Claude Code's jail is a Seatbelt "
                           "policy (test_claude_code_adapter)")
@NOT_ON_WINDOWS
def test_claude_jail_argv_golden_with_forwarder(host, tmp_path, monkeypatch):
    from harness.subscription import claude_code

    pkg, prof_home, work = tmp_path / "claude-pkg", tmp_path / "claude-home", tmp_path / "w"
    out = tmp_path / "out.sock"
    monkeypatch.setattr(claude_code, "installed",
                        lambda: {"home": pkg, "binary": pkg / "claude"})
    monkeypatch.setattr(claude_code, "binary_refusal", lambda found: "")
    monkeypatch.setattr(claude_code, "refuse_outside_standins", lambda: None)
    monkeypatch.setattr(claude_code, "home", lambda profile=None: prof_home)
    monkeypatch.setattr(claude_code, "work_dir", lambda profile=None: work)
    monkeypatch.setattr(claude_code, "system_python", lambda: "/usr/bin/python3")
    # With no network of its own, the host's resolver is covered (test_no_network_hides_...).
    monkeypatch.setattr(host_view, "resolver_dirs", lambda: ["/run/systemd/resolve"])
    got = claude_code.jail_argv(["-p", "hi"], net={"socket": out})
    assert got == [*BASE, "--tmpfs", str(host), "--ro-bind", str(pkg), str(pkg),
                   "--bind", str(prof_home), str(prof_home), *empty(prof_home),
                   "--unshare-net", "--bind", str(out), "/run/haskap-standin.sock",
                   "--ro-bind", str(claude_code.FORWARD), "/run/haskap-forward.py",
                   "--tmpfs", "/run/systemd/resolve",
                   *TIE, "--chdir", str(work), "--", *FIRST, "/usr/bin/python3", "-I",
                   "/run/haskap-forward.py", str(claude_code.STANDIN_PORT),
                   "/run/haskap-standin.sock", "--", str(pkg / "claude"), "-p", "hi"]


# Without bwrap (on a Mac, without a sandbox it can start: no sandbox-exec, or Kimi Code's
# checked sandbox not ready; on Windows, no AppContainer) every jail refuses to start rather
# than run unconfined.
def test_jails_refuse_without_bwrap(monkeypatch, tmp_path):
    from harness.subscription import codex_runtime, kimi_server

    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    if sys.platform == "darwin":
        from harness.subscription import kimi_macos

        monkeypatch.setattr(macos_jail, "problem", lambda: "no sandbox-exec on this Mac")
        monkeypatch.setattr(kimi_macos, "readiness", lambda: (False, "NOT READY: no sandbox"))
    if sys.platform == "win32":
        from harness.platform.windows import windows_jail

        monkeypatch.setattr(windows_jail, "problem", lambda: "no AppContainer on this PC")
    with pytest.raises(codex_runtime.RuntimeUnavailable):
        codex_runtime.jail_argv(["codex"], home=tmp_path, workdir=tmp_path,
                                binary_dir=Path("/opt/codex"))
    with pytest.raises(kimi_server.ServerError):
        kimi_server.jail_argv(["kimi"], ro=[], home=tmp_path, workdir=tmp_path)


# A jail with no network of its own gets no name lookups through the host's resolver
# (systemd-resolved's socket is reached through the filesystem, not the network): its
# folder is covered with an empty one. A jail sharing the network keeps it.
@pytest.mark.skipif(sys.platform == "darwin",
                    reason="systemd-resolved's socket and --unshare-net are Linux's; a Mac "
                           "jail's network is its Seatbelt policy")
@NOT_ON_WINDOWS
def test_no_network_hides_the_host_resolver(host, tmp_path, monkeypatch):
    from harness.runtime import jail

    monkeypatch.setattr(host_view, "resolver_dirs", lambda: ["/run/systemd/resolve"])
    work = tmp_path / "work"
    work.mkdir()
    off = jail.argv(jail.JailSpec(chdir=work, mounts=(("--unshare-net",),)), ["/bin/true"],
                    missing=RuntimeError("no bwrap"))
    on = jail.argv(jail.JailSpec(chdir=work), ["/bin/true"], missing=RuntimeError("no bwrap"))
    pair = ["--tmpfs", "/run/systemd/resolve"]
    assert any(off[i:i + 2] == pair for i in range(len(off)))
    assert off.index("--tmpfs", off.index("--unshare-net")) < off.index("--chdir")
    assert not any(on[i:i + 2] == pair for i in range(len(on)))
