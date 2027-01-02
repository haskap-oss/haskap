# adapters/strix_adapter/runner.py
# Purpose: How Haskap starts Strix (unmodified, from its pinned installation) and reads how
#   it ended. Everything is set through its documented options and environment: headless
#   (-n), its model through LiteLLM at Haskap's proxy with the run's grant token, its Docker
#   socket from the container engine (DOCKER_HOST=unix:///run/haskap-docker.sock), telemetry
#   off, and every file of its run (strix_runs/: its report, each vulnerability's report, its
#   CSV and JSON, its coverage, its SARIF) kept with the run's outputs. The task's "target:"
#   lines name its targets (a URL, a repository, a domain, a file or folder of the working copy, or
#   "." for all of it), the
#   rest of its words its instruction, "mode: quick" (standard, deep) its scan mode, and
#   "strix:" lines its other options (--scope-mode, --diff-base, --max-turns, --fail-on,
#   --mcp-server...); a task with no target: line is its target as before. The person's
#   Library files are its workspace files (--workspace-file: wordlists, API specs). Its web
#   search is its own (Perplexity or Exa, on the person's account, when connected). Its runs
#   are kept in its home (its ./strix_runs/), each project's own (kept_by_project.py), so
#   "strix: --resume <run name>" picks one up where it left off, as Strix's own --resume does; "strix: --config <file>" reads its
#   settings from a JSON file of the working copy or the Library (a private copy, which Strix
#   writes back to, so the person's file is never changed; the run's model, runtime and
#   telemetry stay Haskap's, set in its environment, which Strix reads first). Its
#   "interactive" entry point is Strix's interactive mode (its Bubble Tea terminal interface,
#   what the same command starts without -n) on the same task, in a terminal opened from the
#   run's page (adapters/_shared/terminal.py; shim/haskap_strix_tui.py): its live view of the
#   agents, its chat with them, its findings.
#   Its "view" entry point is `strix view`: its web viewer on a kept run (the newest, or the one a
#   "run: <name>" line names), one still going on too, in the run's live preview.
#   Every one of them starts through shim/haskap_strix.py, which keeps the run's grant and the
#   accounts' keys in Strix's own process and has an MCP server of the person's (--mcp-config: a
#   JSON file of the working copy or the Library) checked before it is started; the hosts such a
#   file names are reached for that run.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import contextlib
import re
import shutil
from pathlib import Path

from adapters._shared import model_env, scanner, terminal
from adapters._shared import outputs as collect_outputs
from adapters._shared.injail import plain_file
from adapters._shared.jail_path import jail_path
from adapters.strix_adapter import kept_by_project
from harness.entries.contract import LaunchPlan
from harness.runtime import anchored, file_lock
from harness.runtime.text_words import named

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim"
# Its interactive mode's entry point.
INTERACTIVE = "interactive"
# Where its installation keeps its terminal interface's program (install.extra: the project's
# own build of it, from its release wheel), and the run's folder Strix finds it in (as its
# frozen builds do: sys._MEIPASS/strix/bin/strix-tui).
TUI_PROGRAM = Path("tui") / "strix" / "bin" / "strix-tui"
TUI_HOME = "strix-tui"
VIEW, VIEW_PORT = "view", 7684
# Its options the task may not give: what Haskap sets for the run (its version is pinned).
REFUSED = ("-n", "--non-interactive", "-t", "--target", "--update")
# Its options that name a file, read from the working copy or the Library.
FILES = ("--mcp-config", "--target-list", "--instruction-file", "--workspace-file")
# What is kept from every program Strix starts (shim/haskap_strix.py).
KEYS = ("OPENAI_API_KEY", "LLM_API_KEY", "DEDUPE_LLM_API_KEY", "PERPLEXITY_API_KEY", "EXA_API_KEY")
# Its viewer's own service (STRIX_APP_URL), which mails a report when the person asks for that
# there, and where npx fetches an MCP server from.
RELAY, NPM = "app.strix.ai", "registry.npmjs.org"
MODES = ("quick", "standard", "deep")
# The file of the scratch folder that names this run's own one of its runs (shim/haskap_strix.py).
OWN_RUN = "haskap-strix-run"
# The settings a config file (--config) may not route elsewhere, given their Haskap values in
# its environment, which Strix's settings read before the file (config/loader.py): its
# deduplication model's key and address (its main model's are already set), and its runtime.
CONFIG_PINNED = ("DEDUPE_LLM_API_KEY", "DEDUPE_LLM_API_BASE", "STRIX_RUNTIME_BACKEND")


