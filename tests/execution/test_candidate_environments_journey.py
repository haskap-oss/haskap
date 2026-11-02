# tests/execution/test_candidate_environments_journey.py
# Purpose: Checks that two candidates pinning conflicting versions of one package, built at once
#   in a real sandboxed `harness run`, interrupted and resumed, each run on their own Python
#   environment throughout.
# Used by: pytest (scripts/run_tests.py collects it).
# The models are scripted (tests/support/standin.py's frame); everything else is real: the
# bubblewrap sandbox, the agents' confined terminals, uv installing from a package index
# stand-in serving vpkg 1.0 and 2.0 (tests/support/pypi_standin.py), the suite and efficacy
# checks, the browser broker starting each candidate's application (and Chrome for Browser
# acceptance), the witness re-runs and `harness resume`.
# Builder A1 pins vpkg==1.0 and A2 vpkg==2.0. Both install, wait for each other, then read what
# their terminal imports; A2 then reinstalls 2.0 repeatedly while A1's suite (which reads its
# version, sleeps and reads it again) runs. The security reviewer blocks each candidate with a
# witness whose failure prints the version it imported. The run is interrupted while the
# coordinator is asked; the resume asks it again (revise), and the second round's builders read
# their environment before installing anything.

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox, toolchains
from tests.support.pypi_standin import Index

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(toolchains.uv() is None, reason="no uv here")]

VENDORED = [f"vendor/openhands-sdk/openhands-{p}" for p in ("sdk", "tools", "workspace",
                                                             "agent-server")]

