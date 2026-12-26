# adapters/pynguin_adapter/shim/haskap_pynguin_steps.py
# Purpose: Pynguin's own command line (python -m pynguin, unmodified), saying on its output as each
#   of its steps begins, one marked line each (haskap_pynguin.MARK), which haskap_pynguin.py passes
#   on for Haskap's live graph (manifest.yaml signals): its own log names them only when verbose.
# Used by: shim/haskap_pynguin.py (python -m haskap_pynguin_steps, with Pynguin's arguments).

from __future__ import annotations

import functools
import sys

from haskap_pynguin import MARK

SEARCHING = "Searching for tests"


# Says ``line`` on its output, at once. The output is the one it was started with: while Pynguin
#   runs a test of the module, sys.stdout is not.
def say(line: str) -> None:
    print(MARK + line, file=sys.__stdout__, flush=True)


# Has ``owner.name`` say ``line`` each time it begins, and ``after`` once it is done.
# Side effects: Wraps it in this process.
def _says(owner, name: str, line: str, after: str = "") -> None:
    call = getattr(owner, name)

    @functools.wraps(call)
    def wrapped(*args, **kwargs):
        say(line)
        try:
            return call(*args, **kwargs)
        finally:
            if after:
                say(after)

    setattr(owner, name, wrapped)


# Has each of Pynguin's steps say that it begins, in this process.
def say_steps() -> None:
    from pynguin import generator
    from pynguin.large_language_model.llmagent import LLMAgent

    _says(generator, "_setup_and_check", "Analysing the module", SEARCHING)
    _says(generator, "_generate_assertions", "Adding assertions")
    _says(generator, "_minimize", "Minimising the tests")
    _says(generator, "_export_chromosome", "Writing the tests")
    _says(LLMAgent, "query", "Asking the run's model for tests", SEARCHING)


if __name__ in ("__main__", "__mp_main__"):
    # (The second is its worker process, which Pynguin runs its generation in.)
    say_steps()
if __name__ == "__main__":
    from pynguin.cli import main

    sys.argv = ["pynguin", *sys.argv[1:]]
    sys.exit(main(sys.argv))
