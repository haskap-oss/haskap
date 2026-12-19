# tests/machines/test_machine_fit.py
# Purpose: A step on a machine, offline with stand-in machines: a machine's resources and
#   Haskap's share of it are read through Haskap's own Incus client (the stand-in client,
#   tests/machines/incus_standin.py) when it joins and on Check now, and shown on its card; a
#   step's needs are its manifest's and what the plan inferred, said in the plan; the fit check
#   gives each reason a step does not fit (no GPU, too little GPU memory, the project's memory
#   limit, the machine's memory, the free share now, the architecture, the instance limit, disk,
#   the entry's own compute exception, a machine not ready); Haskap proposes the machine for a GPU
#   step (as the plan's machine modifier on that step) and explains a no-fit with what would
#   work; and at run time a step whose machine is gone or no longer fits stops before starting,
#   with why and where else it could run, and resuming elsewhere moves it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import registry as entries
from harness.entries import remote
from harness.machines import fit, incus, inventory, join, placement, registry

STANDIN = Path(__file__).resolve().parent / "incus_standin.py"
GIB = 1024 ** 3
LINUX_CLIENT = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Haskap's Incus client is pinned for Linux alone (config/toolchains.yaml): Windows runs none, "
           "and the stand-in for it here is a script run by its #! line")


@pytest.fixture(autouse=True)
def _own_settings(tmp_path, monkeypatch):
    import harness.paths

    conf = tmp_path / "settings"
    conf.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    # This PC, as the fit check reads it: no GPU, 16 GB, x86-64.
    monkeypatch.setattr(fit, "this_pc", lambda: {
        "id": registry.LOCAL_ID, "label": "This PC", "kind": "local", "state": "ready",
        "facts": {"cpus": 8, "memory_mb": 16384, "gpu": {"present": False},
                  "platform": "linux-x64", "arch": "x64"}})
    return conf


def _facts(**kw) -> dict:
    base = {"cpus": 16, "memory_mb": 65536, "platform": "linux-x64", "arch": "x64",
            "gpu": {"present": True, "name": "NVIDIA GeForce RTX 4090", "memory_mb": 24576},
            "share": {"memory_mb": 32768, "cpus": 8, "disk_mb": 102400, "instances": 4},
            "used": {"memory_mb": 0, "cpus": 0, "disk_mb": 0, "instances": 0},
            "disk_free_mb": 400000}
    base.update(kw)
    return base


def _add(mid: str, label: str, **facts) -> dict:
    return registry.add({"id": mid, "remote": mid, "label": label, "project": "haskap",
                         "port": 40111, "tunnels": "/var/lib/haskap/tunnels", "state": "ready",
                         "ssh": {"user": "ray", "host": f"{mid}.example.org", "port": 22},
                         "facts": _facts(**facts)})


def _needs(**kw) -> dict:
    return {"entry": "Evaluator", "memory_mb": 4096, "gpu": "none", "gpu_memory_mb": None,
            "disk_mb": None, "platforms": (), "exception": "", "inferred": {}, **kw}


# ---------------------------------------------------------------- resources, read by Incus


def _standin(tmp_path, monkeypatch, answers: dict) -> Path:
    state = tmp_path / "standin"
    state.mkdir()
    (state / "query.json").write_text(json.dumps(answers), encoding="utf-8")
    monkeypatch.setenv("HX_INCUS_STANDIN", str(state))
    monkeypatch.setattr(incus, "client", lambda: STANDIN)
    monkeypatch.setattr(incus, "conf_dir", lambda: tmp_path / "incus-conf")
    return state


