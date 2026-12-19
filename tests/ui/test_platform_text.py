# tests/ui/test_platform_text.py
# The native Mac app says what the Mac offers instead of Linux setup commands
# (harness.ui.platform_text); Linux keeps its own text.
from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.ui import platform_text, setup_routes

ROOT = Path(__file__).resolve().parents[2]
LINUX_ONLY = re.compile(r"setup\.sh|sudo apt|apt-get|execution computer|computer that runs Haskap")


def _help_paragraphs_with_setup_sh() -> list[str]:
    html = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    block = html[html.index("const HELP = ["):html.index("// The paragraphs of Help question x")]
    # A question with desk paragraphs (Using a terminal) shows those behind every desktop app,
    # the Mac app included (index.html helpParas), never its source-checkout steps.
    block = "".join(q for q in block.split("\n  {id: '") if "desk: [" not in q)
    return [m.group(1) for m in re.finditer(r"'((?:[^'\\]|\\.)*setup\.sh(?:[^'\\]|\\.)*)'", block)]


def _backend_messages() -> list[str]:
    from harness.documents import runtime as doc_runtime
    from harness.providers import connections

    return [*setup_routes.REFUSED.values(), doc_runtime.MISSING, *connections.INSTALL.values(),
            "There is no owner to recover: run ./setup.sh to set Haskap up.",
            ("Setup is complete: the owner signs in with their email address and password. To set "
            "a new password (or recover access), run ./setup.sh recover-owner."),
            ("The mail settings are repaired on the computer that runs Haskap: ./setup.sh "
            "recover-owner."),
            "Kimi sign-in needs the Kimi Code CLI on this computer; run ./setup.sh install kimi-code.",
            "The GLM Coding Plan needs Claude Code on this computer; run ./setup.sh install claude-code.",
            ("the Claude subscription needs Claude Code 2.1.311 on the execution computer. Run "
            "./setup.sh install claude-code there"),
            "the Codex runtime is not installed: run `./setup.sh install codex`",
            "Document readers: broken (why). ./setup.sh install documents installs them again.",
            "./setup.sh install documents",
            "Install git (Ubuntu or Debian: sudo apt install git).",
            "Not installed yet: ./setup.sh installs it (a run that failed is retried).",
            "No owner is set up yet: ./setup.sh opens the owner's setup in the browser.",
            "The owner has no password: run ./setup.sh recover-owner.",
            "uv is not installed: ./setup.sh installs it",
            "Run commands needs bubblewrap on this computer. Run ./setup.sh.",
            ("Bubblewrap (bwrap) is not installed, so the Kimi Code CLI cannot be kept in a sandbox "
            "of its own."),
            "bubblewrap is not installed, and a browser session needs it",
            "Haskap did not answer. On this computer, ./setup.sh status says whether it is running."]


@pytest.mark.parametrize("text", _backend_messages() + _help_paragraphs_with_setup_sh())
def test_mac_wording_leaves_no_linux_instruction(text):
    said = platform_text.mac_text(text)
    assert not LINUX_ONLY.search(said), said
    assert said.strip()


def test_help_paragraphs_were_found():
    # The HELP extraction above must keep finding the provider/owner/tools paragraphs.
    assert len(_help_paragraphs_with_setup_sh()) >= 6


def test_setup_link_wording_names_the_real_mac_menu():
    said = platform_text.mac_text(setup_routes.REFUSED["setup_closed"])
    assert "Backend > Stop backend" in said and "Backend > Start / reconnect" in said
    said = platform_text.mac_text(setup_routes.REFUSED["remote"])
    assert said == "Setup works only in the Haskap app on this Mac."


def test_owner_recovery_is_said_unavailable_never_promised():
    said = platform_text.mac_text("The owner has no password: run ./setup.sh recover-owner.")
    assert "not available in the Mac app" in said


def test_sandbox_names_are_said_as_the_mac_has_them():
    for text in ["Landlock and bubblewrap (harness.runtime.confine, sandbox)",
                 "Landlock writes only in its copy", "bubblewrap"]:
        said = platform_text.mac_text(text)
        assert "Landlock" not in said and "bubblewrap" not in said, said


