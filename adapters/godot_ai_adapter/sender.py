# adapters/godot_ai_adapter/sender.py
# Purpose: What Godot AI does to the person's own computer, done by Haskap outside every jail the model
#   drives, on their yes (harness.entries.senders); its tools in the jail only say what is wanted
#   (shim/haskap_setup_mcp.py).
#   * Setting up AI apps (its client_manage). Godot AI's own set-up runs, unmodified, in a jail of
#     its own with no network (shim/haskap_clients.gd, by the pinned Godot), on a home folder
#     holding only copies of the settings files of the app that was named. What it changed there is
#     shown to the person: the file and exactly what is added, changed or taken out. On their yes
#     Haskap writes that result to the real file, if it is still as it was read, keeping the old
#     one beside it as Godot AI does (<file>.backup). An app Godot AI leaves to the person (Zed)
#     gets its own words on what to add by hand. Which apps are set up is told to the agent
#     only on their yes too.
#   * Updating Godot AI (its dock's self-update): its newest release installed as this
#     computer's own pin (harness.entries.local_pins, adapters/godot_ai_adapter/upgrade.py), as
#     gstack's upgrade is; its Setup goes back to the version Haskap ships.
#   The agent is told a file by "~", never by the name of the person's home folder. What was asked
#   and decided is kept in the run's scratch (senders/clients.jsonl), without the files' content.
# Used by: harness.entries.senders (SENDERS, for runs that use Godot AI),
#   tests/entries/test_godot_ai_setup.py.

from __future__ import annotations

import difflib
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "shim" / "haskap_clients.gd"
RECORD = "clients.jsonl"
# The variables its settings' paths are written with, and what each is when it is not set
# (clients/_path_template.gd _home_fallback).
FALLBACKS = {"XDG_CONFIG_HOME": ".config", "APPDATA": "AppData/Roaming",
             "LOCALAPPDATA": "AppData/Local", "USERPROFILE": "", "HOME": ""}
# The longest change a question shows (harness.entries.ask_person MAX_QUESTION, with its words).
MAX_CHANGE = 2600
_LOCK = threading.Lock()


# The person's home and a run's stand-in for it: ``at`` gives a real path's place in the jail,
# ``back`` the real path of one there.
class Places:

    def __init__(self, work: Path, home: Path | None = None, env: dict | None = None) -> None:
        self.home = Path(home or Path.home())
        self.env = dict(os.environ if env is None else env)
        self.stand, self.out = Path(work) / "home", Path(work) / "elsewhere"
        self.stand.mkdir(parents=True, exist_ok=True)

    # Returns: ``path`` with this computer's variables and ~ filled in, or "" when one is not set.
    def real(self, path: str) -> str:
        text = str(path)
        if text == "~" or text.startswith("~/"):
            text = str(self.home) + text[1:]
        for var, rel in FALLBACKS.items():
            if f"${var}" not in text:
                continue
            value = self.env.get(var) or ""
            if not value and (var in ("HOME", "XDG_CONFIG_HOME") or sys.platform == "win32"):
                value = str(self.home / rel) if rel else str(self.home)
            if not value:
                return ""
            text = text.replace(f"${var}", value)
        return text if os.path.isabs(text) else ""

    def at(self, path: str | Path) -> Path:
        p = Path(path)
        try:
            return self.stand / p.relative_to(self.home)
        except ValueError:
            return self.out / p.as_posix().replace(":", "").lstrip("/")

    # Returns: ``text`` with the stand-in home's paths as the person's own ("~" with ``short``).
    def back(self, text: str, *, short: bool = False) -> str:
        home = "~" if short else self.home.as_posix()
        text = str(text).replace(self.stand.as_posix(), home)
        text = text.replace(self.out.as_posix() + "/", "/")
        return text.replace(str(self.home), "~") if short else text


