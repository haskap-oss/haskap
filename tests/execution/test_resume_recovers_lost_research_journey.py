# tests/execution/test_resume_recovers_lost_research_journey.py
# Purpose: Checks end to end, on stand-in providers and the pinned Kimi Code CLI, that a run whose
#   Research answer was lost fails in its first stage, and that its resume takes up the answer
#   from the CLI's own journal and continues to a candidate awaiting approval.
# Used by: pytest (scripts/run_tests.py collects it).
# `harness run`: Research on Kimi Code answers completely, but the test's wrapper cuts the
# last 85 characters of each Research answer (the CLI and its journal are untouched), so
# the request for the answer only is cut too and the run fails with "R&D compare returned
# no structured result".
#
# `harness resume`: the supervisor reads the CLI's journal of that session and takes up the
# first complete answer that passes Research's validation, without asking Kimi again, and
# records it (`resume_take_up` `recovered_from_runtime_record` with the journal, the line,
# the turn and the answer's digest). The run then goes on through the builder, reviewers
# and coordinator. The failed run's records are unchanged.

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.subscriptions.test_kimi_signin_run import (  # noqa: F401
    _audit,
    kimi_run,
    pytestmark,
)
from tests.support.kimi_fixture import needs_real_cli
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
LOST = 85
WRAPPER = '''\
"""`harness` with the model provider replaced by a local recorder, and (when
HASKAP_TEST_LOSE_TAIL is set) Research's answers on Kimi Code cut short as
Haskap's collector cut them in run-c9d918493600 (tests only)."""
import os, sys
sys.path.insert(0, {root!r})
from harness.runtime import proxy as proxy_mod
from tests.support import speedups
speedups.install()
url = os.environ["HASKAP_TEST_PROVIDER"]
proxy_mod.UPSTREAM.update({{"anthropic": url, "openai": url + "/v1"}})
lose = int(os.environ.get("HASKAP_TEST_LOSE_TAIL") or 0)
if lose:
    from harness.subscription import kimi_runtime
    real = kimi_runtime.AcpRuntime.run_turn

    def run_turn(self, *a, **k):
        out = real(self, *a, **k)
        if (out.text or "").lstrip().startswith('{{"approaches"'):
            out.text = out.text[:-lose]
        return out

    kimi_runtime.AcpRuntime.run_turn = run_turn
from harness import cli
raise SystemExit(cli.main(sys.argv[1:]))
'''


# Stand-in model answer: tests/subscriptions/test_kimi_signin_run.py's, with the answer
# schema read from the task message alone, since a conversation that already holds a cut
# answer would otherwise be read as part of the schema.
def _answer(body: dict, n: int) -> dict:
    from tests.subscriptions import test_kimi_signin_run as base

    msgs = body.get("messages") or []
    told = [m for m in msgs if m.get("role") == "user" and "matches this JSON schema" in json.dumps(m)]
    kept = told[-1:] + [m for m in msgs if m.get("role") == "tool"]
    return base._answer({**body, "messages": kept}, n)


# Runs `argv` in the run's work folder with its environment plus `env` (15 minute timeout).
# Returns: the CompletedProcess and its stdout followed by stderr.
def _run(kimi_run, argv, **env):  # noqa: F811
    done = subprocess.run(argv, cwd=kimi_run["work"], env={**kimi_run["env"], **env},
                          capture_output=True, text=True, timeout=900, check=False,
                          stdin=subprocess.DEVNULL)
    return done, done.stdout + done.stderr


