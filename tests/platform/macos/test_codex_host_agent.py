# tests/platform/macos/test_codex_host_agent.py
# Purpose: Codex CLI as a catalog entry (a workflow's host agent step on entry "codex") in the
#   native Mac app: it is installed and run as the publisher-verified native Codex
#   (harness.subscription.native_codex), never the Linux toolchain's; its launch plan is the
#   Linux one but for what the Mac jail cannot give (no login shell, no terminal commands) and
#   what it needs there (Haskap's own interpreter for its helpers, macOS's certificate bundle);
#   the other places that start the pinned Codex either use the native one or refuse with a
#   plain reason. On Linux (native workflows off) nothing changes. Runs on Linux: the darwin
#   pieces are mocked, as the other tests here do.
# Used by: pytest.

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from adapters.codex_adapter import runner
from harness.entries import broker, install, registry
from harness.entries.contract import RunContext
from harness.subscription import native_codex

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="Codex as the native Mac app's host agent (on Linux and macOS; no Windows build is pinned)")

TOKEN = "hx-" + "a" * 32


def _settings(argv) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]


def _native(tmp_path: Path) -> dict:
    home = tmp_path / "native-bin"
    home.mkdir(exist_ok=True)
    binary = home / "codex"
    binary.touch()
    return {"binary": binary, "home": home, "version": native_codex.VERSION,
            "native_macos": True, "sha256": native_codex.BINARY_SHA256}


def _linux(tmp_path: Path) -> dict:
    home = tmp_path / "linux-bin"
    home.mkdir(exist_ok=True)
    binary = home / "codex"
    binary.touch()
    return {"binary": binary, "home": home, "version": "0.171.0"}


def _ctx(tmp_path: Path, install_dir: Path, asks: bool = True) -> RunContext:
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("Add a README.", encoding="utf-8")
    e = registry.get("codex")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=install_dir,
                      workspace=ws, outputs_dir=out, scratch=scratch, inputs={"task": task},
                      connection="api_key", model="openai/gpt-5.5",
                      proxy_port=broker.PROXY_PORT, proxy_token=TOKEN,
                      risk_socket=broker.RISK_INSIDE, asks=asks)


@pytest.fixture
def no_source(monkeypatch, tmp_path):
    # The pinned source's catalogue and bundled skills (fetched at install) are not what is
    # checked here.
    cat = tmp_path / "codex-models.json"
    cat.write_text('{"models": []}', encoding="utf-8")
    monkeypatch.setattr(runner, "models_catalogue", lambda *a, **k: (cat, ()))
    monkeypatch.setattr(runner.system_skills, "install", lambda source, skills: skills)


def _plan(tmp_path, *, mac: bool):
    found = _native(tmp_path) if mac else _linux(tmp_path)
    from harness.runtime import toolchains

    with patch.object(native_codex, "enabled", return_value=mac), \
            patch.object(native_codex, "installed", return_value=found if mac else None), \
            patch.object(toolchains, "codex", return_value=None if mac else found):
        return found, runner.RUNNER.prepare(_ctx(tmp_path, found["home"]))


# --- installation -------------------------------------------------------------------------

def test_on_a_mac_the_codex_entry_is_installed_as_the_native_codex(tmp_path):
    e = registry.get("codex")
    found = _native(tmp_path)
    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(native_codex, "installed", return_value=found), \
            patch.dict(install.BINARIES, {"codex": lambda: None}):
        assert install.installed(e) == found["home"]
    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(native_codex, "installed", return_value=None), \
            patch.dict(install.BINARIES, {"codex": lambda: _linux(tmp_path)}):
        # Never the Linux toolchain's in the Mac app, even where one is there.
        assert install.installed(e) is None
        why = install.not_installed(e)
        assert native_codex.VERSION in why and "Settings > System > Tools" in why
        assert "setup.sh" not in why and "installed as pinned" not in why