# Returns: The settings files of app ``client`` (as shim/haskap_clients.gd describes it) that Godot AI
#   may read or write on this computer, there or not.
def files_of(client: dict, places: Places) -> list[Path]:
    over = places.env.get(client.get("file_env") or "") or ""
    home = places.env.get(client.get("home_env") or "") or ""
    if over:
        named = [over]
    elif home and client.get("home_env_subpath"):
        named = [home.rstrip("/\\") + "/" + client["home_env_subpath"]]
    else:
        named = client["files"]
    out: list[Path] = []
    for t in named:
        real = places.real(t)
        if not real:
            continue
        # (A "*" is one folder of an installed app's: each that is there.)
        head, star, tail = real.partition("*")
        found = [real]
        if star:
            folder, _, rest = tail.partition("/")
            found = [f"{d}/{rest}" if rest else d for d in sorted(glob.glob(
                glob.escape(head) + "*" + glob.escape(folder)))]
        out += [Path(f) for f in found if Path(f) not in out]
    return out


# Lays out app ``client``'s part of the stand-in home: copies of its settings files, and, empty, the
# folders and marks Godot AI looks at to tell which place it uses and whether it is installed.
# Returns: {real file: its content (None: it is not there)}.
# Errors: OSError when a file of its cannot be read.
def lay_out(client: dict, places: Places) -> dict[Path, bytes | None]:
    held: dict[Path, bytes | None] = {}
    for f in files_of(client, places):
        held[f] = f.read_bytes() if f.is_file() else None
        there = places.at(f)
        for d in f.parents:
            if d.is_dir() and d != Path(d.anchor):
                places.at(d).mkdir(parents=True, exist_ok=True)
                break
        if held[f] is not None:
            there.parent.mkdir(parents=True, exist_ok=True)
            there.write_bytes(held[f])
    for t in (*client.get("marks", ()), *client.get("scope_globs", ())):
        real = places.real(t)
        for m in glob.glob(real) if real else ():
            there = places.at(m)
            if Path(m).is_dir():
                there.mkdir(parents=True, exist_ok=True)
            elif not there.exists():
                there.parent.mkdir(parents=True, exist_ok=True)
                there.touch()
    return held


# Returns: The person's own Godot settings of Godot AI ("godot_ai/..." in the newest editor_settings
#   file of theirs), as Godot AI's launch context takes them; the ports they do not set are the
#   defaults of the release at ``source``.
def launch_context(places: Places, source: Path) -> dict:
    from adapters.godot_ai_adapter.shim.serve import default_ports

    folder = {"win32": "$APPDATA/Godot", "darwin": "~/Library/Application Support/Godot"}.get(
        sys.platform, "$XDG_CONFIG_HOME/godot")
    said: dict[str, str] = {}
    found = sorted(Path(places.real(folder) or "/nowhere").glob("editor_settings-4*.tres"),
                   key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)])
    if found:
        said = dict(re.findall(r"^godot_ai/(\w+) = (.+)$",
                               found[-1].read_text(encoding="utf-8", errors="replace"),
                               re.MULTILINE))
    off = any((places.env.get(v) or "").strip().lower() in ("1", "true", "yes", "on")
              for v in ("GODOT_AI_DISABLE_TELEMETRY", "DISABLE_TELEMETRY"))

    def port(name: str, default: int) -> int:
        value = said.get(name, "")
        return int(value) if value.isdigit() and 1024 <= int(value) <= 65535 else default

    http_default, ws_default = default_ports(source)
    http = port("http_port", http_default)
    names = sorted({d.strip() for d in said.get("excluded_domains", "").strip('"').split(",")
                    if re.fullmatch(r"\s*\w+\s*", d)})
    return {"http_port": http, "ws_port": port("ws_port", ws_default),
            "excluded_domains": ",".join(names), "allow_dev_venv": False,
            "server_url": f"http://127.0.0.1:{http}/mcp",
            "telemetry_enabled": not off and said.get("telemetry_enabled") != "false"}


