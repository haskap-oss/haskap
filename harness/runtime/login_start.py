# harness/runtime/login_start.py
# Purpose: "Start Haskap when I log in" (Settings, Notifications; off until the person turns it on) for a
#   Haskap run from its source on Linux, so workflows with set times go on after the computer restarts:
#   one file of the person's own in the desktop's autostart folder ($XDG_CONFIG_HOME/autostart, else
#   ~/.config/autostart), never admin rights. Run as a module it is what that file starts: Haskap in the
#   background, as ./setup.sh starts it, with no browser.
# Used by: harness.ui.notifications_routes (the setting), harness.setup_cli (repair, as Haskap starts),
#   tests/ui/test_login_start.py. The desktop app has desktop/electron/login_start.cjs, which does the
#   same with its own file.
#
# The text written is kept in <config dir>/login-start.json with the file's name: only a file that still
# has that text is removed, or rewritten once this checkout has moved. One the person changed is theirs:
# off marks it Hidden (the desktops' own word for "do not start it") and on takes that away, the rest
# stays. TryExec names this checkout's Python, so the desktop passes over the file when it is gone.

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

KEPT = "login-start.json"
# Where Haskap's data is, when the environment says so: a login has none of a terminal's.
PLACES = ("HASKAP_HOME", "HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_TOOLCHAINS",
          "HASKAP_ARCHIVE_ROOT", "HASKAP_UPSTREAM_ROOT")
_GROUP = "[Desktop Entry]"
_OFF = re.compile(r"\s*(Hidden|X-GNOME-Autostart-enabled)\s*=")
_STARTS = re.compile(r"\s*(TryExec|Exec|Path)\s*=")


# Returns: The desktop's autostart folder of this person.
def folder() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or ""
    return (Path(base) if os.path.isabs(base) else Path.home() / ".config") / "autostart"


# Returns: ``text`` as a desktop entry's string value (its own escapes; no line break gets in).
def _value(text: str) -> str:
    for a, b in (("\\", "\\\\"), ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t")):
        text = text.replace(a, b)
    return text


# Returns: ``text`` as one quoted argument of an Exec line.
def _argument(text: str) -> str:
    return '"' + _value(re.sub(r'(["`$\\])', r"\\\1", text).replace("%", "%%")) + '"'


# Returns: The autostart file that starts this checkout's Haskap at login.
def entry() -> str:
    from harness import paths

    places = [f"{k}={os.environ[k]}" for k in PLACES if os.environ.get(k)]
    argv = [*(["/usr/bin/env", *places] if places else []), sys.executable, "-m",
            "harness.runtime.login_start"]
    return "\n".join([_GROUP, "Type=Application", "Name=Haskap",
                      f"TryExec={_value(sys.executable)}",
                      "Exec=" + " ".join(map(_argument, argv)),
                      f"Path={_value(str(paths.harness_root()))}", "Terminal=false", ""])


# Returns: The value of ``key`` in ``text``'s [Desktop Entry] group, or None.
def _field(text: str, key: str) -> str | None:
    inside = False
    for line in text.split("\n"):
        if line.lstrip().startswith("["):
            inside = line.strip() == _GROUP
            continue
        name, eq, said = line.partition("=")
        if inside and eq and name.strip() == key:
            return said.strip()
    return None


# Returns: Whether autostart file ``text`` starts something now: it is not marked off, and the program and
#   the folder it names are there.
def _starts(text: str) -> bool:
    if _field(text, "Hidden") == "true" or _field(text, "X-GNOME-Autostart-enabled") == "false":
        return False
    return _field(text, "Exec") is not None and _there(text)


# Returns: Whether the program (TryExec) and the folder (Path) that ``text`` names are there.
def _there(text: str) -> bool:
    # (A value's own escapes, read back.)
    def plain(key: str) -> str:
        return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(
            m[1], m[1]), _field(text, key) or "")

    program, root = plain("TryExec"), plain("Path")
    return (not os.path.isabs(program) or os.access(program, os.X_OK)) \
        and (not root or Path(root).is_dir())


