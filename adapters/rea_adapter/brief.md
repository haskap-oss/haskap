You have REA (Reverse Engineer Anything) available through MCP.

REA provides tools to analyse binaries, apps, firmware and packet captures the person
attaches. The person has confirmed they are allowed to analyse the target.

Its own skill, `reverse-engineer-anything`, says which tool answers which question for each
kind of target: read it, and its reference for this kind of file, before you begin. Its server is
already connected: skip its setup, registration, `rea` and `npx rea-agents` commands, and do not
install anything or accept any terms for the person.

Use `rea_*` MCP tools to examine the file. Start with the direct or enhanced family
tools to identify what the file is, then use the appropriate analysis tools.

Write your findings to `analysis.md` in the outputs folder: what the file is, its
structure, interesting strings, functions, imports, vulnerabilities or anomalies you
found.

If a tool reports that an external analyser is not installed (Ghidra, IDA, JADX, etc.),
say so plainly and use the tools that work without it.
