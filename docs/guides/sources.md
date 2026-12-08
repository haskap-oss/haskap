# Safety checks and known sources

Haskap's safety check (`harness/runtime/risk_checker.py`) looks at a command before it runs.
It reads only the command's own details (the command, a URL and host, a size, a digest, a
file type), the goal and the assignment: never fetched pages, files or tool output.

A command passes at once unless one of these is found in it:

* running a file downloaded this run;
* a `pip install` from a local path, a URL or a requirements file (an install of a package
  by name from the package registries is not risky);
* a download fed to a shell or interpreter (`curl … | sh`, `bash <(curl …)`), which is
  always refused, with no model asked: download the file, then run it as its own command,
  which is checked on its own;
* a download over 100 MB;
* an install from a host not seen before.

Any other risky command is decided by a small model with no tools. If no model can answer,
or its answer cannot be read, the command is refused. A run's decisions are recorded in its
`risk-checks.jsonl`. How a catalog entry's commands reach the check is in
[entries.md](entries.md).

**Settings → Machines → Safety checks** (on by default) is the switch for the commands Haskap
runs in its own workspace (`harness/runtime/download_scope.py`). There, with no model, a
risky command is refused; with the switch off, its commands run without the check.

## Known sources

`config/sources.yaml` declares a few known sources, each with its id, name, kind, URL,
checksum (or `unverified`), licence, terms link, hosts and size limit
(`harness/sources/library.py`). Their hosts count as already seen for the check of
commands in Haskap's workspace, so an install from one is not a first-seen host. A known
source grants nothing else: no model spending, web search, network or other host.
