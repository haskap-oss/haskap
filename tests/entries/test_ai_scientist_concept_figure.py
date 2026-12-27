# tests/entries/test_ai_scientist_concept_figure.py
# Purpose: AI-Scientist-v3's concept figure (Autoillustrate 0.4.8, in its agent image) runs on the
#   run's own agents and way out: the exact command its pinned script builds
#   (src/scripts/lib/concept_figure.sh), which clears its container's environment first, finds
#   Haskap's `autoillustrate`, which puts back where Haskap's helpers and the proxy are (never the
#   run's grant) and starts the image's own; and what it is asked for is what the person's
#   connections can make: audits and a picture, the picture alone, or the diagram's own export.
#   Here Autoillustrate is a stand-in that writes down what it was started with; the real one, with
#   draw.io and an image model, is not run by it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from adapters.ai_scientist_v3_adapter import runner
from harness.entries import registry

SHARED = Path(runner.__file__).resolve().parents[1] / "_shared" / "injail"
SCRIPT = "src/scripts/lib/concept_figure.sh"
# The image's Autoillustrate: its help names what its script probes for; else its arguments and
# environment are written down.
FAKE = """#!/usr/bin/python3 -I
import json, os, sys
if sys.argv[1:] == ["--help"]:
    print("--prompt-file <path>")
else:
    json.dump({"args": sys.argv[1:], "env": dict(os.environ)}, open("started.json", "w"))
"""


def test_what_it_draws_is_what_the_connections_can_make():
    assert runner.concept_options("openai", "api_key") == ()
    assert runner.concept_options("", "claude_sub")[0] == "--skip-enhance"
    for payer, connection in (("openrouter", "api_key"), ("openai", "chatgpt_sub")):
        got = runner.concept_options(payer, connection)
        assert "--skip-enhance" not in got and got[:2] == ("--panel-inspects", "0")


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("bash") is None,
                    reason="its agent image and /proc are Linux's")
@pytest.mark.parametrize("more", [(), ("--skip-enhance", "--panel-inspects", "0")])
def test_its_own_step_starts_the_images_autoillustrate_on_the_runs_way_out(tmp_path, more):
    source = registry.get("ai-scientist-v3").source_dir
    ours, image, work = tmp_path / "ours", tmp_path / "image", tmp_path / "work"
    for d in (ours, image, work):
        d.mkdir()
    (ours / "autoillustrate").write_text(runner.concept_stand_in(SHARED, more))
    (image / "autoillustrate").write_text(FAKE)
    for d in (ours, image):
        (d / "autoillustrate").chmod(0o755)
    # Its script's own two functions make the command, for Claude Code with an OpenAI key.
    made = subprocess.run(["bash", "-c", (
        f'source "{source / SCRIPT}"; AGENT=claude; PAPER_OPENAI_API_KEY_AVAILABLE=true; '
        "PAPER_CONCEPT_FIGURE_AGENT_PROVIDER=; CONCEPT_FIGURE_TIMEOUT_SECONDS=60; "
        "CONCEPT_FIGURE_KILL_GRACE_SECONDS=1; CONCEPT_FIGURE_MODE_FLAGS='--mode full'; "
        "select_concept_figure_backend >/dev/null; "
        "build_concept_figure_command figures/overview.png full-width note.txt one; "
        'printf "%s" "$CONCEPT_FIGURE_COMMAND"')], capture_output=True, text=True, check=True,
        cwd=work, env={"PATH": "/usr/bin:/bin"})
    assert "unset" in made.stdout and "autoillustrate" in made.stdout
    env = {"PATH": f"{ours}:{image}:/usr/bin:/bin", "HOME": str(tmp_path),
           "OPENAI_API_KEY": "hx-grant", "OPENAI_BASE_URL": "http://127.0.0.1:18080/v1",
           "HASKAP_INJAIL": str(SHARED), "HASKAP_RISK_SOCKET": "/run/haskap-risk.sock",
           "CLAUDE_CODE_BIN": "/run/bin/claude", "HASKAP_HOST_GRANT": "hx-run"}
    # As in its container: a first process holding the environment, the step's shell below it.
    done = subprocess.run(["/usr/bin/python3", "-I", "-c",
                           ("import subprocess, sys; sys.exit(subprocess.run(['bash', '-c', "
                           "sys.argv[1]]).returncode)"), made.stdout],
                          capture_output=True, text=True, cwd=work, env=env, check=False,
                          timeout=90)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"renderer executable={ours / 'autoillustrate'}" in done.stdout
    got = json.loads((work / "started.json").read_text())
    for name in ("OPENAI_BASE_URL", "HASKAP_INJAIL", "HASKAP_RISK_SOCKET", "CLAUDE_CODE_BIN",
                 "OPENAI_API_KEY"):
        assert got["env"].get(name) == env[name], name
    # The grant of its agents stays out of its environment, as its script meant.
    assert "HASKAP_HOST_GRANT" not in got["env"]
    assert got["args"][0] == "./paper.tex" and "gpt-image-2" in got["args"]
    assert "--prompt-file" in got["args"]
    if more:
        assert tuple(got["args"][-len(more):]) == more


def test_without_its_image_it_says_where_it_is(tmp_path):
    p = tmp_path / "autoillustrate"
    p.write_text(runner.concept_stand_in(SHARED, ()))
    p.chmod(0o755)
    if os.name != "posix":
        return
    got = subprocess.run([str(p), "--version"], capture_output=True, text=True, check=False,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert got.returncode == 127 and "agent image" in got.stderr


# The grant can make images, and the step is seen when its paper gate "figures" starts.
def test_its_manifest_pays_for_images_and_sees_the_step():
    m = registry.get("ai-scientist-v3").manifest
    assert m.network.images is True
    rules = m.signals.entry_points["study"]
    import re

    line = "[PAPER] ⠋ Figures · started (round=0)"
    assert [r.step for r in rules if r.log and re.search(r.log, line)] == ["concept"]
