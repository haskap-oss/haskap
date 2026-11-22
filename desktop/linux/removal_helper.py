"""Private desktop coordinator for package-managed Linux installations."""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


safety = _load('haskap_deb_safety', 'removal_safety.py')
package = _load('haskap_deb_package', 'package_removal.py')


def plan_request(spec):
    if Path(spec['home']).absolute() != Path.home().absolute():
        raise safety.UninstallError('The request does not belong to this user.')
    if not spec.get('app'):
        raise safety.UninstallError('The running package executable was not supplied.')
    executable = safety.safe_path(Path(spec['app']))
    if executable.name != 'haskap-desktop':
        raise safety.UninstallError('The executable is not the Haskap package executable.')
    if spec.get('include_vm'):
        raise safety.UninstallError('Virtual machines are not selected for package removal.')
    plan = safety.make_plan(mode=spec['mode'], platform='linux', home=Path(spec['home']))
    home = plan.home
    for value in spec.get('extra_paths_app') or []:
        staged = safety.safe_path(Path(value))
        if not staged.exists():
            continue
        if staged.parent not in {home / '.config/Haskap', home / '.config/haskap-desktop'}:
            raise safety.UninstallError('Unexpected staged source location.')
        revision = json.loads(safety.safe_path(staged / 'SOURCE-REVISION.json').read_text(encoding='utf-8'))
        digest = revision.get('digest', '')
        if (not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)
                or staged.name != 'native-' + digest[:16]
                or not safety.safe_path(staged / 'setup.sh').is_file()):
            raise safety.UninstallError('Staged source identity is invalid.')
        if not any(staged == path or path in staged.parents for path in plan.paths):
            safety._existing(plan, staged)
    receipt = safety.safe_path(Path(spec.get('receipt') or home / 'haskap-removal-receipt.txt'))
    if receipt.parent != home or receipt.is_dir():
        raise safety.UninstallError('The receipt must be directly in the home folder.')
    return executable, receipt, plan


def process_request(path: Path, *, check_only=False):
    spec = safety.load_spec(path)
    executable, receipt, plan = plan_request(spec)
    authorization = path.with_name('authorization.json')
    def snapshot():
        return {'package': package.authorize(executable),
                'data': {str(p): list(value) for p, value in plan.identities.items()}}
    if check_only:
        with authorization.open('x', encoding='utf-8') as stream:
            json.dump(snapshot(), stream)
        return
    def write(outcome):
        safety.write_receipt(receipt, '\n'.join([
            'Haskap removal (confirmed in the Haskap app) - ' + outcome,
            'mode: ' + plan.mode, 'package: haskap-desktop',
            *('remove: ' + str(p) for p in plan.paths),
            'Custom data, unrelated files and shared tools are retained.',
        ]) + '\n')
    write('planned')
    try:
        expected = json.loads(safety.safe_path(authorization).read_text(encoding='utf-8'))
        if snapshot() != expected:
            raise safety.UninstallError('The installation changed after confirmation.')
        if spec.get('wait_pid'):
            safety.wait_for_exit(spec['wait_pid'])
        safety.assert_stopped(plan)
        write('verified')
        package.execute(executable, expected['package'])
        safety._remove_paths(plan)
    except Exception as error:
        write('stopped; removal may be incomplete: ' + str(error))
        raise
    write('completed')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-app', required=True, type=Path)
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args(argv)
    try:
        if not sys.platform.startswith('linux'):
            raise safety.UninstallError('This helper requires Linux.')
        process_request(args.from_app, check_only=args.check_only)
        return 0
    except Exception as error:  # noqa: BLE001 - any failure is reported, never a traceback
        print('Removal stopped: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())