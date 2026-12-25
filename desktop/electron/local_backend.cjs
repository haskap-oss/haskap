'use strict';
// desktop/electron/local_backend.cjs
// Owns a real local macOS or Windows (native-windows, Windows' default) API process, on the
// app's bundled Python. Never invokes a VM/container launcher.
// Used by: runtime.cjs (launch: start, stop, status, doctor).
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const policy=require('./policy.cjs');
const runtimeManifest=require('./runtime_manifest.cjs');

// The bundled runtimes this app may carry: the packaged app's Resources/runtime, then a
// development build's staged/runtime. Each holds RUNTIME-MANIFEST.json (stage_runtime.py).
function bundledRuntimes(resources=process.resourcesPath){
  return [resources&&path.join(resources,'runtime'),path.join(__dirname,'staged','runtime')].filter(Boolean);
}
// The Python the local API runs on: an explicit HASKAP_NATIVE_PYTHON (development), else the
// app's bundled pinned Python, whose interpreter must match its manifest (a changed one is
// refused, never replaced by another Python), else a runtime installed by bootstrap.py.
// Homebrew or other system Pythons are never searched.
function pythonFor(env=process.env,home=os.homedir(),runtimes=bundledRuntimes()){
  const explicit=env.HASKAP_NATIVE_PYTHON;
  if(explicit&&path.isAbsolute(explicit)){try{fs.accessSync(explicit,fs.constants.X_OK);return explicit;}catch{}}
  for(const runtime of runtimes){
    if(!fs.existsSync(path.join(runtime,runtimeManifest.MANIFEST)))continue;
    return runtimeManifest.verifyInterpreter(runtime);
  }
  const installed=path.join(home,'Library','Application Support','Haskap Native','runtime','bin','python');
  try{fs.accessSync(installed,fs.constants.X_OK);return installed;}catch{}
  throw Error('This Haskap build has no bundled Python runtime and none is installed. Use a packaged Haskap app, or run desktop/macos/runtime/bootstrap.py --install. No VM was started.');
}
// The environment a backend process is started with: an allowlist, never the desktop's
// whole environment. The backend is long-lived, and on Linux any same-user process can read
// /proc/<pid>/environ (macOS likewise lets same-user processes inspect each other), so a
// secret exported in the person's shell (AWS_*, *_API_KEY, tokens) must not be handed to it
// just because the app was launched from that shell. What is kept is what the backend and
// setup.sh actually use: home and identity, locale and time zone, the display/session
// addresses (a browser or clipboard helper may need them), XAUTHORITY beside DISPLAY,
// SSH_AUTH_SOCK so git can reach the person's agent (a socket path, not a key; GIT_* is
// deliberately not kept, since GIT_SSH_COMMAND and friends name commands to run), the proxy
// variables downloads go through with the certificates a TLS-inspecting proxy needs trusted
// (SSL_CERT_FILE, SSL_CERT_DIR: paths, which installs hand on to uv and the toolchains), and
// the temp folder. HASKAP_* and PYTHON* are never
// inherited: the launchers set the ones they mean (runtime.cjs sets HASKAP_HOME and friends
// after cleaning), and a stray PYTHONPATH must not inject code into the bundled Python.
// Windows also keeps its standard system folders and profile locations, which the Docker
// launcher and Python itself look up. Matching there is case-insensitive, as Windows is.
const ENV_KEEP=new Set(['HOME','USER','LOGNAME','LANG','LANGUAGE','TZ','TERM','SHELL','DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','DBUS_SESSION_BUS_ADDRESS','SSH_AUTH_SOCK','TMPDIR','SSL_CERT_FILE','SSL_CERT_DIR','http_proxy','https_proxy','no_proxy','HTTP_PROXY','HTTPS_PROXY','NO_PROXY','ALL_PROXY','all_proxy']);
const ENV_KEEP_WINDOWS=new Set(['SYSTEMROOT','WINDIR','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA','PROGRAMDATA','PROGRAMFILES','PROGRAMFILES(X86)','COMMONPROGRAMFILES','COMMONPROGRAMFILES(X86)','USERNAME','COMPUTERNAME','PATHEXT','COMSPEC','OS','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE','HOMEDRIVE','HOMEPATH']);
function cleanEnvironment(base=process.env,platform=process.platform,{keepPath=false}={}){
  const win=platform==='win32';
  const env={};
  for(const[key,value]of Object.entries(base||{})){
    if(typeof value!=='string')continue;
    const upper=key.toUpperCase();
    if(upper==='PATH')continue; // set below, by mode
    if(ENV_KEEP.has(key)||key.startsWith('LC_')||key.startsWith('XDG_')||win&&ENV_KEEP_WINDOWS.has(upper))env[key]=value;
  }
  env.PYTHONUNBUFFERED='1';
  // The bundled runtime ships checked bytecode; nothing is written inside the application.
  // -I ignores this variable, so the launch arguments also pass -B.
  env.PYTHONDONTWRITEBYTECODE='1';
  const inheritedPath=Object.entries(base||{}).find(([key,value])=>key.toUpperCase()==='PATH'&&typeof value==='string'&&value)?.[1];
  if(keepPath){
    // setup.sh and the Docker launcher run the person's own tools (apt, sudo, incus,
    // docker), so their PATH is the inherited one; only the secrets around it are dropped.
    env.PATH=inheritedPath||(win?'C:\\Windows\\System32;C:\\Windows':'/usr/bin:/bin:/usr/sbin:/sbin');
    return env;
  }
  // System folders only: the app needs no Homebrew (or other user-installed) programs.
  if(win){
    const root=env.SystemRoot||env.SYSTEMROOT||env.windir||env.WINDIR||'C:\\Windows';
    env.PATH=[path.win32.join(root,'System32'),root].join(';');
    return env;
  }
  env.PATH='/usr/bin:/bin:/usr/sbin:/sbin';
  return env;
}
// Native Windows: an explicit HASKAP_NATIVE_PYTHON (development), else the installer's bundled
// Python and packages (stage_runtime.py --windows-runtime: the packaged app's resources\runtime,
// then a development build's staged\runtime), whose interpreter must match its manifest (a
// changed one is refused, never replaced by another Python); never a PATH search. Always run
// with -B: the installed payload must stay byte for byte as packed, or the NSIS removal
// inventory refuses to uninstall.
function windowsPythonFor(env=process.env,runtimes=bundledRuntimes(),verify=runtimeManifest.verifyInterpreter){
  const explicit=env.HASKAP_NATIVE_PYTHON;
  if(explicit&&path.win32.isAbsolute(explicit))return{command:explicit,prefix:['-B']};
  for(const runtime of runtimes){
    if(!fs.existsSync(path.join(runtime,runtimeManifest.MANIFEST)))continue;
    return{command:verify(runtime),prefix:['-B'],bundled:true};
  }
  throw Error('This Haskap build has no bundled Windows Python runtime. Native Windows needs a packaged Haskap app. Nothing was started.');
}
// The environment the local API starts with. Windows keeps the person's PATH, as setup.ps1's
// Haskap has it: Git for Windows, which every run uses, is found there (Windows has no fixed
// system git as a Mac has); the secrets around it are dropped all the same.
function backendEnvironment(platform,base=process.env){return cleanEnvironment(base,platform,{keepPath:platform==='win32'});}
function launcherFor(root,platform=process.platform){
  return platform==='win32'?path.win32.join(root,'desktop','windows','runtime','launcher.py'):path.posix.join(root,'desktop','macos','runtime','launcher.py');
}
// Turns the launcher's refusal record into a message a person can act on. Only fixed text and
// strictly validated structured fields (package names, an exception type name) are shown; any
// free-form error text from the backend is ignored, since it can carry private data. The data
// folder named is this platform's (the app's userData, whose backend-data the API writes).
function refusalMessage(value,platform=process.platform){
  const reinstall='Reinstall Haskap from the latest download, then try again.';
  const packages=Array.isArray(value.missing_packages)?value.missing_packages.filter(name=>typeof name==='string'&&/^[A-Za-z0-9._-]{1,64}$/.test(name)).slice(0,8):[];
  if(packages.length)return 'Haskap could not start because its built-in Python is missing '+(packages.length===1?'a package':'packages')+' ('+packages.join(', ')+'). '+reinstall;
  if(value.python_supported===false)return 'Haskap could not start because its built-in Python is older than 3.12. '+reinstall;
  if(value.source_valid===false)return 'Haskap could not start because some of its app files are missing. '+reinstall;
  const type=typeof value.error_type==='string'&&/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(value.error_type)?value.error_type:'';
  if(type==='PermissionError')return 'Haskap could not start because it cannot write to its data folder in '+(platform==='win32'?'%APPDATA%\\Haskap':'~/Library/Application Support')+'. Check that the Haskap folders there belong to you, then try again.';
  if(type==='OSError')return 'Haskap OSS could not start (OSError). If an older Haskap is still open, quit it, then try again.';
  if(type)return 'Haskap OSS could not start ('+type+'). Try again. If it keeps happening, reinstall Haskap and include this name when you report it.';
  return 'Haskap OSS could not start. Try again. If it keeps happening, reinstall Haskap.';
}
function handshake(line){
  let value;try{value=JSON.parse(line);}catch{return null;}
  if(value.ok===false)throw Error(refusalMessage(value));
  if(value.protocol!==1||value.runtime!=='native-process'||value.virtual_machine!==false||typeof value.agent_execution!=='boolean')return null;
  const capabilities=value.native_capabilities;
  if(value.agent_execution&&(!capabilities||capabilities.agent_execution!==true||capabilities.confinement_verified!==true||capabilities.conversation_only!==false))return null;
  if(!value.agent_execution&&capabilities&&(capabilities.agent_execution!==false||capabilities.conversation_only!==true||capabilities.confinement_verified!==false))return null;
  const address=typeof value.url==='string'?value.url.replace(/\/$/,'')+'/':'';
  const url=policy.backendURL(address);
  if(!url||url.pathname!=='/'||url.search||url.hash)return null;
  if(value.setup_grant!==undefined){
    if(typeof value.setup_grant!=='string'||!value.setup_grant||value.setup_grant.length>1024||!/^[-A-Za-z0-9_]+$/.test(value.setup_grant))throw Error('Invalid local setup grant.');
    url.hash='setup='+value.setup_grant;
  }
  return url.href;
}