ANSWERS = {
    "/1.0": {"environment": {"kernel_architecture": "aarch64", "architectures": ["aarch64"]}},
    "/1.0/resources": {
        "cpu": {"architecture": "aarch64", "total": 12},
        "memory": {"total": 32 * GIB, "used": 3 * GIB},
        "gpu": {"cards": [{"driver": "nvidia", "vendor": "NVIDIA Corporation",
                           "nvidia": {"model": "NVIDIA RTX A2000"}}], "total": 1},
        "storage": {"disks": [{"size": 500 * GIB}]}},
    "/1.0/projects/haskap": {"config": {"limits.memory": "8GiB", "limits.cpu": "4",
                                        "limits.disk": "50GiB", "limits.instances": "3"}},
    "/1.0/projects/haskap/state": {"resources": {
        "memory": {"Limit": 8 * GIB, "Usage": 2 * GIB},
        "disk": {"Limit": 50 * GIB, "Usage": 10 * GIB},
        "instances": {"Limit": 3, "Usage": 1}}},
}


@LINUX_CLIENT
def test_a_machines_resources_and_share_are_read_through_haskaps_incus_client(tmp_path,
                                                                           monkeypatch):
    state = _standin(tmp_path, monkeypatch, ANSWERS)
    m = {"id": "m-lab", "remote": "m-lab", "project": "haskap"}
    got = inventory.read(m)
    assert got["arch"] == "arm64" and got["platform"] == "linux-arm64"
    assert got["cpus"] == 12 and got["memory_mb"] == 32768 and got["disk_mb"] == 512000
    assert got["gpus"] == [{"name": "NVIDIA RTX A2000", "memory_mb": None}]
    assert got["share"] == {"memory_mb": 8192, "cpus": 4, "disk_mb": 51200, "instances": 3}
    assert got["used"]["memory_mb"] == 2048 and got["used"]["instances"] == 1
    asked = [json.loads(ln) for ln in (state / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    # Every call is a read of Haskap's own project on that remote, through the pinned client.
    assert all(a[0] == "query" and a[1].startswith("m-lab:") and a[-2:] == ["--project",
                                                                            "haskap"]
               for a in asked)
    # A project-restricted client refused the server's resources: what the project says is
    # still read, and nothing is made up.
    (state / "query.json").write_text(json.dumps(
        {k: v for k, v in ANSWERS.items() if k != "/1.0/resources"}), encoding="utf-8")
    got = inventory.read(m)
    assert "cpus" not in got and "memory_mb" not in got and got["share"]["memory_mb"] == 8192



@LINUX_CLIENT
def test_check_now_reads_them_again_with_the_gpus_memory_from_the_machine(tmp_path,
                                                                        monkeypatch):
    _standin(tmp_path, monkeypatch, ANSWERS)
    registry.add({"id": "m-lab", "remote": "m-lab", "label": "lab-box", "project": "haskap",
                  "port": 40111, "state": "ready", "ssh": {"user": "ray", "host": "lab",
                                                           "port": 22},
                  "facts": {"cpus": 2, "memory_mb": 1000, "gpu": {"present": False}}})
    said = json.dumps({"cpus": 12, "memory_mb": 32000, "gpu": "NVIDIA RTX A2000",
                       "gpu_memory_mb": 6144, "arch": "aarch64", "disk_free_mb": 90000,
                       "os": "Debian GNU/Linux 13"})

    def ssh_run(m, command):
        assert "nvidia-smi --query-gpu=name,memory.total" in command
        return subprocess.CompletedProcess(command, 0, stdout=said + "\n")

    closed = []
    m = join.check("m-lab", ssh_run=ssh_run,
                   opener=lambda r: SimpleNamespace(close=lambda: closed.append(1)))
    f = m["facts"]
    assert m["state"] == "ready" and closed == [1]
    assert f["cpus"] == 12 and f["memory_mb"] == 32768 and f["platform"] == "linux-arm64"
    assert f["gpu"] == {"present": True, "count": 1, "name": "NVIDIA RTX A2000",
                        "memory_mb": 6144}
    assert f["share"]["memory_mb"] == 8192 and f["disk_free_mb"] == 90000
    # The Machines card shows them, with Haskap's share and what is free of it now.
    from harness.compute import resources

    card = resources.machine_resource(m)
    assert card["arch"] == "arm64" and card["gpu_memory_mb"] == 6144
    assert card["share"]["memory_mb"] == 8192 and card["free"]["memory_mb"] == 6144
    assert card["free"]["disk_mb"] == 40960
    js = (Path(__file__).resolve().parents[2] / "harness/ui/page/machines.js").read_text(encoding="utf-8")
    # Shown in each machine's Details pop-up: what Haskap may use of it, and what is free of that now.
    assert "Haskap may use " in js and "free now" in js


# ---------------------------------------------------------------- the fit check


def test_a_step_fits_when_the_machine_and_its_share_have_what_it_needs():
    lab = _add("m-gpu", "gpu-box")
    got = placement.fit(_needs(gpu="required", gpu_memory_mb=8192), lab)
    assert got.ok and got.reasons == [] and bool(got)


@pytest.mark.parametrize("needs, facts, said", [
    ({"gpu": "required"}, {"gpu": {"present": False}}, "needs a GPU; lab-box has none"),
    ({"gpu": "required", "gpu_memory_mb": 8192},
     {"gpu": {"present": True, "name": "RTX 3060", "memory_mb": 6144}},
     "needs a GPU with at least 8 GB of memory; lab-box's GPU (RTX 3060) has 6 GB"),
    ({"memory_mb": 16384}, {"share": {"memory_mb": 8192}},
     "needs 16 GB of memory (16.2 GB with its instance); lab-box's limit for Haskap is 8 GB"),
    ({"memory_mb": 16384}, {"memory_mb": 8192, "share": {}},
     "needs 16 GB of memory (16.2 GB with its instance); lab-box has 8 GB"),
    ({"memory_mb": 4096}, {"share": {"memory_mb": 8192}, "used": {"memory_mb": 6144}},
     ("needs 4 GB of memory (4.2 GB with its instance); only 2 GB of lab-box's share for "
      "Haskap is free now (its other steps use the rest)")),
    ({"platforms": ("linux-x64",)}, {"platform": "linux-arm64", "arch": "arm64"},
     "needs linux-x64; lab-box is arm64"),
    ({}, {"share": {"instances": 2}, "used": {"instances": 2}},
     "lab-box already runs 2 instances, its limit for Haskap"),
    ({"disk_mb": 20480}, {"share": {"disk_mb": 10240}, "used": {"disk_mb": 0}},
     "needs 20 GB of disk; lab-box has 10 GB free in its share for Haskap"),
])
def test_a_step_that_does_not_fit_says_each_reason_plainly(needs, facts, said):
    lab = _add("m-lab", "lab-box", **facts)
    got = placement.fit(_needs(**needs), lab)
    assert not got.ok and got.reasons == [said]


def test_the_entrys_own_compute_exception_and_a_machine_not_ready_are_reasons():
    claude = entries.get("claude-code").manifest
    lab = _add("m-lab", "lab-box")
    # Claude Code on the Claude plan fits a machine (relayed there: its sign-in stays here).
    assert placement.fit(fit.step_needs(claude, None, "claude_sub"), lab).ok
    # An entry that does not run on a machine: its own reason.
    here_only = claude.model_copy(update={"compute": claude.compute.model_copy(
        update={"machine": False})})
    got = placement.fit(fit.step_needs(here_only, None, "claude_sub"), lab)
    assert not got.ok and got.reasons == ["Claude Code's adapter does not run it on a machine"]
    registry.update("m-lab", lambda r: r.update(state="unreachable"))
    got = placement.fit(_needs(), registry.get("m-lab"))
    assert got.reasons == [("lab-box did not answer its last check (Settings, Machines: Check "
                            "now)")]


def test_what_is_not_known_is_said_and_refuses_nothing():
    lab = registry.add({"id": "m-new", "remote": "m-new", "label": "new-box", "state": "ready",
                        "project": "haskap", "port": 1, "facts": {}})
    got = placement.fit(_needs(gpu="required", platforms=("linux-x64",)), lab)
    assert got.ok and set(got.unknown) == {"new-box's architecture",
                                           "whether new-box has a GPU", "new-box's memory"}


def test_inferred_needs_are_explicit_and_checked():
    assert fit.inferred({"gpu": True, "gpu_memory_gb": 8, "why": "CNN evaluation"}) == (
        {"gpu": True, "gpu_memory_gb": 8.0, "why": "CNN evaluation"}, [])
    _, problems = fit.inferred({"gpu": True})
    assert problems == ["say why the step needs it (needs.why), in a few plain words"]
    _, problems = fit.inferred({"gpu": "yes", "cores": 4, "why": "x"})
    assert any("has no cores" in p for p in problems) and "needs.gpu is true or false" in problems
    # A GPU for an entry whose manifest gives it none would never reach its jail: refused.
    superpowers = entries.get("superpowers").manifest
    assert "does not use a GPU" in fit.inferred_problem(superpowers, {"gpu": True})
    # For one that takes a GPU when there is one, the inference makes it required.
    godogen = entries.get("godogen").manifest
    n = fit.step_needs(godogen, {"gpu": True, "gpu_memory_gb": 8, "why": "x"})
    assert n["gpu"] == "required" and n["gpu_memory_mb"] == 8192 and n["memory_mb"] == 8192


def test_a_no_fit_offers_what_would_work():
    _add("m-lab", "lab-box", gpu={"present": False})
    _add("m-gpu", "gpu-box")
    needs = _needs(gpu="required")
    lab = fit.fit(needs, registry.get("m-lab"))
    assert fit.offer(needs, "m-lab", lab) == "It can run on gpu-box instead."
    # Only the limit for Haskap stands in the way: raising it there is offered, as a command.
    _add("m-small", "small-box", share={"memory_mb": 8192})
    needs = _needs(memory_mb=16384)
    small = fit.fit(needs, registry.get("m-small"))
    said = fit.offer(needs, "m-small", small)
    assert said.startswith("It can run on lab-box, gpu-box or this PC instead, or raise "
                           "small-box's limit for Haskap")
    assert "incus project set haskap limits.memory=17GiB" in said


# ---------------------------------------------------------------- Haskap plans with machines


from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

GPU_TASK = {"title": "Evaluate the CNNs", "goal": "Accuracy of each CNN on the test set",
            "kill_criteria": ["the test set cannot be read"],
            "plan": [{"entry": "godogen", "entry_point": "make-game",
                      "does": "evaluate the CNNs",
                      "needs": {"gpu": True, "gpu_memory_gb": 8,
                                "why": "CNN evaluation runs on a GPU"}}]}


@pytest.fixture
def _planning(monkeypatch):
    from harness.haskap_agents import planner

    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(planner, "licence_problems", lambda doc, steps: [])
    return planner


def _with_machine(task: dict, machine: str) -> dict:
    return {**task, "plan": [{**s, "machine": machine} for s in task["plan"]]}


def test_haskap_proposes_the_machine_for_a_gpu_step(tmp_path, _planning):
    from harness.haskap_agents import spread

    planner = _planning
    # Haskap's Spread pill is on by default since df902b87, which puts the run's Spread models
    # modifier first on every plan (tests/haskap_agents/test_spread.py checks it); off here, so
    # the plan's modifiers are the machine's alone.
    spread.set_takes_part(spread.HASKAP, False)
    _add("m-lab", "lab-box", gpu={"present": False})
    _add("m-gpu", "gpu-box")
    op, made = opener([[("call", "list_machines", {}),
                        ("call", "check_fit", {"entry": "godogen", "machine": "m-gpu",
                                               "needs": GPU_TASK["plan"][0]["needs"]}),
                        ("call", "propose_task", _with_machine(GPU_TASK, "m-gpu")),
                        ("text", "Step 1 runs on gpu-box.")]])
    view = planner.start("Evaluate my CNNs", CLAUDE, root=tmp_path, opener=op)
    listed = json.loads(made[0].results[0]["content"][0]["text"])["machines"]
    assert [r["id"] for r in listed] == ["this-pc", "m-lab", "m-gpu"]
    gpu = next(r for r in listed if r["id"] == "m-gpu")
    assert gpu["gpu"] == {"name": "NVIDIA GeForce RTX 4090", "memory_gb": 24.0, "count": 1}
    assert gpu["haskaps_share"]["memory_gb"] == 32.0 and gpu["free_now"]["memory_gb"] == 32.0
    checked = json.loads(made[0].results[1]["content"][0]["text"])
    assert checked["fits"] and checked["needs"].startswith("8 GB of memory, a GPU with at least "
                                                           "8 GB of memory")
    assert not made[0].results[2]["isError"], made[0].results[2]
    assert "step 1 on gpu-box among the plan's modifiers" in made[0].results[2]["content"][0][
        "text"]
    step = view["plan"][0]
    assert step["machine"] == "m-gpu" and step["machine_label"] == "gpu-box"
    assert step["needs_words"] == "a GPU with at least 8 GB of memory"
    # It is the plan's machine modifier on that step, shown with the plan's modifiers.
    assert planner.modifiers_of(view) == [{"kind": "machine", "step": "s1-godogen", "settings": {
        "machine": "m-gpu", "needs": {"gpu": True, "gpu_memory_gb": 8.0,
                                      "why": "CNN evaluation runs on a GPU"}}}]
    assert planner.chips_of(view) == [
        "Step 1 on gpu-box (needs a GPU with at least 8 GB of memory)"]
    from harness.host import modifiers

    kind = modifiers.KINDS["machine"]
    s = kind.schema.model_validate(planner.modifiers_of(view)[0]["settings"]).model_dump()
    assert kind.words(s) == ("This step runs on the machine m-gpu, which must have a GPU with "
                             "at least 8 GB of memory")
    # Haskap's own workflow for the plan: the modifier goes on its node that runs the entry.
    own = {"nodes": [{"id": "evaluate", "type": "entry", "entry": "godogen"},
                     {"id": "check", "type": "check"}]}
    assert [m["step"] for m in planner.modifiers_of(view, own)] == ["evaluate"]
    # A plan with no machine places nothing anywhere.
    assert "machine" not in planner.modifiers_of({"plan": [{**step, "machine": ""}]})


def test_haskap_explains_a_no_fit_and_what_would_work(tmp_path, _planning):
    planner = _planning
    _add("m-lab", "lab-box", gpu={"present": False})
    _add("m-gpu", "gpu-box")
    op, made = opener([[("call", "check_fit", {"entry": "godogen", "machine": "m-lab",
                                               "needs": GPU_TASK["plan"][0]["needs"]}),
                        ("call", "propose_task", _with_machine(GPU_TASK, "m-lab")),
                        ("call", "check_fit", {"entry": "godogen", "machine": "nowhere"}),
                        ("text", "lab-box has no GPU; gpu-box has one.")]])
    view = planner.start("Evaluate my CNNs", CLAUDE, root=tmp_path, opener=op)
    checked = json.loads(made[0].results[0]["content"][0]["text"])
    assert not checked["fits"] and checked["reasons"] == ["needs a GPU; lab-box has none"]
    assert checked["offer"] == "It can run on gpu-box instead."
    bad = made[0].results[1]
    text = bad["content"][0]["text"]
    assert bad["isError"] and ("step 1 (godogen) does not fit on lab-box: needs a GPU; lab-box "
                               "has none. It can run on gpu-box instead.") in text
    assert "Tell the person why in one plain sentence" in text
    assert view.get("task") is None                    # nothing recorded, nothing placed
    assert "there is no machine 'nowhere'" in made[0].results[2]["content"][0]["text"]


def test_the_planner_is_told_how_to_place_steps():
    from harness.paths import harness_root

    text = (harness_root() / "harness/haskap_agents/skills/task_planner.md").read_text(encoding="utf-8")
    assert "## Where a step runs" in text and "`check_fit`" in text
    assert "Never guess silently" in text and "one plain\n  sentence" in text


# ---------------------------------------------------------------- at run time


def test_a_step_whose_machine_no_longer_fits_stops_before_starting(tmp_path):
    godogen = entries.get("godogen").manifest
    inf = {"gpu": True, "gpu_memory_gb": 8, "why": "CNN evaluation"}
    _add("m-gpu", "gpu-box")
    _add("m-other", "other-box")
    assert fit.at_start(godogen, "m-gpu", inf) == ""
    # Its GPU was taken out since the plan was approved.
    registry.update("m-gpu", lambda r: r["facts"].update(gpu={"present": False}))
    why = fit.at_start(godogen, "m-gpu", inf)
    assert why == ("Godogen was not started on gpu-box: needs a GPU; gpu-box has none. It can "
                   "run on other-box instead. Resume the run to go on, choosing where it runs.")
    # The machine was removed.
    registry.remove("m-gpu")
    why = fit.at_start(godogen, "m-gpu", inf)
    assert why.startswith("Godogen was not started: the machine 'm-gpu' it was to run on is no "
                          "longer one of your machines (Settings, Machines).")
    assert why.endswith("It can run on other-box instead. Resume the run to go on, choosing "
                        "where it runs.")


def test_the_run_pauses_before_the_step_and_resuming_on_this_pc_runs_it(tmp_path,
                                                                         monkeypatch):
    from harness.host import cli as host_cli
    from harness.record import events
    from tests.host.host_world import World, act

    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md",
                                                                "# Found\n")})}
    # (The stand-in catalog's entries declare no compute: this one needs a GPU.)
    monkeypatch.setattr(fit, "step_needs", lambda m, inf=None, connection="": _needs(
        entry=m.name, gpu="required"))
    _add("m-gpu", "gpu-box", gpu={"present": False})
    data = {"format": "haskap-host/1", "name": "t", "start": "research",
            "nodes": [{"id": "research", "type": "entry", "entry": "researcher",
                       "entry_point": "report", "task": "Evaluate."}],
            "edges": [{"from": "research", "to": "end"}]}
    placed = {"kind": "machine", "scope": "step", "step": "research",
              "settings": {"machine": "m-gpu", "needs": None}, "words": ""}
    status = w.host(data, modifiers=(placed,)).start()
    assert status["status"] == "paused" and status["reason"] == "machine"
    assert status["node"] == "research" and status["detail"] == (
        "Researcher was not started on gpu-box: needs a GPU; gpu-box has none. No machine you "
        "have fits it, and neither does this PC; add a machine that does. Resume the run to go "
        "on, choosing where it runs.")
    assert w.calls == []                                   # nothing started anywhere
    paused = [e for e in w.events() if isinstance(e, events.HostPaused)]
    assert paused[-1].reason == "machine" and "gpu-box has none" in paused[-1].question
    # The run page says why it paused, and offers to choose where it runs and resume.
    from harness.host import needs_you

    c = needs_you.card(w.run_dir)
    assert c["kind"] == "machine" and "gpu-box has none" in c["what"]
    assert c["options"][0] == {"id": "resume", "words": "Choose where it runs and resume"}
    # Resuming on the same machine, still without a GPU, pauses there again.
    again = w.host(data, modifiers=(placed,)).resume()
    assert again["status"] == "paused" and again["reason"] == "machine" and w.calls == []
    # Resuming on this PC (Resume, choosing where it runs: --machine local) runs it here.
    monkeypatch.setattr(fit, "step_needs", lambda m, inf=None, connection="": _needs(
        entry=m.name))
    done = w.host(data, modifiers=(host_cli._moved(placed, ""),)).resume()
    assert done["status"] == "ended" and done["outcome"] == "completed", done
    assert w.ran("researcher") == 1 and not w.calls[0].get("machine")


