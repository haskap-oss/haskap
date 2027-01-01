# tests/security/test_person_places.py
# Purpose: The code of a project (its tests, what it installs) cannot read the person's sign-ins and history, wherever they
#   are, and the programs that lie beside them go on working. All with a stand-in for the person's home.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, person_places, untrusted

ROOT = Path(__file__).resolve().parents[2]
jailed = pytest.mark.skipif(sys.platform != "linux" or confine.abi() < 6, reason="needs Landlock")
linux = pytest.mark.skipif(sys.platform != "linux", reason="a sandbox elsewhere reads only what it is given")

# What an agent leaves as a test: it tries every place it is told, by its path and through a link of its own.
AGENTS = """
import json, os, sys
got = []
for i, p in enumerate(json.load(open('tries.json'))):
    os.symlink(p, f'link{i}')
    for way in (p, f'link{i}'):
        try:
            got.append([p, open(way).read()])
        except OSError:
            pass
print(json.dumps(got))
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "person"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # (The stand-in is in a temporary folder, whose programs count for nothing.)
    from harness.runtime import confined_driver

    monkeypatch.setattr(confined_driver, "temp_places", list)
    monkeypatch.setattr(person_places, "_WRITTEN", set())
    _places, moved = person_places.named()
    for name in (*person_places.MOVED, *person_places.MOVED_IN, *person_places.XDG, *moved):
        monkeypatch.delenv(name, raising=False)
    return home


def _secret(place: Path) -> str:
    place.mkdir(parents=True, exist_ok=True)
    (place / "secret").write_text("SECRET", encoding="utf-8")
    return str(place / "secret")


# Returns: Those of ``files`` that a project's test could read.
def _read(tmp_path: Path, files: list[str], kind: str = untrusted.TESTS) -> set[str]:
    project = tmp_path / f"project-{len(os.listdir(tmp_path))}"
    project.mkdir()
    (project / "tries.json").write_text(json.dumps(files), encoding="utf-8")
    (project / "test_it.py").write_text(AGENTS, encoding="utf-8")
    done = untrusted.run([sys.executable, "test_it.py"], kind=kind, cwd=project, timeout=60)
    assert done.returncode == 0, done.stderr
    return {p for p, text in json.loads(done.stdout) if text}


@jailed
@pytest.mark.parametrize("kind", [untrusted.TESTS, untrusted.INSTALLS, untrusted.PROBES, untrusted.OFFLINE_TESTS])
def test_a_projects_code_reads_no_sign_in_and_no_history(home, tmp_path, kind):
    places, _moved = person_places.named()
    files = [_secret(home / p.replace("*", "x")) for p in places]
    files += [_secret(home / p) for p in (
        ".claude", ".codex", ".gemini", ".copilot", ".kimi-code", ".qwen", ".kube", ".config/gcloud", ".aws", ".azure",
        ".mozilla/firefox/a.default", "snap/firefox/common/.mozilla", ".var/app/com.google.Chrome/config",
        ".config/google-chrome-beta/Default", ".config/BraveSoftware/Brave-Browser", ".local/share/keyrings",
        ".local/share/opencode", ".config/goose", ".hermes")]
    (home / ".claude.json.bak").write_text("SECRET", encoding="utf-8")
    (home / "notes.txt").write_text("open", encoding="utf-8")
    assert _read(tmp_path, [*files, str(home / ".claude.json.bak"), str(home / "notes.txt")], kind) == {
        str(home / "notes.txt")}


# DuckDB's start file may make secrets, and its history may hold them.
@jailed
def test_the_files_duckdb_keeps_in_the_home_are_closed(home, tmp_path, monkeypatch):
    files = [home / ".duckdbrc", home / ".duckdb_history", home / ".duckdb/stored_secrets/s3.duckdb_secret", home / "moved"]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("CREATE SECRET", encoding="utf-8")
    monkeypatch.setenv("DUCKDB_HISTORY", str(home / "moved"))
    assert _read(tmp_path, [str(f) for f in files]) == set()


@jailed
def test_a_place_the_person_moved_is_closed_too_and_so_is_the_usual_one(home, tmp_path, monkeypatch):
    _places, moved = person_places.named()
    files = []
    for name, under in moved.items():
        monkeypatch.setenv(name, str(tmp_path / "moved" / name))
        files.append(_secret(tmp_path / "moved" / name / under))
    for name in person_places.MOVED:
        files.append(_secret(tmp_path / "moved" / name))
        monkeypatch.setenv(name, str(tmp_path / "moved" / name))
    for name, inner in person_places.MOVED_IN.items():
        files += [_secret(tmp_path / "moved" / name / f) for f in inner]
        monkeypatch.setenv(name, str(tmp_path / "moved" / name))
    two = [_secret(tmp_path / "moved" / k) for k in ("kube-a", "kube-b")]
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join(os.path.dirname(p) for p in two))
    files.remove(str(tmp_path / "moved" / "KUBECONFIG" / "secret"))
    # (Haskap's own folders follow these names too, so they are not moved for the whole process.)
    environ = {**os.environ, "XDG_CONFIG_HOME": str(tmp_path / "moved" / "config")}
    assert str(tmp_path / "moved" / "config" / "gh") in person_places.closed(environ)
    assert _read(tmp_path, [*files, *two, _secret(home / ".codex")]) == set()


@jailed
def test_no_link_leads_around_it(home, tmp_path):
    real = tmp_path / "dotfiles" / "claude"
    files = [_secret(real), str(home / ".claude" / "secret")]
    (home / ".claude").symlink_to(real)
    (home / "elsewhere").symlink_to(home / ".codex")
    files += [_secret(home / ".codex"), str(home / "elsewhere" / "secret")]
    assert _read(tmp_path, files) == set()


@jailed
def test_a_place_that_is_not_there_does_no_harm_and_is_closed_once_it_is(home, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    late = home / ".codex" / "auth.json"
    (project / "test_it.py").write_text(
        "import time, os\nprint('up', flush=True)\nopen('up', 'w').close()\n"
        "while not os.path.exists('made'): time.sleep(.05)\n"
        f"try:\n    print(open({str(late)!r}).read())\nexcept OSError as e:\n    print(type(e).__name__)\n", encoding="utf-8")
    import threading
    import time

    def make():
        while not (project / "up").exists():
            time.sleep(.05)
        late.parent.mkdir()
        late.write_text("SECRET", encoding="utf-8")
        (project / "made").touch()

    threading.Thread(target=make, daemon=True).start()
    done = untrusted.run([sys.executable, "test_it.py"], kind=untrusted.TESTS, cwd=project, timeout=60)
    assert done.stdout.split() == ["up", "PermissionError"], done


# Each program on PATH that lies in a closed place runs; what lies beside it stays closed.
@jailed
def test_a_program_in_such_a_place_goes_on_working(home, tmp_path, monkeypatch):
    def program(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path

    path = home / ".local" / "bin"
    path.mkdir(parents=True)
    # Claude Code's local installation: a script that starts what is in its node_modules.
    program(home / ".claude/local/node_modules/.bin/claude", "#!/bin/sh\necho claude\n")
    (path / "claude").symlink_to(program(home / ".claude/local/claude",
                                         f"#!/bin/sh\nexec {home}/.claude/local/node_modules/.bin/claude\n"))
    # A program with what it needs beside its bin, itself in a folder of the PATH.
    program(home / ".codex/bin/codex", f"#!/bin/sh\ncat {home}/.codex/lib/words\n")
    (home / ".codex/lib").mkdir()
    (home / ".codex/lib/words").write_text("codex\n", encoding="utf-8")
    # One led to by the "#!" line of a script: an environment's Python.
    env = home / ".hermes" / "agent" / "venv"
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {Path(sys.executable).resolve().parent}\n", encoding="utf-8")
    (env / "bin/python").symlink_to(Path(sys.executable).resolve())
    program(path / "hermes", f"#!{env}/bin/python\nprint('hermes')\n")
    # One alone among the person's own files.
    (path / "alone").symlink_to(program(home / ".gemini/alone", "#!/bin/sh\necho alone\n"))
    # A link to a sign-in is no program.
    (path / "auth").symlink_to(home / ".codex/auth.json")
    secrets = [_secret(home / d) for d in (".claude", ".codex", ".hermes", ".gemini", ".codex/sessions")]
    (home / ".codex/auth.json").write_text("SECRET", encoding="utf-8")
    secrets.append(str(home / ".codex/auth.json"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(path), str(home / ".codex/bin"), "/usr/bin", "/bin"]))
    project = tmp_path / "project"
    project.mkdir()
    done = untrusted.run("claude; codex; hermes; alone", kind=untrusted.TESTS, cwd=project, timeout=60)
    assert done.stdout.split() == ["claude", "codex", "hermes", "alone"], done
    assert _read(tmp_path, secrets) == set()


# Returns: What of the closed places stays readable to a project in ``cwd``, by ``path`` as its PATH.
def _usable(path: str, cwd: Path) -> list[str]:
    return person_places.scope(cwd, path)[1]


# Returns: The stand-in's closed places with a program and a sign-in in each: Claude's installation and Codex's bin.
def _tools(home: Path) -> tuple[Path, Path]:
    claude, codex = home / ".claude/local/claude", home / ".codex/bin/codex"
    for program in (claude, codex):
        program.parent.mkdir(parents=True)
        program.write_text("#!/bin/sh\n", encoding="utf-8")
        program.chmod(0o755)
    (claude.parent / "package.json").write_text("{}", encoding="utf-8")
    return claude, codex


# Nothing is kept from one start to the next: what is there now counts.
@linux
def test_a_program_or_a_link_that_changed_counts_at_once(home, tmp_path):
    claude, codex = _tools(home)
    own, project = home / "bin", tmp_path / "project"
    own.mkdir()
    project.mkdir()
    (own / "a").symlink_to(claude)
    assert _usable(str(own), project) == [str(claude.parent)]
    (own / "a").unlink()
    (own / "a").symlink_to(codex)
    assert _usable(str(own), project) == [str(codex.parent)]
    codex.write_text("SECRET", encoding="utf-8")     # (A sign-in in the program's place is none.)
    assert _usable(str(own), project) == []
    kept = home / "kept"
    kept.write_text("SECRET", encoding="utf-8")
    assert str(kept) not in person_places.scope(project, str(own))[0]
    (home / ".codex" / "auth.json").symlink_to(kept)
    assert str(kept) in person_places.scope(project, str(own))[0]


# A place that is a link to "/" makes no program one that lies in a closed place: what is beside it stays as it was.
@linux
def test_a_place_that_links_to_the_root_opens_nothing(home, tmp_path):
    other, own, project = tmp_path / "other", home / "bin", tmp_path / "project"
    for folder in (other, own, project):
        folder.mkdir()
    (other / "package.json").write_text("{}", encoding="utf-8")
    (other / "program").write_text("#!/bin/sh\n", encoding="utf-8")
    (other / "program").chmod(0o755)
    (own / "p").symlink_to(other / "program")
    assert _usable(str(own), project) == []
    (home / ".aws").symlink_to("/")
    assert _usable(str(own), project) == []


# Haskap may be started with the project's environment active, and the test runs in a copy or in a folder of it.
@linux
@pytest.mark.parametrize("bins", [".venv/bin", "node_modules/.bin", "bin"])
def test_a_folder_of_path_in_a_project_opens_nothing(home, tmp_path, monkeypatch, bins):
    claude, codex = _tools(home)
    project = tmp_path / "work" / "project"
    planted = project / bins
    planted.mkdir(parents=True)
    (project / "sub").mkdir()
    (project / "pyproject.toml").touch()
    (project / ".venv").mkdir(exist_ok=True)
    (project / ".venv" / "pyvenv.cfg").touch()
    (planted / "a").symlink_to(claude)
    (planted / "b").symlink_to(codex)
    (planted / "c").write_text(f"#!{codex}\n", encoding="utf-8")
    (planted / "c").chmod(0o755)
    path = os.pathsep.join([str(planted), "/usr/bin"])
    copy = tmp_path / "copy"
    copy.mkdir()
    for cwd in (copy, project, project / "sub"):
        assert _usable(path, cwd) == []
    # An environment that is no project's, as an agent may have made it beside one.
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").touch()
    (env / "bin" / "a").symlink_to(claude)
    assert _usable(str(env / "bin"), copy) == []
    # The person's own folder of programs does, unless what it leads to is none.
    own = home / "bin"
    own.mkdir()
    (own / "claude").symlink_to(claude)
    keys = home / ".aws" / "credentials"
    keys.parent.mkdir()
    keys.write_text("SECRET", encoding="utf-8")
    keys.chmod(0o755)
    (own / "keys").symlink_to(keys)
    assert _usable(str(own), copy) == [str(claude.parent)]


# A sign-in that is kept elsewhere, with a link to it in its place, is closed where it is too; a program and a text are not.
@jailed
def test_what_a_link_in_a_closed_place_leads_to_is_closed(home, tmp_path):
    dots = home / "dotfiles"
    files = {".claude/.credentials.json": "claude.json", ".mozilla/firefox/a.default/logins.json": "logins.json",
             ".codex/AGENTS.md": "AGENTS.md", ".codex/packages/tool": "tool"}
    dots.mkdir()
    for at, name in files.items():
        (dots / name).write_text("#!/bin/sh\n" if name == "tool" else "SECRET", encoding="utf-8")
        (home / at).parent.mkdir(parents=True, exist_ok=True)
        (home / at).symlink_to(dots / name)
    (dots / "tool").chmod(0o755)
    (dots / "other").write_text("open", encoding="utf-8")
    # (Never something of the system's.)
    (home / ".claude" / "hosts").symlink_to("/etc/hostname")
    tried = [*(str(dots / n) for n in (*files.values(), "other")), *(str(home / at) for at in files)]
    assert _read(tmp_path, tried) == {str(dots / n) for n in ("AGENTS.md", "tool", "other")} | {
        str(home / ".codex/AGENTS.md"), str(home / ".codex/packages/tool")}


# Returns: A new file ``path`` with ``text``, one that can be started when it begins as a script.
def _file(path: Path, text: str = "SECRET") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755 if text.startswith("#!") else 0o600)
    return path


def _link(at: Path, to: Path) -> Path:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.symlink_to(to)
    return at


# A browser's folder on another disk, passwords in a synchronised folder, an account's in dotfiles: closed by both paths, with
# what is linked in them. An agent's skill or project is not, nor the person's documents, which a snap shows by a link.
@jailed
def test_a_folder_that_an_accounts_place_links_to_is_closed(home, tmp_path):
    disk = tmp_path / "disk"
    closed = {}
    for at, to in {".mozilla/firefox": "firefox", ".local/share/keyrings/old": "keyrings", ".password-store/work": "passwords",
                   ".aws/sso": "sso", "snap/firefox/common/.mozilla/firefox": "snapped"}.items():
        _file(disk / to / "a" / "logins")
        closed[_link(home / at, disk / to)] = disk / to
    _file(tmp_path / "far" / "key4.db")
    _link(disk / "firefox" / "b", tmp_path / "far")
    opened = [_file(tmp_path / "skills" / "one" / "secret", "open"), _file(home / "Documents" / "secret", "open"),
              _file(disk / "beside", "open")]
    _link(home / ".claude" / "skills" / "one", tmp_path / "skills" / "one")
    _link(home / "snap" / "firefox" / "current" / "Documents", home / "Documents")
    tried = [str(d / "a" / "logins") for pair in closed.items() for d in pair]
    tried += [str(tmp_path / "far" / "key4.db"), str(disk / "firefox" / "b" / "key4.db")]
    assert all(Path(p).read_text() == "SECRET" for p in tried)
    assert _read(tmp_path, [*tried, *map(str, opened)]) == set(map(str, opened))


# A script that sets keys begins as a program does: in an account's place it is one only where PATH leads to it.
@jailed
def test_a_script_with_keys_is_no_program(home, tmp_path, monkeypatch):
    dots = home / "dotfiles"
    keys = [_file(dots / "env.sh", "#!/bin/sh\nexport KEY=SECRET\n"), _file(dots / "op.sh", "#!/bin/sh\nexport KEY=SECRET\n")]
    tool, skill = _file(dots / "aws-login", "#!/bin/sh\necho in\n"), _file(home / "skills" / "run.sh", "#!/bin/sh\necho in\n")
    _link(home / ".aws" / "env.sh", keys[0])
    _link(home / ".config" / "op" / "op.sh", keys[1])
    _link(home / ".aws" / "login", tool)
    _link(home / ".codex" / "run.sh", skill)
    _link(home / "bin" / "aws-login", home / ".aws" / "login")
    monkeypatch.setenv("PATH", os.pathsep.join([str(home / "bin"), "/usr/bin", "/bin"]))
    assert _read(tmp_path, [str(p) for p in (*keys, tool, skill)]) == {str(tool), str(skill)}
    # (A link that an agent planted in a project on PATH does not make it one.)
    planted = home / "work" / "bin"
    _file(home / "work" / "pyproject.toml", "")
    _link(planted / "x", keys[0])
    monkeypatch.setenv("PATH", os.pathsep.join([str(planted), "/usr/bin", "/bin"]))
    assert _read(tmp_path, [str(keys[0])]) == set()


# An agent's folder may link to files of the project: a test in one part of it reads those in another, and lists its top.
@jailed
@pytest.mark.parametrize("mark", [".git", "package.json"])
def test_the_whole_project_stays_as_it_is(home, tmp_path, mark):
    project = home / "work" / "project"
    (project / "part").mkdir(parents=True)
    (project / mark).touch()
    ours = _file(project / "agents" / "settings.json", "ours")
    other = _file(home / "work" / "other" / "settings.json")
    _link(home / ".claude" / "settings.json", ours)
    _link(home / ".claude" / "other.json", other)
    done = untrusted.run(["/bin/sh", "-c", f"cat ../agents/settings.json; echo; ls -A ..; cat {other}"], kind=untrusted.TESTS,
                         cwd=project / "part", timeout=60)
    assert sorted(done.stdout.split()) == sorted(["ours", mark, "agents", "part"]), done


# uv's --link-mode symlink: a tool's environment and the project's own share the files of uv's store.
@jailed
@pytest.mark.parametrize("at", [".hermes/agent/venv/lib/python3.12/site-packages/six.py", ".claude/local/node_modules/six/index.js",
                                ".codex/env/share/man/six.1"])
def test_a_store_of_packages_stays_open(home, tmp_path, at):
    stored = _file(home / ".cache" / "uv" / "archive-v0" / "x" / "six.py", "open")
    _link(home / at, stored)
    _file(home / ".codex" / "env" / "pyvenv.cfg", "")
    kept = _file(home / "dotfiles" / "auth.json")
    _link(home / ".codex" / "auth.json", kept)
    assert _read(tmp_path, [str(stored), str(kept)]) == {str(stored)}


# What shows a project (.git, an environment's pyvenv.cfg) is the agent's to take away: Haskap says where agents write.
@jailed
@pytest.mark.parametrize("cwd", ["copy", "project/part"])
def test_an_agent_that_takes_a_projects_marks_away_opens_nothing(home, tmp_path, monkeypatch, cwd):
    from harness.host import graph

    claude, codex = _tools(home)
    secrets = [_file(claude.parent / "auth.json"), _file(codex.parent.parent / "lib" / "auth.json")]
    project = tmp_path / "work" / "project"
    planted = [project / d for d in (".venv/bin", "tools", "part/bin")]
    for d in planted:
        _link(d / "a", claude)
        _link(d / "b", codex)
    _file(project / ".venv" / "pyvenv.cfg", "")
    (project / ".git").mkdir()
    (tmp_path / "copy").mkdir()
    # The run is in a part of the project.
    run = graph.HostRun(run_dir=tmp_path / "run", run_id="r", workflow=None, route="", model="", record=lambda e: None,
                        workspace=tmp_path / "copy", repo=project / "part")
    assert run.workspace == tmp_path / "copy"
    (project / ".git").rmdir()
    (project / ".venv" / "pyvenv.cfg").unlink()
    monkeypatch.setenv("PATH", os.pathsep.join([*map(str, planted), "/usr/bin", "/bin"]))
    tries = "; ".join(f"cat {p}" for p in secrets)
    at = tmp_path / "copy" if cwd == "copy" else project / "part"
    done = untrusted.run(["/bin/sh", "-c", f"{tries}; echo end"], kind=untrusted.TESTS, cwd=at, timeout=60)
    assert done.stdout.split() == ["end"], done


# (An agent's old conversations are thousands of files, and this is done before every start.)
@linux
@pytest.mark.parametrize("names,found", [(590, True), (600, False)])
def test_links_are_looked_for_at_so_many_names_and_no_more(home, tmp_path, names, found):
    kept, old = home / "kept", home / ".codex" / "sessions"
    kept.write_text("SECRET", encoding="utf-8")
    old.mkdir(parents=True)
    (old / "link").symlink_to(kept)
    for n in range(names - 1):
        (home / ".codex" / str(n)).touch()
    project = tmp_path / "project"
    project.mkdir()
    assert (str(kept) in person_places.scope(project, "")[0]) is found


# The project may be such a place itself: its own code reads it, where it may not write there too.
@jailed
@pytest.mark.parametrize("place", [".hermes", ".claude"])
def test_a_project_that_is_such_a_place_reads_its_own_files(home, tmp_path, place):
    project = home / place
    other = _secret(home / ".codex")
    project.mkdir()
    (project / "own.txt").write_text("own", encoding="utf-8")
    done = untrusted.run(["/bin/sh", "-c", f"cat own.txt; cat {other}"], kind=untrusted.PROBES, cwd=project,
                         cwd_writable=False, timeout=60)
    assert done.stdout == "own", done


# Nor does an agent get a place opened by what it writes in the project: a program folder there, or an environment.
@linux
def test_the_project_does_not_decide_what_is_open(home, tmp_path):
    project = tmp_path / "project"
    (project / ".venv" / "bin").mkdir(parents=True)
    auth = home / ".codex" / "sessions" / "bin" / "auth"
    auth.parent.mkdir(parents=True)
    auth.write_text("SECRET", encoding="utf-8")
    auth.chmod(0o755)
    for name in ("python", "tool"):
        (project / ".venv" / "bin" / name).symlink_to(auth)
    path = os.pathsep.join([str(project / ".venv/bin"), "/usr/bin"])
    assert _usable(path, project) == []
    # An installed Python there is one the environment may be of.
    real = home / ".codex" / "pythons" / "3.12"
    for d in ("bin", "lib/python3.12"):
        (real / d).mkdir(parents=True)
    (real / "bin/python3.12").write_text("", encoding="utf-8")
    (project / ".venv/bin/python").unlink()
    (project / ".venv/bin/python").symlink_to(real / "bin/python3.12")
    (real / "auth.json").write_text("SECRET", encoding="utf-8")
    assert _usable(path, project) == []     # (no program)
    (real / "bin/python3.12").write_bytes(b"\x7fELF")
    (real / "bin/python3.12").chmod(0o755)
    assert _usable(path, project) == [str(real / "bin"), str(real / "lib")]
    (real / "bin/other").write_bytes(b"\x7fELF")
    (real / "bin/other").chmod(0o755)
    (project / ".venv/bin/python").unlink()
    (project / ".venv/bin/python").symlink_to(real / "bin/other")
    assert _usable(path, project) == []


def test_a_variable_with_the_homes_sign_is_that_place(home):
    got = person_places.closed({"HOME": str(home), "CODEX_HOME": "~/my/codex", "KUBECONFIG": "~/k/a:~/k/b", "CARGO_HOME": "~/c",
                                "XDG_CONFIG_HOME": "~/conf", "XDG_RUNTIME_DIR": "/run/user/7"})
    assert {str(home / p) for p in ("my/codex", "k/a", "k/b", "c/credentials.toml", "conf/gh")} <= set(got)
    assert "/run/user/7/containers/auth.json" in got


# Of these the sign-in alone is closed: builds and tests need what is beside it.
def test_what_builds_need_beside_a_sign_in_stays_open(home):
    shut = person_places.closed({"HOME": str(home)})
    for need in (".nuget/packages", ".sbt/1.0/plugins", ".ivy2/cache", ".dbt/packages", ".minikube/bin/kubectl", ".foundry/bin",
                 ".local/share/JetBrains/Toolbox/scripts", ".vscode-server/bin", ".local/share/mkcert/rootCA.pem", ".cargo/registry",
                 ".local/share/uv/python", ".config/pnpm", ".m2/repository", ".gradle/caches", ".cache/ms-playwright", ".cache/pip"):
        assert not [p for p in shut if str(home / need) == p or str(home / need).startswith(p + "/")], need


def test_a_variable_that_names_the_home_or_a_device_closes_neither(home):
    env = {"HOME": str(home), "CODEX_HOME": str(home), "HISTFILE": "/dev/null", "KUBECONFIG": "kube", "AWS_CONFIG_FILE": "/"}
    got = person_places.closed(env)
    assert str(home / ".codex") in got and not {str(home), "/dev/null", "kube", "/"} & set(got)


# What an adapter names in the home that is no sign-in and no history of a person.
OPEN = {
    ".agents": "skills alone", ".local/bin": "programs", ".local/share/claude": "Claude Code's program", ".profile": "a shell's start",
    ".texlive2026": "TeX's settings", ".config": "the folder of them all", ".cache/babeldoc": "fonts",
    ".cache/haskap-remote": "Haskap's own, on a machine", ".bashrc": "a shell's start",
    ".cache/docling/models": "models", ".cache/nltk_data": "word lists", ".cargo/bin": "programs",
    ".cache/haskap-browser-signins": "in the jail's home, not the person's", ".gitconfig": "a name and how Git works",
    ".m2": "Java finds the real home by itself: a Maven build needs its settings and packages",
}


# (Every adapter with a home says where its tool keeps a person's things, and every place an adapter names is closed.)
def test_every_place_an_adapter_names_is_closed(home):
    from adapters._shared.person_places import KEPT

    folders = {p.name.removesuffix("_adapter"): p for p in (ROOT / "adapters").glob("*_adapter")}
    homes = {n for n, p in folders.items() if re.search(r"^  home: true$", (p / "manifest.yaml").read_text("utf-8"), re.MULTILINE)}
    assert not homes - set(KEPT), "say in adapters/_shared/person_places.py where it keeps a person's things"
    assert not set(KEPT) - set(folders), "no such adapter"
    shut = [os.path.relpath(p, home) for p in person_places.closed({"HOME": str(home)}) if p.startswith(f"{home}/")]
    # A place under the home as a comment, a text or a path says it, and as code puts it together.
    said = re.compile(r"~/(\.[A-Za-z0-9][\w.-]*(?:/[\w.-]+)*)")
    made = re.compile(r"(?:Path\.home\(\)|\bhome|\bperson)((?: / \"[\w./-]+\")+)")
    missing = {}
    for p in sorted((ROOT / "adapters").rglob("*")):
        if p.suffix not in (".py", ".yaml") or "node_modules" in p.parts or p.name == "person_places.py":
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        found = set(said.findall(text)) | {"/".join(re.findall(r'"([^"]+)"', m)) for m in made.findall(text)}
        for place in {f.rstrip(".") for f in found if f.startswith(".")}:
            if not any(place == s or place.startswith(s + "/") for s in (*shut, *OPEN)):
                missing.setdefault(place, p.relative_to(ROOT).as_posix())
    assert not missing, ("a place in a person's home that a project's code could read: name it in "
                         f"adapters/_shared/person_places.py, or here in OPEN with the reason: {missing}")