def test_linux_keeps_its_text(monkeypatch):
    monkeypatch.setattr(platform_text.sys, "platform", "linux")
    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    assert not platform_text.native_mac()
    assert platform_text.install_hint("claude-code") == {
        "action": "setup-sh", "text": "./setup.sh install claude-code"}


def test_native_mac_needs_both_darwin_and_the_launcher_flag(monkeypatch):
    monkeypatch.setattr(platform_text.sys, "platform", "darwin")
    monkeypatch.delenv("HASKAP_NATIVE_DESKTOP", raising=False)
    assert not platform_text.native_mac()
    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    assert platform_text.native_mac()
    hint = platform_text.install_hint("codex")
    assert hint["action"] == "install-official-cli" and "setup.sh" not in hint["text"]
    assert platform_text.install_hint("kimi-code")["action"] == "app-install"


def test_localize_rewrites_values_never_keys():
    value = {"./setup.sh": ["run ./setup.sh install codex", 3, None],
             "nested": {"why": "on this computer"}}
    out = platform_text.localize(value)
    assert "./setup.sh" in out
    assert "setup.sh" not in out["./setup.sh"][0]
    assert out["./setup.sh"][1:] == [3, None]
    assert out["nested"]["why"] == "on this Mac"


def test_wording_patterns_are_portable_to_javascript():
    # The page compiles each pattern with RegExp(p, 'g'): no Python-only syntax.
    for pattern, replacement in platform_text.client_wording():
        assert not re.search(r"\(\?P|\(\?<[=!]?|\\A|\\Z|\(\?[aiLmsux]", pattern), pattern
        assert "$" not in replacement and "\\" not in replacement


def test_mac_provider_cards_say_no_setup_sh(monkeypatch):
    from harness.providers import connections

    monkeypatch.setattr(platform_text, "native_mac", lambda: True)
    cards = connections.cards()
    routes = {r["id"]: r for c in cards for r in c["routes"]}
    for route in routes.values():
        runtime = route.get("runtime") or {}
        assert "setup.sh" not in runtime.get("install_hint", ""), route["id"]
        assert "setup.sh" not in str(route.get("reason") or ""), route["id"]
        if runtime:
            assert runtime["mac_reason"] and "setup.sh" not in runtime["mac_reason"]
    signin = routes["claude-code"]["signin"]
    assert signin["terminal"] == "" and "Mac accounts" in signin["relay_reason"]


def test_linux_provider_cards_keep_setup_sh(monkeypatch):
    from harness.providers import connections

    monkeypatch.setattr(platform_text, "native_mac", lambda: False)
    routes = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    runtime = routes["chatgpt"].get("runtime") or {}
    if not runtime.get("installed", True):
        assert runtime["install_hint"] == "./setup.sh install codex"
    assert "mac_reason" not in runtime


def test_mac_claude_install_text_names_the_exact_required_version(monkeypatch):
    from harness.subscription import native_claude

    monkeypatch.setattr(platform_text, "native_mac", lambda: True)
    for component in ("claude-code",):
        said = platform_text.install_hint(component)["text"]
        assert native_claude.SUPPORTED_VERSION in said and "setup.sh" not in said
    # The GLM card installs the same Claude Code; Linux text stays version-free.
    assert native_claude.SUPPORTED_VERSION in platform_text.mac_text("./setup.sh install claude-code")


def test_mac_cards_for_claude_and_glm_name_the_version(monkeypatch):
    from harness.providers import connections
    from harness.subscription import native_claude

    monkeypatch.setattr(platform_text, "native_mac", lambda: True)
    routes = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    for rid in ("claude-code", "glm-coding"):
        rt = routes[rid].get("runtime") or {}
        if rt.get("installed") is False:
            assert native_claude.SUPPORTED_VERSION in rt["mac_reason"], rid


def test_compute_and_execution_computer_say_this_mac():
    for text, want in [("This PC", "This Mac"),
                       ("This PC already fits within the current per-run limits.",
                        "This Mac already fits within the current per-run limits."),
                       ("Raising limits cannot add a GPU to this PC.",
                        "Raising limits cannot add a GPU to this Mac."),
                       ("Only This PC has editable per-run limits.",
                        "Only This Mac has editable per-run limits."),
                       ("System checks are available on the execution computer only.",
                        "System checks are available on this Mac only."),
                       (("Installation checks verify the files, dependencies and sandbox on the "
                        "execution computer."),
                        "Installation checks verify the files, dependencies and sandbox on this Mac.")]:
        assert platform_text.mac_text(text) == want
    out = platform_text.localize({"name": "This PC", "label": "This PC", "id": "local"})
    assert out == {"name": "This Mac", "label": "This Mac", "id": "local"}
    assert platform_text.localize("no pc here, only PCs") == "no pc here, only PCs"


