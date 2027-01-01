# adapters/shinka_evolve_adapter/shim/haskap_shinka_run.py
# Purpose: "Improve a measured result" with ShinkaEvolve, unmodified: runs its documented
#   headless command (`shinka_run`: python -m shinka.cli.run) on the person's task folder
#   (their evaluate.py and initial program, copied into the run's scratch so ShinkaEvolve
#   never writes the working copy), its models the run's through Haskap's proxy as their own
#   "local/<model>@<url>" OpenAI-compatible connections (the run's one model, or an ensemble a
#   "models:" line names, a bandit selecting among them), its embeddings (its novelty search)
#   there too, its meta recommendations on, its own concurrency (or the task's), its own price table only
#   (SHINKA_PRICING_MODE=offline), its own spending cap (evo.max_api_costs) beside
#   Haskap's, and its optional Weights & Biases logging on the person's own account when
#   --wandb (their WANDB_API_KEY in the environment). Then writes its best program into the working copy (evolved.<ext>), its best
#   score and metrics (OUT/best.json), a short report (OUT/report.md) and its own figures of the
#   evolution (OUT/figures: shinka.plots, haskap_shinka_figures.py). ShinkaEvolve runs
#   with Haskap's grant guard in its process (injail/grant_run.py, when HASKAP_SHARED names
#   the helpers), and this program marks itself non-dumpable, so no program it starts can
#   read the grant token.
#   Its log is kept in WORK/shinka.log; the lines of it that begin one of its steps (BEGINS) are
#   printed as they come, for Haskap's live graph (manifest.yaml signals).
# Used by: adapters/shinka_evolve_adapter/runner.py (run inside the entry's jail with the
#   installation's Python: python -I haskap_shinka_run.py ...).
#
# Exit codes: 0 it kept a best program; 2 no program it tried was correct; 1 anything else.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# How the lines of ShinkaEvolve's own log (shinka/core/async_runner.py) that begin one of its steps
# start: its first evaluation, a proposal (its parent), its patch asked for, applied, sent to be
# evaluated, and the program kept.
BEGINS = ("Starting initial program evaluation:", "Generating proposal for generation ",
          "Generated patch type:", "Generated FIX patch type:", "Applying patch with language:",
          "Proposal → Eval: gen ", "💾 DB ADD: Adding program to database")

# What its log puts before each line (its time, module and level).
PREFIX = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d - \S+ - [A-Z]+ - ")

# How wide its log's lines are: it wraps them at the terminal's width (80 without one), which would
# cut the words of BEGINS.
WIDTH = "200"


# What ShinkaEvolve keeps in its results of how well each of its models did (shinka/core/async_runner.py), a pickle: it
# loads it when it goes on from them. And the longest that is looked at, in bytes.
BANDIT, MOST = "bandit_state.pkl", 16 << 20
# How numpy writes the kind of a number (never "O", a Python object, which an array holds as the address it is at).
KIND = re.compile(r"[<>|=]?(b1|[iu][1248]|f(2|4|8|12|16)|c(8|16|24|32))")


# What a pickle of names, numbers and arrays of numbers names in place of each thing of numpy's: none makes anything, each
#   only looks at what numpy would be given for it, and raises ValueError unless it is what numpy itself writes.
class _Named:

    def __setstate__(self, _state) -> None:
        raise ValueError("it changes a part of numpy")


# numpy.ndarray, which is named, never called.
class _Array(_Named):
    pass


# numpy.dtype, of numbers alone.
class _Kind(_Named):

    def __call__(self, kind, *flags):
        # (The flags numpy writes: a copy of its own, so that what follows never changes the one all of numpy uses.)
        if not isinstance(kind, str) or not KIND.fullmatch(kind) or len(flags) != 2 or flags[0] is not False \
                or flags[1] is not True:
            raise ValueError("it holds more than numbers")
        return _OneKind(int(kind.lstrip("<>|=")[1:]))


class _OneKind:

    def __init__(self, size: int) -> None:
        self.size = size

    def __setstate__(self, state) -> None:
        if not isinstance(state, tuple) or len(state) != 8 or state[:1] != (3,) or state[1] not in ("<", ">", "|", "=") \
                or state[2:] != (None, None, None, -1, -1, 0):
            raise ValueError("it holds more than numbers")


