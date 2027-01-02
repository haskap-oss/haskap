# tests/security/test_program_starts.py
# Purpose: Finds by itself every place where Haskap starts a program, and fails for one that is not listed here with the
#   reason why no agent decides what is started or by which settings it runs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A program that is started with the person's rights must not be one an agent wrote, nor be led by one: not by the folder
# it starts in (Python, npm, uv, git and many others read settings or code there), not by a file it is given, not by a
# variable. So a start is one of: a program in a jail, one of the system's or Haskap's own in a folder no jail may write,
# or one that is confined itself. (Those of git are gone through one by one in test_unconfined_git.py.)

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOW = re.compile(r"(\w+\.)*_?subprocess\.(run|Popen|call|check_call|check_output|getoutput|getstatusoutput)"
                 r"|os\.(exec\w+|spawn\w+|posix_spawn\w*|system|popen|startfile)|asyncio\.create_subprocess_\w+"
                 r"|webbrowser\.open\w*|pty\.(spawn|fork)|pexpect\.\w+")
# Why each is safe: the places it holds for, by file.
WHY = {
    "it starts the jail, or the confined process, that all else runs in": {
        "harness/entries/broker.py": "_serve", "harness/entries/start_check.py": "jailed",
        "harness/entries/source_build.py": "build", "harness/entries/vendor_signin_session.py": "start",
        "harness/entries/install.py": "_build_node_bin _bun_builds",
        "harness/entries/py_source_build.py": "build_into _install _run_in_windows_jail _web_client",
        "harness/entries/remote_agent.py": "run _start_daemon _start_display",
        "harness/documents/frame_driver.py": "_run", "harness/haskap_agents/workspace_driver.py": "run",
        "harness/local_llm/install.py": "run_confined", "harness/local_llm/server.py": "_start",
        "harness/platform/macos/macos_seatbelt.py": "supervise _controls",
        "harness/platform/windows/windows_jail.py": "popen", "harness/providers/quota_claude.py": "get_usage",
        "harness/runtime/archive_reader.py": "inspect", "harness/runtime/confined_driver.py": "run",
        "harness/runtime/confine_check.py": "jail_probe _probe_one", "harness/runtime/container.py": "problem",
        "harness/runtime/container_engine.py": "_run_exec", "harness/runtime/container_mount.py": "make", "harness/runtime/display.py": "start",
        "harness/runtime/browser_relay.py": "start _start_mac _start_windows",
        "harness/runtime/host_git.py": "_run_past_pipes", "harness/runtime/podman_engine.py": "begin",
        "harness/runtime/service_stack.py": "start", "harness/runtime/toolchain_install.py": "run_confined npm_run",
        "harness/runtime/untrusted.py": "run", "harness/tool_search/worker.py": "start", "harness/voice/worker.py": "start",
        "harness/subscription/antigravity_cli.py": "run", "harness/subscription/antigravity_runtime.py": "start",
        "harness/subscription/claude_code.py": "run _asked", "harness/subscription/claude_runtime.py": "_run_turn",
        "harness/subscription/claude_signin.py": "_run", "harness/subscription/copilot_cli.py": "start",
        "harness/subscription/copilot_runtime.py": "run_turn", "harness/subscription/copilot_signin.py": "_spawn_and_watch",
        "harness/subscription/kimi_macos.py": "kimi_controls", "harness/subscription/kimi_server.py": "_rotate",
        "harness/subscription/launcher.py": "run", "harness/subscription/native_codex.py": "_run_tls_control chat_catalog",
        "harness/subscription/search_gate_check.py": "_ask",
    },
    "it runs inside a jail, or is the last step into one": {
        "harness/documents/attach_worker.py": "_ocr_page", "harness/extract/code_mode.py": "__init__",
        "harness/extract/executor.py": "_kill_group run", "harness/extract/images.py": "prepare",
        "harness/extract/responses_agent.py": "_apply_patch run_hooks start",
        "harness/platform/linux/netjail.py": "main _run", "harness/platform/linux/netjail_forward.py": "main",
        "harness/platform/macos/macos_tool_probe.py": "main", "harness/platform/windows/windows_terminal.py": "main",
        "harness/runtime/binfmt_jail.py": "main", "harness/runtime/confine_net.py": "run",
        "harness/runtime/env_exec.py": "main", "harness/runtime/execve_guard.py": "_helper",
        "harness/runtime/held_check.py": "main", "harness/runtime/podman_one_id.py": "main",
        "harness/runtime/podman_sandbox.py": "_inner", "harness/runtime/stack_holder.py": "_egress _run_step",
        "harness/subscription/claude_forward.py": "main", "harness/subscription/codex_mcp_http.py": "main",
        "harness/subscription/kimi_relay.py": "main",
        "adapters/hermes_agent_adapter/extras.py": "fetch_git _run_hook steps_main",
        "adapters/hermes_agent_adapter/surfaces.py": "acp_connection main",
        "adapters/hermes_agent_adapter/windows_bash.py": "main",
    },
    "one of the system's own programs, with words of Haskap's alone and nothing read from the folder it starts in": {
        "harness/custom_entries/folder.py": "open_in_file_manager",
        "harness/entries/broker.py": "apple_run_dirs _nvidia", "harness/entries/install.py": "_codesign_problem _undmg",
        "harness/entries/remote_agent.py": "_literal probe _scope_works _start_appliance _ctl",
        "harness/host/route_copies.py": "copy_tree", "harness/install.py": "_children listener",
        "harness/local_llm/hardware.py": "_nvidia_smi", "harness/local_llm/server.py": "_stop",
        "harness/machines/incus.py": "run", "harness/machines/kvm_vm.py": "create _keygen start _version_of write_seed",
        "harness/machines/local_vm.py": "_keygen run start _sysctl _tool",
        "harness/machines/placement.py": "run open_reverse _popen", "harness/machines/setup.py": "agent_keys run_playbook run_with",
        "harness/machines/ssh_machine.py": "run run_setup session", "harness/machines/tunnel.py": "run their_keys open",
        "harness/machines/vm_session.py": "_popen",
        "harness/machines/windows_vm.py": "keys qemu_create qemu_start run _wait_ssh _wsl",
        "harness/runtime/confine_check.py": "host", "harness/runtime/display.py": "install _missing_libraries",
        "harness/runtime/host_git.py": "_version_of", "harness/runtime/jail.py": "binds_by_fd",
         "harness/runtime/jail_scope.py": "_end _more",
        "harness/runtime/memory_limit.py": "literal problem _show ended", "harness/runtime/own_group.py": "_moved",
        "harness/runtime/podman_engine.py": "close",
        "harness/runtime/remote_access.py": "_docker reload_gateway vpns", "harness/runtime/sandbox.py": "available",
        "harness/runtime/service_stack.py": "close",
        "harness/runtime/toolchain_install.py": "download_chrome install_chrome _mac_tool",
        "harness/runtime/toolchains.py": "_processes", "harness/setup_cli.py": "cmd_check open_browser",
        "adapters/artex_adapter/haskap_artex/drive.py": "setup_token",
        "adapters/artex_adapter/haskap_artex/orchestrate.py": "docker logs start_postgres teardown",
        "adapters/gstack_adapter/browser_signins.py": "keyring_password",
        "adapters/jcode_adapter/mac_computer.py": "_osascript",
        "adapters/jcode_adapter/voice.py": "say said _started",
    },
    "Haskap's own program or one it pinned, in a folder of its own that no jail may write": {
        "harness/documents/install.py": "install_documents", "harness/documents/runtime.py": "_probe",
        "harness/entries/install.py": "uv_run", "harness/entries/local_pins.py": "start",
        "harness/haskap_agents/langmem_work.py": "__init__",
        "harness/host/forker.py": "_start", "harness/install.py": "start",
        "harness/local_llm/install.py": "_vllm_env", "harness/machines/install.py": "install_ansible",
        "harness/machines/vm_link.py": "client serve",
        "harness/platform/native_build.py": "build _cargo_here",
        "harness/platform/shared/sandbox-helpers/bench.py": "relay_timed timed",
        "harness/runtime/app_install.py": "_run", "harness/runtime/own_git.py": "install install_windows",
        "harness/runtime/system_checks.py": "_run", "harness/runtime/toolchain_install.py": "npm_ci",
        "harness/subscription/codex_runtime.py": "model_catalog", "harness/subscription/native_claude.py": "_check",
        "harness/tool_search/install.py": "_engine", "harness/ui/server.py": "popen",
        "harness/voice/install.py": "_uv_install",
        "adapters/godot_ai_adapter/upgrade.py": "lock", "adapters/jcode_adapter/mac_computer.py": "tool",
    },
    "the person's own program, found where they put it, asked its version alone": {
        "adapters/godot_ai_adapter/sender.py": "launch_of",
    },
    "Haskap's own reader of a database a run made, and what copies rows out of one or adds some, in a jail on Linux; "
    "everywhere with bounds on its memory, its time and what it may write (harness/runtime/run_database_read.py and "
    "run_database_change_worker.py)": {
        "harness/runtime/run_database.py": "started",
    },
    "for Haskap's makers, on projects they give it": {"harness/extract/clone.py": "run_upstream_tests"},
    "commands for the machine a run is on, made by Haskap (what it runs there is in that machine's jail)": {
        "harness/entries/remote.py": "run session",
    },
    "Haskap's own resolver on what a person wrote in a custom entry, in a new folder and with no settings of any folder read": {
        "harness/custom_entries/locks.py": "_python",
    },
    "git: test_unconfined_git.py says why": {
        "harness/custom_entries/making.py": "_fetch", "harness/entries/upstream.py": "git",
        "harness/github/person.py": "_configured", "harness/host/cli.py": "working_copy", "harness/install.py": "_commit",
        "harness/runtime/host_git.py": "run reading", "harness/runtime/sandbox.py": "_git_identity",
        "adapters/copilot_cli_adapter/plugins.py": "_git", "adapters/gascity_adapter/runner.py": "rig_files",
        "adapters/godot_ai_adapter/upgrade.py": "latest", "adapters/gstack_adapter/upgrade.py": "latest",
    },
}


