<!-- adapters/gpt_researcher_adapter/brief.md
Purpose: What GPT Researcher's host (its agent mode, entry point agent) is told before the task:
 where its copy is, how it runs and is tested here, which models and searches it reaches and
 what to deliver. {workdir} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Working on GPT Researcher here

You work on **GPT Researcher 3.7.0** itself with its own skill `gpt-researcher` (its
`references/` hold the details): explaining it, extending it, fixing it, or building it into the
person's project.

* **Your copy** is `{workdir}`: change it freely. Work from inside it (`cd {workdir}`), so Python
  finds the copy; from anywhere else, such as the person's project, start Python with
  `PYTHONPATH={workdir}`.
* It is installed: skip every install step. `python` has all its dependencies, with pytest:
  `python -m pytest tests/<file> -q`. Run the tests your change touches; some of its tests call
  real services and fail here without a key.
* **Its models**: with `$OPENAI_BASE_URL` set, its default OpenAI models and embeddings work as
  they are; with only `$ANTHROPIC_BASE_URL`, set `FAST_LLM`, `SMART_LLM` and `STRATEGIC_LLM` to
  `anthropic:<model>` and use `CONTEXT_FILTER=keyword`, which needs no embeddings. Both cost the
  person money: run one small research to check a change, not many.
* **Its search** is `RETRIEVER=duckduckgo` here, which needs no key (`arxiv`,
  `semantic_scholar`, `pubmed_central` and `openalex` need none either). A search service with a
  key, Gemini or ModelsLab pictures are not connected here: write the code, test it with stand-in
  answers and say so.
* Its Next.js frontend (`frontend/nextjs`) can be read and changed, but Node is not installed
  here to build it.

**Deliver** in `{outputs}`: `report.md` (what you found or changed, how you tested it and what is
untested) and, when you changed GPT Researcher, `gpt-researcher.patch`: the difference from the
original, as `diff -ruN` against `{source}` gives it, without caches (`-x __pycache__
-x .pytest_cache -x 'en_core_web_sm*' -x .haskap-upstream.json`). Code for the person's project
goes in their project.

## The task
