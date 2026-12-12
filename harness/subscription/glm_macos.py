# harness/subscription/glm_macos.py
# Purpose: Starts the GLM Coding Plan's Claude Code on a Mac inside a Seatbelt policy whose only network is the Z.ai allow-list gate (harness.runtime.macos_net).
# Used by: harness.subscription.claude_runtime (``_glm_start``, ``run_turn``), harness.providers.accounts
#   (``_glm_coding_route``), harness.providers.connections.
#
# The macOS counterpart of claude_code.jail_argv's GLM sandbox. Linux gives Claude
# Code an empty network namespace whose one way out is a forwarder to zai_gate; here
# Seatbelt (deny default) allows outbound TCP to exactly the loopback port of a
# ``macos_net.ZaiGate`` and to Haskap's tool socket, nothing else: no DNS, no other
# loopback port, no LAN, no internet. Claude Code sends ``CONNECT api.z.ai:443`` to
# the gate (HTTPS_PROXY); the gate admits only the plan's hosts on 443 while the
# connection's switch is on. Files: read the fixed system places and the verified
# official CLI's own directory, write only the profile's own directory (its
# configuration, emptied HOME, temp and work directories). The CLI is the same
# verified official build and argument checks the Mac's Claude subscription uses
# (native_claude), and like it the session's tools run only behind Haskap's
# ToolServer, behind the verified native boundary. So GLM is offered and started
# only when the Mac's native workflow sandbox is ready (``macos_sandbox.available``:
# every same-user Seatbelt control), checked again by ``command`` before every
# launch, and refused otherwise. Every launch's finished policy is checked with
# ``macos_net.verify_profile``; any problem refuses the start.

from __future__ import annotations

import os
import sys
from pathlib import Path

from harness.runtime import file_lock
from harness.subscription import claude_code as cc

NOT_NATIVE = ("The GLM Coding Plan in the Mac app runs on Haskap's native workflow runtime, "
              "which is not enabled.")
NOT_READY = "The Mac's native workflow sandbox is NOT READY, so the GLM Coding Plan is not started"


# Whether this process would run GLM through the Mac path (the native Mac app with
# native workflows on): then ``readiness`` decides, never the Linux bubblewrap path.
def applies() -> bool:
    from harness.subscription import native_claude

    return sys.platform == "darwin" and native_claude.enabled()


# Returns: (True, "") when the Mac's native workflow sandbox is ready (the same gate
#   native Claude workflows' tools run behind: every same-user Seatbelt control), else (False, why). When the Mac
#   launcher's startup check left native workflows off as NOT READY, why is that
#   check's plain reason (``macos_sandbox.startup_refusal``) rather than NOT_NATIVE.
def readiness() -> tuple[bool, str]:
    from harness.runtime import macos_sandbox, macos_seatbelt

    if sys.platform != "darwin":
        return False, "the GLM Coding Plan's Mac sandbox requires macOS"
    if not applies():
        startup = macos_sandbox.startup_refusal()
        return False, f"{NOT_READY}: {startup}" if startup else NOT_NATIVE
    if not os.path.isfile(macos_seatbelt.SANDBOX_EXEC):
        return False, NOT_READY + ": sandbox-exec is unavailable on this system."
    from harness.runtime import macos_sandbox

    try:
        ok, why = macos_sandbox.available()
    except Exception as exc:  # noqa: BLE001 - a probe that cannot run is not a ready sandbox
        ok, why = False, f"the readiness check failed ({type(exc).__name__})"
    if not ok:
        return False, f"{NOT_READY}: {why or 'no reason given'}."
    return True, ""


# The session's allow-list gate for ``profile``'s hosts, admitting only while the
# connection's switch is on.
def gate(profile: cc.Profile):
    from harness.runtime import macos_net, switchgate

    return macos_net.ZaiGate(profile.allowed_hosts,
                             admit=lambda: switchgate.local().is_on(profile.route))


