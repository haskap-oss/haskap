# adapters/promptfoo_adapter/runner.py
# Purpose: How Haskap starts promptfoo as a catalog entry (its pinned npm release, unmodified,
#   on the pinned Node) and reads how it ended. Two entry points, each by the adapter's
#   program (shim/haskap_promptfoo.py, on the system's python3), both on the run's model at
#   Haskap's proxy with the run's grant token, its OpenAI-compatible provider
#   ("openai:chat:<model>", OPENAI_BASE_URL) or, for an Anthropic API connection, its
#   Anthropic one ("anthropic:messages:<model>", ANTHROPIC_BASE_URL):
#   * judge: the task is the rubric; the files judged are those of the ``files`` folder, else
#     the working copy (a check of results gets their copies there); promptfoo's standalone
#     assertions mode grades each with its llm-rubric assertion;
#   * eval: the person's promptfooconfig.yaml (the ``config`` input, else the working copy's),
#     its providers and grader replaced by the run's model.
#   Its telemetry, update check, sharing and remote generation are off by its own documented
#   settings; its home, config folder and cache are in the run's scratch.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env, scanner
from harness.entries.contract import LaunchPlan

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_promptfoo.py"
PYTHON = "/usr/bin/python3"
NODE = "node/bin/node"
PROMPTFOO = "node_modules/promptfoo/dist/src/entrypoint.js"
CONFIGS = ("promptfooconfig.yaml", "promptfooconfig.yml", "promptfooconfig.json")
NONE, NOTHING = 3, 4
# promptfoo's own switches for everything that could reach out, and where it keeps its state.
QUIET = {"PROMPTFOO_DISABLE_TELEMETRY": "1", "PROMPTFOO_DISABLE_UPDATE": "1",
         "PROMPTFOO_DISABLE_SHARING": "1", "PROMPTFOO_DISABLE_REMOTE_GENERATION": "1",
         "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION": "1", "DO_NOT_TRACK": "1"}


# Returns: promptfoo's provider id for the run's model: its OpenAI-compatible one (Chat
#   Completions at the proxy; a re-hosted plan answers it too), or its Anthropic one for a
#   connection that speaks only Messages.
def provider_of(ctx) -> str:
    from harness import providers
    from harness.providers import wire

    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    if not bare:
        raise ValueError("promptfoo needs a model to grade with")
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return f"anthropic:messages:{bare}"
    return f"openai:chat:{bare}"


class _Runner:

    # Returns: The launch of the program in its mode.
    # Errors: ValueError for a missing rubric, nothing to judge, or no config.
    def prepare(self, ctx):
        for rel, what in ((NODE, "Node"), (PROMPTFOO, "promptfoo")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        mode = ctx.entry_point.id
        argv = [PYTHON, "-I", str(SHIM), "--node", str(ctx.install_dir / NODE),
                "--promptfoo", str(ctx.install_dir / PROMPTFOO), "--mode", mode,
                "--provider", provider_of(ctx), "--work", str(ctx.scratch / "promptfoo"),
                "--out", str(ctx.outputs_dir),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120))]
        extra_ro: list[Path] = []
        if mode == "judge":
            task = ctx.inputs.get("task")
            if task is None or not Path(task).read_text(encoding="utf-8").strip():
                raise ValueError("promptfoo's judge needs a rubric (the task)")
            given = ctx.inputs.get("files")
            root = Path(given) if given is not None else ctx.workspace
            if not root.is_dir():
                raise ValueError(f"its files must be a folder: {root}")
            argv += ["--root", str(root), "--rubric", str(task)]
            extra_ro += [Path(task), *((root,) if root != ctx.workspace else ())]
        else:
            given = ctx.inputs.get("config")
            config = Path(given) if given is not None else next(
                (ctx.workspace / c for c in CONFIGS if (ctx.workspace / c).is_file()), None)
            if config is None or not config.is_file():
                raise ValueError("there is no promptfooconfig.yaml to evaluate")
            argv += ["--root", str(config.parent), "--config", str(config)]
            extra_ro += [config.parent] if config.parent != ctx.workspace else []
        env = {**scanner.env(ctx, PATH=f"{(ctx.install_dir / NODE).parent}:/usr/bin:/bin",
                              PROMPTFOO_CONFIG_DIR=str(ctx.scratch / "promptfoo-home"),
                              PROMPTFOO_CACHE_PATH=str(ctx.scratch / "promptfoo-cache")),
               **QUIET,
               # Both its clients at the proxy, with the grant token (never a key).
               "OPENAI_BASE_URL": model_env.base_url(ctx), "OPENAI_API_KEY": ctx.proxy_token,
               "ANTHROPIC_BASE_URL": model_env.base_url(ctx),
               "ANTHROPIC_API_KEY": ctx.proxy_token}
        plan = scanner.plan(ctx, argv, env, ro=[SHIM.parent, *extra_ro], chdir=ctx.scratch)
        return LaunchPlan(argv=plan.argv, env=plan.env, chdir=plan.chdir, ro=plan.ro,
                          rw=plan.rw)

    # Returns: Completed when it evaluated and its findings are SARIF; failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="promptfoo",
                                 noun="failed tests",
                                 failed_why={NONE: "promptfoo could not evaluate",
                                             NOTHING: "there was nothing to judge"})


RUNNER = _Runner()
