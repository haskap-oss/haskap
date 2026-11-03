'use strict';
// "Sign in to Claude in Terminal": opens the person's own terminal on Claude Code's own
// sign-in, so nobody has to copy the command from the page. Anthropic's rules leave this
// sign-in to Claude Code in a terminal (harness/providers/route_policy.py SIGNIN_RELAY),
// so nothing is relayed: the person pastes Anthropic's code at Claude Code's own prompt.
//
// The commands are the ones the Claude card shows (harness/subscription/claude_signin.py
// terminal_command / desktop_terminal_command). Everything in a script is a fixed string
// or a path this module verified itself; nothing the renderer sends ever reaches it.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),crypto=require('node:crypto'),{spawn}=require('node:child_process');

// The container's sign-in on the Docker path (Windows): claude_signin.DESKTOP_CONTAINER and DESKTOP_SIGNIN.
const DOCKER_COMMAND='docker exec -it haskap-desktop /opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py claude-signin';
// The no-VM Mac path: the official CLI, as native_claude.py finds and verifies it (these
// candidate paths, in this order, and these published sha256 values; tests keep them equal).
const MAC_CANDIDATES=['.local/bin/claude','/opt/homebrew/bin/claude','/usr/local/bin/claude'];
const PUBLISHED_SHA256={arm64:'64c327e92b2c5e0f78c0a980c5a518121e1f0d140ca771ca5dd4488d1a2dcb3f',x86_64:'203d22fbafdab9f6b0cda962ec573e32ab970894c63b1dfb0409378f28b9c344'};
const MAC_ARGS='auth login --claudeai';
const SUPPORTED_VERSION='2.1.316';  // native_claude.SUPPORTED_VERSION
// Then the copy the app's own installer puts in its data folder (native_claude.app_binary):
// <data>/toolchains/native-claude/<version>/claude, checked the same way.
const APP_CANDIDATE=['toolchains','native-claude',SUPPORTED_VERSION,'claude'];

