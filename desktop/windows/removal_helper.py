"""Private app-driven Windows removal, using only the bundled fixed NSIS identity.

Copied beside its standard-library dependencies before the installed app closes.
No registry command is parsed or executed; Docker resources are never removed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


safety = _load('haskap_removal_safety', 'removal_safety.py')
inventory = _load('install_inventory', 'install_inventory.py')
identity = _load('uninstall_identity', 'uninstall_identity.py')


def _normalized(value):
    return json.loads(json.dumps(value))


def plan_request(spec: dict):
    home = Path(spec['home']).absolute()
    if home != Path.home().absolute():
        raise safety.UninstallError('The request does not belong to this Windows user.')
    if spec.get('extra_paths_app') or spec.get('include_vm'):
        raise safety.UninstallError('Extra installation paths and VMs are not selected on Windows.')
    if not spec.get('app'):
        raise safety.UninstallError('The running Windows installation was not identified.')
    root = safety.safe_path(Path(spec['app']))
    receipt = safety.safe_path(Path(spec.get('receipt') or home / 'haskap-removal-receipt.txt'))
    if receipt.parent != home or receipt.is_dir():
        raise safety.UninstallError('The receipt must be a file directly in the home folder.')
    plan = safety.Plan(spec['mode'], 'win32', home)
    if plan.mode == 'all':
        for variable, fallback in [('APPDATA', home / 'AppData/Roaming'),
                                   ('LOCALAPPDATA', home / 'AppData/Local')]:
            parent = safety.safe_path(Path(os.environ.get(variable, str(fallback))))
            if home not in parent.parents:
                raise safety.UninstallError('Custom Windows data locations are retained.')
            for name in ('Haskap', 'haskap-desktop'):
                data = parent / name
                if data == root or data in root.parents or root in data.parents:
                    raise safety.UninstallError('Application and data paths overlap.')
                safety._existing(plan, data)
    return root, receipt, plan


def process_request(spec_path: Path, *, check_only: bool = False) -> None:
    spec = safety.load_spec(spec_path)
    root, receipt, plan = plan_request(spec)
    authorization = spec_path.with_name('authorization.json')
    if check_only:
        snapshot = identity.authorize(root)
        # The snapshot is created by the helper, never supplied by renderer code.
        with authorization.open('x', encoding='utf-8') as stream:
            json.dump({'installation': _normalized(snapshot),
                       'data': {str(path): list(value) for path, value in plan.identities.items()}}, stream)
        return
    expected = json.loads(safety.safe_path(authorization).read_text(encoding='utf-8'))

    def write(outcome: str) -> None:
        text = ['Haskap removal (confirmed in the Haskap app) - ' + outcome,
                'mode: ' + plan.mode, 'native uninstaller: ' + str(root),
                'Docker resources and custom data locations are retained.']
        text.extend('remove: ' + str(path) for path in plan.paths)
        safety.write_receipt(receipt, '\n'.join(text) + '\n')

    write('planned')
    try:
        snapshot = identity.authorize(root)
        if (_normalized(snapshot) != expected.get('installation')
                or {str(path): list(value) for path, value in plan.identities.items()} != expected.get('data')):
            raise safety.UninstallError('The installation changed after confirmation; nothing was removed.')
        if spec.get('wait_pid'):
            safety.wait_for_exit(spec['wait_pid'])
        safety.assert_no_haskap_windows()
        identity.recheck(root, snapshot)
        # Validate all data identities before uninstalling, then validate them again
        # after NSIS finishes. Native uninstall is configured to preserve app data.
        for path in plan.paths:
            safety.safe_path(path)
            info = path.stat()
            if plan.identities[path] != (info.st_dev, info.st_ino):
                raise safety.UninstallError('Selected data changed after confirmation.')
        write('verified')
        identity.execute(root, snapshot)
        safety._remove_paths(plan)
    except Exception as error:
        write('stopped; removal may be incomplete: ' + str(error))
        raise
    write('completed')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-app', required=True, type=Path)
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args(argv)
    try:
        if sys.platform != 'win32':
            raise safety.UninstallError('This helper requires Windows.')
        process_request(args.from_app, check_only=args.check_only)
        return 0
    except Exception as error:  # noqa: BLE001 - any failure is reported, never a traceback
        print('Removal stopped: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())