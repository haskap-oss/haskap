# tests/entries/test_contract_shared.py
# Purpose: Checks what every adapter shares: the model environment pointing an entry's
#   client at the proxy (grant token, never a provider key), output collection by kind
#   (missing, empty, outside its folder, valid), and the risky-command round trip from
#   the in-jail client to the supervisor's RiskChecker, failing closed when anything is
#   wrong.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import socket
from pathlib import Path

import yaml

from adapters._shared import model_env, outputs
from adapters._shared.injail import risk_client
from harness.entries import registry, risk_service, upstream
from harness.entries.contract import RunContext
from harness.runtime import risk_checker
from tests.entries.test_manifest_and_registry import COMMIT, _m


def _entry(tmp_path: Path, **changes):
    data = _m(**changes)
    ad = tmp_path / "co" / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    (ad.parent / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    (ad / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    src = tmp_path / "co" / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "x.py").write_text("x = 1\n", encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    return registry.entries(tmp_path / "co")["echo-agent"]


def _ctx(tmp_path: Path, entry, **kw) -> RunContext:
    for d in ("ws", "out", "scratch", "inst"):
        (tmp_path / d).mkdir(exist_ok=True)
    base = {"entry": entry, "entry_point": entry.manifest.entry_points[0],
            "install_dir": tmp_path / "inst", "workspace": tmp_path / "ws",
            "outputs_dir": tmp_path / "out", "scratch": tmp_path / "scratch", "inputs": {},
            "connection": "api_key", "model": "openai/gpt-x", "proxy_port": 3128,
            "proxy_token": "hx-token"}
    base.update(kw)
    return RunContext(**base)


def test_model_env_points_the_client_at_the_proxy_with_the_grant(tmp_path):
    e = _entry(tmp_path)
    env = model_env.for_manifest(_ctx(tmp_path, e))
    assert env == {"OPENAI_BASE_URL": "http://127.0.0.1:3128", "OPENAI_API_KEY": "hx-token"}


def test_litellm_model_names():
    class C:
        model = "openai/gpt-x"

    assert model_env.litellm_model(C, "openai_chat") == "openai/gpt-x"
    C.model = "anthropic/claude-y"
    assert model_env.litellm_model(C, "anthropic_messages") == "anthropic/claude-y"


def test_outputs_found_valid_and_hashed(tmp_path):
    e = _entry(tmp_path)
    ctx = _ctx(tmp_path, e)
    (ctx.outputs_dir / "report.md").write_text("# Done\n", encoding="utf-8")
    found, problems = outputs.collect(ctx)
    assert problems == ()
    assert [(o.name, o.kind) for o in found] == [("report", "report")]
    assert len(found[0].sha256) == 64


def test_missing_and_empty_outputs_are_problems(tmp_path):
    e = _entry(tmp_path)
    ctx = _ctx(tmp_path, e)
    assert outputs.collect(ctx) == ((), ("report: not produced",))
    (ctx.outputs_dir / "report.md").write_text("", encoding="utf-8")
    found, problems = outputs.collect(ctx)
    assert found == () and "empty" in problems[0]


def test_an_output_linking_outside_its_folder_is_not_taken(tmp_path):
    e = _entry(tmp_path)
    ctx = _ctx(tmp_path, e)
    secret = tmp_path / "secret.md"
    secret.write_text("# not yours\n", encoding="utf-8")
    (ctx.outputs_dir / "report.md").symlink_to(secret)
    found, problems = outputs.collect(ctx)
    assert found == ()
    assert problems


class _Checker:
    def __init__(self, allow: bool):
        self.allow = allow
        self.seen: list[str] = []

    async def check(self, action, **kw):
        self.seen.append(action.command)
        return risk_checker.Decision(self.allow, "ok" if self.allow else "too risky")


def test_risk_round_trip_allows_and_blocks(tmp_path):
    for allow in (True, False):
        checker = _Checker(allow)
        with risk_service.serve(checker, agent="echo-agent") as path:
            got = risk_client.ask("rm -rf build", "/w", path=str(path))
        assert got == (allow, "ok" if allow else "too risky")
        assert checker.seen == ["rm -rf build"]


def test_risk_client_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv(risk_client.ENV, raising=False)
    assert risk_client.ask("ls")[0] is False
    assert risk_client.ask("ls", path=str(tmp_path / "nothing.sock"))[0] is False

    class Broken:
        async def check(self, action, **kw):
            raise RuntimeError("boom")

    with risk_service.serve(Broken(), agent="e") as path:
        allowed, reason = risk_client.ask("ls", path=str(path))
    assert allowed is False and "failed" in reason


def test_risk_service_refuses_an_empty_request(tmp_path):
    with (risk_service.serve(_Checker(True), agent="e") as path,
          socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s):
        s.connect(str(path))
        s.sendall(b"{}\n")
        data = s.recv(4096)
    assert b'"allowed": false' in data
