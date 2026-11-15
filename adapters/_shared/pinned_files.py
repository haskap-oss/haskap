# adapters/_shared/pinned_files.py
# Purpose: Finds an entry's pinned data files (model weights, voices, fonts: its manifest's
#   install.data, fetched and checked against their sha256 and size by
#   harness.entries.install when the entry is installed) in its installation, and says why
#   one cannot be used before a run starts, so an adapter never names a path by hand and
#   nothing is ever fetched from inside a jail (which has no network).
# Used by: adapters/kokoro_onnx_adapter/runner.py, adapters/moneyprinter_turbo_adapter/
#   runner.py, tests/entries.

from __future__ import annotations

from pathlib import Path, PurePosixPath


# Returns: The pinned data file of ``entry`` (a registry Entry) named ``name`` (the last
#   part of its install.data ``to``), as a path in its installation ``install_dir``.
# Errors: ValueError when the manifest pins no such file.
def path_of(entry, install_dir: Path, name: str) -> Path:
    for d in entry.manifest.install.data:
        if PurePosixPath(d.to).name == name:
            return Path(install_dir) / d.to
    raise ValueError(f"{entry.manifest.name} pins no data file {name}")


# Returns: Why the pinned data files ``names`` of ``entry`` cannot be used from its
#   installation ``install_dir`` ("" when each is there as a plain file of its pinned
#   size). The installation's marker, written only once every file was checked against its
#   sha256, is what says they are the pinned ones; this catches one removed or cut since.
def problem(entry, install_dir: Path, *names: str) -> str:
    sizes = {PurePosixPath(d.to).name: d.size for d in entry.manifest.install.data}
    for name in names:
        try:
            path = path_of(entry, install_dir, name)
        except ValueError as exc:
            return str(exc)
        if not path.is_file() or path.is_symlink():
            return (f"{name} is not in its installation (harness entries install "
                    f"{entry.id} fetches its pinned files)")
        if sizes.get(name) and path.stat().st_size != sizes[name]:
            return (f"{name} is not the pinned file (harness entries install {entry.id} "
                    "installs it again)")
    return ""
