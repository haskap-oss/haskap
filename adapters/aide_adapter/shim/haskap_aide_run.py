# adapters/aide_adapter/shim/haskap_aide_run.py
# Purpose: Runs AIDE inside its jail exactly as its `aide` command does (its console script,
#   aide.run:run, unmodified, from the pinned source on PYTHONPATH, given its documented
#   OmegaConf options as its command line), then puts the best solution AIDE kept
#   (<log_dir>/<experiment>/best_solution.py, AIDE's own file) into the run's workspace as
#   best_solution.py, the entry's code change. One thing is added, outside AIDE: its OpenAI
#   library's Chat Completions call is given the output limit AIDE v0.2.2 names in the
#   Responses API's word (max_output_tokens: aide/backend/backend_openai.py renames
#   max_tokens to it for every request, which that library refuses on Chat Completions), as
#   Chat Completions' own max_completion_tokens (_chat_output_limit), so its report is written
#   on its OpenAI-compatible client too. AIDE's own files are not changed.
#   It also says on its output as each of AIDE's steps begins (_say_steps): AIDE's own progress
#   display is drawn only in a terminal, and Haskap's live graph reads these lines (manifest.yaml
#   signals).
#   With --webui APP (the "webui" entry point), its web UI instead: Streamlit's own command
#   (`streamlit run APP`, as its README starts it) in this process, so its model clients keep
#   the grant in-process like its command's; the web UI's Experiment loads AIDE's
#   config.yaml as its own code does, with the given options merged over it as its command
#   line's would be (its models and folders the run's: _config_options).
# Used by: adapters/aide_adapter/runner.py (its argv: python -m haskap_aide_run).
#
#   python -m haskap_aide_run --workspace DIR -- data_dir=... desc_file=... log_dir=... ...
#   python -m haskap_aide_run --webui APP -- log_dir=... agent.code.model=... ...

from __future__ import annotations

import shutil
import sys
from pathlib import Path


# Returns: (--workspace or --webui, its folder or app, AIDE's own options) from ``argv``.
# Errors: SystemExit(2) when they are not given as above.
def _args(argv: list[str]) -> tuple[str, Path, list[str]]:
    if len(argv) < 3 or argv[0] not in ("--workspace", "--webui") or argv[2] != "--":
        print("usage: haskap_aide_run --workspace DIR | --webui APP -- AIDE_OPTION=VALUE ...",
              file=sys.stderr)
        raise SystemExit(2)
    return argv[0], Path(argv[1]), argv[3:]


# Returns: The log_dir option's value among AIDE's ``options`` (its top log folder).
def _log_dir(options: list[str]) -> Path:
    for opt in options:
        if opt.startswith("log_dir="):
            return Path(opt.split("=", 1)[1])
    raise SystemExit("haskap_aide_run: log_dir must be given")


# Has the OpenAI library's Chat Completions call take the Responses API's max_output_tokens as
#   max_completion_tokens (the same limit in Chat Completions' own word); every other argument
#   is passed as it is.
# Side effects: Wraps openai.resources.chat.completions.Completions.create in this process.
def _chat_output_limit() -> None:
    import functools

    from openai.resources.chat.completions import Completions

    create = Completions.create
    if getattr(create, "_haskap_output_limit", False):
        return

    @functools.wraps(create)
    def wrapped(self, *args, **kwargs):
        if "max_output_tokens" in kwargs:
            limit = kwargs.pop("max_output_tokens")
            kwargs.setdefault("max_completion_tokens", limit)
        return create(self, *args, **kwargs)

    wrapped._haskap_output_limit = True  # type: ignore[attr-defined]
    Completions.create = wrapped  # type: ignore[method-assign]


# Has AIDE's Experiment (its web UI's, aide/__init__.py) load its configuration as its own
#   code does (aide.utils.config._load_cfg: config.yaml, without its command line) with
#   ``options`` (key=value) merged over it, as its command line's would be.
# Side effects: Wraps aide._load_cfg, the name its Experiment calls, in this process.
def _config_options(options: list[str]) -> None:
    import functools

    import aide
    from omegaconf import OmegaConf

    load = aide._load_cfg
    if getattr(load, "_haskap_options", None) is not None:
        return

    @functools.wraps(load)
    def wrapped(*args, **kwargs):
        return OmegaConf.merge(load(*args, **kwargs), OmegaConf.from_dotlist(list(options)))

    wrapped._haskap_options = list(options)  # type: ignore[attr-defined]
    aide._load_cfg = wrapped  # type: ignore[assignment]


# Has ``owner.name`` say ``line`` on its output each time it begins.
# Side effects: Wraps it in this process.
def _says(owner, name: str, line: str) -> None:
    import functools

    call = getattr(owner, name)

    @functools.wraps(call)
    def wrapped(*args, **kwargs):
        print(line, flush=True)
        return call(*args, **kwargs)

    setattr(owner, name, wrapped)


# Has each of AIDE's steps say that it begins: its data preview, its choice of what to work on,
#   its code, the script's run, its review and its report.
def _say_steps() -> None:
    import aide.run
    from aide.agent import Agent
    from aide.interpreter import Interpreter

    for module in (aide, aide.run):
        _says(module, "prep_agent_workspace", "Copying the data into the workspace")
    _says(Agent, "update_data_preview", "Previewing the data")
    _says(Agent, "search_policy", "Choosing what to work on next")
    _says(Agent, "plan_and_code_query", "Writing a plan and a script")
    _says(Interpreter, "run", "Running the script")
    _says(Agent, "parse_exec_result", "Reviewing the script's output")
    _says(aide.run, "journal2report", "Writing the report")


# Serves its web UI: Streamlit's `streamlit run APP` in this process (its server settings
#   from the STREAMLIT_* environment the runner sets), until it is stopped.
# Returns: Streamlit's exit status.
def webui(app: Path, options: list[str]) -> int:
    _chat_output_limit()
    _config_options(options)
    _say_steps()
    from streamlit.web import cli

    sys.argv = ["streamlit", "run", str(app)]
    try:
        cli.main()
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 0
    return 0


# Runs AIDE's command, then copies its best solution into the workspace (or, with --webui,
#   serves its web UI).
# Returns: 0 when AIDE finished and kept a best solution; 4 when it finished without one.
def main(argv: list[str]) -> int:
    mode, path, options = _args(argv)
    if mode == "--webui":
        return webui(path, options)
    workspace = path
    # OmegaConf.from_cli reads sys.argv[1:], as when started as `aide ...`.
    sys.argv = ["aide", *options]
    _chat_output_limit()
    _say_steps()
    from aide.run import run

    run()
    found = sorted(_log_dir(options).glob("*/best_solution.py"))
    if not found:
        print("haskap_aide_run: AIDE kept no best solution", file=sys.stderr)
        return 4
    print("Putting the best solution into your working copy", flush=True)
    shutil.copyfile(found[-1], workspace / "best_solution.py")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
