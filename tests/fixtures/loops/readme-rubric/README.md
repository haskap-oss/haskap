# readme-rubric (synthetic loop fixture: Refine against a rubric)

`repo/` is a tiny command line (`greet.py`, flags `--name`, `--times`, `--shout`) with a
one-line README. `repo/rubric/rubric.yaml` is the protected rubric:

* `completeness` (mechanical, `rubric/flags_documented.py`): every flag in `--help` is
  in README.md;
* `examples` (mechanical, `rubric/examples_run.py`): every ```sh example runs and prints
  what its `# ->` lines say;
* `clarity` (judged by the Evaluator, threshold 7, weight 2, with two scored exemplars).

`versions/` are what a stand-in producer writes: `README-v1.md` (a flag missing and a
wrong example: fails both mechanical criteria), `README-generic.md` (passes the
mechanical ones but is generic: the Evaluator flags it and scores clarity 4) and
`README-v2.md` (meets every threshold). `evaluations/` holds the stand-in Evaluator's
answers (`EvaluationOut`). `expected.json` gives the refinement path that completes and
the plateau path that ends `target_unmet` with the best verified version kept. The
improvement rule never counts length. Standard library only.
