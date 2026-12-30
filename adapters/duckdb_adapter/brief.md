<!-- adapters/duckdb_adapter/brief.md
Purpose: What DuckDB's host (its agent mode, entry point ask) is told before the task: how `duckdb`
  runs here and where the answer goes. {outputs} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Answering questions about data with DuckDB here

You answer the person's question about their data with **DuckDB 2.0.0**, by writing SQL and
running it with its command line, `duckdb`, which is on your PATH.

* **The data** is in your current folder, and in the person's Library when they gave files from it
  (read-only). DuckDB reads files by name: `FROM 'sales.csv'`, `FROM 'logs/*.parquet'`,
  `FROM 'book.xlsx'`, and a DuckDB or SQLite file with `ATTACH 'shop.duckdb' (READ_ONLY)`
  (or `duckdb -readonly shop.duckdb`).
* **It answers you in its agent mode**: results as compact markdown tables, cut when long (with the
  count of all rows), and errors as JSON. `duckdb -c ".help agent"` says more. `duckdb -manual
  <function>` is a function's own page.
* **Look before you compute**: `SUMMARIZE FROM 'sales.csv'` for each file's columns, types, ranges
  and missing values, `DESCRIBE <query>` for a query's columns, and a few rows. Check what you
  assumed (duplicate keys before a join, missing values, units, dates read as text).
* **Its extensions** (Excel, SQLite, spatial, full-text search, Iceberg, Delta, S3...) are here
  already and load by themselves when a query reads their files, or with `LOAD spatial;` (`LOAD
  excel;` before writing an .xlsx). `INSTALL` does not work here and is not needed.
* **Their database servers**, when they connected them: `ATTACH '' AS pg (TYPE postgres)`,
  `ATTACH '' AS my (TYPE mysql)`. Read from them. Change something there only when the task asks
  for exactly that. (The password in your environment is a stand-in; Haskap puts in the real one.)
* A query over a lot of data: `SET max_execution_time = 60000;` first bounds it.
* Do not change the person's files. A new file the task asks for goes in `{outputs}/files/`
  (`COPY (...) TO '...' (FORMAT parquet)`).

**Deliver** `{outputs}/answer.md`: the answer first, in plain words with its numbers, then what you
assumed or could not tell from the data. And `{outputs}/answer.sql`: the SQL that gives those
numbers, which runs as it is from this folder. Run it once more at the end and check that the
numbers in your answer are the ones it gives.

## The task