# The directory the CLI uses for temporary files (Claude Code's per-uid temp
# directory, CLAUDE_CODE_TMPDIR): inside the profile's own directory, since the
# policy grants no /tmp.
def tmp_dir(profile: cc.Profile) -> Path:
    return cc.home(profile) / "tmp"


# Creates the profile's configuration and temp directories (0700) and empties the
# temp one. claude_code.prepare makes the rest.
def prepare(profile: cc.Profile) -> None:
    for d in (cc.config_dir(profile), tmp_dir(profile)):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for child in tmp_dir(profile).iterdir():
        if child.is_dir() and not child.is_symlink():
            file_lock.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


# The Seatbelt grants for a GLM session: write the profile's directory, read the CLI's
# own, the tool sockets, and the gate as the only network.
def _grants(profile: cc.Profile, the_gate, found: dict, sockets) -> tuple[list, dict]:
    from harness.runtime import macos_net

    writable = [cc.home(profile)]
    kwargs = {"readable": [Path(found["home"])], "sockets": [Path(s) for s in sockets],
              **macos_net.seatbelt_args(the_gate)}
    return writable, kwargs


# Returns: the reasons the policy for this session would grant network beyond the
#   gate ([] when none), from ``macos_net.verify_profile``.
def problems(profile: cc.Profile, the_gate, found: dict, sockets=()) -> list[str]:
    from harness.runtime import macos_net, macos_seatbelt

    writable, kwargs = _grants(profile, the_gate, found, sockets)
    try:
        policy = macos_seatbelt.profile(writable, **kwargs)
    except ValueError as exc:
        return [f"the policy could not be built: {exc}"]
    return macos_net.verify_profile(policy, the_gate)


# The environment additions of a confined GLM turn: the gate as every proxy, and
# the CLI's temp directory inside its own.
def environment(profile: cc.Profile, the_gate) -> dict[str, str]:
    from harness.runtime import macos_net

    tmp = str(tmp_dir(profile))
    return {**macos_net.environment(the_gate), "TMPDIR": tmp, "CLAUDE_CODE_TMPDIR": tmp}


# ``argv`` (Claude Code's arguments, as for the Claude subscription's native launch)
# as the verified official CLI under the GLM session's Seatbelt policy, carrying the
# named variables of ``env`` (values stay in the environment, never the command line).
# Returns: the full command line (macos_seatbelt's supervisor).
# Errors: claude_code.Unavailable while the sandbox is NOT READY (``readiness``'s reason),
#   when the CLI is not the verified build, the arguments
#   are not Haskap's fixed workflow shape, or the finished policy grants network beyond
#   the gate (``macos_net.verify_profile``).
def command(argv: list[str], *, profile: cc.Profile, the_gate, sockets=(),
            env: dict[str, str] | None = None) -> list[str]:
    from harness.runtime import macos_net, macos_seatbelt
    from harness.runtime.confine import PASSED_ENV
    from harness.subscription import native_claude

    if profile.route != "glm-coding" or not profile.confined_network or the_gate is None:
        raise cc.Unavailable("the GLM Seatbelt launch needs the GLM profile and its gate")
    ok, why = readiness()
    if not ok:
        raise cc.Unavailable(why)
    found = native_claude.verified()
    args = native_claude.checked_args(argv, profile=profile, sockets=sockets)
    writable, kwargs = _grants(profile, the_gate, found, sockets)
    carry = [k for k in (env or {})
             if k not in PASSED_ENV and "PROXY" not in k.upper() and not k.startswith("LC_")]
    try:
        full = macos_seatbelt.command([str(found["binary"]), *args], writable,
                                      parent=os.getpid(), carry=carry, **kwargs)
    except ValueError as exc:
        raise cc.Unavailable(f"the GLM Seatbelt policy could not be built: {exc}") from exc
    # The policy that will run is the one checked.
    policy = full[full.index("--") - 1]
    found_problems = macos_net.verify_profile(policy, the_gate)
    if found_problems:
        raise cc.Unavailable("the GLM Coding Plan's Seatbelt policy grants more than the Z.ai "
                             "gate, so it is not started: " + "; ".join(found_problems))
    return full