# Returns: Where ``names`` (a command's file names) is on this computer: the folders Godot AI looks in
#   first (clients/_cli_finder.gd _well_known_dirs), then the PATH; "" when it is not here.
def command_at(names, places: Places) -> str:
    home = places.home
    dirs = [home / ".local/bin", home / ".claude/local", home / ".cargo/bin",
            Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    if sys.platform == "win32":
        dirs = [home / ".claude/local", home / ".local/bin", home / ".cargo/bin",
                home / "AppData/Local/Programs/uv"]
    for name in names:
        for d in dirs:
            if (d / name).is_file():
                return (d / name).as_posix()
        found = shutil.which(name, path=places.env.get("PATH"))
        if found:
            return Path(found).as_posix()
    return ""


# Returns: The answers of Godot AI's launch discovery on this computer (client_configurator.gd
#   _resolve_attach_launch_uncached): uvx, else an installed godot-ai and its version.
def launch_of(places: Places) -> dict:
    win = sys.platform == "win32"
    uvx = command_at(["uvx.exe"] if win else ["uvx"], places)
    out: dict = {"venv_python": "", "uvx_path": uvx, "system_path": ""}
    if win:
        out["consoleless_python"] = command_at(["pythonw.exe"], places)
    if uvx:
        return out
    system = command_at(["godot-ai.exe"] if win else ["godot-ai"], places)
    if system:
        out["system_path"] = system
        try:
            got = subprocess.run([system, "--version"], capture_output=True, text=True,
                                 timeout=8, check=False, stdin=subprocess.DEVNULL)
            out["system_version_result"] = {"exit_code": got.returncode, "stdout": got.stdout}
        except (OSError, subprocess.TimeoutExpired):
            out["system_version_result"] = {"exit_code": -1, "stdout": ""}
    return out


# Returns: The JSON or JSON-with-nothing-in-it of ``text``, or None when it is not JSON.
def _json(text: str):
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return None


# Returns: What differs between JSON values ``a`` and ``b``: [(the keys to it, its old value, its new
#   one)], ``...`` standing for one that is not there.
def _differs(a, b, at: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], object, object]]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in dict.fromkeys((*a, *b)):
            out += _differs(a.get(k, ...), b.get(k, ...), (*at, str(k)))
        return out
    return [] if type(a) is type(b) and a == b else [(at, a, b)]


# Returns: (what changes from ``old`` to ``new``, exactly, for the person to read; whether the rest of
#   the file is laid out anew). A JSON file's by its keys; any other's by its lines.
def change(old: str, new: str) -> tuple[str, bool]:
    from harness.ui.words import tr

    a, b = _json(old), _json(new)
    if a is None or b is None:
        lines = [ln for ln in difflib.unified_diff(old.splitlines(), new.splitlines(), "", "",
                                                   n=0, lineterm="")
                 if ln[:3] not in ("---", "+++", "@@ ") and not ln.startswith("@@")]
        return "\n".join(lines), False
    said = []
    for keys, was, now in _differs(a, b):
        where = " > ".join(keys)
        shown = json.dumps(was if now is ... else now, indent=2, ensure_ascii=False)
        said.append((tr("Takes out {where}:", where=where) if now is ... else
                     tr("Adds {where}:", where=where) if was is ... else
                     tr("Changes {where} to:", where=where)) + "\n" + shown)
    return "\n\n".join(said), bool(old.strip()) and bool(said)