def test_the_placement_itself_refuses_an_instance_that_does_not_fit(tmp_path, monkeypatch):
    state = _standin(tmp_path, monkeypatch, {})
    _add("m-small", "small-box", share={"memory_mb": 4096})
    _add("m-big", "big-box")
    launch = SimpleNamespace(gpu="none", entry_name="Evaluator", memory_mb=8192, tasks_max=0)
    with pytest.raises(remote.RemoteRefused) as got:
        placement.run("m-small", launch, lambda e: None, iter(()),
                      call=lambda *a, **k: pytest.fail("nothing is made there"))
    assert str(got.value) == (
        "Evaluator was not started on small-box: needs 8 GB of memory (8.2 GB with its "
        "instance); small-box's limit for Haskap is 4 GB. It can run on big-box or this PC "
        "instead, or raise small-box's limit for Haskap (on small-box: incus project set "
        "haskap limits.memory=9GiB).")
    assert not (state / "log.jsonl").exists()


def test_resuming_elsewhere_moves_a_step_the_plan_placed(tmp_path):
    from harness.host import cli

    x = {"kind": "machine", "scope": "step", "step": "s1", "settings": {
        "machine": "m-gpu", "needs": {"gpu": True, "gpu_memory_gb": 8, "why": "x"}},
         "words": "This step runs on the machine m-gpu"}
    moved = cli._moved(x, "m-other")
    assert moved["settings"]["machine"] == "m-other" and moved["settings"]["needs"]
    here = cli._moved(x, "")
    assert here["settings"] == {"machine": "local", "needs": None}
    assert here["words"] == "This step runs on this PC"
    other = {"kind": "time_limit", "step": "s1", "settings": {"seconds": 60}}
    assert cli._moved(other, "m-other") is other
    from harness.host import graph

    run = SimpleNamespace(machine="", modifiers=[here])
    assert graph.machine_of(run, SimpleNamespace(id="s1", machine=None)) == ""


