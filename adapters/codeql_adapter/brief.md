<!-- adapters/codeql_adapter/brief.md
Purpose: What CodeQL's host is told before the task: how to build a CodeQL database of the
  working copy, run the security queries and write the findings. {install} and {outputs} are
  filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# CodeQL here

**CodeQL 2.27.5** (GitHub's CodeQL bundle: the CLI and its standard query packs) is `codeql`
on your PATH. Its licence allows it on open-source code, for academic research or a
demonstration, unless the person has a GitHub Advanced Security licence; the person was asked
before this run.

1. **Find the languages** in the working copy (`codeql resolve languages` lists what CodeQL
   supports).
2. **Build a database for each language**, outside the working copy:
   `codeql database create ../codeql-db/<language> --language=<language> --source-root=.`
   For Java, C#, C and C++ add `--build-mode=none` unless the task asks for a traced build
   (then give the project's own build with `--command`). A failed build stops it: read the
   log, fix the command, and build again.
3. **Run the security queries** on each database:
   `codeql database analyze ../codeql-db/<language> codeql/<language>-queries:codeql-suites/<language>-security-extended.qls --format=sarif-latest --output={outputs}/codeql-<language>.sarif`
4. **Confirm each finding**: read its path from source to sink in the code and say whether it
   is a real bug, with the evidence. Write a short report (`{outputs}/codeql-report.md`):
   each confirmed finding with its file, line and fix, and the ones you ruled out and why.

Query packs the task names beyond the bundle's (`codeql pack download <pack>`) come from
GitHub's package registry through Haskap's one way out. Do not change the working copy's code
unless the task asks you to fix what you found.

## The task