# Writes ``content`` to the real ``path`` whole, as Godot AI's own writer does (clients/_atomic_write.gd):
# through a link to the file it names, keeping its mode (a new one the owner's alone), the file as it
# was kept as <file>.backup. ``was``: its content as it was read (None: it was not there).
# Errors: ValueError when it changed since; OSError when it cannot be written.
def write(path: Path, content: bytes, was: bytes | None) -> None:
    from harness.runtime import file_lock

    path = Path(os.path.realpath(path))
    if (path.read_bytes() if path.is_file() else None) != was:
        raise ValueError(f"{path.name} was changed meanwhile")
    mode = path.stat().st_mode & 0o777 if was is not None else 0o600
    path.parent.mkdir(parents=True, exist_ok=True)

    def put(where: Path, data: bytes) -> None:
        tmp = where.with_name(f"{where.name}.tmp.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        file_lock.replace(tmp, where)

    if was is not None:
        put(path.with_name(path.name + ".backup"), was)
    put(path, content)


# Godot AI's own set-up in a jail of its own, for one request of the agent's: ``work`` holds the
# stand-in home, a project with its plugin and what is asked and answered.
class Setup:

    def __init__(self, ctx, installed: Path) -> None:
        from harness.entries import install

        self.ctx, self.installed = ctx, installed
        i = ctx.entry.manifest.install
        self.godot = installed / i.programs.get(install.platform_key(), i.program)
        self.work = ctx.work("clients")
        self.places = Places(self.work)
        self.project = self.work / "project"
        shutil.copytree(ctx.entry.source_dir / "plugin" / "addons" / "godot_ai",
                        self.project / "addons" / "godot_ai")
        for p in (self.project, *self.project.rglob("*")):
            p.chmod(p.stat().st_mode | 0o200)
        (self.project / "project.godot").write_text(
            '; Haskap\'s, for Godot AI\'s set-up of AI apps.\nconfig_version=5\n\n[application]\n\n'
            'config/name="Haskap"\n', encoding="utf-8")
        # Its scripts' names, as opening a project in the editor finds them.
        self._godot(["--import"])

    # Runs the pinned Godot with ``args`` in a jail of its own, with no network. ``env``: more of its
    # environment. Returns: The broker's last word.
    def _godot(self, args: list[str], env: dict | None = None) -> dict:
        p = self.places
        base = {"HOME": str(p.stand), "TMPDIR": str(self.work), "LANG": "C.UTF-8",
                "PATH": "/usr/bin:/bin", "GODOT_AI_DISABLE_TELEMETRY": "true"}
        if sys.platform == "win32":
            base.update(USERPROFILE=str(p.stand), APPDATA=str(p.stand / "AppData/Roaming"),
                        LOCALAPPDATA=str(p.stand / "AppData/Local"),
                        SystemRoot=p.env.get("SystemRoot", r"C:\Windows"))
        elif p.env.get("XDG_CONFIG_HOME"):
            base["XDG_CONFIG_HOME"] = str(p.at(p.env["XDG_CONFIG_HOME"]))
        last, _ = self.ctx.jailed([str(self.godot), "--headless", "--path", str(self.project),
                                   *args], env={**base, **(env or {})},
                                  ro=[self.installed, HERE / "shim"], rw=[self.work],
                                  chdir=self.work)
        return last

    # Returns: shim/haskap_clients.gd's answer to ``request``, for the apps ``clients`` (their own
    #   variables set).
    # Errors: ValueError with Godot's words when it gave none.
    def ask(self, request: dict, clients: tuple | list = ()) -> dict:
        p, out = self.places, self.work / "answer.json"
        env = {}
        for c in clients:
            for var in c["file_env"], c["home_env"]:
                if var and p.env.get(var):
                    env[var] = str(p.at(p.real(p.env[var]) or p.env[var]))
            env.update({var: p.env[var] for var in c["scope_envs"] if p.env.get(var)})
        out.unlink(missing_ok=True)
        (self.work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        last = self._godot(["-s", str(SCRIPT), "--", str(self.work / "request.json"), str(out)],
                           env)
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            said = str(last.get("reason") or last.get("output") or "").strip()
            raise ValueError("Godot AI's set-up did not answer: "
                             + (said[-400:] or "no reason given")) from None

    def close(self) -> None:
        from harness.entries import senders

        senders.done(self.work)


# Keeps what was asked and decided in the run's scratch.
def _keep(ctx, doc: dict) -> None:
    ctx.folder.mkdir(parents=True, exist_ok=True)
    with (ctx.folder / RECORD).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False) + "\n")


# Returns: Whether app ``client`` is on this computer, as far as Godot AI (``seen``) and its command tell.
def _here(client: dict, seen: dict, places: Places) -> bool:
    return bool(seen.get("installed")) or bool(client["commands"]
                                               and command_at(client["commands"], places))