# On a machine reached by SSH alone no instance is made: a step with no memory limit of its own
# is fitted against what its manifest declares (Launch.need_mb), as the plan's fit check does,
# not an instance's default 4 GB (which refused every such step on This PC's Linux VM of 4 GB,
# whose guest has 3.8 GB: found on the real VM, 2026-12-10). With a limit, the limit counts.
def test_a_step_without_its_own_limit_fits_a_small_machine_reached_by_ssh_alone():
    small = {"id": "m-ssh", "kind": "ssh", "label": "small-vm", "state": "ready",
             "ssh": {"user": "haskap-steps", "host": "127.0.0.1", "port": 2222},
             "facts": {"cpus": 2, "memory_mb": 3900, "platform": "linux-x64", "arch": "x64"}}
    t = placement.Target(remote="", project=None, machine=small)

    def launch(**kw):
        return remote.Launch(entry_name="Echo agent", spec=None, argv=[], env={}, writable=[],
                             **kw)

    assert placement.misfit(t, launch(need_mb=2048)) == ""
    assert placement.misfit(t, launch(need_mb=8192)).startswith(
        "Echo agent was not started on small-vm: needs 8 GB of memory; small-vm has 3.8 GB.")
    assert "needs 6 GB of memory; small-vm has 3.8 GB" in placement.misfit(
        t, launch(memory_mb=6144, need_mb=2048))
    # Not known: the instance's default, as before.
    assert "needs 4 GB of memory" in placement.misfit(t, launch())
    # An Incus machine's instance is still made at the default size for such a step.
    inc = placement.Target(remote="m-inc", project="haskap",
                           machine={**small, "kind": "incus", "label": "small-inc"})
    assert "needs 4 GB of memory (4.2 GB with its instance)" in placement.misfit(
        inc, launch(need_mb=2048))
