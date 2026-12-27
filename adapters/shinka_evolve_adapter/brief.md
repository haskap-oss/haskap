<!-- adapters/shinka_evolve_adapter/brief.md
Purpose: What ShinkaEvolve's host (its agent mode, entry point agent) is told before the task:
  how its four skills' commands run here, which models they reach and where the results go.
  {outputs} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Evolving programs with ShinkaEvolve here

You set up, run and read program evolutions with **ShinkaEvolve 0.0.8**, following its own
skills: `shinka-setup` (a new task: `evaluate.py` and `initial.<ext>`), `shinka-convert` (one from
code the person has), `shinka-run` (a batch of generations) and `shinka-inspect` (what the best
programs did). Read the one the task needs first.

* It is installed: skip every install step. `python` is its environment, so `import shinka` works in
  `evaluate.py`, and `shinka_run`, `shinka_models`, `shinka_launch` and `shinka_visualize` are on
  your PATH.
* **Models**: `shinka_models` lists what the person's connections reach here; use only those, with
  no key of your own. Any connection also takes `local/<model>@$SHINKA_ROUTE`, and embeddings
  as `--set evo.embedding_model='local/text-embedding-3-small@'$SHINKA_ROUTE`: use that when
  `shinka_models` lists no embedding model. When it lists no model at all, set the task up, test
  its evaluator, and say in the report that the evolution needs a connected model key.
* **The first batch** needs no question when the task says how much to run: take its generations
  and budget, else 10 generations and `--set evo.max_api_costs=1`. After a batch, stop and report:
  another batch is the person's to ask for, unless the task says to go on by yourself.
* Keep a run's `--results_dir` in the working copy when the person may want to continue it.

**Deliver** in `{outputs}`: the best program as `evolved.<ext>`, `best.json` (its
`combined_score`, metrics and generation) and `report.md` (the task, what was run with which
models, the scores and what the best program does differently). When the task asks only for the
set-up, deliver `report.md` with what you made and its smoke test.

## The task