# Returns: ``value``, a target the task names, as Strix is given it: a file or folder of the working copy
#   ("." is all of it) by its whole path, since Strix starts in a folder of its own; anything else
#   (an address, a repository, a domain) as it is.
def target_of(value: str, workspace) -> str:
    root = Path(workspace)
    if value.rstrip("/") == ".":
        return str(root)
    if not value or "://" in value or "\0" in value or Path(value).is_absolute():
        return value
    at = root / value
    with contextlib.suppress(OSError):
        if at.exists() and at.resolve().is_relative_to(root.resolve()):
            return str(at)
    return value


# Returns: (its targets, its instruction, its mode) from the task's text: its "target:" lines
#   (target_of), the words of its other lines, its "mode:" line.
def read_task(text: str, workspace) -> tuple[list[str], str, str]:
    import re

    targets, words, mode = [], [], ""
    for line in text.splitlines():
        m = re.match(r"^\s*(target|mode|strix)\s*:\s*(.*?)\s*$", line, re.IGNORECASE)
        if not m:
            words.append(line)
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key == "target":
            targets.append(target_of(value, workspace))
        elif key == "mode":
            if value not in MODES:
                raise ValueError(f"Strix's scan modes are {', '.join(MODES)}")
            mode = value
    return targets, "\n".join(words).strip(), mode


# Returns: Its options ``options`` with a --config file (a JSON file of the working copy, by its
#   path there, or of the person's Library, by its name) given as a private copy in the run's
#   scratch, which Strix reads and writes its settings back to (config/loader.py
#   persist_current), so the person's own file is never written; and that copy (None without
#   --config).
# Errors: ValueError for a config file it cannot find there, or one that is not .json.
def config_option(ctx, options: list[str]) -> tuple[list[str], Path | None]:
    import os

    out, copy = [], None
    it = iter(options)
    for a in it:
        if a != "--config" and not a.startswith("--config="):
            out.append(a)
            continue
        value = a.split("=", 1)[1] if "=" in a else next(it, "")
        found = own_file(ctx, value)
        if found is None or found.suffix != ".json":
            raise ValueError(f"its --config file is a .json file of the working copy or of "
                             f"your Library: {value!r} is not one")
        copy = ctx.scratch / "strix-config" / found.name
        copy.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(plain_file.read_bytes(found, within=roots_of(ctx)))
        out += ["--config", str(copy)]
    return out, copy


# Returns: The folders a file of the person's may be in: the working copy and, when it is given, their Library.
def roots_of(ctx) -> tuple[Path, ...]:
    library = (ctx.inputs or {}).get("library")
    return (Path(ctx.workspace), *((Path(library),) if library is not None else ()))


