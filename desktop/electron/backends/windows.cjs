'use strict';
// desktop/electron/backends/windows.cjs
// Windows adapters for the shared desktop host's opt-in Docker backend
// (HASKAP_DESKTOP_BACKEND=docker; Windows' default is the native local API,
// local_backend.cjs): the Python its launcher is started with (the installer's
// own, else py.exe, Store execution aliases refused), the launcher command itself
// (desktop/windows/backend/desktop.py, staged into the package at
// scripts/desktop.py), and the Claude sign-in console scripts (the Docker route's fixed
// one, and the native backend's, which runs its launcher's --claude-signin). The Docker
// backend (launcher, container image, entrypoint) and the installer configuration
// live in desktop/windows/.
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');

// The container's sign-in on the Docker path: claude_signin.DESKTOP_CONTAINER and DESKTOP_SIGNIN.
const DOCKER_COMMAND='docker exec -it haskap-desktop /opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py claude-signin';

// The installer's own pinned Python (stage_runtime.py --windows-runtime, packaged at
// resources/runtime/python), which the native backend runs on too. Always run with -B: the
// installed payload must stay byte for byte as packed, or the NSIS removal inventory
// refuses to uninstall.
function bundledWindowsPython(resources=process.resourcesPath,exists=fs.existsSync){
  if(!resources)return null;
  const executable=path.win32.join(resources,'runtime','python','python.exe');
  return exists(executable)?{command:executable,prefix:['-B'],bundled:true}:null;
}

function findWindowsPython(run=spawnSync,bundled=bundledWindowsPython()){
  if(bundled)return bundled;
  const candidates=[['py.exe',['-3']],['python3.exe',[]],['python.exe',[]]];
  for(const[command,prefix]of candidates){
    const where=run('where.exe',[command],{encoding:'utf8',windowsHide:true,timeout:10000,shell:false});
    const executable=String(where.stdout||'').split(/\r?\n/).find(p=>p&&!/[\\/]Microsoft[\\/]WindowsApps[\\/]/i.test(p));
    if(!executable)continue;
    const result=run(executable,[...prefix,'-I','-c','import sys; sys.exit(sys.version_info < (3,10))'],{encoding:'utf8',windowsHide:true,timeout:10000,shell:false});
    if(result.status===0)return{command:executable,prefix};
  }
  throw Error('Install Python 3.10 or newer, then retry. Windows Store execution aliases are not used.');
}

// The staged launcher runs at scripts/desktop.py in the packaged source (stage_runtime.py).
function dockerCommand(root,action,python){
  return{command:python.command,args:[...python.prefix,'-I',path.win32.join(root,'scripts','desktop.py'),action,'--backend','docker','--no-browser']};
}

const WINDOWS_UNSAFE=/["%^&|<>!\r\n\0]/;
function windowsSignInScript(){
  return['@echo off','title Haskap: sign in to Claude',
    'echo Haskap: signing in to Claude with Claude Code'+"'s own sign-in, inside Haskap's container.",
    "echo Paste the code Anthropic's page shows at Claude Code's prompt here, not into Haskap.",'echo.',
    DOCKER_COMMAND,'echo.','echo Finished. You can close this window and return to Haskap.','pause',
    '(goto) 2>nul & rmdir /s /q "%~dp0."',''].join('\r\n');
}
// The native backend's sign-in console script: argv (the bundled Python, its flags, the native
// launcher and its --claude-signin arguments, desktop/native-windows/runtime/launcher.py) as one
// command line, every argument in double quotes. An argument a command script cannot carry
// safely (WINDOWS_UNSAFE, or a closing backslash that would escape its quote) is refused.
function nativeSignInScript(argv){
  for(const arg of argv)if(typeof arg!=='string'||!arg||WINDOWS_UNSAFE.test(arg)||arg.endsWith('\\'))throw Error('Haskap\'s folders have characters a command script cannot carry safely, so the sign-in terminal was not opened.');
  return['@echo off','title Haskap: sign in to Claude',
    'echo Haskap: signing in to Claude with Claude Code'+"'s own sign-in, in Haskap's data folder on this PC.",
    "echo Paste the code Anthropic's page shows at Claude Code's prompt here, not into Haskap.",'echo.',
    argv.map(arg=>'"'+arg+'"').join(' '),'echo.','echo Finished. You can close this window and return to Haskap.','pause',
    '(goto) 2>nul & rmdir /s /q "%~dp0."',''].join('\r\n');
}
module.exports={DOCKER_COMMAND,bundledWindowsPython,findWindowsPython,dockerCommand,WINDOWS_UNSAFE,windowsSignInScript,nativeSignInScript};