# Returns: What is kept of the file this checkout wrote: (the file, its text), or (the file it would
#   write, None).
def _mine() -> tuple[Path, str | None]:
    from harness import paths
    from harness.runtime import private_json

    try:
        kept = json.loads((private_json.config_dir() / KEPT).read_text(encoding="utf-8"))
        name, text = kept["file"], kept["entry"]
        if re.fullmatch(r"haskap-[0-9a-f]{8}\.desktop", name) and isinstance(text, str):
            return folder() / name, text
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # (Each checkout has a file of its own.)
    root = hashlib.sha256(str(paths.harness_root()).encode()).hexdigest()[:8]
    return folder() / f"haskap-{root}.desktop", None


# Returns: What file ``path`` has, None when it is not there or cannot be read.
def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


# Writes ``text`` to autostart file ``path``, whole or not at all.
def _write(path: Path, text: str) -> None:
    from harness import paths
    from harness.runtime import file_lock

    paths.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_name(f".{path.name}.{os.getpid()}")
    new.write_text(text, encoding="utf-8")
    file_lock.replace(new, path)


# Writes this checkout's autostart file, and what it wrote.
def _put(path: Path) -> None:
    from harness.runtime import private_json

    text = entry()
    private_json.write_json(private_json.config_dir() / KEPT,
                            {"version": 1, "file": path.name, "entry": text})
    _write(path, text)


# Returns: Whether it can be set here: Haskap run from its source, on Linux (a desktop app sets its own).
def _can() -> bool:
    from harness.runtime import desktop_host

    return sys.platform == "linux" and not desktop_host.kind()


# Returns: {"can" (whether it can be set here), "on" (whether the desktop starts Haskap at login now, as the
#   file in its folder has it)}.
def state() -> dict:
    if not _can():
        return {"can": False, "on": False}
    text = _read(_mine()[0])
    return {"can": True, "on": text is not None and _starts(text)}


# Turns it ``on`` or off.  Returns: state() after it.  Errors: OSError when the file cannot be written.
def turn(on: bool) -> dict:
    from harness.runtime import private_json

    if not _can():
        return state()
    path, mine = _mine()
    text = _read(path)
    own = text is not None and text == mine
    lines = [ln for ln in (text or "").split("\n") if not _OFF.match(ln)]
    if on:
        if text is None or own or _field(text, "Exec") is None:
            _put(path)
        else:
            if not _there(text):    # (What it starts is gone: this checkout, with the rest as it is.)
                starts = [ln for ln in entry().split("\n") if _STARTS.match(ln)]
                lines = [ln for ln in lines if not _STARTS.match(ln)]
                at = next(i for i, ln in enumerate(lines) if ln.strip() == _GROUP) + 1
                lines[at:at] = starts
            if "\n".join(lines) != text:
                _write(path, "\n".join(lines))
    elif own:
        path.unlink(missing_ok=True)
        (private_json.config_dir() / KEPT).unlink(missing_ok=True)
    elif text is not None and _starts(text):
        at = next(i for i, ln in enumerate(lines) if ln.strip() == _GROUP) + 1
        _write(path, "\n".join([*lines[:at], "Hidden=true", *lines[at:]]))
    return state()


# Has the file this checkout wrote name where it is now, when it was moved; a file the person changed or
#   removed is left alone, and never stops Haskap from starting.
def repair() -> None:
    try:
        path, mine = _mine()
        if not _can() or mine is None or _read(path) != mine or mine == entry():
            return
        # (A copy of this checkout, still where it was, keeps its file.)
        if _field(mine, "Path") == _field(entry(), "Path") or not _there(mine):
            _put(path)
    except OSError:
        pass


# What the file starts: Haskap in the background on its own port, unless it runs already.
# Returns: 0, or 1 when it did not start (its reason is printed, and in its log).
def main() -> int:
    from harness import install

    port = install.default_port()
    if install.running(port):
        return 0
    try:
        install.start(port)
    except (OSError, RuntimeError) as exc:
        print(f"Haskap did not start: {exc}", file=sys.stderr)
        return 1
    return 0


__all__ = ("entry", "folder", "main", "repair", "state", "turn")

if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        sys.exit(main())
