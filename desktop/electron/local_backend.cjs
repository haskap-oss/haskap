'use strict';
// Owns a real local macOS API process. Never invokes a VM/container launcher.
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const policy=require('./policy.cjs');

function pythonFor(env=process.env,home=os.homedir()){
  const candidates=[env.HASKAP_NATIVE_PYTHON,path.join(home,'Library','Application Support','Haskap Native','runtime','bin','python')];
  for(const candidate of candidates){
    if(!candidate||!path.isAbsolute(candidate))continue;
    try{fs.accessSync(candidate,fs.constants.X_OK);return candidate;}catch{}
  }
  throw Error('The local Python runtime is not installed. Run desktop/native-macos/runtime/bootstrap.py --install using uv. No VM was started.');
}
function cleanEnvironment(base=process.env){
  const env={...base,PYTHONUNBUFFERED:'1'};
  for(const key of Object.keys(env))if(key.startsWith('HASKAP_')||key.startsWith('PYTHON')&&key!=='PYTHONUNBUFFERED')delete env[key];
  env.PATH='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin';
  return env;
}
function handshake(line){
  let value;try{value=JSON.parse(line);}catch{return null;}
  if(value.ok===false)throw Error('Local backend refused startup. Check the pinned Python dependencies and native runtime data folder.');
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

class LocalBackend {
  constructor({spawnProcess=spawn,python=null,timeout=45000}={}){this.spawnProcess=spawnProcess;this.python=python;this.timeout=timeout;this.child=null;this.url=null;}
  start(root,dataHome){
    if(this.child&&!this.child.killed&&this.child.exitCode===null&&this.url)return Promise.resolve(this.url);
    if(this.child)return Promise.reject(Error('Local backend is already starting or stopping.'));
    const command=this.python||pythonFor();
    const args=[path.join(root,'desktop','native-macos','runtime','launcher.py'),'--serve','--source-root',root,'--data-root',dataHome,'--port','8765'];
    return new Promise((resolve,reject)=>{
      const child=this.spawnProcess(command,args,{cwd:root,env:cleanEnvironment(),shell:false,stdio:['ignore','pipe','pipe']});
      this.child=child;let pending='',settled=false;
      const fail=message=>{if(settled)return;settled=true;clearTimeout(timer);if(this.child===child){this.url=null;}if(!child.killed)child.kill('SIGTERM');reject(Error(message));};
      const timer=setTimeout(()=>fail('The local backend did not become ready in 45 seconds.'),this.timeout);
      child.stdout.on('data',data=>{
        pending+=data.toString('utf8');
        if(pending.length>65536){fail('Local backend startup response was too large.');return;}
        let newline;
        while((newline=pending.indexOf('\n'))!==-1){
          const line=pending.slice(0,newline);pending=pending.slice(newline+1);
          try{const url=handshake(line);if(url&&!settled){settled=true;clearTimeout(timer);this.url=url;resolve(url);}}
          catch(error){fail(error.message);}
        }
      });
      // Do not forward private diagnostics or JSON grants into renderer logs.
      child.stderr.on('data',()=>{});
      child.on('error',()=>fail('Could not launch the local Python runtime.'));
      child.on('close',code=>{clearTimeout(timer);if(this.child===child){this.child=null;this.url=null;}if(!settled){settled=true;reject(Error('Local backend exited before becoming ready ('+code+').'));}});
    });
  }
  async stop(){
    const child=this.child;if(!child)return;
    this.url=null;
    await new Promise(resolve=>{
      if(child.exitCode!==null){if(this.child===child)this.child=null;resolve();return;}
      const timer=setTimeout(()=>{if(child.exitCode===null)child.kill('SIGKILL');},10000);
      child.once('close',()=>{clearTimeout(timer);if(this.child===child)this.child=null;resolve();});
      child.kill('SIGTERM');
    });
  }
}
module.exports={LocalBackend,pythonFor,cleanEnvironment,handshake};