# With HASKAP_TEST_SHOTS set and Chrome available, saves each run's Troubleshooting view
# as the served page shows it (stand-in evidence: the providers here are stand-ins).
# Side effects: starts and stops a UI server; writes PNGs into the shots folder.
def _shots(kimi_run, runs: list[str]) -> None:  # noqa: F811
    shots = shots_folder("resume-recovers-lost-research-journey")
    from tests.support.browser import CHROME

    if not shots.name or CHROME is None:
        return
    import threading

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.browser import Page

    work = kimi_run["work"]
    argv = kimi_run["argv"]
    config = load_config(Path(argv[3]), mode="trial", repo_path=argv[argv.index("--repo") + 1]
                         ).model_copy(update={"runs_root": work / "runs"})
    srv = server.serve(config=config, config_path=Path(kimi_run["argv"][3]),
                       tickets_root=work / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    shots.mkdir(parents=True, exist_ok=True)
    try:
        for run_id in runs:
            page = Page(kimi_run["tmp"] / f"chrome-{run_id}", width=1280, height=1600)
            try:
                signin.open_signed_in(page, ui, f"/#run/{run_id}")
                page.js(f"await until(() => typeof troubleshooting === 'function', 30000); "
                        f"troubleshooting('run', {json.dumps(run_id)}); "
                        "await until(() => document.querySelector('[data-part=validation-state]'), 60000); "
                        "for (const s of document.querySelectorAll('.dx-sec h4')) "
                        "  if (/Saved work/.test(s.textContent)) s.scrollIntoView(); return 1")
                page.shot(shots / f"standin-{run_id}-troubleshooting.png")
                assert page.errors == [], page.errors
            finally:
                page.close()
    finally:
        srv.shutdown()
        srv.server_close()


# Returns: how many chat requests the stand-in provider received that mention `approaches`
# (Research's requests).
def _research_requests(world) -> int:
    return sum(1 for r in world.chat_requests() if "approaches" in json.dumps(r["body"]["messages"]))


# A run that lost its Research answer fails soundly; resume-preview starts and writes
# nothing; the resume recovers the answer from the CLI's journal without a new request,
# runs to awaiting_approval and leaves the failed run's records unchanged.
# On the pinned Kimi Code CLI only: the journal the resume reads is the real
# CLI's own (the stand-in CLI's journal is its imitation of it).
@pytest.mark.toolchain
@needs_real_cli()
@pytest.mark.parametrize("kimi_run", ["pinned"], indirect=True)
def test_a_run_that_lost_its_research_answer_resumes_from_the_cli_s_journal(kimi_run):  # noqa: F811
    script = kimi_run["work"] / "losing_harness.py"
    script.write_text(WRAPPER.format(root=str(ROOT)))
    argv = [kimi_run["argv"][0], str(script), *kimi_run["argv"][2:]]
    world = kimi_run["world"]
    world.script = _answer

    # ---- 1. the run that lost its research answer
    _done, out = _run(kimi_run, argv, HASKAP_TEST_LOSE_TAIL=str(LOST))
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    first = kimi_run["work"] / "runs" / ids[0]
    a1 = _audit(first)
    [failed] = [e for e in a1 if e["event"] == "run_failed"]
    assert failed["detail"] == "R&D compare returned no structured result", failed
    [call] = [e for e in a1 if e["event"] == "plan_call"]
    assert call["role"] == "rnd_compare" and call["outcome"] == "error" and call["requests"] == 2
    asked_before = _research_requests(world)
    assert asked_before == 2, "the task, then the request for the answer only"
    record = first / "conversations" / call["conversation_id"] / "plan.json"
    kept = record.read_bytes()
    assert json.loads(kept)["status"] == "no_answer"
    # Its record is sound (the stages after research were unreached, and said
    # so), and that is never shown as the task passing.
    assert [e["state"] for e in a1 if e["event"] == "postrun_result"] == ["passed"], \
        [e for e in a1 if e["event"].startswith("postrun")]
    from harness.ui import run_troubleshooting as troubleshooting

    summary = troubleshooting.build_run(first)["summary"]
    assert summary["state"] == "failed", summary["state"]
    assert summary["integrity"]["validation"]["state"] == "sound"
    assert summary["integrity"]["validation"]["label"] != "Passed"

    # ---- 2. the dry run: what a resume would do, with nothing started or written
    base = [x for x in argv[:argv.index("run")]]
    runs_before = sorted(p.name for p in (kimi_run["work"] / "runs").iterdir())
    dry, dry_out = _run(kimi_run, [*base, "resume-preview", ids[0]])
    assert dry.returncode == 0, dry_out[-3000:]
    assert "RECOVER" in dry_out and "research call identity: same call" in dry_out, dry_out[-3000:]
    assert "would start" in dry_out
    assert sorted(p.name for p in (kimi_run["work"] / "runs").iterdir()) == runs_before
    assert _research_requests(world) == asked_before

    # ---- 3. its resume
    new_id = "run-resumed-c9d"
    done2, out2 = _run(kimi_run, [*base, "resume", "--new-run-id", new_id, ids[0]])
    resumed = kimi_run["work"] / "runs" / new_id
    assert (resumed / "audit.jsonl").exists(), out2[-3000:]
    a2 = _audit(resumed)
    assert _research_requests(world) == asked_before, "Research was not asked again"
    [taken] = [e for e in a2 if e["event"] == "resume_take_up"
               and e["kind"] == "recovered_from_runtime_record"]
    assert (taken["stage"], taken["agent_role"]) == ("compare", "rnd_compare")
    assert taken["origin_run_id"] == ids[0] and taken["turn_id"] == "0"
    journal = Path(taken["record_file"])
    assert journal.name == "wire.jsonl" and call["thread_id"] in str(journal)
    line = json.loads(journal.read_text().splitlines()[taken["record_index"]])
    text = "".join(c.get("text", "") for c in line["message"]["message"]["content"]
                   if c.get("type") == "text")
    assert hashlib.sha256(text.encode()).hexdigest() == taken["text_sha256"]
    assert not [e for e in a2 if e["event"] == "resume_take_up" and e["kind"] == "asked_again"]
    [replay] = [e for e in a2 if e["event"] == "plan_call" and e["role"] == "rnd_compare"]
    assert replay["outcome"] == "replayed" and replay["requests"] == 0
    # From the failed operation on: the builder ran (on Kimi), then the rest.
    builders = [e for e in a2 if e["event"] == "plan_call" and e["role"] == "builder"]
    assert builders and builders[0]["outcome"] == "ok", out2[-3000:]
    [outcome] = [e for e in a2 if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval", out2[-3000:]
    assert [e["state"] for e in a2 if e["event"] == "postrun_result"][-1:] == ["passed"], out2[-3000:]
    assert done2.returncode == 0, out2[-3000:]
    # Said where a person looks: the run's diagnostics name the recovered answer.
    resumed_view = troubleshooting.build_run(resumed)["summary"]["resumed"]
    assert resumed_view["from"] == ids[0]
    [shown] = resumed_view["taken_up"]
    assert shown["kind"] == "recovered_from_runtime_record"
    assert shown["text_sha256"] == taken["text_sha256"] and shown["stage"] == "compare"
    # The run resumed is only read.
    assert record.read_bytes() == kept
    _shots(kimi_run, [ids[0], new_id])
    assert json.loads((resumed / "runtime_records.json").read_text())["origin_run_id"] == ids[0]
    assert os.stat(resumed / "runtime_records.json").st_mode & 0o077 == 0
