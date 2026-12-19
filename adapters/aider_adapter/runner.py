# adapters/aider_adapter/runner.py
# Purpose: How Haskap starts Aider (Aider-AI/aider at its pinned release, unmodified, run from
#   the read-only upstream folder on its hash-locked environment) as a catalog entry, and reads
#   how it ended. Everything is set through its documented options and variables
#   (aider/args.py; aider.chat/docs/config):
#   * `aider --message <task> --yes-always`, headless: one message, every question it asks
#     answered yes (its shell commands, its file additions, its URL scraping), as its scripting
#     docs run it; every program it starts (the shell commands it runs, git, its linters and
#     test command) checked by Haskap at the kernel first (execve-audit);
#   * its model at Haskap's proxy through its OpenAI-compatible route (litellm's
#     "openai/<model>", OPENAI_API_BASE, the run's grant token as OPENAI_API_KEY): forwarded on
#     a provider that speaks Chat Completions, translated on every other connection. Aider's
#     own settings for the run's model (aider/resources/model-settings.yml: its edit format,
#     repo map, caching and reasoning settings, by the model's own name) are given under that
#     name (--model-settings-file), its weak and editor models the run's own; its context
#     window Haskap's catalogue's (--model-metadata-file);
#   * started with Haskap's grant guard in its process (grant_env.guard_python): the grant is
#     read in-process only, and every program it starts runs without it, in a Landlock domain
#     of its own;
#   * its own options from the task's "aider:" lines (`aider: --auto-test --test-cmd "pytest"`,
#     `aider: --architect`, `aider: --lint-cmd "python: ruff check"`, `aider: --read CONVENTIONS.md`),
#     each as its command line takes it; those that would replace a control are refused
#     (REFUSED: its model and keys, which are the run's; its message, which is the task; its
#     history files, which are kept; its update and analytics switches; its clipboard);
#   * its browser GUI (`aider --gui`, the "gui" entry point): Streamlit on loopback in the
#     jail, opened by the person from the run's page (Haskap's preview), every program it
#     starts checked as above;
#   * its interactive help (a task whose message is `/help <question>`, as its command line
#     takes one: its help extra installed, CPU PyTorch): its embedding model
#     (BAAI/bge-small-en-v1.5, install.optional_data, fetched the first time) read offline
#     from a Hugging Face cache laid out over it in the run's scratch (help_cache), the index
#     it builds of its documentation kept in its home (~/.aider/caches, as Aider keeps it), so
#     only its first /help builds it;
#   * its page scraper (a URL in the task, or /web) on Playwright's Chromium: the Chrome
#     Headless Shell its Playwright pins, installed with it (PLAYWRIGHT_BROWSERS_PATH), and
#     the pinned pandoc it converts pages with on its PATH, so it never installs either;
#   * its update check, release notes and analytics off; its chat history kept as the run's
#     output (aider.chat.history.md), its input history in its scratch; its own user folder
#     (HOME) in the run's scratch, nothing of the person's. A project's own .aider.conf.yml,
#     .env and conventions are read as Aider reads them. Its commits go into the working copy's
#     repository as it makes them (the change is judged against the commit it started from);
#     with no repository in the working copy it makes none (--no-git), rather than creating
#     one in the person's project.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env
from adapters._shared.jail_path import git_folder, jail_path
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Its interactive help's embedding model (aider/help.py), its revision as pinned
# (install.optional_data), and the optional data set that holds it.
HELP_DATA = "help-embeddings"
HELP_MODEL = "BAAI/bge-small-en-v1.5"
HELP_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
# Its page scraper's browser (the Chrome Headless Shell its Playwright pins) and pandoc, in
# the installation (install.extra).
BROWSERS = "browsers"
PANDOC = "pandoc/bin"
HISTORY = "aider.chat.history.md"
SETTINGS = "aider-model-settings.json"
METADATA = "aider-model-metadata.json"
GRANT_ENV = "OPENAI_API_KEY"
# Its browser GUI's port (Streamlit's own default), on loopback in the jail.
GUI_PORT = 8501
# Its options a task's "aider:" line may not give: what Haskap sets for the run.
REFUSED = frozenset({
    "--model", "--weak-model", "--editor-model", "--openai-api-key", "--anthropic-api-key",
    "--openai-api-base", "--openai-api-type", "--openai-api-version",
    "--openai-api-deployment-id", "--openai-organization-id", "--set-env", "--api-key",
    "--model-settings-file", "--model-metadata-file", "--message", "--msg", "-m",
    "--message-file", "-f", "--chat-history-file", "--input-history-file", "--analytics",
    "--analytics-log", "--analytics-posthog-host", "--analytics-posthog-project-api-key",
    "--just-check-update", "--check-update", "--install-main-branch", "--upgrade", "--update",
    "--analytics-disable", "--show-release-notes", "--gui", "--browser", "--copy-paste", "--apply-clipboard-edits", "--yes-always",
    "--4", "-4", "--4o", "--mini", "--4-turbo", "--35turbo", "--35-turbo", "--3", "-3",
    "--deepseek", "--o1-mini", "--o1-preview", "--sonnet", "--haiku", "--opus"})