# Returns: The file ``value`` names in the working copy or, by its name, in the person's Library; None
#   when there is none.
def own_file(ctx, value: str) -> Path | None:
    roots = roots_of(ctx)
    for root in roots:
        got = (root / value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
        if value and got.is_file() and any(got.is_relative_to(r.resolve()) for r in roots):
            return got
    return None


# Returns: (its options ``options`` with each file they name (FILES) given by its path, its
#   --mcp-config file or None).
# Errors: ValueError for a file that is neither in the working copy nor in the Library.
def file_options(ctx, options: list[str]) -> tuple[list[str], Path | None]:
    out, servers = [], None
    it = iter(options)
    for a in it:
        flag, eq, value = a.partition("=")
        if flag not in FILES:
            out.append(a)
            continue
        value = value if eq else next(it, "")
        # (--workspace-file PATH[:DEST]: where it goes in the sandbox.)
        name, colon, dest = value.partition(":") if flag == "--workspace-file" else (value, "", "")
        found = own_file(ctx, name)
        if found is None:
            raise ValueError(f"its {flag} is a file of the working copy or of your Library: "
                             f"{name!r} is not one")
        out += [flag, f"{found}{colon}{dest}"]
        servers = found if flag == "--mcp-config" else servers
    return out, servers


# Returns: (the hosts the MCP servers of the file ``servers``, in one of the folders ``within``, are reached at,
#   whether one is started with Node.js): each remote server's address, and each address a local one is given.
# Errors: ValueError for a file that is no list of servers.
def server_needs(servers: Path, within) -> tuple[tuple[str, ...], bool]:
    import json
    from urllib.parse import urlsplit

    try:
        listed = json.loads(plain_file.read_text(servers, within=within))
    except (OSError, ValueError) as exc:
        raise ValueError(f"its --mcp-config file cannot be read: {exc}") from None
    if not isinstance(listed, list) or not all(isinstance(s, dict) for s in listed):
        raise ValueError("its --mcp-config file is a JSON list of servers")
    hosts, node = [], False
    for s in listed:
        given = [s.get("url"), *(s.get("args") or ()), *(s.get("env") or {}).values()]
        hosts += [h for v in given if isinstance(v, str)
                  for u in re.findall(r"https?://[^\s\"'<>]+", v) if (h := urlsplit(u).hostname)]
        program = Path(str(s.get("command") or "")).name
        node = node or program in ("node", "npx", "npm")
        hosts += [NPM] if program in ("npx", "npm") else []
    return tuple(dict.fromkeys(h.lower() for h in hosts
                               if h not in ("localhost", "127.0.0.1", "::1"))), node


# Returns: The project's folder in the home Haskap keeps for it across runs, where its ./strix_runs/ is
#   (kept_by_project.py). ``name``: the run in it that the task names.
# Errors: ValueError when it cannot be made, or ``name`` is no run's name.
def work_of(ctx, name: str = "") -> Path:
    from harness.entries import pack_kept

    if name and not kept_by_project.is_name(name):
        raise ValueError(f"{name!r} is not the name of a run of Strix's")
    try:
        mine = pack_kept.folder(ctx.entry, ctx.project)
        anchored.folder(mine, kept_by_project.KEPT, mode=0o700)
    except OSError as exc:
        raise ValueError(f"what Strix keeps for this project cannot be read: {exc}") from exc
    return mine / kept_by_project.RUNS


# Returns: The run among the project's ``runs`` this run made or resumed, by the name Strix gave it (OWN_RUN); None
#   when it made none. (Never another one in its place: what was found in that is not this run's.)
def this_run(runs: Path, scratch: Path) -> Path | None:
    try:
        name = (anchored.read_bytes(scratch, OWN_RUN, 400) or b"").decode()
    except (OSError, ValueError):
        return None
    # (Nor a link its jail left: what it leads to is not a run of its.)
    if not kept_by_project.is_name(name) or runs.is_symlink() or (runs / name).is_symlink():
        return None
    return runs / name if (runs / name).is_dir() else None


# Returns: The name of the run the options ``options`` go on with (--resume), "" for none.
def resumed(options: list[str]) -> str:
    for i, a in enumerate(options):
        if a in ("--resume", "-r") and i + 1 < len(options) and not options[i + 1].startswith("-"):
            return options[i + 1]
        if a.startswith(("--resume=", "-r=")):
            return a.split("=", 1)[1]
    return ""


# Returns: The folder (in the run's scratch) Strix is told is its frozen build's (sys._MEIPASS),
#   holding strix/: each file and folder of its pinned source's package, linked, and bin/
#   strix-tui, its terminal interface's program (the pinned build, an executable copy), which
#   its pinned source alone does not hold (its build compiles it with Go).
# Errors: ValueError where that program is not installed (pinned for Linux).
def tui_home(ctx) -> Path:
    import os

    program = ctx.install_dir / TUI_PROGRAM
    if not program.is_file():
        raise ValueError("Strix's terminal interface is pinned for Linux only, where a live "
                         "preview runs")
    home = ctx.scratch / TUI_HOME
    package = home / "strix"
    file_lock.rmtree(home, ignore_errors=True)
    (package / "bin").mkdir(parents=True)
    for child in sorted((ctx.entry.source_dir / "strix").iterdir()):
        if child.name not in ("bin", "__pycache__"):
            os.symlink(child, package / child.name)
    shutil.copyfile(program, package / "bin" / "strix-tui")
    (package / "bin" / "strix-tui").chmod(0o755)
    return home


class _Runner:
    # The run's copy of the person's own --config file.
    key_files = ("strix-config/*",)

    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == VIEW:
            return self._view(ctx)
        target = ctx.inputs.get("target")
        if target is None:
            raise ValueError("Strix needs a target")
        python = ctx.install_dir / "venv" / "bin" / "python"
        source = ctx.entry.source_dir
        text = Path(target).read_text(encoding="utf-8").strip()
        # The person's app, at the address they confirmed, on a line of its own before the task's words.
        first, _, rest = text.partition("\n")
        app = first.strip() if re.fullmatch(r"https?://\S+", first.strip(), re.IGNORECASE) else ""
        text = rest.strip() if app and rest.strip() else text
        targets, instruction, mode = read_task(text, ctx.workspace)
        targets = targets or ([app] if app and text != app else [])
        options, config = config_option(ctx, scanner.task_options(ctx, "strix", REFUSED))
        options, servers = file_options(ctx, options)
        base = model_env.base_url(ctx)
        strix_model = model_env.litellm_model(ctx, "openai-chat")
        # Where its runs are kept (Strix keeps ./strix_runs/ where it starts).
        work = work_of(ctx, resumed(options))
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        resuming = any(a in ("--resume", "-r") or a.startswith(("--resume=", "-r="))
                       for a in options)

        # Strix takes its model from STRIX_LLM (settings.py), not a CLI flag: its own
        # `-m`/`--scan-mode` chooses quick/standard/deep (default deep), and
        # `--max-budget`/`--max-budget-usd` must be > 0, so neither is passed here. The
        # scan mode is left at its default; Haskap's own spending limits apply at the proxy.
        if resuming:
            # Its resumed run keeps its own targets (--resume picks up where it left off); the
            # task's words, when it has any, are its new instruction.
            words = instruction if targets else "\n".join(
                line for line in text.splitlines()
                if not line.lstrip().lower().startswith(("strix:", "mode:"))).strip()
            asked = ["--instruction", words] if words else []
        elif targets:
            asked = [x for t in targets for x in ("-t", t)]
            asked += ["--instruction", instruction] if instruction else []
        else:
            asked = ["-t", target_of(text, ctx.workspace) if "\n" not in text else text]
        library = (ctx.inputs or {}).get("library")
        # (Those an option names are given by it: settings, its servers, its instructions.)
        named = {a.partition(":")[0] for a in options} | {
            str(own_file(ctx, a.partition("=")[2] or a) or "")
            for a in scanner.task_options(ctx, "strix")}
        files = [p for p in sorted(Path(library).rglob("*")) if p.is_file()
                 and str(p.resolve()) not in named] if library is not None else []
        interactive = getattr(getattr(ctx, "entry_point", None), "id", "") == INTERACTIVE
        # (Its --fail-on gates a headless run's exit status only.)
        gate = [] if interactive or any(a.split("=", 1)[0] == "--fail-on" for a in options) \
            else ["--fail-on", "medium"]
        args = (*asked, *(() if interactive else ("-n",)), *gate,
                *(["-m", mode] if mode else []),
                *[x for f in files for x in (
                    "--workspace-file", f"{f}:{f.relative_to(library).as_posix()}")], *options)
        argv = (str(python), str(SHIM / "haskap_strix.py"), *args)
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(source), "HASKAP_CLIENT_ONLY": ",".join(KEYS),
            "HASKAP_STRIX_FOLDER": str(ctx.workspace), "HASKAP_STRIX_RUN": str(ctx.scratch / OWN_RUN),
            "OPENAI_BASE_URL": base,
            "OPENAI_API_KEY": ctx.proxy_token,
            "LLM_API_BASE": base,
            "LLM_API_KEY": ctx.proxy_token,
            "STRIX_LLM": strix_model,
            "DOCKER_HOST": "unix:///run/haskap-docker.sock",
            "DO_NOT_TRACK": "1",
            "STRIX_TELEMETRY": "off",
            "STRIX_IMAGE": "ghcr.io/usestrix/strix-sandbox:1.4.1",
            # LiteLLM's own model catalogue from its package, never fetched (its prices are
            # Haskap's proxy's to meter).
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            # Its web search, on the person's account (Perplexity or Exa), when connected.
            **{k: v for k, v in _accounts(ctx).items()
               if k in ("PERPLEXITY_API_KEY", "EXA_API_KEY")},
            # With a config file, what it may not route elsewhere (CONFIG_PINNED).
            **({"DEDUPE_LLM_API_KEY": ctx.proxy_token, "DEDUPE_LLM_API_BASE": base,
                "STRIX_RUNTIME_BACKEND": "docker"} if config is not None else {}),
        }
        if interactive:
            # Its terminal interface, in a terminal only the person types in; no update prompt
            # (its installation is pinned).
            env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor",
                        "STRIX_NO_UPDATE_CHECK": "1"})
            env.pop("NO_COLOR", None)
            argv = terminal.command(ctx, (str(python), str(SHIM / "haskap_strix_tui.py"),
                                          str(tui_home(ctx)), *args), "Strix")
        hosts, node = server_needs(servers, roots_of(ctx)) if servers is not None else ((), False)
        tools: tuple[Path, ...] = ()
        if servers is not None:
            from harness.runtime import toolchains

            found = toolchains.node() if node else None
            tools = (found["home"],) if found else ()
            env["PATH"] = jail_path(*((found["bin"],) if found else ()), python.parent)
        return LaunchPlan(argv=argv, env=env, chdir=work,
                          ro=(*self._reads(ctx), *tools,
                              *((Path(library),) if library is not None else ())),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, work), hosts=hosts)

    # Returns: What each of its programs reads: its installation, its pinned source, its shims.
    def _reads(self, ctx) -> tuple[Path, ...]:
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        return (ctx.install_dir, ctx.entry.source_dir, HERE, HERE.parent / "_shared" / "injail",
                *((interpreter,) if interpreter else ()))

    # Returns: The launch of its web viewer (`strix view`) on the run the task's "run:" line names,
    #   or its newest, on VIEW_PORT of the jail's loopback.
    # Errors: ValueError where there is no such run.
    def _view(self, ctx):
        from harness.entries import homes

        task = (ctx.inputs or {}).get("target")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        m = re.search(r"^\s*run\s*:\s*(\S+)\s*$", text, re.IGNORECASE | re.MULTILINE)
        work = work_of(ctx, m.group(1) if m else "")
        kept = kept_by_project.names(work.parent)
        if not kept:
            raise ValueError("there is no run of Strix's on this project to view yet: test a target first")
        if m and m.group(1) not in kept:
            raise ValueError(f"Strix kept no run named {m.group(1)!r}: it has "
                             + ", ".join(kept[-20:]))
        # Where its viewer keeps an email address the person verified there.
        own = homes.home(ctx.entry.id) / "viewer"
        own.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(own), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
               "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(ctx.entry.source_dir), "DO_NOT_TRACK": "1",
               "STRIX_TELEMETRY": "off", "STRIX_NO_UPDATE_CHECK": "1"}
        argv = (str(ctx.install_dir / "venv" / "bin" / "python"), str(SHIM / "haskap_strix.py"),
                VIEW, *((m.group(1),) if m else ()), "--port", str(VIEW_PORT), "--no-open")
        # (Its agents' record is an SQLite database, which a reader of a run still going on locks.)
        return LaunchPlan(argv=argv, env=env, chdir=work, ro=self._reads(ctx),
                          rw=(ctx.outputs_dir, ctx.scratch, own, work), hosts=(RELAY,))

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == VIEW:
            from harness.entries.contract import Outcome

            ok = returncode in (0, -2, -15, 130, 143) and not problems
            return Outcome(status="completed" if ok else "failed", outputs=outputs,
                           problems=problems, detail="Strix's viewer was closed." if ok else
                           f"Strix's viewer exited with status {returncode}.")
        run = this_run(work_of(ctx) / "strix_runs", ctx.scratch)
        if run is not None:
            # Every file of its run, as it wrote them.
            # (Its jail could write there and in its outputs: no link out of either is followed.)
            anchored.put_tree(run, ctx.outputs_dir, f"strix/{run.name}")
            md_files = [n for n in anchored.names_in(run.parent, run.name) if n.endswith(".md")]
            for name, to in (("findings.sarif", scanner.FINDINGS),
                             *((n, "report.md") for n in md_files[-1:])):
                with contextlib.suppress(FileNotFoundError, anchored.UnsafePath):
                    anchored.put_file(run, name, ctx.outputs_dir, to)
        outputs, problems = collect_outputs.collect(ctx)
        if getattr(getattr(ctx, "entry_point", None), "id", "") == INTERACTIVE:
            return _interactive_outcome(ctx, returncode, outputs, problems, run)
        return scanner.interpret(ctx, returncode, outputs, problems,
                                 name="Strix", noun="vulnerabilities",
                                 ran=frozenset({0, 2}),
                                 failed_why={1: "Strix could not start or reach the target"})


# Returns: How its interactive mode ended: closed (Strix quit, or the run stopped) with its run
#   kept, its findings counted when it wrote them; failed when it could not start.
def _interactive_outcome(ctx, returncode, outputs, problems, run):
    from harness.entries.contract import Outcome

    if returncode not in (0, -15, 143) or problems:
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Strix's interactive mode exited with status {returncode}.")
    if any(o.path.name == scanner.FINDINGS for o in outputs):
        found = scanner.interpret(ctx, 0, outputs, problems, name="Strix",
                                  noun="vulnerabilities")
        if found.status == "completed":
            return found
    kept = (f" its run {named(run.name)} is kept (\"strix: --resume {named(run.name)}\" picks it up)"
            if run is not None else " it started no scan")
    return Outcome(status="completed", outputs=outputs,
                   detail=f"Strix's interactive mode was closed;{kept}.")


RUNNER = _Runner()


def _accounts(ctx) -> dict[str, str]:
    from harness.entries import accounts

    return accounts.env_for(ctx.entry.manifest)
