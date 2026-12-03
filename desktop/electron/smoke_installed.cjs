'use strict';
// Launch a disposable-profile installed app, inspect its renderer, close its
// window normally and require exit zero. Never signal an Electron process group.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os');
const {spawn}=require('node:child_process');
const net=require('node:net');
const {inspect}=require('./verify_startup.cjs');
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function closeWindow(endpoint){
  const targets=await(await fetch(endpoint+'/json',{signal:AbortSignal.timeout(3000)})).json();
  const target=targets.find(item=>item.type==='page'&&item.url.startsWith('haskap://startup/'));
  if(!target)throw Error('Startup window is missing before normal close');
  const address=new URL(target.webSocketDebuggerUrl),base=new URL(endpoint);
  if(address.hostname!==base.hostname||address.port!==base.port)throw Error('Foreign debugger target');
  const socket=new WebSocket(address);
  try{
    await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Normal window close request timed out')),5000);
      socket.onerror=()=>{clearTimeout(timer);reject(Error('Close debugger connection failed'));};
      socket.onopen=()=>{socket.send(JSON.stringify({id:1,method:'Runtime.evaluate',params:{expression:'window.close()'}}));clearTimeout(timer);resolve();};
    });
    await delay(250);
  }finally{socket.close();}
}
async function waitExit(child,timeout=30000){
  if(child.exitCode!==null||child.signalCode!==null)return{code:child.exitCode,signal:child.signalCode};
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>{child.removeListener('exit',onExit);reject(Error('App did not exit after normal window close; no forced termination attempted'));},timeout);
    function onExit(code,signal){clearTimeout(timer);resolve({code,signal});}
    child.once('exit',onExit);
  });
}
async function smoke(executable,output,port=19491){
  if(!Number.isInteger(port)||port<1024||port>65535)throw Error('Use a debugger port from 1024 to 65535');
  // Refuse a debugger already owned by another app before launching or closing
  // anything. Never inspect a developer's pre-existing browser session.
  await new Promise((resolve,reject)=>{
    const server=net.createServer();server.once('error',reject);
    server.listen(port,'127.0.0.1',()=>server.close(resolve));
  });
  const profile=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-installed-smoke-'));
  const endpoint='http://127.0.0.1:'+port;
  const log=fs.openSync(output+'.log','w');
  const child=spawn(executable,['--user-data-dir='+profile,'--remote-debugging-address=127.0.0.1','--remote-debugging-port='+port],{stdio:['ignore',log,log]});
  let launchError;child.on('error',error=>{launchError=error;});
  const result={executable,profile,passed:false};
  try{
    let last;
    for(let attempt=0;attempt<60;attempt++){
      if(launchError)throw launchError;
      if(child.exitCode!==null||child.signalCode!==null)throw Error('App exited before inspection');
      try{result.renderer=await inspect(endpoint);break;}catch(error){last=error;await delay(500);}
    }
    if(!result.renderer)throw last||Error('No startup renderer');
    await closeWindow(endpoint);
    result.exit=await waitExit(child);
    if(result.exit.code!==0||result.exit.signal)throw Error('App did not exit cleanly: '+JSON.stringify(result.exit));
    result.passed=true;
  }catch(error){
    result.error=error.message;
    // Still running (a renderer check failed): its window closed normally if it can be, then
    // let go of, so this script ends and says why. Never signalled.
    if(child.exitCode===null&&child.signalCode===null&&!launchError){
      try{await closeWindow(endpoint);await waitExit(child,10000);}catch{}
      child.unref();
    }
    throw error;
  }
  finally{
    fs.closeSync(log);fs.writeFileSync(output,JSON.stringify(result,null,2)+'\n');
    if(result.passed)fs.rmSync(profile,{recursive:true,force:true});
  }
  return result;
}
module.exports={smoke,waitExit};
if(require.main===module){
  const [executable,output,port]=process.argv.slice(2);
  if(!executable||!output){console.error('usage: node smoke_installed.cjs EXECUTABLE OUTPUT_JSON [PORT]');process.exitCode=1;}
  else smoke(executable,output,port?Number(port):undefined).catch(error=>{console.error(error.message);process.exitCode=1;});
}