SCENARIO = r'''
# ---------------------------------------------------------------- candidate environments
import asyncio as _ca
import base64 as _cb
import json as _cj
import re as _cre
import time as _ct

_CENV_INTERRUPT = @INTERRUPT@
_CENV = {"installed": set(), "reinstall_started": False, "coordinator": 0, "security": set()}


def _cenv_log(kind, **fields):
    print("CENV " + _cj.dumps({"kind": kind, "t": _ct.time(), **fields}), file=sys.stderr,
          flush=True)


def _cenv_tool_texts(kw):
    out = []
    for m in kw.get("messages") or []:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        if role == "tool":
            c = m.get("content") if isinstance(m, dict) else getattr(m, "content", "")
            if isinstance(c, list):
                c = " ".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in c)
            out.append(str(c))
    return out


_CENV_SEEN = "python -c \"import vpkg, sys; print('SEEN', vpkg.__version__, sys.prefix)\""


def _cenv_seen(texts):
    for t in reversed(texts):
        i = t.rfind("SEEN ")
        if i >= 0:
            return t[i:].split()[1:3]
    return []


_CENV_APP = """import http.server, os, sys
from app_version import version

SAID = "vpkg " + version() + " " + sys.prefix
print(SAID, flush=True)


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = ("<html><body><p id=v>" + SAID + "</p></body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)


http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
"""

_CENV_TEST = """import importlib.metadata as md
import time

from app_version import version


def test_the_pinned_version_throughout():
    assert version() == "@V@"
    time.sleep(4)
    assert md.version("vpkg") == "@V@"
"""


def _cenv_files(version, revised):
    files = {"requirements.txt": f"vpkg=={version}\n",
             "app_version.py": ("# revised: the pin is kept\n" if revised else "")
             + "import vpkg\n\n\ndef version():\n    return vpkg.__version__\n",
             "server.py": _CENV_APP,
             "test_app_version.py": _CENV_TEST.replace("@V@", version)}
    blob = _cb.b64encode(_cj.dumps(files).encode()).decode()
    return ("python -c \"import base64, json, pathlib; [pathlib.Path(k).write_text(v) for k, v "
            "in json.loads(base64.b64decode('" + blob + "')).items()]\"")


_CENV_LAUNCH = {"services": [{"name": "web", "runtime": "python", "working_directory": ".",
                              "argv": ["python", "server.py"], "port_env": "PORT",
                              "readiness_path": "/"}],
                "open_path": "/"}


async def _cenv(**kw):
    props = finish_props(kw)
    text = text_of(kw)
    texts = _cenv_tool_texts(kw)
    n = len(texts)

    def fin(**fields):
        return scripted_model.tool_call("finish", {"message": "done", **fields})

    def run(cmd):
        return scripted_model.tool_call("terminal", {"command": cmd})

    def browse(**action):
        return scripted_model.tool_call("haskap_browser", action)

    if "approaches" in props:
        return fin(approaches=[{"id": "A1", "overview": "pin vpkg 1.0", "tradeoffs": "older"},
                               {"id": "A2", "overview": "pin vpkg 2.0", "tradeoffs": "newer"}])
    if "implemented" in props:
        m = _cre.search(r"ASSIGNED APPROACH \((A[12])\)", text)
        approach = m.group(1) if m else "?"
        version = "1.0" if approach == "A1" else "2.0"
        done = dict(implemented=True, what_changed=f"serves the vpkg version, pinned at {version}",
                    test_added="test_the_pinned_version_throughout", launch=_CENV_LAUNCH)
        if "REVISION INSTRUCTIONS FROM ROUND" in text:
            # Round 2: what its environment holds before it installs anything.
            if n == 0:
                return run(_CENV_SEEN)
            if n == 1:
                _cenv_log("seen", who="builder", approach=approach, round=2,
                          seen=_cenv_seen(texts))
                return run(_cenv_files(version, True))
            return fin(**done)
        if n == 0:
            return run(f"pip install vpkg=={version} 2>&1 | tail -2")
        if n == 1:
            _CENV["installed"].add(approach)
            while len(_CENV["installed"]) < 2:
                await _ca.sleep(0.1)
            return run(_CENV_SEEN)
        if n == 2:
            _cenv_log("seen", who="builder", approach=approach, round=1, seen=_cenv_seen(texts))
            return run(_cenv_files(version, False))
        if approach == "A2" and n == 3:
            _CENV["reinstall_started"] = True
            _cenv_log("reinstall_started")
            return run("for i in 1 2 3 4 5 6 7 8 9 10 11 12; do sleep 1; "
                       "pip install -q --reinstall vpkg==2.0 2>&1 | tail -1; done; echo reinstalled")
        if approach == "A2" and n == 4:
            _cenv_log("reinstall_ended", said=texts[-1][-300:])
        if approach == "A1" and n == 3:
            # Its checks start while A2 is reinstalling 2.0.
            while not _CENV["reinstall_started"]:
                await _ca.sleep(0.1)
            await _ca.sleep(1.5)
        return fin(**done)
    if "verdict" in props:
        version = "1.0" if "vpkg==1.0" in text else "2.0" if "vpkg==2.0" in text else "?"
        security = "You are a security reviewer" in text
        if n == 0:
            return run(_CENV_SEEN)
        if n == 1:
            _cenv_log("seen", who="security" if security else "architecture", version=version,
                      revised="revised: the pin is kept" in text, seen=_cenv_seen(texts))
        if security and "revised: the pin is kept" not in text:
            return fin(verdict="block", reasoning="the page must not depend on an unchecked pin",
                       findings=["the pinned version is asserted only by its own test"],
                       checked=["app_version.py", "test_app_version.py"],
                       evidence_claim="the version the application imports is not 'none'",
                       evidence_test_path="test_witness_version.py",
                       evidence_test_source=("import vpkg\n\n\ndef test_witness():\n"
                                             "    assert vpkg.__version__ == 'none'\n"),
                       evidence_command="python -m pytest -q test_witness_version.py",
                       evidence_observed="1 failed")
        return fin(verdict="pass", reasoning="the version is read from the installed package",
                   checked=["app_version.py", "server.py", "test_app_version.py"])
    if "checks" in props and "observations" in props:
        plan = [dict(op="goto", path="/"), dict(op="read", selector="body"),
                dict(op="assert_text", selector="body", text="vpkg"),
                dict(op="screenshot", name="version-page")]
        if n < len(plan):
            return browse(**plan[n])
        said = next((t for t in texts if "vpkg " in t), "")
        _cenv_log("seen", who="browser_acceptance", said=said[-300:])
        return fin(checks=[{"criterion": "The page shows the vpkg version the application runs "
                                         "with", "assertions": ["A1"], "outcome": "checked",
                            "note": said[-200:]}], observations=[])
    if "risk" in props and "unverified" in props:
        return fin(risk="low", findings=["vpkg is the pinned package"], unverified=[])
    if "action" in props:
        _CENV["coordinator"] += 1
        _cenv_log("coordinator", n=_CENV["coordinator"], interrupt=_CENV_INTERRUPT)
        if _CENV_INTERRUPT:
            await _ca.sleep(600)      # interrupted here by the test
        branches = _cre.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)
        if "revised: the pin is kept" not in text:
            return fin(action="revise", rationale="the witness reproduced",
                       revision_instructions="Keep your pin; mark the module as revised.")
        return fin(action="select", selected_branches=[branches[0]], rationale="both pass")
    if "narrative" in props:
        return fin(narrative="n", blocking_issue="b", decision_needed="d")
    if "statements" in props and "unchanged_because" in props:     # Documentation
        return fin(files=[], statements=[], checks=[], uncertainties=[], outside_docs=[],
                   unchanged_because="no Markdown file describes what this change touches")
    raise AssertionError("candidate environments journey: an unscripted role: "
                         + str(sorted(props)))


llm_mod.litellm_acompletion = _cenv
'''