# Returns: Aider's own options from the task's "aider:" lines, in order.
# Errors: ValueError for one that would replace a control (REFUSED), or a line it cannot read.
def task_options(task: Path) -> list[str]:
    import re
    import shlex

    out: list[str] = []
    for m in re.finditer(r"^\s*aider\s*:\s*(.*?)\s*$", Path(task).read_text(encoding="utf-8"),
                         re.IGNORECASE | re.MULTILINE):
        try:
            args = shlex.split(m.group(1))
        except ValueError as exc:
            raise ValueError(f"the task's aider: line cannot be read: {exc}") from None
        for a in args:
            flag = a.split("=", 1)[0]
            if flag.startswith("-") and (flag in REFUSED or flag.startswith("--no-") and
                                         "--" + flag[5:] in REFUSED):
                raise ValueError(f"the task's aider: line gives {flag}, which Haskap sets for "
                                 "the run")
        out += args
    return out


# Returns: Whether ``message`` (the task's message) is a question for its interactive help, as
#   its commands read one: "/help <question>" (aider/commands.py cmd_help).
def asks_help(message: str) -> bool:
    words = message.split(None, 2)
    return len(words) > 1 and words[0].lower() == "/help"


# Returns: The Hugging Face cache its help reads its embedding model from offline (HF_HOME, its
#   hub/ being llama-index's cache folder, LLAMA_INDEX_CACHE_DIR):
#   in the run's scratch, its model's snapshot at its pinned revision being the optional data
#   folder ``folder`` itself (read-only), its "main" that revision.
def help_cache(ctx, folder: Path) -> Path:
    root = ctx.scratch / "hf"
    repo = root / "hub" / ("models--" + HELP_MODEL.replace("/", "--"))
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "refs" / "main").write_text(HELP_REVISION, encoding="utf-8")
    (repo / "snapshots").mkdir(exist_ok=True)
    snapshot = repo / "snapshots" / HELP_REVISION
    if not snapshot.is_symlink():
        snapshot.symlink_to(folder, target_is_directory=True)
    return root


def _bare(ctx) -> str:
    return ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model


# Returns: The name Aider is given for the run's model: litellm's OpenAI-compatible route.
def model_name(ctx) -> str:
    return "openai/" + _bare(ctx)


# Returns: Whether Haskap's catalogue records that the run's connection sends the run's model
#   images (its "vision" capability). Aider names the model litellm's "openai/<model>", which
#   LiteLLM knows only as an OpenAI model, so a Claude or Gemini model through the proxy takes
#   no picture unless its metadata claims it; this says whether to claim it, so Haskap never
#   claims vision the catalogue does not record. False when the catalogue does not serve it.
def reads_images(ctx) -> bool:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:  # noqa: BLE001 - the registry may be unreadable here (a sandbox): no vision
        return False
    return c is not None and "vision" in c.caps


