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


# Nor does an agent get a place opened by what it writes in the project: a program folder there, or an environment.
def test_the_project_does_not_decide_what_is_open(home, tmp_path):
    project = tmp_path / "project"
    (project / ".venv" / "bin").mkdir(parents=True)
    auth = home / ".codex" / "sessions" / "bin" / "auth"
    auth.parent.mkdir(parents=True)
    auth.write_text("SECRET", encoding="utf-8")
    auth.chmod(0o755)
    for name in ("python", "tool"):
        (project / ".venv" / "bin" / name).symlink_to(auth)
    shut = person_places.closed()
    path = os.pathsep.join([str(project / ".venv/bin"), "/usr/bin"])
    assert person_places.programs(shut, path, project) == []
    # An installed Python there is one the environment may be of.
    real = home / ".codex" / "pythons" / "3.12"
    for d in ("bin", "lib/python3.12"):
        (real / d).mkdir(parents=True)
    (real / "bin/python3.12").write_text("", encoding="utf-8")
    (project / ".venv/bin/python").unlink()
    (project / ".venv/bin/python").symlink_to(real / "bin/python3.12")
    assert person_places.programs(shut, path, project) == [str(real)]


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