// The agent-execution state the local API published in its accepted handshake. Only a
// handshake() that passed (consistent, verified claims) reaches this; anything else is
// reported as blocked. The reason is the launcher's fixed, path-free text.
function executionState(line){
  let value;try{value=JSON.parse(line);}catch{return{agent_execution:false,reason:''};}
  const c=value.native_capabilities;
  const enabled=value.agent_execution===true&&!!c&&c.agent_execution===true&&c.confinement_verified===true&&c.conversation_only===false;
  const reason=typeof value.execution_reason==='string'?value.execution_reason.slice(0,600):'';
  return{agent_execution:enabled,reason:enabled?'':reason};
}
// Read-only native isolation report: the launcher's --doctor runs the real same-user Seatbelt
// probes (and the optional worker-identity ones, only where installed) and prints READINESS. Exit 0 = the report ran (ready or not).
// Stdout only: stderr may carry private diagnostics and is dropped.
function doctor(root,{spawnProcess=spawn,python=null,onOutput=()=>{},timeout=180000,platform=process.platform}={}){
  const win=platform==='win32';
  const py=python||(win?windowsPythonFor():pythonFor());
  const command=typeof py==='string'?py:py.command;
  const args=[...(typeof py==='string'?[]:py.prefix||[]),'-I','-B',launcherFor(root,platform),'--doctor','--source-root',root];
  return new Promise((resolve,reject)=>{
    let output='',settled=false;
    const child=spawnProcess(command,args,{cwd:root,env:backendEnvironment(platform),shell:false,stdio:['ignore','pipe','pipe']});
    const finish=(error,value)=>{if(settled)return;settled=true;clearTimeout(timer);error?reject(error):resolve(value);};
    const timer=setTimeout(()=>{if(!child.killed)child.kill('SIGTERM');finish(Error('The native isolation check did not finish in time. Agent execution stays blocked.'));},timeout);
    child.stdout.on('data',data=>{const text=data.toString('utf8');output=(output+text).slice(-65536);onOutput(text);});
    child.stderr.on('data',()=>{});
    child.on('error',()=>finish(Error('Could not launch the local Python runtime for the isolation check.')));
    child.on('close',code=>code===0?finish(null,output):finish(Error('The native isolation check could not run (exit '+code+'). Agent execution stays blocked. '+output.slice(-2000))));
  });
}