def test_linux_and_container_pages_keep_their_text():
    html = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    # Every Mac-only branch in the page is behind nativeMac(); the Linux text is still there.
    assert "on {host} or through the HTTPS gateway" in html
    # "How access works" (a pop-up since the Settings rebuild, cf143f62) names the terminal's
    # session commands, each as code.
    # (One sentence for translation, harness.ui.words: each command goes where it names it.)
    assert "T('In the Haskap folder on {host}, {list} and {revoke} do the same from a terminal.'" in html
    assert "cmds = {list: '.venv/bin/harness access sessions list', revoke: 'revoke'}" in html
    assert "On the computer that runs Haskap, run ./setup.sh in the Haskap folder" in html
    for source in ("harness/compute/resources.py",):
        assert "This PC" in (ROOT / source).read_text(encoding="utf-8")


def test_mac_access_and_setup_fallback_text_is_branched_on_the_mac():
    html = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    # "How access works" (accessHow, the Settings rebuild's pop-up, cf143f62): the Mac's words
    # first, behind nativeMac(); the gateway, the sign-out refusal and the terminal's session
    # commands only off the Mac.
    intro = html[html.index("function accessHow()"):html.index("function settingsLoader")]
    assert intro.index("nativeMac()") < intro.index("HTTPS gateway")
    assert "Haskap window" in intro.split("HTTPS gateway")[0]
    assert intro.index("nativeMac()") < intro.index("A browser you sign out is refused on its next request.")
    assert intro.index("if (!nativeMac())") < intro.index("access sessions list")
    fallback = html[html.index("Quit Haskap and open it again"):][:300]
    assert "new setup link" in fallback
    assert html.index("nativeMac()\n    ? T('Quit Haskap") < html.index("On the computer that runs Haskap, run ./setup.sh in the Haskap folder")


def test_mac_missing_program_hints_do_not_say_choose_install_for_git_or_ssh(monkeypatch):
    from harness import desktop_host
    from harness.machines import capabilities
    from harness.runtime import app_install

    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    monkeypatch.setattr(desktop_host.sys, "platform", "darwin")
    git = capabilities.setup_hint("git")
    assert "xcode-select --install" in git and "choose Install" not in git
    for m in ("node", "documents"):
        if m in capabilities.SETUP and m in app_install.APP_COMPONENTS:
            assert "choose Install for it in Settings > System > Tools on this Mac" in \
                capabilities.setup_hint(m)
    # Linux keeps its text.
    monkeypatch.delenv("HASKAP_NATIVE_DESKTOP")
    assert capabilities.setup_hint("git") == capabilities.SETUP["git"]


def test_windows_git_steps_name_git_for_windows_in_the_persons_language(monkeypatch):
    import sys

    from harness import install
    from harness.machines import capabilities
    from harness.runtime import host_git, language, own_git

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(own_git, "binary", lambda: None)
    monkeypatch.setattr(own_git, "declared", lambda: {"version": "2.53.0"})
    monkeypatch.setattr(language, "current", lambda: "en")
    # No git at all: Git for Windows in Program Files, never apt or Apple's tools.
    monkeypatch.setattr(host_git, "on_path", lambda: (_ for _ in ()).throw(FileNotFoundError()))
    missing = install._git()
    assert missing.state == "missing" and missing.detail == install.windows_git()
    assert "Git for Windows" in missing.detail and "Program Files" in missing.detail
    assert not LINUX_ONLY.search(missing.detail) and "xcode-select" not in missing.detail
    assert capabilities.setup_hint("git") == install.windows_git()
    # Too old: the version it has and the current Git for Windows, not ./setup.sh's own build.
    monkeypatch.setattr(host_git, "on_path", lambda: "C:/Program Files/Git/cmd/git.exe")
    monkeypatch.setattr(host_git, "version_problem", lambda path: "too old")
    monkeypatch.setattr(host_git, "version_text", lambda path: "2.20.1.windows.1")
    old = install._git()
    assert old.state == "missing" and not old.installable and old.version == "2.20.1.windows.1"
    assert old.detail.startswith("Git for Windows 2.20.1.windows.1 is older than Haskap needs")
    assert not LINUX_ONLY.search(old.detail)
    # Both in the person's language.
    monkeypatch.setattr(language, "current", lambda: "fr")
    assert install.windows_git().startswith("Installez Git for Windows")
    assert install._git().detail.startswith("Git for Windows 2.20.1.windows.1 est plus ancien")
    # A Linux host keeps apt's words.
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(language, "current", lambda: "en")
    monkeypatch.delenv("HASKAP_NATIVE_DESKTOP", raising=False)
    monkeypatch.delenv("HASKAP_DESKTOP_CONTAINER", raising=False)
    assert capabilities.setup_hint("git") == capabilities.SETUP["git"]


