# adapters/_shared/source_metadata.py
# Purpose: The package metadata a Python project run from its pinned source (install
#   source_use: path, not installed) would have had installed: a .dist-info folder with its
#   name and version, and its entry points when it finds its plugins through them, made in the
#   run's scratch and put on its path. Copied from what the project itself declares, so the
#   program finds itself (importlib.metadata.version) and its plugins as an installed one does.
# Used by: adapters/bandit_adapter/runner.py, adapters/mutmut_adapter/runner.py,
#   adapters/pynguin_adapter/runner.py.

from __future__ import annotations

import configparser
import re
from pathlib import Path


# Returns: The folder (``scratch``/<name>-metadata) holding <name>-<version>.dist-info, with
#   METADATA and, when ``entry_points`` is given, entry_points.txt.
# Errors: ValueError for a name or version that is not a plain one.
def dist_info(scratch: Path, name: str, version: str, entry_points: str = "") -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or \
            not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise ValueError(f"not a package name and version: {name!r} {version!r}")
    root = scratch / f"{name}-metadata"
    info = root / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
                                   encoding="utf-8")
    if entry_points:
        (info / "entry_points.txt").write_text(entry_points, encoding="utf-8")
    return root


# Returns: The entry points a setup.cfg's [entry_points] section declares, as an
#   entry_points.txt says them ("[group]" then "name = module:attr" lines).
def setup_cfg_entry_points(setup_cfg: Path) -> str:
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(setup_cfg, encoding="utf-8")
    lines = []
    for group, value in cfg["entry_points"].items():
        lines.append(f"[{group}]")
        lines += [line.strip() for line in value.splitlines()
                  if line.strip() and not line.strip().startswith("#")]
        lines.append("")
    return "\n".join(lines)