function shellQuote(value){const text=String(value);if(/[\0\r\n]/.test(text))throw Error('Refusing a path with control characters.');return"'"+text.replace(/'/g,"'\\''")+"'";}
async function sha256(file){const hash=crypto.createHash('sha256');for await(const chunk of fs.createReadStream(file))hash.update(chunk);return hash.digest('hex');}

// The real path of the official Claude Code binary, or null. Candidates are the fixed list;
// the binary must be an executable regular file that only its owner or root can write, in
// a directory nobody else can write, and its bytes must be Anthropic's published build.
async function macClaudeBinary({home=os.homedir(),machine=os.machine(),fsApi=fs,hash=sha256,uid=process.getuid?.(),dataHome=null}={}){
  const expected=PUBLISHED_SHA256[machine];if(!expected)return null;
  const candidates=MAC_CANDIDATES.map(c=>path.isAbsolute(c)?c:path.join(home,c));
  if(dataHome)candidates.push(path.join(dataHome,...APP_CANDIDATE));
  for(const candidate of candidates){
    try{
      const real=fsApi.realpathSync(candidate);
      const info=fsApi.statSync(real);if(!info.isFile())continue;fsApi.accessSync(real,fs.constants.X_OK);
      if(info.mode&0o022||(uid!==undefined&&info.uid!==uid&&info.uid!==0))continue;
      const parent=fsApi.statSync(path.dirname(real));if(parent.mode&0o002)continue;
      if(await hash(real)===expected)return real;
    }catch(_){}
  }
  return null;
}

function macScript(binary,directory){
  return['#!/bin/bash',
    `cd "$HOME" || exit 1`,
    `cleanup(){ rm -rf -- ${shellQuote(directory)}; }`,'trap cleanup EXIT',
    'echo "Haskap: signing in to Claude with Claude Code\'s own sign-in."',
    'echo "Paste the code Anthropic\'s page shows at Claude Code\'s prompt here, not into Haskap."','echo',
    `${shellQuote(binary)} ${MAC_ARGS}`,'status=$?',
    'echo; echo "Finished (exit $status). You can close this window and return to Haskap."','exit "$status"',''].join('\n');
}
const WINDOWS_UNSAFE=/["%^&|<>!\r\n\0]/;
function windowsScript(){
  return['@echo off','title Haskap: sign in to Claude',
    'echo Haskap: signing in to Claude with Claude Code'+"'s own sign-in, inside Haskap's container.",
    "echo Paste the code Anthropic's page shows at Claude Code's prompt here, not into Haskap.",'echo.',
    DOCKER_COMMAND,'echo.','echo Finished. You can close this window and return to Haskap.','pause',
    '(goto) 2>nul & rmdir /s /q "%~dp0."',''].join('\r\n');
}

// What would be written for this host: {kind,file,content,mode} or null when this host has no such item.
async function plan({platform=process.platform,backend,directory,dataHome=null,macBinary=()=>macClaudeBinary({dataHome})}={}){
  if(platform==='darwin'&&backend==='native-macos'){
    const binary=await macBinary();
    if(!binary)throw Error('Haskap could not find the verified Claude Code '+SUPPORTED_VERSION+' on this Mac (checked ~/.local/bin, /opt/homebrew/bin, /usr/local/bin and Haskap\'s data folder for its published build). Install it in Settings > System & storage > Tools on this Mac. A different version, such as an automatic update, is not used.');
    return{kind:'mac',file:'Claude sign-in.command',content:macScript(binary,directory),mode:0o700};
  }
  if(platform==='win32'&&backend==='docker')return{kind:'windows',file:'Claude sign-in.cmd',content:windowsScript(),mode:0o700};
  return null;
}
function available(platform,backend){return platform==='darwin'&&backend==='native-macos'||platform==='win32'&&backend==='docker';}

// Writes the script into a fresh private directory and opens it in the OS terminal.
// macOS: `open -a Terminal file.command` (Launch Services; unlike Terminal's AppleScript
// `do script` it needs no Automation permission). Windows: `start` a new console.
async function openTerminal({platform=process.platform,backend,tmpdir=os.tmpdir(),dataHome=null,macBinary,spawnFn=spawn,fsApi=fs}={}){
  if(!available(platform,backend))throw Error('Claude sign-in in a terminal is not available for this backend.');
  const directory=fsApi.mkdtempSync(path.join(tmpdir,'haskap-signin-'));
  try{
    fsApi.chmodSync(directory,0o700);
    if(platform==='win32'&&WINDOWS_UNSAFE.test(directory))throw Error('The temporary folder name has characters a command script cannot carry safely.');
    const spec=await plan({platform,backend,directory,dataHome,...(macBinary?{macBinary}:{})});
    const file=path.join(directory,spec.file);
    fsApi.writeFileSync(file,spec.content,{mode:spec.mode,flag:'wx'});fsApi.chmodSync(file,spec.mode);
    const [command,args,options]=spec.kind==='mac'?['/usr/bin/open',['-a','Terminal',file],{}]:['cmd.exe',['/d','/s','/c','start "" "'+file+'"'],{windowsVerbatimArguments:true}];
    const child=spawnFn(command,args,{stdio:'ignore',detached:true,shell:false,...options});
    await new Promise((resolve,reject)=>{child.once('error',reject);child.once('exit',code=>code?reject(Error('The terminal could not be opened (exit '+code+').')):resolve());});
    child.unref?.();
    return{directory,file,kind:spec.kind};
  }catch(error){try{fsApi.rmSync(directory,{recursive:true,force:true});}catch(_){}throw error;}
}
module.exports={SUPPORTED_VERSION,DOCKER_COMMAND,MAC_CANDIDATES,APP_CANDIDATE,MAC_ARGS,PUBLISHED_SHA256,shellQuote,macClaudeBinary,macScript,windowsScript,plan,available,openTerminal};
