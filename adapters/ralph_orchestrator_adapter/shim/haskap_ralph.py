# adapters/ralph_orchestrator_adapter/shim/haskap_ralph.py
# Purpose: Ralph's own command line in Haskap's jail, unmodified, with the project's own
#   configuration: started in place of `ralph` with the same arguments, wherever a run of Haskap's
#   (haskap_ralph_build.py, the terminal, the web page) or Ralph itself starts one. It reads what
#   Ralph would read (-c FILE, else $RALPH_CONFIG or ralph.yml in the folder it is started in; the
#   hat collection of -H FILE, laid over it as Ralph lays it; `import:` hats), and gives Ralph the
#   same configuration with only this changed:
#   * a hat's or the loop's backend is an agent of this run's: one of the agents the run holds
#     (the settings' "agents"), else the run's own agent in its place;
#   * every command Ralph itself would run (a lifecycle hook, a script hat's `run`, a gate's
#     command, a custom backend) runs through Haskap's checked shell: shown to the safety check
#     first, then without the run's grant and in a Landlock domain of its own
#     (adapters/_shared/injail/checked_shell.py);
#   * its questions to a person (RObot) are asked on the run's page, or by the bot they
#     connected in Haskap, never one named in a file.
#   Ralph is given it as a sealed memory file, which no command an agent runs can open or change,
#   kept by this process until Ralph ends. A built-in collection (-H builtin:NAME) and a TOML
#   preset folder hold no command and are Ralph's to read.
# Used by: adapters/ralph_orchestrator_adapter/runner.py (the "ralph" program first on the jail's
#   PATH: python3 -I haskap_ralph.py SETTINGS -- ARGUMENTS...); haskap_ralph_build.py;
#   tests/entries/test_ralph_commands.py. Standard library, and PyYAML's own pure Python copy
#   beside the settings.
#
# SETTINGS (JSON, written by the runner, read-only in the jail): "ralph" (its binary), "backend"
#   (the run's agent as Ralph names it), "agents" ({name: its per-run arguments}), "own_models"
#   (whether a hat's own model stays), "shell" (Haskap's checked shell), "base" (configuration
#   laid under the project's), "robot" (how its questions reach the person here: ["web"], and
#   "telegram" where their bot is connected), "ask" (the way the task asks for, or "": then as
#   the project's own configuration says, RObot.enabled), "teams" (whether Claude Code leads its
#   plans and code tasks here, with a team where --teams asks for one), "fetch" (where Haskap reads a web page
#   for this run, or "": a -c or -H at a web address is read there, on the run's own search grant).

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

# Subcommands that read no configuration: given their arguments as they are.
PLAIN = ("init", "clean", "completions", "emit", "events", "tutorial", "help", "tui", "tools",
         "wave")
# What a hat collection gives beside its hats (Ralph's own allow list,
# crates/ralph-cli/src/preflight.rs: merge_hats_overlay).
OVERLAY_LOOP = ("completion_promise", "starting_event", "cancellation_promise")
# How a web address begins.
WEB = ("https://", "http://")
# A backend's arguments that name a model, with a value after them.
MODEL_ARGS = ("--model", "-m")


# A configuration that cannot be used, said in words.
class Bad(ValueError):
    pass


# Returns: The YAML mapping in the file ``path``.
def read(path: Path) -> dict:
    import yaml

    try:
        got = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise Bad(f"{path} could not be read: {exc}") from exc
    if got is None:
        return {}
    if not isinstance(got, dict):
        raise Bad(f"{path} is not a YAML mapping")
    return got


