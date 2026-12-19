# tests/installation/test_bundle_not_checkout.py
# Purpose: A copy of Haskap inside an app bundle (the Mac app's Resources/Haskap) is never
#   taken for a checkout, so no data folder is made inside the signed bundle; and the
#   ChatGPT route's preflight accepts the verified native Codex on a Mac.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

from harness import paths


def test_a_copy_inside_an_app_bundle_is_not_a_checkout(tmp_path, monkeypatch):
    root = tmp_path / "Haskap OSS.app" / "Contents" / "Resources" / "Haskap"
    root.mkdir(parents=True)
    (root / "setup.sh").write_text("", encoding="utf-8")
    (root / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "harness_root", lambda: root)
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.delenv(paths.LAYOUT_ENV, raising=False)
    assert paths.checkout_root() is None
    assert paths.layout() == "xdg"
    plain = tmp_path / "haskap"
    plain.mkdir()
    (plain / "setup.sh").write_text("", encoding="utf-8")
    (plain / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(paths, "harness_root", lambda: plain)
    assert paths.checkout_root() == plain


def test_the_chatgpt_route_accepts_the_native_codex_on_a_mac(monkeypatch):
    from harness.providers import route_policy
    from harness.runtime import toolchains
    from harness.subscription import broker, native_codex

    monkeypatch.setattr(route_policy, "reason", lambda *a, **k: "")
    monkeypatch.setattr(toolchains, "codex", lambda: None)
    monkeypatch.setattr(native_codex, "enabled", lambda: True)
    monkeypatch.setattr(native_codex, "installed", lambda: {"binary": Path("/x/codex")})
    assert broker._route_refusal("chatgpt") == ""
    monkeypatch.setattr(native_codex, "installed", lambda: None)
    assert "native Codex" in broker._route_refusal("chatgpt")
    monkeypatch.setattr(native_codex, "enabled", lambda: False)
    assert "Codex runtime is not installed" in broker._route_refusal("chatgpt")