class LocalBackend {
  constructor({spawnProcess=spawn,python=null,timeout=45000,platform=process.platform}={}){this.platform=platform;this.spawnProcess=spawnProcess;this.python=python;this.timeout=timeout;this.child=null;this.url=null;this.execution=null;this.place=null;}
  // Status text in one fixed shape whether or not the API runs; agent execution is shown as
  // enabled only from an accepted handshake whose verified capabilities said so.
  status(){
    const running=!!(this.child&&this.child.exitCode===null&&this.url);
    const lines=[this.platform==='win32'?'runtime: native Windows process; no Docker, WSL or virtual machine':'runtime: native macOS process; no virtual machine','backend: '+(running?'running (local API on 127.0.0.1)':'not running')];
    if(!running||!this.execution)lines.push('agent execution: unknown until the backend starts; run Check backend sandbox for the native isolation report');
    else if(this.execution.agent_execution)lines.push('agent execution: enabled (native isolation controls passed at startup)');
    else lines.push('agent execution: blocked'+(this.execution.reason?' ('+this.execution.reason+')':''));
    return lines.join('\n');
  }
  start(root,dataHome){
    if(this.child&&!this.child.killed&&this.child.exitCode===null&&this.url)return Promise.resolve(this.url);
    if(this.child)return Promise.reject(Error('Local backend is already starting or stopping.'));
    const win=this.platform==='win32';
    const py=this.python||(win?windowsPythonFor():pythonFor());
    const command=typeof py==='string'?py:py.command;
    const args=[...(typeof py==='string'?[]:py.prefix||[]),'-I','-B',launcherFor(root,this.platform),'--serve','--source-root',root,'--data-root',dataHome,'--port','8765'];
    return new Promise((resolve,reject)=>{
      const child=this.spawnProcess(command,args,{cwd:root,env:backendEnvironment(this.platform),shell:false,stdio:['ignore','pipe','pipe']});
      this.child=child;this.place=[root,dataHome];let pending='',settled=false;
      const fail=message=>{if(settled)return;settled=true;clearTimeout(timer);if(this.child===child){this.url=null;}if(!child.killed)child.kill('SIGTERM');reject(Error(message));};
      const timer=setTimeout(()=>fail('The local backend did not become ready in 45 seconds.'),this.timeout);
      child.stdout.on('data',data=>{
        pending+=data.toString('utf8');
        if(pending.length>65536){fail('Local backend startup response was too large.');return;}
        let newline;
        while((newline=pending.indexOf('\n'))!==-1){
          const line=pending.slice(0,newline);pending=pending.slice(newline+1);
          try{const url=handshake(line);if(url&&!settled){settled=true;clearTimeout(timer);this.url=url;this.execution=executionState(line);resolve(url);}}
          catch(error){fail(error.message);}
        }
      });
      // Do not forward private diagnostics or JSON grants into renderer logs.
      child.stderr.on('data',()=>{});
      child.on('error',()=>fail('Could not launch the local Python runtime.'));
      child.on('close',code=>{clearTimeout(timer);if(this.child===child){this.child=null;this.url=null;this.execution=null;}if(!settled){settled=true;reject(Error('Local backend exited before becoming ready ('+code+').'));}});
    });
  }
  async stop(){
    const child=this.child;if(!child)return;
    this.url=null;this.execution=null;
    await new Promise(resolve=>{
      if(child.exitCode!==null){if(this.child===child)this.child=null;resolve();return;}
      const timer=setTimeout(()=>{if(child.exitCode===null)child.kill('SIGKILL');},10000);
      child.once('close',()=>{clearTimeout(timer);if(this.child===child)this.child=null;resolve();});
      child.kill('SIGTERM');
    });
    await this.stopLinuxVm();
  }
  // Windows ends the local API at once (it has no SIGTERM), before it can stop the Linux VM as it
  // closes on a Mac: the launcher's --stop-linux-vm does it, unless a run still uses the VM. Waited
  // for (an update replaces the files it runs from), up to ``limit``; it finishes by itself when the
  // app ends first. Never fails.
  stopLinuxVm(limit=20000){
    if(this.platform!=='win32'||!this.place)return Promise.resolve();
    const [root,dataHome]=this.place;this.place=null;
    return new Promise(resolve=>{
      const timer=setTimeout(resolve,limit),done=()=>{clearTimeout(timer);resolve();};
      try{
        const py=this.python||windowsPythonFor();
        const child=this.spawnProcess(typeof py==='string'?py:py.command,[...(typeof py==='string'?[]:py.prefix||[]),'-I','-B',launcherFor(root,this.platform),'--stop-linux-vm','--source-root',root,'--data-root',dataHome],{cwd:root,env:backendEnvironment(this.platform),shell:false,stdio:'ignore',windowsHide:true});
        child.on('error',done);child.on('close',done);
      }catch{done();}
    });
  }
}
module.exports={LocalBackend,pythonFor,windowsPythonFor,launcherFor,bundledRuntimes,cleanEnvironment,backendEnvironment,handshake,refusalMessage,executionState,doctor};