# Returns: Aider's own settings for the run's model (an entry of its model-settings.yml, by the
#   model's name as Haskap names it, bare, or after any provider's prefix), renamed to the name
#   Aider is given, its weak and editor models that same model; None when it has none.
def model_settings(ctx, source: Path) -> dict | None:
    import yaml

    try:
        known = yaml.safe_load((source / "aider" / "resources" / "model-settings.yml")
                               .read_text(encoding="utf-8")) or []
    except (OSError, ValueError):
        return None
    route, _, bare = ctx.model.partition("/")
    bare = bare or route
    wanted = [ctx.model, f"{route}/{bare}", bare]
    by_name = {str(s.get("name")): s for s in known if isinstance(s, dict)}
    found = next((by_name[w] for w in wanted if w in by_name), None)
    if found is None:
        found = next((s for n, s in by_name.items() if n.endswith("/" + bare)), None)
    if found is None:
        return None
    name = model_name(ctx)
    out = {**found, "name": name}
    out.pop("weak_model_name", None)
    if out.get("editor_model_name"):
        out["editor_model_name"] = name
    return out


# Makes ``link`` lead to the folder ``target``: a symbolic link, or on Windows a junction
# (which needs no privilege there, where a symbolic link does).
def _link_folder(link: Path, target: Path) -> None:
    if link.is_symlink() or (sys.platform == "win32" and link.is_junction()):
        return
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class _Runner:

    # Returns: The LaunchPlan: Aider on the task, in the working copy, its grant guarded.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        source = ctx.entry.source_dir
        if not python.is_file() or not (source / "aider" / "main.py").is_file():
            raise ValueError("the pinned Aider is not installed")
        gui = ctx.entry_point.id == "gui"
        task = ctx.inputs.get("task")
        if not gui and (task is None or not Path(task).read_text(encoding="utf-8").strip()):
            raise ValueError("Aider needs a task")
        options = task_options(Path(task)) if task is not None else []
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        name = model_name(ctx)
        # Headless on the task; or its browser GUI, where the person writes its messages.
        if not gui:
            # The task without its "aider:" lines (they are its options, not its message).
            message = ctx.scratch / "aider-message.md"
            message.write_text("".join(
                line for line in Path(task).read_text(encoding="utf-8").splitlines(True)
                if not line.lstrip().lower().startswith("aider:")), encoding="utf-8")
        mode = (["--gui"] if gui else ["--message-file", str(message), "--yes-always"])
        # Its interactive help: its embedding model (fetched the first time), and the index it
        # builds of its documentation kept in its home, where Aider keeps it (~/.aider/caches).
        help_model = None
        if not gui and asks_help(message.read_text(encoding="utf-8")):
            from harness.entries import install as _install

            help_model = (_install.optional_ready(ctx.entry, HELP_DATA)
                          or _install.fetch_optional(ctx.entry, HELP_DATA))
        from harness.entries import homes

        caches = homes.home(ctx.entry.id) / "caches"
        caches.mkdir(parents=True, exist_ok=True)
        (home / ".aider").mkdir(exist_ok=True)
        _link_folder(home / ".aider" / "caches", caches)
        argv = [str(python), "-m", "haskap_aider", *mode,
                "--model", name, "--no-check-update", "--no-show-release-notes",
                "--analytics-disable", "--no-pretty", "--no-fancy-input",
                "--chat-history-file", str(ctx.outputs_dir / HISTORY),
                "--input-history-file", str(ctx.scratch / "aider.input.history")]
        settings = model_settings(ctx, source)
        if settings is not None:
            path = ctx.scratch / SETTINGS
            path.write_text(json.dumps([settings], indent=2), encoding="utf-8")
            argv += ["--model-settings-file", str(path)]
        context = model_env.context_window(ctx)
        vision = reads_images(ctx)
        if context or vision:
            meta = {"litellm_provider": "openai", "mode": "chat"}
            if context:
                meta["max_input_tokens"] = context
                meta["max_tokens"] = context
            # A vision connection: claim vision and PDF input, so Aider takes a picture or a PDF
            # added with /add or pasted (aider/commands.py, aider/coders/base_coder.py); without
            # it LiteLLM reads the OpenAI name and refuses them on a Claude or Gemini model.
            if vision:
                meta["supports_vision"] = True
                meta["supports_pdf_input"] = True
            path = ctx.scratch / METADATA
            path.write_text(json.dumps({name: meta}, indent=2), encoding="utf-8")
            argv += ["--model-metadata-file", str(path)]
        if not (ctx.workspace / ".git").exists():
            argv.append("--no-git")
        if options:
            # The task's own options, read in its process (shim/haskap_aider.py).
            opts = ctx.scratch / "aider-options.json"
            opts.write_text(json.dumps(options), encoding="utf-8")
            argv[3:3] = ["--haskap-options", str(opts)]
        notes = ctx.inputs.get("notes")
        if notes is not None:
            argv += ["--read", str(notes)]
        library = ctx.inputs.get("library")
        if library is not None:
            for f in sorted(p for p in Path(library).rglob("*") if p.is_file())[:200]:
                argv += ["--read", str(f)]
        hf = (help_cache(ctx, help_model) if help_model is not None else ctx.scratch / "hf")
        env = {
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": os.pathsep.join([str(HERE / "shim"), str(source)]),
            # Its pinned pandoc first (pypandoc finds it on PATH, so it downloads none); git
            # (GitPython runs it from PATH) is on Windows in a folder of its own.
            "PATH": jail_path(ctx.install_dir / PANDOC, python.parent, git=True),
            # Its scraper's Chromium: the Chrome Headless Shell its Playwright pins, installed
            # with it, so it never installs one (aider/scrape.py install_playwright).
            "PLAYWRIGHT_BROWSERS_PATH": str(ctx.install_dir / BROWSERS),
            # Its help's embedding model only from the pinned copy (help_cache), never fetched:
            # llama-index gives its HuggingFace embeddings its own cache folder as the hub's.
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HOME": str(hf),
            "LLAMA_INDEX_CACHE_DIR": str(hf / "hub"),
            "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "OPENAI_API_BASE": model_env.base_url(ctx),
            GRANT_ENV: ctx.proxy_token,
            # litellm's own model catalogue from its package, never fetched.
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "AIDER_ANALYTICS_DISABLE": "true", "AIDER_CHECK_UPDATE": "false",
            # Its GUI's Streamlit on loopback, headless, its usage statistics off.
            "STREAMLIT_SERVER_ADDRESS": "127.0.0.1", "STREAMLIT_SERVER_PORT": str(GUI_PORT),
            "STREAMLIT_SERVER_HEADLESS": "true", "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [*git_folder(), *((Path(task),) if task is not None else ()), ctx.install_dir, source, HERE / "shim", *((interpreter,) if interpreter else ()),
              *((Path(notes),) if notes is not None else ()),
              *((Path(library),) if library is not None else ()),
              *((help_model,) if help_model is not None else ())]
        return grant_env.guard_python(LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.workspace, ro=tuple(ro),
            rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch, caches)))

    # Returns: completed when it exited 0; failed otherwise, with the end of what it said.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "gui" and not problems and returncode in (0, -15, 143):
            return Outcome(status="completed", outputs=outputs,
                           detail="Aider's browser GUI was closed.")
        history = ctx.outputs_dir / HISTORY
        said = history.read_text(encoding="utf-8", errors="replace") if history.is_file() else ""
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Aider finished its task.")
        tail = said.strip().splitlines()[-3:] if said else []
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Aider exited with status {returncode}"
                              + (": " + " ".join(tail)[:400] if tail else "."))


RUNNER = _Runner()
