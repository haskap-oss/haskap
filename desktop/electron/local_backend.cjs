'use strict';
// Owns a real local macOS or Windows (opt-in native-windows) API process. Never invokes a VM/container launcher.
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const policy=require('./policy.cjs');
const runtimeManifest=require('./runtime_manifest.cjs');
const windows=require('./backends/windows.cjs');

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
  throw Error('This Haskap build has no bundled Python runtime and none is installed. Use a packaged Haskap app, or run desktop/native-macos/runtime/bootstrap.py --install. No VM was started.');
}
function cleanEnvironment(base=process.env,platform=process.platform){
  const env={...base,PYTHONUNBUFFERED:'1'};
  for(const key of Object.keys(env))if(key.startsWith('HASKAP_')||key.startsWith('PYTHON')&&key!=='PYTHONUNBUFFERED')delete env[key];
  // The bundled runtime ships checked bytecode; nothing is written inside the application.
  // -I ignores this variable, so the launch arguments also pass -B.
  env.PYTHONDONTWRITEBYTECODE='1';
  // System folders only: the app needs no Homebrew (or other user-installed) programs.
  if(platform==='win32'){
    // Windows: the inherited PATH spelling varies (Path/PATH); keep only the system folders.
    for(const key of Object.keys(env))if(key.toUpperCase()==='PATH')delete env[key];
    const root=env.SystemRoot||env.SYSTEMROOT||'C:\\Windows';
    env.PATH=[path.win32.join(root,'System32'),root].join(';');
    return env;
  }
  env.PATH='/usr/bin:/bin:/usr/sbin:/sbin';
  return env;
}
// Native Windows: the installer's bundled Python (backends/windows.cjs) or an explicit
// HASKAP_NATIVE_PYTHON; never a PATH search. The bundled one carries -B in its prefix.
function windowsPythonFor(env=process.env,bundled=windows.bundledWindowsPython()){
  const explicit=env.HASKAP_NATIVE_PYTHON;
  if(explicit&&path.win32.isAbsolute(explicit))return{command:explicit,prefix:['-B']};
  if(bundled)return bundled;
  throw Error('This Haskap build has no bundled Windows Python runtime. Native Windows needs a packaged Haskap app. Nothing was started.');
}
function launcherFor(root,platform=process.platform){
  return platform==='win32'?path.win32.join(root,'desktop','native-windows','runtime','launcher.py'):path.posix.join(root,'desktop','native-macos','runtime','launcher.py');
}
// Turns the launcher's refusal record into a message a person can act on. Only fixed text and
// strictly validated structured fields (package names, an exception type name) are shown; any
// free-form error text from the backend is ignored, since it can carry private data.
function refusalMessage(value){
  const reinstall='Reinstall Haskap from the latest download, then try again.';
  const packages=Array.isArray(value.missing_packages)?value.missing_packages.filter(name=>typeof name==='string'&&/^[A-Za-z0-9._-]{1,64}$/.test(name)).slice(0,8):[];
  if(packages.length)return 'Haskap could not start because its built-in Python is missing '+(packages.length===1?'a package':'packages')+' ('+packages.join(', ')+'). '+reinstall;
  if(value.python_supported===false)return 'Haskap could not start because its built-in Python is older than 3.12. '+reinstall;
  if(value.source_valid===false)return 'Haskap could not start because some of its app files are missing. '+reinstall;
  const type=typeof value.error_type==='string'&&/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(value.error_type)?value.error_type:'';
  if(type==='PermissionError')return 'Haskap could not start because it cannot write to its data folder in ~/Library/Application Support. Check that the Haskap folders there belong to you, then try again.';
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
    const child=spawnProcess(command,args,{cwd:root,env:cleanEnvironment(process.env,platform),shell:false,stdio:['ignore','pipe','pipe']});
    const finish=(error,value)=>{if(settled)return;settled=true;clearTimeout(timer);error?reject(error):resolve(value);};
    const timer=setTimeout(()=>{if(!child.killed)child.kill('SIGTERM');finish(Error('The native isolation check did not finish in time. Agent execution stays blocked.'));},timeout);
    child.stdout.on('data',data=>{const text=data.toString('utf8');output=(output+text).slice(-65536);onOutput(text);});
    child.stderr.on('data',()=>{});
    child.on('error',()=>finish(Error('Could not launch the local Python runtime for the isolation check.')));
    child.on('close',code=>code===0?finish(null,output):finish(Error('The native isolation check could not run (exit '+code+'). Agent execution stays blocked. '+output.slice(-2000))));
  });
}

class LocalBackend {
  constructor({spawnProcess=spawn,python=null,timeout=45000,platform=process.platform}={}){this.platform=platform;this.spawnProcess=spawnProcess;this.python=python;this.timeout=timeout;this.child=null;this.url=null;this.execution=null;}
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
      const child=this.spawnProcess(command,args,{cwd:root,env:cleanEnvironment(process.env,this.platform),shell:false,stdio:['ignore','pipe','pipe']});
      this.child=child;let pending='',settled=false;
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
  }
}
module.exports={LocalBackend,pythonFor,windowsPythonFor,launcherFor,bundledRuntimes,cleanEnvironment,handshake,refusalMessage,executionState,doctor};
