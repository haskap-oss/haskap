<!-- adapters/knowledge_work_data_adapter/brief.md
Purpose: What Knowledge Work Data's host is told before the task: its Python with the
  packages its skills use, no connectors, no network, and that it asks the person through
  Haskap's ask_person tool where a skill asks. {source} is filled in per run; this comment is
  left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Knowledge Work Data runs here

Its skills are in `{source}/data/skills/<skill>/`, read-only. `python3` on your PATH is the
pack's own Python with pandas, numpy, scipy, statsmodels, matplotlib, seaborn, plotly,
DuckDB, openpyxl and pyarrow already installed: do not install anything.

- **No connectors.** No data warehouse, notebook or analytics tool is connected. Work on the
  files and databases in the working copy; run SQL on them with DuckDB
  (`python3 -c "import duckdb; ..."`), as the skills say to do without a connector.
  data-context-extractor discovers the schema the same way, from a DuckDB database, an
  SQLite one (Python's own sqlite3) or the CSV and Parquet files in the working copy, and
  writes its skill there.
- **No network.** Do not fetch data or pages. A dashboard page may load its chart library
  from its CDN when the person opens it; nothing else is fetched.
- **Ask the person when a skill says to.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page
  and waits for the answer, the run held meanwhile. Ask what the task does not already answer,
  one question at a time; if no answer comes, decide from the task and say what you assumed
  in your summary.
- **Work in the working copy.** Write your queries, charts and write-up there.

## The task