def test_off_a_mac_the_toolchain_decides_as_before(tmp_path):
    e = registry.get("codex")
    linux = _linux(tmp_path)
    with patch.object(native_codex, "enabled", return_value=False), \
            patch.object(native_codex, "installed") as nat, \
            patch.dict(install.BINARIES, {"codex": lambda: linux}):
        assert install.installed(e) == linux["home"]
        nat.assert_not_called()
    with patch.object(native_codex, "enabled", return_value=False), \
            patch.dict(install.BINARIES, {"codex": lambda: None}):
        assert install.installed(e) is None
        assert install.not_installed(e) == "Codex CLI is not installed as pinned"


def test_installing_codex_on_a_mac_installs_the_native_codex():
    from harness.runtime import toolchain_install

    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(native_codex, "install", return_value="native line") as nat, \
            patch.object(toolchain_install, "_install_package") as linux:
        assert toolchain_install.install_codex() == "native line"
        nat.assert_called_once()
        linux.assert_not_called()


def test_the_run_and_the_broker_give_the_plain_reason(tmp_path):
    from harness.entries import run as entry_run

    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(native_codex, "installed", return_value=None):
        b = broker.Broker(tmp_path / broker.SOCKET_NAME, private_tmp=tmp_path,
                          writable=[tmp_path])
        with pytest.raises(broker.Refused, match="verified native Codex"):
            b._launch({"entry": "codex", "plan": {"argv": ["/x"]}})
        task = tmp_path / "t.md"
        task.write_text("x", encoding="utf-8")
        with pytest.raises(entry_run.EntryRefused, match="verified native Codex"):
            entry_run.run_entry(
                "codex", "change", proxy_state=None, proxy_port=1, provider="openai",
                workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                scratch=tmp_path / "scratch", inputs={"task": task}, connection="chatgpt_sub",
                model="chatgpt/gpt-6-luna", checker=None, broker_path="", tmp=tmp_path)


# --- its launch plan ----------------------------------------------------------------------

@pytest.mark.usefixtures("no_source")
def test_on_a_mac_it_starts_the_native_codex_without_a_login_shell(tmp_path):
    found, plan = _plan(tmp_path, mac=True)
    assert plan.argv[0] == str(found["binary"])
    assert plan.ro[0] == found["home"]
    # macOS cannot be shown a passwd naming Haskap's shell: none is asked for or written.
    assert plan.login_shell is None
    assert not (tmp_path / "scratch" / runner.CONFINED_SHELL_DIR).exists()
    assert all(runner.CONFINED_SHELL_DIR not in str(p) for p in plan.sealed)
    got = _settings(plan.argv)
    # The Mac's settings come last, so nothing before them can turn them back.
    assert got[-len(runner.MAC_SETTINGS):] == list(runner.MAC_SETTINGS)
    assert "allow_login_shell=false" in got and "features.unified_exec_tty=false" in got
    # Its own sandbox stays off inside Haskap's (Seatbelt does not nest), as on Linux.
    assert 'sandbox_mode="danger-full-access"' in got and 'approval_policy="never"' in got
    # The grant never reaches a command, as on Linux.
    assert runner.command_env_exclude() in got
    assert plan.env[runner.KEY_ENV] == TOKEN


# Returns: The native helper that starts Haskap's own ``script`` in a jail, when it is built and
#   chosen (adapters/_shared/injail/helper_bin.py); "" when the script runs on Python.
def _helper(script: str) -> str:
    from adapters._shared.injail import helper_bin

    return helper_bin.binary(Path(helper_bin.__file__).with_name(script)) or ""


# Returns: How it starts the pre-tool hook ("<binary> "), or "".
def _native_start() -> str:
    import shlex

    native = _helper("pretooluse_hook.py")
    return shlex.quote(native) + " " if native else ""


@pytest.mark.usefixtures("no_source")
def test_on_a_mac_its_helpers_run_on_haskaps_interpreter(tmp_path):
    _found, plan = _plan(tmp_path, mac=True)
    got = _settings(plan.argv)
    py = str(Path(sys.executable).resolve())
    hooks = next(s for s in got if s.startswith("hooks.PreToolUse="))
    # (Started by Haskap's interpreter, or by the native helper when it is built: helper_bin.)
    assert (_native_start() or f"{py} -I ") in hooks and "/usr/bin/python3" not in hooks
    # Haskap's ask tool (every run that can ask the person).
    ask = _helper("haskap_ask_mcp.py") or py
    assert any(s.startswith("mcp_servers.") and s.endswith(f'.command="{ask}"') for s in got)
    assert not any(s.endswith('.command="/usr/bin/python3"') for s in got)


