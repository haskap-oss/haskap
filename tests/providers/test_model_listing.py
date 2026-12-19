# tests/providers/test_model_listing.py
# Purpose: Checks the proxy's model listing (GET /v1/models): on a grant that has the run's
#   model (Grant.model, set by harness.entries.run) it answers that model alone, with the window
#   and output limit Haskap uses for it, under OpenAI's fields and the ones Roo Code CLI's model
#   list reads (context_window, max_tokens...), sending nothing upstream; a grant without a
#   model, or none, is answered as before (not found).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import urllib.error
import urllib.request

from harness.runtime import proxy as proxy_mod


def _get(base: str, token: str, path: str):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None


def test_the_runs_model_is_listed_with_its_limits(tmp_path, monkeypatch):
    from harness.catalog import capabilities

    monkeypatch.setattr(capabilities, "limits", lambda route, model, level=None: {
        "context": 262144, "max_output": 32768} if (route, model) == ("kimi", "kimi-k2.6")
        else None)
    p = proxy_mod.Proxy({}, log_path=tmp_path / "proxy.jsonl", run_id="run-l").start()
    try:
        token, gid = p.state.mint(role="entry:roo-cli", entry_id="roo-cli", call_id="call-l",
                                  adapter="kimi")
        bare, _ = p.state.mint(role="entry:roo-cli", entry_id="roo-cli", call_id="call-l",
                               adapter="kimi")
        assert p.state.set_model(gid, "kimi/kimi-k2.6")
        code, doc = _get(p.base_url, token, "/v1/models")
        none, _ = _get(p.base_url, bare, "/v1/models")
        nobody, _ = _get(p.base_url, "hx-" + "x" * 32, "/v1/models")
    finally:
        p.stop()
    assert code == 200 and doc["object"] == "list"
    (row,) = doc["data"]
    assert row["id"] == "kimi-k2.6" and row["object"] == "model"
    assert row["context_window"] == 262144 and row["max_tokens"] == 32768
    assert row["type"] == "language" and row["pricing"] == {"input": "0", "output": "0"}
    assert none == 404 and nobody == 404


# Roo Code CLI's own schema for its model list (packages/types/src/providers/roo.ts) takes the row.
def test_the_row_has_every_field_roos_model_list_requires():
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "catalog_upstream" / "roo-cli" / "packages" /
           "types" / "src" / "providers" / "roo.ts").read_text(encoding="utf-8")
    schema = src.split("export const RooModelSchema = z.object({", 1)[1].split("})", 1)[0]
    required = {m.group(1) for m in re.finditer(r"^\s*(\w+): z\.(?!.*optional\(\)).*$", schema,
                                                re.MULTILINE)}
    g = proxy_mod.Grant(grant_id="g", role="entry:roo-cli", adapter="openai", model="openai/gpt-5")
    row = proxy_mod.model_row(g)
    assert required and required <= set(row), required - set(row)


# The row carries the model's vision and reasoning as Roo reads them (src/api/providers/fetchers/
# roo.ts: tags.includes("vision"/"reasoning")), from Haskap's capability registry, so a model that
# can see images or reason is not served as a text-only default.
def test_the_row_tags_vision_and_reasoning_from_the_registry(monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class _Cap:
        caps: frozenset
        reasoning: str

    from harness.catalog import capabilities

    monkeypatch.setattr(capabilities, "capability",
                        lambda route, model: _Cap(frozenset({"vision", "tool_calls"}), "in_output"))
    g = proxy_mod.Grant(grant_id="g", role="entry:roo-cli", adapter="openai", model="openai/gpt-5")
    assert set(proxy_mod.model_row(g)["tags"]) == {"vision", "reasoning"}
    monkeypatch.setattr(capabilities, "capability",
                        lambda route, model: _Cap(frozenset({"tool_calls"}), "none"))
    assert proxy_mod.model_row(g)["tags"] == []
