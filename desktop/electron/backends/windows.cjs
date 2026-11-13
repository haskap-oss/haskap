'use strict';
// Windows backend adapters for the shared desktop host: the Python the Docker
// launcher is started with (py.exe first, Store execution aliases refused), the
// launcher command itself (desktop/windows/backend/desktop.py, staged into the
// package at scripts/desktop.py), and the fixed Claude sign-in console script.
// The heavyweight Windows backend (launcher, container image, entrypoint,
// installer configuration) lives in desktop/windows/.
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');

// The container's sign-in on the Docker path: claude_signin.DESKTOP_CONTAINER and DESKTOP_SIGNIN.
const DOCKER_COMMAND='docker exec -it haskap-desktop /opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py claude-signin';

// The installer's own pinned Python (stage_runtime.py --windows-runtime, packaged at
// resources/runtime/python). Always run with -B: the installed payload must stay byte for
// byte as packed, or the NSIS removal inventory refuses to uninstall.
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
module.exports={DOCKER_COMMAND,bundledWindowsPython,findWindowsPython,dockerCommand,WINDOWS_UNSAFE,windowsSignInScript};