@pytest.mark.usefixtures("no_source")
def test_on_a_mac_it_checks_certificates_against_macos_bundle(tmp_path):
    with patch.dict(os.environ, {"SSL_CERT_DIR": "/somewhere"}):
        _found, plan = _plan(tmp_path, mac=True)
    for k, v in native_codex.TLS_ENVIRONMENT.items():
        assert plan.env[k] == v == "/private/etc/ssl/cert.pem"
    assert "SSL_CERT_DIR" not in plan.env


@pytest.mark.usefixtures("no_source")
def test_on_linux_its_plan_is_unchanged(tmp_path):
    found, plan = _plan(tmp_path, mac=False)
    # (Its own runs on Linux go through Haskap's driver, which starts that binary.)
    assert str(found["binary"]) in plan.argv
    assert plan.login_shell is not None and plan.login_shell.name == "bash"
    assert plan.login_shell.parent in plan.sealed
    got = _settings(plan.argv)
    for s in runner.MAC_SETTINGS:
        assert s not in got
    assert (_native_start() or "/usr/bin/python3 -I ") in next(
        s for s in got if s.startswith("hooks.PreToolUse="))
    ask = _helper("haskap_ask_mcp.py") or "/usr/bin/python3"
    assert any(s.endswith(f'.command="{ask}"') for s in got)
    for k in native_codex.TLS_ENVIRONMENT:
        assert k not in plan.env


def test_on_a_mac_a_missing_native_codex_stops_prepare(tmp_path):
    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(native_codex, "installed", return_value=None), \
            pytest.raises(ValueError, match="not installed"):
        runner.RUNNER.prepare(_ctx(tmp_path, tmp_path))


# --- the other places that start the pinned Codex -----------------------------------------

def test_a_packs_nested_codex_is_refused_on_a_mac_with_its_reason(tmp_path):
    pack = next((e for e in registry.entries().values() if e.manifest.pack is not None
                 and "codex" in e.manifest.pack.clients), None)
    if pack is None:
        pytest.skip("no listed pack starts a nested Codex")
    with patch.object(native_codex, "enabled", return_value=True), \
            pytest.raises(broker.Refused, match="nested Codex.*macOS"):
        broker._codex_client_mounts(pack, None, {}, tmp_path / "home")


def test_the_gateway_says_why_before_anything_starts():
    from harness.haskap_agents import gateway
    from harness.runtime import toolchains

    route = next((r for r in ("openai", "openrouter") if gateway.host_entry(r) == gateway.CODEX
                  and not gateway.refusal(r).startswith(r)), None)
    if route is None:
        pytest.skip("no Codex-hosted route here")
    with patch.object(native_codex, "enabled", return_value=True), \
            patch.object(toolchains, "codex", return_value=None):
        why = gateway.refusal(route)
    if "rules" in why or "speaks neither" in why:
        pytest.skip(f"{route} is refused before its host is checked: {why}")
    assert "native Codex runtime" in why and "setup.sh" not in why


def test_an_extracted_codex_agent_is_refused_on_a_mac_with_its_reason():
    from types import SimpleNamespace

    from harness.host import extracted

    host = SimpleNamespace(agent=SimpleNamespace(meta={"settings": {"apply_patch_program": ""}}))
    with patch.object(native_codex, "enabled", return_value=True), \
            pytest.raises(ValueError, match=f"native Codex {native_codex.VERSION}"):
        extracted.Runner._responses(host, None, None)


def test_wire_fidelity_cases_are_refused_on_a_mac():
    pytest.importorskip("jinja2")
    from harness.extract import fidelity

    with patch.object(native_codex, "enabled", return_value=True), \
            pytest.raises(ValueError, match="run them on Linux"):
        fidelity.run_wire_case(None, None, {}, None, Path("/nonexistent"))