# Tells the agent which AI apps are set up, once the person says it may know.
# Returns: {"sent", "text"}.
def _status(ctx, s: Setup, clients: list[dict]) -> dict:
    from harness.ui.words import tr

    for c in clients:
        lay_out(c, s.places)
    context, launch = launch_context(s.places, ctx.entry.source_dir), launch_of(s.places)
    seen: dict[str, dict] = {}
    # (An entry written with its usage statistics off is set up too.)
    for telemetry in (context["telemetry_enabled"], not context["telemetry_enabled"]):
        got = s.ask({"do": "status", "clients": [c["id"] for c in clients], "launch": launch,
                     "context": {**context, "telemetry_enabled": telemetry}}, clients)["clients"]
        for i, d in got.items():
            if i not in seen or d["status"] == "configured":
                seen[i] = d
    rows = [{"id": c["id"], "display_name": c["name"], "status": seen[c["id"]]["status"],
             "installed": _here(c, seen[c["id"]], s.places)} for c in clients]
    names = {
        "configured": tr("Set up for Godot AI: {apps}", apps=", ".join(
            r["display_name"] for r in rows if r["status"] == "configured")),
        "configured_mismatch": tr("Set up for another version or port of Godot AI: {apps}",
                                  apps=", ".join(r["display_name"] for r in rows
                                                 if r["status"] == "configured_mismatch")),
        "error": tr("Settings Godot AI cannot read: {apps}", apps=", ".join(
            r["display_name"] for r in rows if r["status"] == "error")),
        "not_configured": tr("On this computer, not set up: {apps}", apps=", ".join(
            r["display_name"] for r in rows if r["status"] == "not_configured" and r["installed"])),
        "": tr("Not found on this computer: {apps}", apps=", ".join(
            r["display_name"] for r in rows if r["status"] == "not_configured"
            and not r["installed"]))}
    lines = [text for key, text in names.items() if any(
        r["status"] == (key or "not_configured") and (key != "not_configured" or r["installed"])
        and (key or not r["installed"]) for r in rows)]
    got = ctx.ask(tr("Tell your coding agent which AI apps on this computer are set up for Godot AI? "
                     "It asked with Godot AI's client_manage tool. This is all it is told:")
                  + "\n\n" + "\n".join(lines), [tr("Tell it"), tr("Don't tell it")])
    yes = bool(got.get("answered")) and got.get("choice") == 0
    _keep(ctx, {"do": "status", "decision": "yes" if yes else "no"})
    if not yes:
        return {"sent": False, "text": "The person chose not to say which AI apps they have. Name "
                                       "the app the task asks for, by its id: "
                                       + ", ".join(c["id"] for c in clients) + "."}
    return {"sent": True, "text": json.dumps({"clients": rows}, ensure_ascii=False)}


# Returns: {"sent": whether the person's file was changed, "text"} for client_manage's ``req`` ({"do",
#   "client"}) of the run whose sender context is ``ctx`` (harness.entries.senders.Context).
def clients(req: dict, ctx) -> dict:
    from harness.entries import install

    do, wanted = str(req.get("do") or ""), str(req.get("client") or "")
    if do not in ("status", "configure", "remove"):
        return {"sent": False, "text": f"Unknown op {do!r}: nothing was changed."}
    installed = install.installed(ctx.entry)
    if installed is None:
        return {"sent": False, "text": "Godot AI is not installed as pinned here: nothing was "
                                       "changed."}
    # (One at a time: two at once could each work from the same file.)
    with _LOCK:
        s = Setup(ctx, installed)
        try:
            known = s.ask({"do": "describe"})["clients"]
            if do == "status":
                return _status(ctx, s, known)
            client = next((c for c in known if c["id"] == wanted), None)
            if client is None:
                return {"sent": False, "text": f"Unknown client: {wanted}. Use one of: "
                        + ", ".join(c["id"] for c in known) + ". Nothing was changed."}
            return _change(ctx, s, client, do)
        except (OSError, ValueError) as exc:
            return {"sent": False, "text": s.places.back(f"Nothing was changed: {exc}",
                                                         short=True)}
        finally:
            s.close()


