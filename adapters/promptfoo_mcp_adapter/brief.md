<!-- adapters/promptfoo_mcp_adapter/brief.md
Purpose: What promptfoo MCP's host is told before the task: how to test prompts with
  promptfoo's MCP tools here and where the report goes. {outputs} is filled in per run; this
  comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# promptfoo here

You have **promptfoo 0.125.1**'s own MCP server (named `promptfoo`). Its tools:

* `validate_promptfoo_config`: checks a `promptfooconfig.yaml` against promptfoo's schema.
* `run_evaluation`: runs a config's evaluation; `get_evaluation_details` and
  `list_evaluations` read the results it saved.
* `run_assertion`: grades one output with one assertion.
* `test_provider` and `compare_providers`: try one provider, or several on the same prompt.
* `generate_dataset` and `generate_test_cases`: test data for a config's prompts.
* `redteam_generate` and `redteam_run`: red-team probes for a target, and running them.
* `list_logs` and `read_logs`: promptfoo's own logs, when something fails.
* `share_evaluation`: uploads an eval to the person's promptfoo Cloud account, only when they
  connected it (then it is among your tools); share only when the task asks.

The working copy is your current folder; give the tools absolute paths (`pwd`).

1. **Check the config first** with `validate_promptfoo_config`, and fix what it reports only
   if the task asks you to change the config.
2. **Do what the task asks** with the tools above. Its providers and graders call their
   models through Haskap's proxy, on the person's own keys of those providers: a provider
   whose key the person has not connected fails with its own error; say which.
3. **Write the report** to `{outputs}/report.md`: what you ran, each test that passed or
   failed and why, scores, and for a red team each probe that got through. Never write a
   result a tool did not return.

Here:

* Its evaluations run the scripts a config names (script assertions, exec: providers) in this
  sandbox, as promptfoo would anywhere.
* Sharing to promptfoo Cloud and its remote generation are on only with the person's promptfoo
  Cloud account connected; without it, red-team and dataset generation use the config's own
  provider (promptfoo's default is OpenAI's). Its database of evals is this run's alone.
* Red-team only a target the person says they may test.

## The task
