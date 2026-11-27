<!-- adapters/gptr_mcp_adapter/brief.md
Purpose: What GPT Researcher MCP's host is told before the task: how to research with its MCP
  tools and where the report goes. {outputs} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# GPT Researcher here

You have **GPT Researcher MCP 0.0.1**'s own server (named `gptr`), on GPT Researcher 0.17.0,
with four tools:

* `conduct_research`: researches `query` on the web on its own: it plans sub-questions,
  searches each with Tavily, reads the pages it finds and gathers what bears on the query.
  It answers with a `research_id`, the research `context` and its `sources` (each title and
  URL). It takes a minute or more.
* `write_report`: writes a report from a research (`research_id`), with an optional
  `custom_prompt` saying what the report should be (its length, structure or focus).
* `get_research_sources` and `get_research_context`: a research's sources, or its full
  context, by its `research_id`.

1. **Research**: call `conduct_research` with the task's question as `query` (several calls
   for a task with separate questions).
2. **Report**: call `write_report` with its `research_id`, and a `custom_prompt` when the task
   asks for a particular kind of report.
3. **Write it**: put the report in `{outputs}/report.md`, its sources listed at the end with
   their URLs, as the tools gave them.

If a tool answers with `"status": "error"`, say what it said: its web search needs the
person's Tavily account and its research their OpenAI API key, and without them it cannot
research. Never write findings the tools did not return, nor sources they did not give.

Do not change the working copy unless the task asks you to.

## The task