def test_other_claude_code_is_named_without_running_it(monkeypatch, tmp_path):
    from harness.subscription import native_claude

    versions = tmp_path / ".local/share/claude/versions"
    versions.mkdir(parents=True)
    real = versions / "2.1.330"
    real.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")   # would fail the check if it were run
    real.chmod(0o755)
    (tmp_path / ".local/bin").mkdir(parents=True)
    (tmp_path / ".local/bin/claude").symlink_to(real)
    monkeypatch.setattr(native_claude.sys, "platform", "darwin")
    monkeypatch.setattr(native_claude.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(native_claude, "_check", lambda p: None)
    other = native_claude.other_install()
    assert other == {"path": str(tmp_path / ".local/bin/claude"), "version": "2.1.330"}
    said = native_claude.other_words(other)
    assert "2.1.330" in said and native_claude.SUPPORTED_VERSION in said
    assert "administrator" in said and "setup.sh" not in said
    # Not a versions link: no version is made up.
    (tmp_path / ".local/bin/claude").unlink()
    (tmp_path / ".local/bin/claude").write_text("x", encoding="utf-8")
    (tmp_path / ".local/bin/claude").chmod(0o755)
    assert native_claude.other_install()["version"] == ""
    assert native_claude.other_words(native_claude.other_install()).startswith("A different")


def test_mac_claude_card_names_the_other_version(monkeypatch):
    from harness.providers import connections
    from harness.subscription import native_claude

    monkeypatch.setattr(platform_text, "native_mac", lambda: True)
    monkeypatch.setattr(native_claude, "other_install",
                        lambda: {"path": "/Users/x/.local/bin/claude", "version": "2.1.330"})
    routes = {r["id"]: r for c in connections.cards() for r in c["routes"]}
    rt = routes["claude-code"].get("runtime") or {}
    if rt.get("installed") is False:
        assert "2.1.330" in rt["mac_reason"] and rt["install_action"] == "install-official-cli"


def test_claude_card_offers_the_install_instead_of_a_dead_button():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text(encoding="utf-8")
    body = page[page.index("function claudeActions("):page.index("function claudeTerminal(")]
    assert "rt.install_action === 'install-official-cli'" in body
    assert "appInstallControl({id: 'claude-code'}" in body


# The Mac wording of every page text reads whole: no "a macOS sandbox sandbox" (a machine's
# bubblewrap sandbox stays one: machines are Linux), no code span cut so its closing backtick or
# arguments are left behind, and a fenced code block (what a terminal shows) left as it is.
def test_the_mac_wording_of_every_page_text_reads_whole():
    from harness.ui import words

    for text in words.page_keys()[0]:
        mac = platform_text.mac_text(text)
        if mac == text:
            continue
        assert "sandbox sandbox" not in mac, mac
        assert mac.count("`") % 2 == 0, mac
        assert not re.search(r"\(Backend > Start / reconnect\) (?:install|--help|status|stop)\b", mac), mac
        assert re.findall(r"```[\s\S]*?```", mac) == re.findall(r"```[\s\S]*?```", text), mac
    assert platform_text.mac_text("Install it with `./setup.sh install copilot`.") \
        == "Install it in Settings > System > Tools on this Mac."
    assert platform_text.mac_text("Haskap’s bubblewrap sandbox on the machine") \
        == "Haskap’s bubblewrap sandbox on the machine"
