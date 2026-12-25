# tests/ui/test_loading_look.py
# Purpose: Keeps every wait in Haskap's page looking the same: Haskap's two turning arcs, never bare words or a
#   spinner of its own. Reads the page's source: a waiting text (T('…') ending in "…") must go through one of the
#   shared helpers of index.html (uiSay, uiButtonWait, uiWorkingLine, uiLogoLoader, uiAreaLoader, uiWait), or be
#   one of the few named below that are no wait (a menu item, a placeholder, a tooltip). What it looks like in a
#   real browser is tests/ui/test_loading_look_ui.py's.
# Used by: pytest.
"""The shared loading look, kept by reading the page's source."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "harness" / "ui"

# The helpers that draw a wait, in any file.
HELPERS = {"uiSay", "uiButtonWait", "uiWorkingLine", "uiLogoLoader", "uiAreaLoader", "uiWait", "setTag"}

# A file's own functions that hand their words to one of those.
PASS_ON = {
    "before_merge.js": {"text"},
    "local_models.js": {"act"},
    "paid_search.js": {"tell"},
    "theme_wizard.js": {"step", "done"},
    "voice.js": {"say"},
    "voice_call.js": {"wait"},
    "voice_settings.js": {"act"},
}

# Waiting texts put in a variable first, which a helper then draws in the same file.
BY_NAME = {
    "app_install.js": {"Installing…"},
    "catalog.js": {"Waiting to install {name} ({n} in line)…", "Waiting to install {name}…", "Installing {name}…"},
    "custom_entries.js": {"Haskap is working on it…"},
    "native_macos.js": {"Checking your connected accounts…"},
    "updates.js": {"Downloading update…", "Checking the update…"},
    "voice.js": {"Getting voice ready…"},
    "voice_settings.js": {
        "Downloading {name} ({size})…", "Cancelling the download of {name}…", "Switching to {name}…",
        "Deleting {name}…", "Switching the noise filter to {name}…"},
}

# No wait, or one that already moves: each with why. Add to it only what is one of these.
ALLOWED = {
    # Placeholders and examples in a field.
    "index.html": {
        "github_pat_… or ghp_…", "filter repositories…", "A new idea, a small fix, a big what if…",
        "Choose your plan…",                      # a native choice
        "Stopping…", "Stopping this turn…",       # the send button's name and tooltip (an icon)
        "Uploading…", "Reading…"},                # drawn with the arcs by drawFiles, on the file itself
    "help_chat.js": {"Ask about Haskap…"},
    "theme_wizard.js": {"A new idea, a small fix, a big what if…"},
    "voice_call.js": {"Type while the call goes on…", "Thinking…"},   # a field; a member's state on its tile
    "composer.js": {"Listening…", "Getting voice ready…"},            # the box's placeholder; tooltips
    "native_macos.js": {"A new idea, a small fix, a big what if…", "Write a message…", "Waiting for {name}…"},
    # Menu items and buttons that open something.
    "projects.js": {"New project…"},
    "defaults.js": {"Restore…"},
    "trash.js": {"Custom…"},
    "machines.js": {"Continue the setup…", "Set up the Linux VM…"},
    "myagents.js": {"Run at set times…", "Run before merging…"},
    # A pop-up's title over the loader.
    "language.js": {"Restarting Haskap in {language}…"},
    # Agents at work, which have their own live marks.
    "conversation_run.js": {"Haskap is checking what came out…", "{step} is working…"},
    "new_planner.js": {"Thinking…", "Writing its reply…"},
}

# The map of your machines draws its own first screen (tests/ui has its own tests of it).
OWN = {"machine_map.js"}

# A text ending in "…": T('Saving…') or T('Installing {name}…', {name}).
WAIT = re.compile(r"\bT\((['\"`])((?:\\.|(?!\1).)*?(?:…|\.\.\.))\1")


# Returns: the page's source files.
def _sources():
    return [p for p in [UI / "index.html", *sorted((UI / "page").glob("*.js"))] if p.name not in OWN]


# Returns: the names of the calls that hold position at of a line of source, innermost first.
def _calls(line, at):
    out, depth = [], 0
    for i in range(at - 1, -1, -1):
        if line[i] == ")":
            depth += 1
        elif line[i] == "(":
            if depth:
                depth -= 1
            else:
                name = re.search(r"([\w$]+)\s*$", line[:i])
                out.append(name.group(1) if name else "")
    return out


# Returns: the waiting texts of source text (file name's) that no shared helper draws: [(words, line number)].
def _bare(name, text):
    drawn = HELPERS | PASS_ON.get(name, set())
    return [(m.group(2), n) for n, line in enumerate(text.split("\n"), 1) if not line.lstrip().startswith("//")
            for m in WAIT.finditer(line) if not drawn & set(_calls(line, m.start()))]


# Every waiting text of the page is drawn by a shared helper, or is named above.
def test_every_wait_goes_through_the_shared_animation():
    bare = [f"{p.name}:{n}: {words}" for p in _sources() for words, n in _bare(p.name, p.read_text(encoding="utf-8"))
            if words not in ALLOWED.get(p.name, set()) | BY_NAME.get(p.name, set())]
    assert not bare, ("These waits show bare words. Use uiSay(node, words) for a line, uiButtonWait(button, words) for a "
                      "button, uiAreaLoader() or uiWait(parent, promise) for an area (harness/ui/index.html):\n" + "\n".join(bare))


# The scan sees a bare wait however it is written, and leaves a drawn one alone.
def test_the_scan_catches_bare_words():
    for line in ("msg.textContent = T('Saving…');", "box.append(el('p', 'dim', T('Installing {name}…', {name})));",
                 "b.textContent = busy ? T('Asking…') : T('Ask');"):
        assert _bare("x.js", line), line
    for line in ("uiSay(msg, T('Saving…'));", "uiButtonWait(b, busy ? T('Asking…') : T('Ask'));", "// T('Saving…')"):
        assert not _bare("x.js", line), line


# The names above are still in their files (none is left behind when its text goes).
def test_the_lists_name_what_is_there():
    texts = {p.name: p.read_text(encoding="utf-8") for p in _sources()}
    for listed in (ALLOWED, BY_NAME):
        for name, words in listed.items():
            assert not [w for w in words if w not in texts[name]], name
    for name, calls in PASS_ON.items():
        assert not [c for c in calls if not re.search(rf"\b{c}\b\s*(=|\()", texts[name])], name


# No page part draws a spinner of its own: what turns round for ever is index.html's two arcs.
def test_no_other_spinner():
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        spins = set(re.findall(r"@keyframes ([\w-]+)\s*\{\s*(?:from\s*\{[^}]*\}\s*)?to\s*\{\s*transform:\s*rotate\(-?360deg\)", text))
        assert spins <= ({"ui-arc-spin", "ui-arc-back"} if path.name == "index.html" else set()), path.name


# The frames of a run's model and PDF, and the desktop app's first screens, have no bare "Loading…" either.
def test_frames_and_desktop_say_no_bare_loading():
    for path in [*UI.glob("*_frame/index.html"), *(ROOT / "desktop" / "electron" / "startup").glob("*.html")]:
        if path.parent.name != "machine_map_frame":
            assert not re.search(r">\s*(Loading|Starting|Opening)[^<]*(…|\.\.\.)\s*<", path.read_text(encoding="utf-8")), path
