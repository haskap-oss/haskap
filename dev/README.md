# Optional developer tools

The desktop runtime does not need this folder. It contains the preview and demo
servers, source catalogue generator, provider/model probes, trial fixtures,
negative-control research tools, brand asset builder and source release builder.
Tests stay in `tests/`; the isolated test runner stays at `scripts/run_tests.py`.

A normal Git checkout includes everything. `scripts/` retains small compatibility
entry points so existing Makefile commands and test imports continue to work.
For example, `python scripts/ui_preview.py --export Preview.html` runs the
implementation at `dev/tools/ui_preview.py`. Preview fixtures never start agents.
Some other tools can contact paid providers or modify disposable repositories;
read their `--help` and existing approval requirements before running them.

Desktop CI publishes **Haskap-DeveloperTools-<version>.zip** separately from
installers. Extract its `dev/` folder into the **matching version's source root**
(the directory containing `harness/`, `scripts/`, and `tests/`). Compare the
archive's `.sha256` and `.manifest.json` with the matching build. Never overwrite
a different version's developer tools. App bundles are signed build products;
use a matching source checkout for development rather than editing a signed app.

Build the optional overlay without starting an app or backend:

```sh
python dev/build_package.py --out /tmp/haskap-developer-package
```

The installed runtime retains its test suite. The complete source test suite
also exercises developer commands, so it requires this optional folder. Quick
installation checks remain available without developer tools; absence of this
folder must never be reported as a successful full-suite run.