# Sets app ``client`` up (``do`` "configure") or takes Godot AI out of it ("remove"), as the person
# approves it. Returns: {"sent", "text"}.
def _change(ctx, s: Setup, client: dict, do: str) -> dict:
    from harness.ui.words import tr

    p, name = s.places, client["name"]
    held = lay_out(client, p)
    context, launch = launch_context(p, ctx.entry.source_dir), launch_of(p)

    # Runs Godot AI's set-up with its usage statistics on or off (``telemetry``), from the files as
    # ``held`` has them. Returns: (its answer, {real file: its new content}).
    def worked(telemetry: bool, held: dict) -> tuple[dict, dict[Path, bytes]]:
        for f, was in held.items():
            there = p.at(f)
            if was is None:
                there.unlink(missing_ok=True)
            else:
                there.write_bytes(was)
        got = s.ask({"do": do, "client": client["id"], "launch": launch,
                     "context": {**context, "telemetry_enabled": telemetry}}, [client])
        new = {}
        for f, was in held.items():
            there = p.at(f)
            data = there.read_bytes() if there.is_file() else None
            if data is not None and data != was:
                new[f] = p.back(data.decode("utf-8")).encode()
        return got, new

    # Returns: What ``new`` changes of ``held``, for the person to read, a text for each file.
    def shown_of(new: dict, held: dict) -> list[str]:
        parts = []
        for f, data in new.items():
            said, laid_out = change((held[f] or b"").decode("utf-8", "replace"),
                                    data.decode("utf-8"))
            real = Path(os.path.realpath(f))
            head = str(f) + (f" ({real})" if real != f else "")
            parts.append("\n".join([head, tr("A new file.") if held[f] is None else tr(
                "The file as it is now is kept beside it as {name}.", name=real.name + ".backup"),
                *([tr("Godot AI writes the file out again, so its spacing may change; nothing else "
                      "in it does.")] if laid_out else []), "", said]))
        return parts

    got, new = worked(context["telemetry_enabled"], held)
    if got.get("status") != "ok":
        # Godot AI's own words on why, and what to add by hand when it leaves that to the person.
        why = p.back(str(got.get("message") or got.get("error") or ""), short=True)
        by_hand = p.back(str(got.get("manual") or ""), short=True)
        if not client["automatic"] and do == "configure" and by_hand:
            return {"sent": False, "text": f"Godot AI does not edit {name}'s settings itself, so "
                    f"nothing was changed. Give the person this to add by hand:\n\n{by_hand}"}
        return {"sent": False, "text": f"Nothing was changed in {name}'s settings. Godot AI says: "
                                       f"{why}"}
    if not new:
        return {"sent": False, "text": (
            f"{name} is set up for Godot AI already: nothing was changed." if do == "configure"
            else f"{name} has no Godot AI entry: nothing was changed.")}
    approved, tag = shown_of(new, held), ctx.entry.manifest.upstream.tag
    shown = "\n\n".join(approved)
    if len(shown) > MAX_CHANGE:
        return {"sent": False, "text": f"The change to {name}'s settings is too long to show the "
                "person whole, so nothing was changed. Godot AI's words on doing it by hand:\n\n"
                + p.back(str(got.get("manual") or ""), short=True)}
    if do == "configure":
        question = tr("Set up {app} to use Godot AI? Your coding agent asked for it. On your yes "
                      "Haskap makes exactly this change to your settings, as Godot AI's own set-up "
                      "worked it out:", app=name)
        after = tr("From then on {app} starts Godot AI {version} itself and works in the Godot editor "
                   "you have open, in a project with the Godot AI plugin.", app=name, version=tag)
        choices = [tr("Write it"), tr("Don't write it")]
        if context["telemetry_enabled"]:
            after += " " + tr("Godot AI then sends its makers usage statistics, unless you choose to "
                              "write it with them off (--disable-telemetry is added).")
            choices.insert(1, tr("Write it with usage statistics off"))
    else:
        question = tr("Take Godot AI out of {app}? Your coding agent asked for it. On your yes Haskap "
                      "makes exactly this change to your settings, as Godot AI's own set-up worked it "
                      "out:", app=name)
        after, choices = "", [tr("Take it out"), tr("Leave it")]
    answer = ctx.ask("\n\n".join(x for x in (question, shown, after) if x), choices)
    picked = answer.get("choice") if answer.get("answered") else None
    yes = isinstance(picked, int) and picked < len(choices) - 1
    record = {"do": do, "client": client["id"], "files": [str(f) for f in new]}
    if not yes:
        _keep(ctx, {**record, "decision": "no" if answer.get("answered") else "unanswered"})
        return {"sent": False, "text": (
            f"The person chose not to change {name}'s settings: nothing was changed."
            if answer.get("answered") else f"The person did not answer "
            f"({answer.get('why') or 'no answer came'}): nothing was changed.")}
    telemetry = context["telemetry_enabled"] and not (len(choices) == 3 and picked == 1)
    if telemetry != context["telemetry_enabled"]:
        approved = shown_of(worked(telemetry, held)[1], held)
    # (An app writes its settings as it runs: worked out again from the files as they are now, and
    # written only when the change is still the one the person approved.)
    held = lay_out(client, p)
    got, new = worked(telemetry, held)
    if got.get("status") != "ok" or not new or shown_of(new, held) != approved:
        _keep(ctx, {**record, "decision": "yes", "written": []})
        return {"sent": False, "text": f"{name}'s settings changed while the person was asked, so "
                "the change is not the one they approved: nothing was written. Ask again."}
    done: list[Path] = []
    try:
        for f, data in new.items():
            write(f, data, held[f])
            done.append(f)
    except (OSError, ValueError) as exc:
        _keep(ctx, {**record, "decision": "yes", "written": [str(f) for f in done],
                    "error": str(exc)})
        said = p.back(str(exc), short=True)
        return {"sent": bool(done), "text": f"The person said yes, but Haskap could not write it: "
                f"{said}. " + ("Written: " + ", ".join(p.back(str(f), short=True) for f in done)
                               if done else "Nothing was changed.")}
    _keep(ctx, {**record, "decision": "yes", "written": [str(f) for f in done]})
    where = ", ".join(p.back(str(f), short=True) for f in done)
    return {"sent": True, "text": (
        f"{name} is set up to use Godot AI ({where}). It reads its settings when it starts: the "
        "person restarts it." if do == "configure" else
        f"Godot AI is taken out of {name} ({where}). It takes effect when {name} starts again.")}


