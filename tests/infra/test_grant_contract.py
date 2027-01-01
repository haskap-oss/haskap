# tests/infra/test_grant_contract.py
# Purpose: The catalog-wide contract that keeps the run's grant token from the commands and
#   code an entry's program runs, so a new entry cannot leak it silently:
#   * every adapter whose launch hands the token to its program (its runner names
#     ctx.proxy_token or model_env.for_manifest, or its agents are Haskap's hosted agents)
#     is in adapters/_shared/grant_env.GUARDS, with one of its MECHANISMS;
#   * each mechanism is really there: a confined shell names Haskap's tool shell or confined
#     shell; a grant guard names the guard (grant_env.kept / grant_guard / GRANT_RUN); an entry
#     whose model-written code shares the model client's process says so in its Risk line;
#     one that runs no command or code of the model's declares none
#     (risky_commands no-commands) or says so in its Risk line;
#   * below them, the jail itself: a launch's environment reaches its program by a descriptor
#     (bubblewrap and the forwarder start with START_ENV, holding no token), and the command
#     wrappers confine each command with Landlock where the kernel can.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re
from pathlib import Path

import yaml

from adapters._shared import grant_env
from harness.paths import harness_root

ROOT = harness_root()
ADAPTERS = ROOT / "adapters"


def _hands_grant(runner: str) -> bool:
    return bool(re.search(r"\bproxy_token\b|for_manifest\(|host_agents\.prepare\(", runner))


def _entry_id(adapter_dir: Path) -> str:
    return str(yaml.safe_load((adapter_dir / "manifest.yaml").read_text(encoding="utf-8"))["id"])


def _adapters():
    for d in sorted(ADAPTERS.glob("*_adapter")):
        runner = d / "runner.py"
        if runner.is_file() and (d / "manifest.yaml").is_file():
            yield d, runner.read_text(encoding="utf-8")


def test_every_entry_that_hands_a_grant_says_how_commands_are_kept_from_it():
    missing = [_entry_id(d) for d, text in _adapters()
               if _hands_grant(text) and _entry_id(d) not in grant_env.GUARDS]
    assert missing == [], ("these entries hand the run's grant token to their program but do "
                           "not say how its commands are kept from it (adapters/_shared/"
                           f"grant_env.GUARDS): {missing}")
    for eid, (mechanism, how) in grant_env.GUARDS.items():
        assert mechanism in grant_env.MECHANISMS, (eid, mechanism)
        assert how.strip(), eid


def test_each_mechanism_is_really_there():
    by_id = {_entry_id(d): (d, text) for d, text in _adapters()}
    for eid, (mechanism, _how) in grant_env.GUARDS.items():
        assert eid in by_id, f"{eid} is in GUARDS but has no adapter"
        d, runner = by_id[eid]
        manifest = yaml.safe_load((d / "manifest.yaml").read_text(encoding="utf-8"))
        risk = " ".join(str(r) for r in (manifest.get("risk") or {}).get("reasons") or [])
        shims = " ".join(p.read_text(encoding="utf-8") for p in (d / "shim").glob("*.py")) \
            if (d / "shim").is_dir() else ""
        code = runner + shims + (" ".join(p.read_text(encoding="utf-8")
                                          for p in (d / "plugin").glob("*.js"))
                                 if (d / "plugin").is_dir() else "")
        if mechanism == "confined-shell":
            assert re.search(r"tool_shell|confined_shell|TOOL_SHELL|host_agents\.prepare|"
                             r"CLAUDE_CODE_SHELL_PREFIX", code), eid
        elif mechanism == "grant-guard":
            assert re.search(r"grant_env\.(kept|guard_python|run)|grant_guard|GRANT_RUN|"
                             r"grant_run", code), eid
        elif mechanism == "same-process":
            assert "same process" in risk, (f"{eid}: its Risk line must say its model-written "
                                            "code shares the model client's process")
        elif mechanism == "no-model-code":
            assert (manifest.get("controls") or {}).get("risky_commands") == "no-commands" \
                or "no command or code of its model" in risk, eid
        elif mechanism == "container":
            # The sandbox gives it real containers: Haskap's own container engine, or (for a
            # machine-appliance like ARTEX) the machine's own daemon.
            assert set((manifest.get("sandbox") or {}).get("needs") or []) \
                & {"container-engine", "machine-appliance"}, eid
            assert (manifest.get("controls") or {}).get("risky_commands") != "no-commands", eid
        elif mechanism == "program-scrub":
            assert "not confined by Haskap" in risk, (f"{eid}: its Risk line must say its "
                                                      "commands are not confined by Haskap")


def test_the_jail_itself_keeps_the_token_out_of_its_start_environment():
    from harness.entries import broker
    from harness.runtime import jail, jail_tie

    # Bubblewrap, the forwarder and the memory scope start with START_ENV: nothing of the run.
    assert set(broker.START_ENV) == {"PATH", "LANG"}
    text = (ROOT / "harness" / "entries" / "broker.py").read_text(encoding="utf-8")
    assert "env_fd=env_r" in text and "env={**START_ENV, **bus}" in text
    # The program is started behind the forwarder, or env_exec, with its environment read
    # from that descriptor.
    spec = jail.JailSpec(chdir=Path("/"), env_fd=7)
    started = jail.started(spec, ["/bin/true"])
    first = len(jail_tie.started(()))
    assert started[first:first + 4] == [spec.env_python, "-I", jail.ENV_EXEC_INSIDE, "7"]
    fwd = jail.Forward(socket=Path("/s"), forwarder=Path("/f.py"), port=1, python="/p")
    assert "--env-fd" in jail.started(jail.JailSpec(chdir=Path("/"), forward=fwd, env_fd=7),
                                      ["/bin/true"])


def test_every_command_wrapper_confines_the_command():
    injail = ADAPTERS / "_shared" / "injail"
    for name in ("tool_shell.py", "checked_shell.py", "grant_guard.py"):
        text = (injail / name).read_text(encoding="utf-8")
        assert re.search(r"confine\.(restrict|prepared)\(", text), name
    from adapters._shared import host_agents

    assert "tool_shell.py" in host_agents.confined_shell_text()
