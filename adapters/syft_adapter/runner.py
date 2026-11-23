# adapters/syft_adapter/runner.py
# Purpose: How Haskap starts syft as a catalog entry (its project's own pinned release build,
#   unmodified) and reads how it ended. Everything is set through its documented options and
#   environment: `syft scan dir:<working copy>` (read-only), both formats written at once
#   (spdx-json and cyclonedx-json) to the outputs folder, its update check off
#   (SYFT_CHECK_FOR_APP_UPDATE=false; the jail has no network either), no logging, and a
#   configuration file of its own (empty, in the scratch: -c), so a .syft.yaml or
#   .syft/config.yaml in the working copy cannot change what it reads or leaves out. The source
#   is named "workspace", so the run's own folder is not written into the SBOM.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import scanner
from harness.entries.contract import Outcome

SPDX = "sbom.spdx.json"
CYCLONEDX = "sbom.cdx.json"
# Its documented exit code for an error; it exits 0 whether or not it found a package.
FAILED = {1: "an error while reading or writing"}


# Returns: The number of packages in the CycloneDX document ``data`` (its components that
#   are not files), or None when it is not one.
def count_packages(data) -> int | None:
    if not isinstance(data, dict) or data.get("bomFormat") != "CycloneDX" \
            or not isinstance(data.get("components", []), list):
        return None
    return sum(1 for c in data.get("components", [])
               if isinstance(c, dict) and c.get("type") != "file")


# Returns: Why ``data`` is not an SPDX JSON document, or "".
def spdx_problem(data) -> str:
    if not isinstance(data, dict) or not str(data.get("spdxVersion", "")).startswith("SPDX-") \
            or not isinstance(data.get("packages", []), list):
        return f"{SPDX} is not an SPDX JSON document"
    return ""


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class _Runner:

    def prepare(self, ctx):
        config = ctx.scratch / "syft.yaml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("", encoding="utf-8")
        argv = [scanner.program(ctx), "scan", f"dir:{ctx.workspace}", "-c", str(config),
                "--quiet", "--source-name", "workspace",
                "-o", f"spdx-json={ctx.outputs_dir / SPDX}",
                "-o", f"cyclonedx-json={ctx.outputs_dir / CYCLONEDX}"]
        env = scanner.env(ctx, SYFT_CHECK_FOR_APP_UPDATE="false")
        return scanner.plan(ctx, argv, env, chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0:
            why = FAILED.get(returncode, "")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"syft exited with status {returncode}"
                           + (f": {why}" if why else "."))
        n = count_packages(_load(ctx.outputs_dir / CYCLONEDX))
        bad = list(problems)
        if n is None:
            bad.append(f"{CYCLONEDX} is not a CycloneDX JSON document")
        why = spdx_problem(_load(ctx.outputs_dir / SPDX))
        if why:
            bad.append(why)
        if bad:
            return Outcome(status="failed", outputs=outputs, problems=tuple(bad),
                           detail="syft ran but its SBOM is not usable.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"syft listed {n} package{'s' if n != 1 else ''} "
                       "(SPDX JSON and CycloneDX JSON).")


RUNNER = _Runner()
