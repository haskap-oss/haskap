#!/usr/bin/env python3
"""Stage the canonical checkout and shared desktop adapter; never starts a backend."""
from pathlib import Path
import hashlib
import importlib.util
import json
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = Path(__file__).resolve().parent / 'staged' / 'Haskap'


def stage(destination: Path = DEFAULT) -> dict:
    destination = destination.resolve()
    if destination.exists():
        raise ValueError('Staging directory exists; remove only generated desktop/electron/staged before rebuilding.')
    spec = importlib.util.spec_from_file_location('haskap_mac_builder', ROOT / 'scripts/build_macos_app.py')
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    destination.mkdir(parents=True)
    try:
        count = builder.stage_source(destination)
        # stage_source packages the same current frontend/backend and the
        # reviewed source-only Mac compatibility overlay; no compiled host.
        fingerprint = hashlib.sha256()
        for source in sorted(destination.rglob('*')):
            if source.is_file():
                fingerprint.update(source.relative_to(destination).as_posix().encode() + b'\0')
                fingerprint.update(hashlib.sha256(source.read_bytes()).digest())
        manifest = {'digest': fingerprint.hexdigest(), 'sourceFiles': count,
                    'canonicalSource': 'current checkout', 'runtimeStarted': False,
                    'nativeLinux': True, 'macBackend': 'private Linux Lima VM',
                    'windowsBackend': 'existing local Docker Linux engine'}
        (destination / 'SOURCE-REVISION.json').write_text(json.dumps(manifest, indent=2) + '\n')
        return manifest
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise


if __name__ == '__main__':
    print(json.dumps(stage(Path(sys.argv[1]) if len(sys.argv) == 2 else DEFAULT), indent=2))