def _sized(shape, kind, raw) -> None:
    n = 1
    if not isinstance(kind, _OneKind) or not isinstance(raw, (bytes, bytearray)) or not isinstance(shape, tuple):
        raise TypeError("it holds an array of something else")
    for part in shape:
        if type(part) is not int or part < 0:
            raise ValueError("it holds an array of no size")
        n *= part
    if n * kind.size != len(raw):
        raise ValueError("it holds an array of another size")


# One array, empty until its state is set.
class _OneArray:

    def __setstate__(self, state) -> None:
        if not isinstance(state, tuple) or len(state) != 5 or type(state[0]) is not int or state[0] != 1 \
                or not isinstance(state[3], int):
            raise ValueError("it holds an array of something else")
        _sized(state[1], state[2], state[4])


class _Reconstruct(_Named):

    def __call__(self, of, shape, kind):
        if not isinstance(of, _Array) or shape != (0,) or type(shape[0]) is not int or kind not in (b"b", "b"):
            raise ValueError("it makes an array of something else")
        return _OneArray()


class _Scalar(_Named):

    def __call__(self, kind, raw):
        _sized((), kind, raw)
        return 0.0


class _FromBuffer(_Named):

    def __call__(self, raw, kind, shape, order):
        _sized(shape, kind, raw)
        if order not in ("C", "F"):
            raise ValueError("it holds an array of something else")
        return _Named()


ARRAYS = {("numpy", "ndarray"): _Array(), ("numpy", "dtype"): _Kind(),
          **{(f"numpy.{core}.{part}", name): of for core in ("core", "_core") for part, name, of in (
              ("multiarray", "_reconstruct", _Reconstruct()), ("multiarray", "scalar", _Scalar()),
              ("numeric", "_frombuffer", _FromBuffer()))}}


# Takes away the one in ``results`` when it is anything else: a pickle can name any function, called as it is loaded, and the
#   programs an earlier run evaluated could write there. ShinkaEvolve then begins to choose among its models anew.
def plain_numbers(results: Path) -> None:
    import pickle

    class Reader(pickle.Unpickler):
        def find_class(self, module: str, name: str):
            if (module, name) not in ARRAYS:
                raise pickle.UnpicklingError(f"it names {module}.{name}")
            return ARRAYS[module, name]

    path = results / BANDIT
    if not os.path.lexists(path):
        return
    try:
        if path.is_symlink() or not path.is_file():
            raise pickle.UnpicklingError("it is no file")
        if path.stat().st_size > MOST:
            raise pickle.UnpicklingError("it is too large")
        with open(path, "rb") as f:
            if not isinstance(Reader(f).load(), dict):
                raise pickle.UnpicklingError("it holds no record")
    except Exception as exc:    # noqa: BLE001 (whatever it is, ShinkaEvolve does not load it)
        print(f"Not loaded: how well each model did in the earlier run ({exc})", flush=True)
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()


# Runs ``cmd`` for at most ``timeout`` seconds, its output kept in ``log`` and its steps' lines
#   (BEGINS) printed as they come.
# Returns: Its exit status, or "timeout".
def logged(cmd: list[str], log: Path, timeout: int, **how) -> int | str:
    import threading

    # Copies what it prints to its log, its steps' lines to this program's output.
    def read() -> None:
        with open(log, "wb") as kept:
            for raw in proc.stdout:
                kept.write(raw)
                kept.flush()
                line = PREFIX.sub("", raw.decode("utf-8", "replace").strip())
                if line.startswith(BEGINS):
                    print(line, flush=True)

    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **how)
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        code: int | str = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = "timeout"
    # (An evaluation it left running may still hold its output: not waited for.)
    reader.join(timeout=10)
    return code


# Marks this process (which holds the grant token in its environment) non-dumpable, so no
# other process of the jail can read its /proc environ (injail/confine.py, from HASKAP_SHARED).
# Returns: What its child must run before its program starts: made dumpable again, so the exec
#   check can read the program it starts (None when not marked, or where nothing need be run).
def _not_dumpable():
    shared = os.environ.get("HASKAP_SHARED")
    if not shared:
        return None
    sys.path.insert(0, shared)
    import confine

    # (Windows, where not_dumpable closes the process, starts no program through a function.)
    return confine.dumpable_again if confine.not_dumpable() and sys.platform != "win32" else None