# Writes `where`/scripted_harness.py: the CLI with SCENARIO's scripted models inside the SCRIPTED
# and PROXIED frame read from tests/support/standin.py, so requests go through the egress proxy.
# Inputs: interrupt makes the coordinator call wait 600 s so the test can interrupt the run.
# Returns: the script path.
def script(where: Path, *, interrupt: bool) -> Path:
    import ast
    import textwrap

    found = {}
    for node in ast.parse((ROOT / "tests" / "support" / "standin.py").read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", None) in ("SCRIPTED", "PROXIED"):
            found[node.targets[0].id] = eval(  # the tree's own constant
                compile(ast.Expression(node.value), "standin", "eval"), {"textwrap": textwrap})
    head, tail = found["SCRIPTED"].format(root=str(ROOT)).split("from harness import cli\n")
    where.mkdir(parents=True, exist_ok=True)
    path = where / "scripted_harness.py"
    preamble = "import sys\nsys.path[0:0] = " + repr([str(ROOT / p) for p in VENDORED]) + "\n"
    path.write_text(preamble + head + SCENARIO.replace("@INTERRUPT@", str(interrupt))
                    + found["PROXIED"] + "from harness import cli\n" + tail)
    return path


DEFINE = '''
import json, sys
from harness.config import load_config
from harness.workflow import definition as wf
from harness.workflow import v4
cfg = load_config({cfg!r}, repo_path={repo!r})
d = wf.default_definition(cfg, {cfg!r}, ["prepare", "implement", "browser-validation", "independent-review"])
p = {{**d["parameters"], "builders": 2, "max_rounds": 2, "run_usd": 40, "allowance_approved": True}}

p["agents"] = {{**p["agents"], "builder-b": dict(p["agents"]["builder-a"])}}
print(json.dumps(wf.validate(v4.resolve_parameters(p, cfg, {cfg!r}), cfg, {cfg!r})))
'''


# Returns: the run's non-blank audit.jsonl records, parsed.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()
            if x.strip()]


# Returns: the scenario's CENV log records parsed from a run's output.
def _said(text: str) -> list[dict]:
    return [json.loads(line.split(" ", 1)[1]) for line in text.splitlines()
            if line.startswith("CENV ")]


# Returns: an audit event's ISO `ts` as a POSIX timestamp.
def _ts(e: dict) -> float:
    return datetime.fromisoformat(e["ts"]).timestamp()


# When HASKAP_ENVS_EVIDENCE names a folder, copies the run's records (without bundles and zips)
# and the stand-in log to <folder>/<name> for reading outside the test; otherwise does nothing.
def _keep(run_dir: Path, name: str, log: str) -> None:
    import shutil

    dest = os.environ.get("HASKAP_ENVS_EVIDENCE", "")
    if not dest:
        return
    out = Path(dest) / name
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(run_dir, out, ignore=shutil.ignore_patterns("*.bundle", "*.zip"))
    (out / "standin.log").write_text(log)


