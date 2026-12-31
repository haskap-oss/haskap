"""Linux desktop login must use the same verified CLI/config as its backend."""
import importlib.util
import io
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from harness.subscription import claude_code

ROOT = Path(__file__).resolve().parents[3]


def load():
    spec = importlib.util.spec_from_file_location(
        'linux_claude_signin_test', ROOT / 'desktop/linux/claude_signin.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_login_requires_a_terminal_before_reading_or_starting_the_runtime():
    module = load()
    with patch.object(module.sys, 'stdin', io.StringIO()), \
            patch.object(claude_code, 'installed') as installed, \
            patch.object(module.os, 'execve') as execute, \
            pytest.raises(RuntimeError, match='attached terminal'):
        module.main()
    installed.assert_not_called()
    execute.assert_not_called()


@pytest.mark.parametrize('found,refusal,message', [
    (None, '', 'Start Haskap first'),
    ({'binary': '/verified/claude'}, 'tampered binary', 'tampered binary'),
])
def test_missing_or_tampered_runtime_never_starts(found, refusal, message):
    module = load()
    with patch.object(module.sys, 'stdin', Mock(isatty=Mock(return_value=True))), \
            patch.object(claude_code, 'installed', return_value=found), \
            patch.object(claude_code, 'binary_refusal', return_value=refusal), \
            patch.object(module.os, 'execve') as execute, \
            pytest.raises(RuntimeError, match=message):
        module.main()
    execute.assert_not_called()


def test_verified_login_preserves_backend_config_and_excludes_api_credentials(tmp_path):
    module = load()
    config = tmp_path / 'backend-account/config'
    found = {'binary': '/verified/claude'}
    # execve replaces the helper in production; raise to observe its exact call.
    with patch.object(module.sys, 'stdin', Mock(isatty=Mock(return_value=True))), \
            patch.object(claude_code, 'installed', return_value=found), \
            patch.object(claude_code, 'binary_refusal', return_value='') as verify, \
            patch.object(claude_code, 'terminal_dir', return_value=config), \
            patch.dict(module.os.environ, {'ANTHROPIC_API_KEY': 'secret',
                                          'ANTHROPIC_AUTH_TOKEN': 'secret',
                                          'CLAUDE_CODE_OAUTH_TOKEN': 'secret',
                                          'HASKAP_HOME': str(tmp_path)}), \
            patch.object(module.os, 'chdir') as moved, \
            patch.object(module.os, 'execve', side_effect=RuntimeError('replaced')) as execute, \
            pytest.raises(RuntimeError, match='replaced'):
        module.main()
    verify.assert_called_once_with(found)
    binary, args, env = execute.call_args.args
    assert binary == '/verified/claude'
    assert args == [binary, 'auth', 'login', '--claudeai']
    assert env['CLAUDE_CONFIG_DIR'] == str(config)
    assert env['HASKAP_HOME'] == str(tmp_path)
    assert not {'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN'} & env.keys()
    moved.assert_called_once_with(config)