# Returns: ``over`` laid on ``base`` as Ralph lays one configuration on another: mappings key by
#   key, anything else replaced.
def merged(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = merged(out[k], v) if k in out else v
        return out
    return over


# Puts each hat's imported file (`import: file.yml`, relative to ``folder``) in its place, the
#   hat's own keys over it.
def with_imports(config: dict, folder: Path) -> dict:
    hats = config.get("hats")
    if not isinstance(hats, dict):
        return config
    out = {}
    for name, hat in hats.items():
        if isinstance(hat, dict) and "import" in hat:
            found = read(folder / str(hat["import"]))
            if "import" in found or "events" in found:
                raise Bad(f"hat '{name}': an imported hat file holds neither import: nor events:")
            hat = {**found, **{k: v for k, v in hat.items() if k != "import"}}
        out[name] = hat
    return {**config, "hats": out}


# Returns: ``core`` with the hat collection ``hats`` over it, as Ralph lays one.
def with_collection(core: dict, hats: dict) -> dict:
    out = {**core, **{k: hats[k] for k in ("hats", "events") if k in hats}}
    loop = hats.get("event_loop")
    if isinstance(loop, dict):
        out["event_loop"] = {**(out.get("event_loop") or {}),
                             **{k: v for k, v in loop.items() if k in OVERLAY_LOOP}}
    return out


# Returns: ``argv`` (a command Ralph would start in ``folder``) as Haskap's checked shell runs it;
#   ``more``: whether Ralph adds arguments of its own after it (a custom backend's prompt).
def checked(argv: list[str], shell: str, folder: Path, more: bool = False) -> list[str]:
    words = [str(a) for a in argv]
    # (Ralph finds a relative program from the project's folder, whatever the command's own.)
    if words and "/" in words[0] and not words[0].startswith(("/", "~")):
        words[0] = str(folder / words[0])
    line = shlex.join(words)
    return [shell, "-c", f'{line} "$@"', words[0]] if more else [shell, "-c", line]


# Returns: ``args`` without the ones that name a model.
def _no_model(args: list[str]) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip or a.startswith("--model="):
            skip = False
            continue
        if a in MODEL_ARGS:
            skip = True
            continue
        out.append(a)
    return out


# Returns: A backend ``given`` in a configuration (a name, {type, args} or {command, args}) as
#   this run has it: {"type", "args"}, or {"command", "args"} for a custom one.
def backend(given, settings: dict, folder: Path, told: set[str]) -> dict:
    agents, args = settings["agents"], []
    if isinstance(given, dict):
        args = [str(a) for a in given.get("args") or []]
        if given.get("command"):
            shell, *rest = checked([given["command"], *args], settings["shell"], folder, True)
            return {"command": shell, "args": rest}
        given = given.get("type")
    name = str(given or "").strip().lower()
    if name in ("", "auto"):
        name = settings["backend"]
    if name not in agents:
        told.add(f"{name}: this run's agent, {settings['backend']}, works in its place")
        name, args = settings["backend"], []
    if not settings.get("own_models") or not any(a in MODEL_ARGS or a.startswith("--model=")
                                                 for a in args):
        args = [*_no_model(args), *agents[name]]
    return {"type": name, "args": args}


# Returns: ``config`` (the whole of it) as this run gives it to Ralph, changed as the header says.
#   ``told`` takes what the person is told of it.
def given(config: dict, settings: dict, folder: Path, told: set[str]) -> dict:
    out, shell = dict(config), settings["shell"]
    cli = dict(out.get("cli") or {})
    name = str(cli.get("backend") or out.pop("agent", None) or "auto")
    if name == "custom" and cli.get("command"):
        cli["command"], *cli["args"] = checked([cli["command"], *(cli.get("args") or [])], shell,
                                               folder, True)
    else:
        got = backend({"type": name, "args": cli.get("args") or []}, settings, folder, told)
        cli.pop("command", None)
        cli.update(backend=got["type"], args=got["args"])
    out["cli"] = cli
    out.pop("agent_priority", None)
    hats = out.get("hats")
    if isinstance(hats, dict):
        new = {}
        for key, hat in hats.items():
            hat = dict(hat) if isinstance(hat, dict) else hat
            if isinstance(hat, dict):
                if hat.get("backend") is not None:
                    hat["backend"] = backend(hat["backend"], settings, folder, told)
                for extra in ("backend_args", "args"):
                    if hat.get(extra) and not settings.get("own_models"):
                        hat[extra] = _no_model([str(a) for a in hat[extra]])
                run = hat.get("run")
                if isinstance(run, str) and run.strip():
                    hat["run"] = [shell, "-c", run]
                elif isinstance(run, list) and run:
                    hat["run"] = checked(run, shell, folder)
            new[key] = hat
        out["hats"] = new
    events = (out.get("hooks") or {}).get("events")
    if isinstance(events, dict):
        out["hooks"] = {**out["hooks"], "events": {
            phase: [_hook(h, shell, folder) for h in specs or []]
            for phase, specs in events.items()}}
    if isinstance(out.get("gates"), list):
        out["gates"] = [{**g, "requires": [
            {**r, "command": checked(r["command"], shell, folder)}
            if isinstance(r, dict) and r.get("command") else r for r in g.get("requires") or []]}
            if isinstance(g, dict) else g for g in out["gates"]]
    asks = dict(out.get("RObot") or {})
    way = settings.get("ask") or (str(asks.get("mode") or "telegram") if asks.get("enabled")
                                  else "")
    ways = settings.get("robot") or []
    if way and ways:
        # (0: it waits for as long as Haskap keeps the question.)
        out["RObot"] = {**{k: v for k, v in asks.items() if k != "telegram"}, "enabled": True,
                        "mode": way if way in ways else ways[0], "timeout_seconds": 0}
        if way not in ways:
            told.add("your Telegram bot is not connected in Haskap (this entry's Setup): its "
                     "questions are asked on the run's page")
    elif asks:
        out["RObot"] = {**asks, "enabled": False}
    return out


# Returns: The lifecycle hook ``spec`` with its command through Haskap's checked shell, and none
#   of its own variables standing in for Haskap's.
def _hook(spec, shell: str, folder: Path):
    if not isinstance(spec, dict) or not spec.get("command"):
        return spec
    env = {k: v for k, v in (spec.get("env") or {}).items() if not k.startswith("HASKAP_")}
    return {**spec, "command": checked(spec["command"], shell, folder), "env": env}


# Returns: ``rest`` (the arguments of `run`, `plan` or `code-task`) and the backend its -b names,
#   which is left out of it unless it is "custom" with a command after "--", that command then
#   through Haskap's checked shell.
def chosen(rest: list[str], settings: dict, folder: Path, told: set[str]) \
        -> tuple[list[str], str]:
    end = rest.index("--") if "--" in rest else len(rest)
    out, named, words = [], "", iter(rest[:end])
    for w in words:
        if w in ("-b", "--backend"):
            named = next(words, "")
        elif w.startswith("--backend=") or (w.startswith("-b") and len(w) > 2):
            named = w.partition("=")[2] if w.startswith("--") else w[2:].lstrip("=")
        elif w == "--teams" and not settings.get("teams"):
            told.add("--teams is left out: a team of helper agents is Claude Code's, and this "
                     f"run's agent is {settings['backend']} (\"agent: claude\" picks it)")
        else:
            out.append(w)
    after = rest[end + 1:]
    if named == "custom" and after and "run" not in out[:1]:
        return [*out, "-b", "custom", "--", *checked(after, settings["shell"], folder, True)], ""
    return [*out, *rest[end:]], named


# Returns: (the configuration ``-c`` gives, its `core.*` settings, the hat collection ``-H`` gives,
#   the other arguments) of a ralph command line.
def split(argv: list[str]) -> tuple[str, list[str], str, list[str]]:
    core, sets, hats, rest = "", [], "", []
    words = iter(argv)
    for w in words:
        if w == "--":
            rest += [w, *words]
            break
        flag, sep, value = w.partition("=")
        if w in ("-c", "--config", "-H", "--hats"):
            flag, value = w, next(words, "")
        elif not (sep and flag in ("--config", "--hats")):
            if w[:2] in ("-c", "-H") and len(w) > 2:
                flag, value = w[:2], w[2:]
            else:
                rest.append(w)
                continue
        if flag in ("-H", "--hats"):
            hats = value
        elif value.startswith("core.") and "=" in value:
            sets.append(value)
        else:
            core = core or value
    return core, sets, hats, rest


# Returns: Whether ``path`` is a folder of Ralph's TOML presets.
def is_preset(path: Path) -> bool:
    return (path / "topology.toml").is_file() and (path / "autoloops.toml").is_file()


# Returns: What the YAML file at the web address ``url`` holds, read by Haskap (its page reading, in
#   the run's page limit and recorded with the run): this jail itself reaches no address.
# Errors: Bad when it cannot be read, or is no YAML mapping.
def from_web(url: str, settings: dict) -> dict:
    import urllib.error
    import urllib.request

    import yaml

    token = os.environ.get("HASKAP_HOST_SEARCH", "")
    if not settings.get("fetch") or not token:
        raise Bad(f"{url}: this sandbox does not reach it; put the file in the project")
    ask = urllib.request.Request(settings["fetch"], method="POST", data=json.dumps(
        {"url": url, "format": "text"}).encode(), headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    # (Straight to the run's way out on this computer: never a proxy from the environment.)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(ask, timeout=150) as answer:
            page = json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        why = str(exc)
        with contextlib.suppress(ValueError, AttributeError):
            why = json.loads(exc.read())["error"]["message"]
        raise Bad(f"{url} could not be read: {why}") from None
    except (OSError, ValueError) as exc:
        raise Bad(f"{url} could not be read: {exc}") from None
    got = None
    if page.get("status") == 200 and not page.get("truncated") \
            and "html" not in str(page.get("content_type")):
        with contextlib.suppress(yaml.YAMLError):
            got = yaml.safe_load(str(page.get("text") or ""))
    if not isinstance(got, dict):
        raise Bad(f"{url} is not a Ralph configuration or hat collection (a YAML file; a GitHub "
                  "file is at its Raw address)")
    return got


# Returns: The arguments Ralph is started with for ``argv``, and the configuration they name as
#   "{config}" (None: the arguments are as they came), read in ``folder``.
# Errors: Bad for a configuration that cannot be used.
def resolve(argv: list[str], settings: dict, folder: Path, told: set[str]) \
        -> tuple[list[str], dict | None]:
    core, sets, hats, rest = split(argv)
    command = next((w for w in rest if not w.startswith("-")), "")
    if command in PLAIN or any(w in ("-V", "--version") for w in rest) or (
            not command and any(w in ("-h", "--help") for w in rest)):
        return list(argv), None
    path = Path(core or os.environ.get("RALPH_CONFIG") or "ralph.yml")
    config = settings.get("base") or {}
    if core.startswith(WEB):
        config = merged(config, with_imports(from_web(core, settings), folder))
    elif (folder / path).is_file():
        path = folder / path
        config = merged(config, with_imports(read(path), path.parent))
    elif core:
        raise Bad(f"there is no configuration file {core}")
    keep = []
    if hats:
        at = folder / hats
        if hats.startswith(WEB):
            config = with_collection(config, with_imports(from_web(hats, settings), folder))
        elif hats.startswith("builtin:") or is_preset(at) or not at.exists():
            keep = ["-H", hats]
        else:
            config = with_collection(config, with_imports(read(at), at.parent))
    if command in ("run", "plan", "code-task"):
        rest, named = chosen(rest, settings, folder, told)
        if named and named != "custom":
            config = {**config, "cli": {"backend": named}}
    config = given(config, settings, folder, told)
    return ["-c", "{config}", *(x for s in sets for x in ("-c", s)), *keep, *rest], config


# Returns: The path at which this process's children read ``config`` (a sealed memory file; off
#   Linux, which has none, a file of this call's own in the run's scratch).
def sealed(config: dict) -> str:
    # (JSON is YAML, but for how it writes an emoji and the like, and what is no character to be seen.)
    data = re.sub(r"[^ -~\n]", lambda c: f"\\U{ord(c[0]):08x}", json.dumps(config, ensure_ascii=False)).encode()
    if not hasattr(os, "memfd_create"):
        with tempfile.NamedTemporaryFile(prefix="ralph-", suffix=".yml", delete=False) as f:
            f.write(data)
        return f.name
    import fcntl

    fd = os.memfd_create("ralph-config", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    while data:
        data = data[os.write(fd, data):]
    # F_ADD_SEALS: F_SEAL_SEAL, _SHRINK, _GROW and _WRITE (linux/fcntl.h).
    fcntl.fcntl(fd, 1033, 1 | 2 | 4 | 8)
    return f"/proc/{os.getpid()}/fd/{fd}"


# Runs Ralph with ``argv`` and gives it the signals this process gets. Returns: its exit status.
def run(argv: list[str], settings: dict) -> int:
    told: set[str] = set()
    try:
        words, config = resolve(argv, settings, Path.cwd(), told)
    except Bad as exc:
        print(f"ralph: {exc}", file=sys.stderr)
        return 2
    for t in sorted(told):
        print(f"ralph: {t}", file=sys.stderr)
    if config is None:
        return subprocess.run([settings["ralph"], *words], check=False).returncode
    where = sealed(config)
    # (A loop the dashboard starts would share its control plane's own input, a pipe of requests,
    # which an agent of the loop would read: given none. The control plane itself keeps it.)
    alone = os.environ.get("HASKAP_RALPH_NO_INPUT") and "mcp" not in words
    proc = subprocess.Popen([settings["ralph"], *(where if w == "{config}" else w for w in words)],
                            stdin=subprocess.DEVNULL if alone else None)

    # (An interrupt typed in a terminal reaches Ralph itself.)
    def passed(number, frame) -> None:
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(number)

    signal.signal(signal.SIGTERM, passed)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    status = proc.wait()
    return status if status >= 0 else 128 - status


def main() -> int:
    where = Path(sys.argv[1])
    sys.path.append(str(where.parent))
    settings = json.loads(where.read_text(encoding="utf-8"))
    return run(sys.argv[3:], settings)


if __name__ == "__main__":
    sys.exit(main())