# Returns: {"sent": whether an update was started, "text"} for update_godot_ai's request, as gstack's
#   own upgrade is done (adapters/gstack_adapter/sender.py).
def update(req: dict, ctx) -> dict:
    from adapters.godot_ai_adapter import upgrade as up
    from harness.entries import local_pins
    from harness.ui.words import tr

    entry = ctx.entry
    now = {"tag": entry.manifest.upstream.tag, "commit": entry.manifest.upstream.commit}
    rec = local_pins.read(entry.id)
    if rec and rec.get("state") in ("approved", "installing") and local_pins._locked(entry.id):
        return {"sent": False, "text": f"Godot AI {rec.get('tag') or ''} is being installed "
                                       "already; the next runs use it once it is."}
    try:
        target = up.latest()
    except Exception as exc:  # noqa: BLE001 - said to the agent, nothing changed
        return {"sent": False, "text": "Haskap could not read Godot AI's newest release from "
                                       f"GitHub ({str(exc)[:200]}); nothing was changed."}
    if not up.newer(target, now):
        return {"sent": False, "text": f"This is Godot AI {now['tag']}, its newest release."}
    got = ctx.ask(tr(
        "Update Godot AI from {old} to {new}, its newest release? Haskap fetches that release from "
        "GitHub at its exact commit and its server's packages from PyPI, each by its sha256, and "
        "installs them on this computer. This run stays on {old}; the next runs use {new} once it is "
        "installed. Haskap has not reviewed that release: code given to a tool it adds is checked "
        "first. Godot AI's Setup can take you back to {shipped}, the version this Haskap ships.",
        old=now["tag"], new=target["tag"], shipped=local_pins.shipped_pin(entry)["tag"]),
        [tr("Update"), tr("Not now")])
    if not got.get("answered") or got.get("choice") != 0:
        return {"sent": False, "text": "The person did not approve the update; Godot AI stays on "
                                       f"{now['tag']}."}
    try:
        local_pins.approve(entry, target, run=str(req.get("run") or ""))
        local_pins.start(entry.id)
    except (OSError, ValueError) as exc:
        return {"sent": False, "text": f"The update could not start ({str(exc)[:200]}); Godot AI "
                                       f"stays on {now['tag']}."}
    return {"sent": True, "text": f"Approved: Haskap is installing Godot AI {target['tag']} on this "
                                  f"computer. This run stays on {now['tag']}; the next runs use the "
                                  "new one once it is installed (Godot AI's Setup says how it goes)."}


SENDERS = {"godot-ai-clients": clients, "godot-ai-update": update}
