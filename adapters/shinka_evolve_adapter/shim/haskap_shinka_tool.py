# adapters/shinka_evolve_adapter/shim/haskap_shinka_tool.py
# Purpose: What the `shinka_run`, `shinka_models`, `shinka_launch` and `shinka_visualize` of
#   ShinkaEvolve's skills share in a run of its agent mode: ShinkaEvolve's own command,
#   unmodified, in its pinned environment, its models the run's own routes. ShinkaEvolve reads a
#   .env file in the folder it is started from over what is set (a key there would go to
#   Haskap's proxy in place of the run's grant and be refused), so the routes are set again
#   after it; it names OpenRouter's address in its code, which is the run's route here; and a
#   "local/<model>@$SHINKA_ROUTE" model or embedding goes on the first route the run has.
# Used by: shinka_run.py, shinka_models.py, shinka_launch.py and shinka_visualize.py beside it,
#   tests/entries/test_shinka_evolve_skills.py.

import functools
import importlib
import os
import sys

# The run's routes to the models (manifest pack.tool_routes), the first set one also the key
# of its "local/" models.
KEYS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY")
ROUTES = (*KEYS, "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", "OPENROUTER_BASE_URL",
          "GOOGLE_GEMINI_BASE_URL", "LOCAL_OPENAI_API_KEY")
OPENROUTER = "https://openrouter.ai/api/v1"


# Returns: The run's routes, from environment ``env``.
def routes(env):
    ours = {k: env[k] for k in ROUTES if env.get(k)}
    first = next((ours[k] for k in KEYS if k in ours), "")
    return {**ours, **({"LOCAL_OPENAI_API_KEY": first} if first else {})}


# Makes ``cls``, one of the openai package's clients, reach OpenRouter at ``address``.
def _reach_openrouter(cls, address):
    made = cls.__init__

    @functools.wraps(made)
    def init(self, *args, **kw):
        if str(kw.get("base_url") or "").rstrip("/") == OPENROUTER:
            kw["base_url"] = address
        made(self, *args, **kw)

    cls.__init__ = init


# Runs ShinkaEvolve's module ``module`` as the command ``name``.
def run(name, module):
    ours = routes(os.environ)

    def ours_again():
        for k in ROUTES:
            os.environ.pop(k, None)
        os.environ.update(ours)

    import shinka.env

    ours_again()
    read = shinka.env.load_shinka_dotenv

    def load(*args, **kw):
        found = read(*args, **kw)
        ours_again()
        return found

    shinka.env.load_shinka_dotenv = load
    if ours.get("OPENROUTER_BASE_URL"):
        import openai

        for cls in (openai.OpenAI, openai.AsyncOpenAI):
            _reach_openrouter(cls, ours["OPENROUTER_BASE_URL"])
    sys.argv[0] = name
    raise SystemExit(importlib.import_module(module).main())