# Across the interrupted run and its resume, each candidate's terminal, suite, launch, Browser
# acceptance, reviewer terminal and witness re-run saw its own vpkg version; every check names its
# candidate's environment; the resume continued both environments with the same packages, kept the
# taken-up checks' environments, restarted the applications on them and built the next round there.
def test_conflicting_pins_built_at_once_each_run_on_their_own_environment_across_a_resume(
        tmp_path):
    from harness.decide import ticket_doc
    from harness.github.clones import ensure_clone
    from harness.models import Ticket
    from tests.planning.test_specialists import _need_browser
    from tests.support.github_world import FULL
    from tests.support.standin import seed_github, write_config

    _need_browser()
    home = tmp_path / "home"
    xdg = {"XDG_CONFIG_HOME": home / ".config", "XDG_STATE_HOME": home / ".local/state",
           "XDG_DATA_HOME": home / ".local/share", "XDG_CACHE_HOME": home / ".cache"}
    for d in xdg.values():
        d.mkdir(parents=True)
    _bare, git_base = seed_github(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    cfg = write_config(work)
    # The gate's suite as shipped: `pytest`, which PATH resolves to the
    # candidate's environment (the stand-in config names Haskap's own python).
    cfg.write_text("\n".join('test_command: "pytest -q"' if line.startswith("test_command:")
                             else line for line in cfg.read_text().splitlines()) + "\n")
    tickets = work / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text(ticket_doc.render(Ticket(
        id="T-1", problem="Serve a page that shows the version of the vpkg package the "
                          "application runs with. Pin vpkg in requirements.txt and test the pin.",
        new_files=("requirements.txt", "app_version.py", "server.py", "test_app_version.py"),
        definition_of_done="1. The page shows the vpkg version. 2. The suite passes.",
        acceptance_criteria=("The page shows the vpkg version the application runs with",
                             "The suite passes.")),
        source="the test; no model call"))
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("HASKAP_", "XDG_"))}
    keep = {k: v for k, v in os.environ.items() if k.startswith("HASKAP_")
            and k not in ("HASKAP_ROOTS_HOME", "HASKAP_ARCHIVE_ROOT", "HASKAP_SCRIPTED_TOKENS",
                          "HASKAP_PYTHON_INDEX")}
    (tmp_path / "rt").mkdir(mode=0o700)
    with Index(tmp_path / "index", ["vpkg==1.0", "vpkg==2.0"]) as idx:
        env = {**base_env, **keep, **{k: str(v) for k, v in xdg.items()},
               "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
               "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
               "XDG_RUNTIME_DIR": str(tmp_path / "rt"), "HASKAP_SCRIPTED_TOKENS": "1000",
               "HASKAP_ARCHIVE_ROOT": str(tmp_path / "archive"), "HASKAP_ROOTS_HOME": str(home),
               "HASKAP_PYTHON_INDEX": idx.url}
        # Open downloads for the Builder, as the person chooses in Agent profiles:
        # a registry-only terminal never reaches an index on loopback by address
        # (tests/security/test_terminal_net.py), an open one does.
        turn_on = ("from harness.runtime import search_settings as s;"
                   " assert s.save_profile_settings('builder', {'downloads': 'open'})['ok']")
        on = subprocess.run([sys.executable, "-c", turn_on],
                            cwd=work, env=env, capture_output=True, text=True, timeout=60, check=False)
        assert on.returncode == 0, on.stderr[-2000:]
        clone = ensure_clone(FULL, "main", token=None,
                             root=xdg["XDG_DATA_HOME"] / "haskap" / "clones", git_base=git_base)
        made = subprocess.run(
            [sys.executable, "-c", DEFINE.format(cfg=str(cfg), repo=str(clone))],
            cwd=work, env=env, capture_output=True, text=True, timeout=300, check=False)
        assert made.returncode == 0, made.stderr[-3000:]
        definition = json.loads(made.stdout.strip().splitlines()[-1])
        base = ["--config", str(cfg), "--tickets-root", str(tickets), "--repo", str(clone)]

        # ---- 1. built at once, interrupted while the coordinator is asked
        log1 = work / "run1.log"
        with log1.open("w") as out:
            proc = subprocess.Popen(
                [sys.executable, str(script(work / "s1", interrupt=True)), *base, "run",
                 "--ticket", str(ticket), "--workflow-json", json.dumps(definition)],
                cwd=work, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 900
            while '"kind": "coordinator"' not in log1.read_text(errors="replace"):
                assert proc.poll() is None, log1.read_text(errors="replace")[-4000:]
                assert time.monotonic() < deadline, log1.read_text(errors="replace")[-4000:]
                time.sleep(0.2)
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
        text1 = log1.read_text(errors="replace")
        origin_id = next(line.split()[2] for line in text1.splitlines()
                         if line.startswith("run id:"))
        origin = work / "runs" / origin_id
        a1 = _audit(origin)
        _keep(origin, "run1-interrupted", text1)
        said1 = _said(text1)

        # ---- 2. resumed: the coordinator asked again, then the second round
        new_id = "run-cenv-resumed"
        second = subprocess.run(
            [sys.executable, str(script(work / "s2", interrupt=False)), *base, "resume",
             "--new-run-id", new_id, origin_id],
            cwd=work, env=env, capture_output=True, text=True, timeout=1500, check=False)
        text2 = second.stdout + second.stderr
        resumed = work / "runs" / new_id
        assert (resumed / "audit.jsonl").exists(), text2[-4000:]
        a2 = _audit(resumed)
        _keep(resumed, "run2-resumed", text2)
        said2 = _said(text2)
        place = xdg["XDG_DATA_HOME"] / "haskap" / "run-envs" / origin_id

    # Returns: the audit events named `name` whose fields equal every `match` value.
    def of(audit, name, **match):
        return [e for e in audit if e["event"] == name
                and all(e.get(k) == v for k, v in match.items())]

    # Which candidate pinned which version: A1's builder 1.0, A2's 2.0.
    cid = {{"A1": "1.0", "A2": "2.0"}[b["approach"]]: b["candidate_id"]
           for b in of(a1, "build", round=1)}
    assert sorted(cid.values()) == ["candidate-a", "candidate-b"], cid
    venv = {v: str(place / "candidates" / c / "venv") for v, c in cid.items()}
    for b in of(a1, "build", round=1):
        assert b["environment"]["env"] == f"{origin_id}/{b['candidate_id']}", b["environment"]
    assert {e["candidate_id"] for e in of(a1, "run_python", outcome="created") if
            e["candidate_id"]} == {"candidate-a", "candidate-b"}

    # Run 1. Each builder's terminal imported its own version after both installed.
    seen1 = {(s["approach"], s["round"]): s["seen"] for s in said1
             if s["kind"] == "seen" and s["who"] == "builder"}
    assert seen1[("A1", 1)] == ["1.0", venv["1.0"]], said1
    assert seen1[("A2", 1)] == ["2.0", venv["2.0"]], said1
    # A2 reinstalled 2.0 while A1's suite ran; A1's suite still read 1.0 throughout.
    [rs] = [s["t"] for s in said1 if s["kind"] == "reinstall_started"]
    [re_] = [s["t"] for s in said1 if s["kind"] == "reinstall_ended"]
    started = {(e["candidate_id"], e["check"]): e for e in of(a1, "check_started", round=1)}
    ended = {(e["candidate_id"], e["check"]): e for e in of(a1, "check_ended", round=1)
             if not e.get("reviewer_role")}
    a_suite = (_ts(started[(cid["1.0"], "tests")]), _ts(ended[(cid["1.0"], "tests")]))
    assert rs < a_suite[1] and re_ > a_suite[0], ("no overlap", rs, re_, a_suite)
    for v in ("1.0", "2.0"):
        e = ended[(cid[v], "tests")]
        assert e["outcome"] == "passed", e["detail"]
        assert e["environment"]["env"] == f"{origin_id}/{cid[v]}"
        assert e["environment"]["path"] == venv[v] and e["environment_after"] == {}
    assert ended[(cid["1.0"], "tests")]["environment"]["packages"] != \
        ended[(cid["2.0"], "tests")]["environment"]["packages"]
    # The launch and Browser acceptance started each application on its own.
    for v in ("1.0", "2.0"):
        [launch] = of(a1, "app_launch", round=1, candidate_id=cid[v])
        assert launch["environment"]["python"]["scope"] == cid[v]
        [ready] = of(a1, "app_readiness", round=1, candidate_id=cid[v])
        assert ready["ready"], ready
        logged = (origin / "specialists" / "launch" / f"{cid[v]}-r1" / "app-web.log").read_text()
        assert logged.split()[:3] == ["vpkg", v, venv[v]], logged
        [checked] = of(a1, "specialist_checked", round=1, candidate_id=cid[v])
        assert checked["outcome"] == "passed", checked
        accepted = (origin / checked["artifacts"] / "app-web.log").read_text()
        assert accepted.split()[:3] == ["vpkg", v, venv[v]], accepted
    browsed = [s["said"] for s in said1 if s["kind"] == "seen" and s["who"] == "browser_acceptance"]
    assert sorted(x for b in browsed for x in ("1.0", "2.0") if f"vpkg {x} " in b) == ["1.0", "2.0"]
    # The reviewers' terminals read the candidate they reviewed.
    for s in (s for s in said1 if s["kind"] == "seen" and s["who"] in ("security", "architecture")):
        assert s["seen"] == [s["version"], venv[s["version"]]], s
    # The witness re-runs ran on the reviewed candidate's environment.
    for v in ("1.0", "2.0"):
        [rerun] = of(a1, "evidence_rerun", round=1, candidate_id=cid[v])
        assert rerun["outcome"] == "reproduced", rerun
        assert rerun["environment"]["env"] == f"{origin_id}/{cid[v]}"
        assert f"'{v}'" in rerun["output"] and f"'{'2.0' if v == '1.0' else '1.0'}'" \
            not in rerun["output"], rerun["output"][-800:]
    assert of(a1, "run_interrupted"), text1[-3000:]
    assert not of(a1, "run_python_superseded")
    then = {e["candidate_id"]: e["environment"] for e in of(a1, "check_ended", round=1,
                                                            check="tests")}

    # Run 2 (the resume). Both environments found as they were.
    found = {e["candidate_id"]: e for e in of(a2, "run_python") if e["candidate_id"]}
    assert {c: (e["outcome"], e["environment"]["packages"]) for c, e in found.items()} == {
        c: ("continued", then[c]["packages"]) for c in then}, found
    # Taken-up checks keep the environment they ran on.
    for e in of(a2, "check_ended", round=1, check="tests"):
        assert e["taken_up_from"] == origin_id and e["environment"] == then[e["candidate_id"]]
    # The applications started again, on the same environments.
    for v in ("1.0", "2.0"):
        logged = (resumed / "specialists" / "launch" / f"{cid[v]}-r1" / "app-web.log").read_text()
        assert logged.split()[:3] == ["vpkg", v, venv[v]], logged
    # Round 2's builders found their own version installed before installing anything.
    seen2 = {s["approach"]: s["seen"] for s in said2 if s["kind"] == "seen"
             and s["who"] == "builder" and s["round"] == 2}
    assert seen2 == {"A1": ["1.0", venv["1.0"]], "A2": ["2.0", venv["2.0"]]}, said2
    ended2 = {e["candidate_id"]: e for e in of(a2, "check_ended", round=2, check="tests")}
    for v in ("1.0", "2.0"):
        assert ended2[cid[v]]["outcome"] == "passed", ended2[cid[v]]["detail"]
        assert ended2[cid[v]]["environment"]["packages"] == then[cid[v]]["packages"]
        logged = (resumed / "specialists" / "launch" / f"{cid[v]}-r2" / "app-web.log").read_text()
        assert logged.split()[:3] == ["vpkg", v, venv[v]], logged
    for s in (s for s in said2 if s["kind"] == "seen" and s["who"] in ("security", "architecture")):
        assert s["seen"] == [s["version"], venv[s["version"]]], s
    assert not of(a2, "run_python_superseded"), of(a2, "run_python_superseded")
    [outcome] = of(a2, "ticket_outcome")
    assert outcome["status"] == "awaiting_approval", (outcome, text2[-3000:])
