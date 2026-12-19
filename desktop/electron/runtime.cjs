'use strict';
// desktop/electron/runtime.cjs
// Canonical interface on every OS. macOS and Windows run a local API process without a VM
// (local_backend.cjs); Linux runs setup.sh natively; Windows' Docker engine is an opt-in.
// Used by: main.cjs, build.cjs (findPython), after_sign.cjs.
const {spawn,spawnSync}=require('node:child_process');const path=require('node:path');const fs=require('node:fs');const crypto=require('node:crypto');const os=require('node:os');
// Platform specifics live in backends/windows.cjs (the opt-in Docker engine, py.exe) and
// backends/linux.cjs (setup.sh installer); the Mac and Windows local API is local_backend.cjs.
const windows=require('./backends/windows.cjs'),linux=require('./backends/linux.cjs');
// Windows/Linux packages ship per architecture. Each must run on a kernel of its own
// architecture: a translated (emulated) userspace cannot supply the sandbox syscalls.
const MACHINES={x64:['x86_64','amd64'],arm64:['aarch64','arm64']};
function checkArch(platform=process.platform,arch=process.arch,machine=os.machine()){if(platform==='darwin')return;if(!Object.hasOwn(MACHINES,arch))throw Error('Windows/Linux execution requires an x86-64 or ARM64 build of Haskap. Other architectures cannot supply Haskap’s sandbox kernel.');if(platform==='linux'&&!MACHINES[arch].includes(String(machine).toLowerCase()))throw Error('This '+arch+' build is running on a '+machine+' kernel through emulation, which cannot supply Haskap’s sandbox. Install the Haskap package built for '+machine+'.');}
// Returns: The backend for this platform: requested (HASKAP_DESKTOP_BACKEND) when it fits the
//   platform, else its default: native-macos, native-windows (agents in Windows' AppContainer
//   sandbox; no Docker, WSL or VM) or native Linux. Windows' Docker engine is HASKAP_DESKTOP_BACKEND=docker.
// Errors: a backend this platform cannot run.
function backendFor(platform=process.platform,requested=''){const fallback=platform==='darwin'?'native-macos':platform==='win32'?'native-windows':'native';const backend=requested||fallback;if(!['native','native-macos','native-windows','docker'].includes(backend)||backend==='native'&&platform!=='linux'||backend==='native-macos'&&platform!=='darwin'||backend==='native-windows'&&platform!=='win32'||platform==='darwin'&&backend!=='native-macos')throw Error('Unsupported platform/backend pairing. Linux runs agents natively; the Mac local API uses no VM and runs agents only behind its verified native isolation; Windows runs the native-windows local API, or its Docker Linux engine when HASKAP_DESKTOP_BACKEND=docker.');return backend;}
function findPython(platform=process.platform,run=spawnSync){if(platform==='win32')return windows.findWindowsPython(run);const result=run('python3',['-I','-c','import sys; sys.exit(sys.version_info < (3,10))'],{encoding:'utf8',windowsHide:true,timeout:10000,shell:false});if(result.status===0)return{command:'python3',prefix:[]};throw Error('Install Python 3.10 or newer, then retry.');}
function prepareRoot(source,userData,{platform=process.platform,arch=process.arch,machine=os.machine(),backend=backendFor(platform)}={}){if(backend!=='native')return source;if(platform!=='linux')throw Error('The native backend requires x86-64 or ARM64 Linux with the actual sandbox capabilities.');checkArch(platform,arch,machine);const manifest=JSON.parse(fs.readFileSync(path.join(source,'SOURCE-REVISION.json'),'utf8'));if(!/^[a-f0-9]{64}$/.test(manifest.digest))throw Error('The packaged source revision is invalid.');const destination=path.join(userData,'native-'+manifest.digest.slice(0,16));if(fs.existsSync(path.join(destination,'setup.sh')))return destination;fs.mkdirSync(userData,{recursive:true});const temporary=destination+'.'+crypto.randomBytes(6).toString('hex');try{fs.cpSync(source,temporary,{recursive:true,errorOnExist:true,force:false,dereference:false});fs.renameSync(temporary,destination);}catch(error){fs.rmSync(temporary,{recursive:true,force:true});throw error;}return destination;}
// size: the install size of the Linux desktop's first start (light, medium or full) for 'run';
// 'check' runs only setup.sh's checks of this computer. Both exist on native Linux only.
function commandFor(root,action,{platform=process.platform,arch=process.arch,machine=os.machine(),python=null,backend=backendFor(platform),size=null,experiments=false}={}){backendFor(platform,backend);if(!['run','doctor','status','stop','build','link','recover-owner','check'].includes(action))throw Error('Unsupported desktop action.');checkArch(platform,arch,machine);if(backend==='native-macos'||backend==='native-windows')throw Error('Native macOS and Windows use the managed local API process, never a shell or VM launcher.');if(backend==='native')return linux.nativeCommand(root,action,{size,experiments});if(action==='check'||size!==null)throw Error('Install sizes and the computer check exist on native Linux only.');return windows.dockerCommand(root,action,python||findPython(platform));}
function execute(spec,root,env,onOutput){return new Promise((resolve,reject)=>{let output='';const job=spawn(spec.command,spec.args,{cwd:root,env,windowsHide:true,shell:false,stdio:['ignore','pipe','pipe']});const receive=data=>{const text=data.toString('utf8');output=(output+text).slice(-1024*1024);onOutput(text);};job.stdout.on('data',receive);job.stderr.on('data',receive);job.on('error',reject);job.on('close',code=>code===0?resolve(output):reject(Error('Backend command stopped (exit '+code+'). '+output.slice(-5000))));});}
const local=require('./local_backend.cjs');const localBackend=new local.LocalBackend({platform:process.platform});
// Native macOS: 'doctor' runs the real same-user Seatbelt probes (read-only; it starts
// no backend, VM or agent) and reports them; agent execution itself is enabled only by the
// local API's own startup probe, which its handshake must report as verified.
// The setup.sh/Docker child gets the same allowlisted environment as the local API
// (local_backend.cjs cleanEnvironment), keeping only the inherited PATH its tools need:
// a secret exported in the shell the app was launched from is not the backend's to hold.
// Native Linux: the account's data folder is HASKAP_HOME, and the catalog's fetched pinned
// sources are kept in it (HASKAP_UPSTREAM_ROOT, as the Mac and Windows launchers set it), so an
// update, which replaces the code copy, never leaves an installed entry without its source.
async function launch(root,action,{onOutput=()=>{},platform=process.platform,arch=process.arch,machine=os.machine(),dataHome=null,backend=backendFor(platform),backendHost=localBackend,runDoctor=local.doctor,size=null,experiments=false}={}){if(backend==='native-macos'||backend==='native-windows'){backendFor(platform,backend);if(action==='run'||action==='link')return backendHost.start(root,dataHome);if(action==='stop'){await backendHost.stop();return 'Local backend stopped; no VM was used.';}if(action==='doctor')return runDoctor(root,{python:backendHost.python,onOutput,platform});if(action==='status'){const note=backendHost.status();onOutput(note);return note;}throw Error('This action is unavailable for the no-VM native runtime.');}const spec=commandFor(root,action,{platform,arch,machine,backend,size,experiments});const env=local.cleanEnvironment(process.env,platform,{keepPath:true});if(backend==='native'&&dataHome){env.HASKAP_HOME=dataHome;env.HASKAP_LINUX_DESKTOP='1';env.HASKAP_UPSTREAM_ROOT=path.join(dataHome,'upstream');}let output=await execute(spec,root,env,onOutput);if(action==='run'&&backend==='native')output+='\n'+await execute(commandFor(root,'link',{platform,arch,machine,backend}),root,env,onOutput);return output;}
// Returns: Whether a process this user can see runs from `folder`: its program, working folder
//   or one of its arguments is under it (/proc; false where there is none).
function inUse(folder,procRoot='/proc',fsApi=fs){
  const under=value=>typeof value==='string'&&(value===folder||value.startsWith(folder+path.sep));
  let pids=[];try{pids=fsApi.readdirSync(procRoot).filter(n=>/^\d+$/.test(n));}catch{return false;}
  for(const pid of pids){
    const at=path.join(procRoot,pid);
    for(const link of ['exe','cwd']){try{if(under(fsApi.readlinkSync(path.join(at,link))))return true;}catch{}}
    try{if(fsApi.readFileSync(path.join(at,'cmdline'),'utf8').split('\0').some(under))return true;}catch{}
  }
  return false;
}
// Removes the copies of earlier versions prepareRoot left in userData (native-<digest>, about
// 1 GB each with its Python environment; each update makes a new one), and half-made ones
// (native-<digest>.<random>), keeping `keep` and any copy a process still runs from (inUse):
// the backend may be an earlier version's that was busy when this one started, so it was kept
// and the app reconnected to it, and removing its folder would break it. Such a copy goes at a
// later start. The person's data is in backend-data, never in a copy. Best effort.
// Returns: A promise of the paths removed.
async function removeOldCopies(userData,keep,fsApi=fs,used=folder=>inUse(folder,'/proc',fsApi)){let names=[];try{names=fsApi.readdirSync(userData,{withFileTypes:true}).filter(e=>e.isDirectory()&&!e.isSymbolicLink()&&/^native-[a-f0-9]{16}(\.[a-f0-9]{12})?$/.test(e.name)).map(e=>path.join(userData,e.name));}catch{return[];}const removed=[];for(const folder of names){if(path.resolve(folder)===path.resolve(keep)||used(path.resolve(folder)))continue;try{await fsApi.promises.rm(folder,{recursive:true,force:true});removed.push(folder);}catch{}}return removed;}
module.exports={backendFor,checkArch,findPython,prepareRoot,removeOldCopies,inUse,commandFor,launch,stopLocal:()=>localBackend.stop()};