# The languages a first program may be in, in the order ShinkaEvolve looks for them
# (shinka/cli/run.py: INITIAL_EXTENSION_PRIORITY).
EXTENSIONS = (".py", ".go", ".sv", ".jl", ".rs", ".cpp", ".cc", ".cxx", ".cu", ".swift",
              ".json", ".f90", ".f95", ".f03", ".f08")


# Returns: The task folder's initial program (initial.<ext>, ShinkaEvolve's contract), or None.
def initial_of(folder: Path) -> Path | None:
    for ext in EXTENSIONS:
        p = folder / f"initial{ext}"
        if p.is_file():
            return p
    return None


# Its concurrency options, by the names the task's lines give them.
JOBS_FLAGS = {"evaluation_jobs": "--max-evaluation-jobs", "proposal_jobs": "--max-proposal-jobs",
              "db_workers": "--max-db-workers"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--task-text", required=True, type=Path)
    ap.add_argument("--task-dir", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--model", required=True)
    # The ensemble its evolution draws from (each its own local/<model>@<url> connection at the
    # proxy); without it, the run's one --model. The bandit that selects among them generation by
    # generation (evo.llm_dynamic_selection: ucb, ucb1, thompson, fixed, or off); without it, its
    # own default.
    ap.add_argument("--ensemble", action="append", default=[])
    ap.add_argument("--bandit", default="")
    # The models of its meta recommendations, novelty judge and prompt evolution, when they are not
    # the ensemble's; its embeddings' model ("none" for no novelty search); its extra diagnostics.
    for name in ("--meta", "--novelty", "--prompt"):
        ap.add_argument(name, action="append", default=[])
    ap.add_argument("--embedding", default="text-embedding-3-small")
    ap.add_argument("--debug", action="store_true")
    # Its optional Weights & Biases logging, on only when the person connected their W&B account
    # (its key is already in the environment, WANDB_API_KEY; evo.enable_wandb_logging).
    ap.add_argument("--wandb", action="store_true")
    ap.add_argument("--generations", type=int, required=True)
    ap.add_argument("--max-cost", required=True)
    ap.add_argument("--timeout", type=int, default=7000)
    # The task's own settings (--set key=value) and its configuration file (in its task folder).
    ap.add_argument("--set", dest="extra", action="append", default=[])
    ap.add_argument("--config", default="")
    # Its concurrency, as the task sets it (--jobs evaluation_jobs=N ...); else its own.
    ap.add_argument("--jobs", action="append", default=[])
    # Its results folder, kept by Haskap across runs (a new one, or the last one to resume).
    ap.add_argument("--results", type=Path, default=None)
    # What is said of scores that are of another state of the task folder.
    ap.add_argument("--scored-before", default="")
    args = ap.parse_args(argv)
    again = _not_dumpable()
    work = args.work
    shutil.rmtree(work, ignore_errors=True)
    task_dir = work / "task"
    shutil.copytree(args.task_dir, task_dir, symlinks=False,
                    ignore=shutil.ignore_patterns(".git", "results*", "__pycache__"))
    initial = initial_of(task_dir)
    results = args.results or work / "results"
    results.mkdir(parents=True, exist_ok=True)
    plain_numbers(results)
    # Every model it asks for is the run's: its proposals', its meta recommendations' (on, as
    # upstream has them: every 10 generations), its novelty judge's and its prompt evolution's.
    # One model, or (a task's "models:" line) an ensemble, each its own local/<model>@<url>
    # connection at the proxy; a bandit selecting among them generation by generation
    # (evo.llm_dynamic_selection: unset here keeps its own default). Its embeddings (its novelty
    # search: each new program's code embedded, near duplicates judged): its default model,
    # text-embedding-3-small, at Haskap's proxy's embeddings route as its own local
    # OpenAI-compatible connection (harness.runtime.embeddings: OpenAI's on an OpenAI API key,
    # else Haskap's own embedding model).
    models = json.dumps(args.ensemble or [args.model])
    embedding = "none" if args.embedding == "none" else \
        f"local/{args.embedding}@" + args.model.split("@", 1)[1]
    extra = dict(x.split("=", 1) for x in args.extra if "=" in x)
    sets = {**extra, "evo.llm_models": models,
            "evo.meta_llm_models": json.dumps(args.meta) if args.meta else models,
            "evo.novelty_llm_models": json.dumps(args.novelty) if args.novelty else models,
            "evo.prompt_llm_models": json.dumps(args.prompt) if args.prompt else models,
            "evo.embedding_model": embedding,
            "evo.task_sys_msg": args.task_text.read_text(encoding="utf-8").strip(),
            "evo.max_api_costs": args.max_cost,
            "evo.init_program_path": initial.name if initial else "initial.py"}
    if args.bandit:
        # "off" turns selection off (it then picks uniformly at random among the ensemble);
        # any other value is its own strategy name (shinka.core.async_runner).
        sets["evo.llm_dynamic_selection"] = "none" if args.bandit == "off" else args.bandit
        # Its default selection kwargs (cost_aware_coef) are the UCB sampler's; the Thompson and
        # fixed samplers take their own, so clear them for a non-UCB bandit unless the task set its
        # own, letting each sampler use its own defaults.
        if args.bandit not in ("ucb", "ucb1", "off") \
                and "evo.llm_dynamic_selection_kwargs" not in sets:
            sets["evo.llm_dynamic_selection_kwargs"] = "{}"
    if args.wandb:
        # Its own W&B logging, additive to its database and WebUI; it logs to the person's
        # account (WANDB_API_KEY in the environment).
        sets["evo.enable_wandb_logging"] = "true"
    # With Haskap's grant guard in its process (injail/grant_run.py), so neither the
    # evaluations of the programs its model writes nor any other program it starts sees the
    # grant token, nor can read it from another process.
    run_module = ([str(Path(os.environ["HASKAP_SHARED"]) / "grant_run.py")]
                  if os.environ.get("HASKAP_SHARED") else ["-m"])
    config = ["--config-fname", str(task_dir / args.config)] if args.config else []
    cmd = [args.python, *run_module, "shinka.cli.run", "--task-dir", str(task_dir), *config,
           "--results_dir", str(results), "--num_generations", str(args.generations),
           *(["--debug"] if args.debug else []),
           *[x for k, v in (j.split("=", 1) for j in args.jobs)
             for x in (JOBS_FLAGS[k], str(int(v)))],
           *[x for k, v in sets.items() for x in ("--set", f"{k}={v}")]]
    env = {**os.environ, "PYTHONPATH": args.source, "SHINKA_PRICING_MODE": "offline",
           "COLUMNS": WIDTH}
    # Started in (its copy of) the task folder, so the evaluator it runs there reads its files
    # (its data) relative to where it runs, as Haskap's measure runs it from a copy of the result.
    code = logged(cmd, work / "shinka.log", args.timeout, cwd=task_dir, env=env, preexec_fn=again)
    if args.debug:
        args.out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work / "shinka.log", args.out / "shinka.log")
    best = results / "best"
    metrics_file = best / "results" / "metrics.json"
    programs = [p for p in best.glob("main.*") if p.is_file()] if best.is_dir() else []
    if not programs or not metrics_file.is_file():
        tail = (work / "shinka.log").read_text(encoding="utf-8", errors="replace")
        print(f"ShinkaEvolve kept no correct program (exit {code}): {tail[-800:]}",
              file=sys.stderr)
        return 2 if code == 0 else 1
    print("Writing the best program into your working copy", flush=True)
    metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
    evolved = args.workspace / f"evolved{programs[0].suffix}"
    shutil.copyfile(programs[0], evolved)
    generations = sorted(int(p.name.split("_")[-1]) for p in results.glob("gen_*")
                         if p.name.split("_")[-1].isdigit())
    record = {"combined_score": metrics.get("combined_score"), "metrics": metrics,
              "program": evolved.name, "initial": initial.name if initial else "",
              "generations_run": len(generations), "shinka_exit": code}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "best.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    (args.out / "report.md").write_text(
        "# Improve a measured result\n\n"
        f"ShinkaEvolve ran {len(generations)} generations. Its best program scored "
        f"{metrics.get('combined_score')} on your evaluator, and is in `{evolved.name}`.\n\n"
        + (f"{args.scored_before}\n\n" if args.scored_before else "") +
        "Its metrics:\n\n```json\n" + json.dumps(metrics, indent=2) + "\n```\n",
        encoding="utf-8")
    # Its figures: an extra, so their failure is only said.
    subprocess.run([args.python, str(Path(__file__).with_name("haskap_shinka_figures.py")),
                    str(results), str(args.out / "figures")], check=False, timeout=300, preexec_fn=again,
                   env={k: v for k, v in env.items() if not k.endswith("_API_KEY")})
    print(json.dumps({"combined_score": metrics.get("combined_score"),
                      "generations": len(generations)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