# Returns: Every place in source ``text`` that starts a program, as the name of the function it is in.
def starts(text: str) -> set[str]:
    tree, found = ast.parse(text), set()
    alias, named = {}, set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            alias.update({a.asname: a.name for a in n.names if a.asname})
        elif isinstance(n, ast.ImportFrom) and n.module in ("subprocess", "os", "webbrowser", "pty", "asyncio"):
            named.update(a.asname or a.name for a in n.names if HOW.fullmatch(f"{n.module}.{a.name}"))

    def is_start(n) -> bool:
        if isinstance(n, ast.Name):
            return n.id in named and isinstance(n.ctx, ast.Load)
        if not isinstance(n, ast.Attribute):
            return False
        first, _, rest = ast.unparse(n).partition(".")
        return HOW.fullmatch(f"{alias.get(first, first)}.{rest}") is not None

    def walk(n, where: str) -> None:
        # (A type is no start: "p: subprocess.Popen".)
        types = (getattr(n, "annotation", None), getattr(n, "returns", None))
        for child in ast.iter_child_nodes(n):
            if child in types:
                continue
            if is_start(child) and not isinstance(n, ast.Attribute):
                found.add(where)
            walk(child, child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else where)

    walk(tree, "")
    return found


def test_every_program_haskap_starts_is_one_no_agent_decides_on():
    listed = {f"{file}::{name}" for places in WHY.values() for file, names in places.items() for name in names.split()}
    found = set()
    for top in ("harness", "adapters"):
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            # (What is bound into a jail runs there.)
            if not re.search(r"/injail/|/shim/|_injail\.py$|node_modules|_upstream/", rel):
                found.update(f"{rel}::{name}" for name in starts(p.read_text(encoding="utf-8")))
    new = sorted(found - listed)
    assert not new, (
        "a program is started here. Can an agent write it, the folder it starts in, or a file it is given or finds there? "
        "Then start it in a jail (harness.runtime.sandbox) or confined (harness.runtime.untrusted); else say why not in WHY: "
        f"{new}")
    assert not sorted(listed - found), "no longer there: take it out of WHY"


def test_it_finds_each_way_of_starting_a_program():
    text = ("import subprocess\nimport subprocess as sp\nimport os\nfrom subprocess import Popen as P\n"
            "def a():\n    subprocess.run(['x'])\n"
            "def b():\n    sp.Popen(['x'])\n"
            "def c():\n    P(['x'])\n"
            "def d():\n    os.execvp('x', ['x'])\n"
            "def e(run=subprocess.run):\n    run(['x'])\n"
            "def f():\n    use(subprocess.check_output)\n"
            "def g(p: subprocess.Popen) -> subprocess.CompletedProcess:\n    raise subprocess.TimeoutExpired('x', 1)\n")
    assert starts(text) == {"a", "b", "c", "d", "e", "f"}
