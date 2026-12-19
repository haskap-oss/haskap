// adapters/codex_security_adapter/shim/haskap_private_folders.cjs
// Purpose: Has Codex Security's check of its private folders answered in Haskap's Windows jail
//   by haskap_private_folder.py beside this file (which says why, and what it answers). Loaded
//   first in its Node (--require); Codex Security's own files are not changed. Three calls are
//   answered, each recognised by what only that check passes, and every other goes as it is:
//   * its PowerShell script that lists access lists (the folder in its environment's
//     CODEX_SECURITY_CREDENTIAL_ACL_PATH, and the line it ends its list with): "read";
//   * `icacls <that folder> /inheritance:d`, which closes a new folder: "protect";
//   * createPrivateWindowsDirectory of its native helper (windows.node): "make".
//   (Its other icacls calls, which would change a list that lets someone else in, are not: the
//   jail may change no access list, so they fail, and Codex Security refuses to run.)
// Used by: adapters/codex_security_adapter/runner.py, on Windows.
'use strict';

if (process.platform === 'win32') {
  const cp = require('child_process');
  const path = require('path');
  const helper = path.join(__dirname, 'haskap_private_folder.py');
  const python = process.env.PYTHON;
  const record = process.env.HASKAP_CS_FOLDERS;
  const ACL_PATH = 'CODEX_SECURITY_CREDENTIAL_ACL_PATH';
  const COMPLETE = 'CODEX_SECURITY_ACL_COMPLETE:';

  // Returns: what haskap_private_folder.py is asked in place of the program `options` starts,
  //   or null when it is not one of the check's.
  const asked = (options) => {
    const env = new Map((options.envPairs || []).map((pair) => {
      const at = pair.indexOf('=', 1);
      return [pair.slice(0, at).toUpperCase(), pair.slice(at + 1)];
    }));
    const folder = env.get(ACL_PATH);
    if (!folder) return null;
    const args = options.args || [];
    switch (path.win32.basename(String(options.file || '')).toLowerCase()) {
      case 'powershell.exe':
        return String(args[args.length - 1]).includes(COMPLETE) ? ['read', folder, record] : null;
      case 'icacls.exe':
        return args.length === 3 && args[1] === folder && args[2] === '/inheritance:d'
          ? ['protect', folder] : null;
      default:
        return null;
    }
  };

  const spawn = cp.ChildProcess.prototype.spawn;
  cp.ChildProcess.prototype.spawn = function (options) {
    const ask = asked(options);
    if (ask) {
      options.file = python;
      options.args = [python, '-I', helper, ...ask];
    }
    return spawn.call(this, options);
  };

  const dlopen = process.dlopen;
  process.dlopen = function (module, filename, ...rest) {
    const out = dlopen.call(this, module, filename, ...rest);
    if (typeof module.exports?.createPrivateWindowsDirectory === 'function') {
      module.exports = {
        ...module.exports,
        // (A UTF-16 path in a Buffer, as the native one takes; the Windows error, 0 for none.)
        createPrivateWindowsDirectory(folder) {
          const said = cp.execFileSync(python, ['-I', helper, 'make', folder.toString('utf16le')],
            { encoding: 'utf8', windowsHide: true });
          return Number.parseInt(said, 10);
        },
      };
    }
    return out;
  };
}
