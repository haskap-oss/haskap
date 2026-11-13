'use strict';
// Confirmed removal of the Haskap desktop app, driven by the app itself: no helper to
// download and no terminal. After the app's own typed confirmation it stops its
// backend, copies the bundled desktop/uninstall.py into a private folder (so removing
// the app's staged source cannot pull the helper out from under itself), writes the
// host-built request there and runs it detached as this app quits. The page supplies
// nothing but a fixed mode name; the helper re-applies its own safe_path checks to
// every path, waits for this app to exit and writes a receipt to the home folder.
const {spawn}=require('node:child_process');const fs=require('node:fs');const os=require('node:os');const path=require('node:path');

// What the confirmation page asks the person to type for local-data removal.
const CONFIRM_ALL='REMOVE HASKAP DATA';

function appRoot(execPath,platform=process.platform){
  if(platform==='win32')return path.win32.basename(String(execPath))==='Haskap.exe'?path.win32.dirname(String(execPath)):null;
  if(platform==='darwin'){
    let dir=path.dirname(String(execPath));
    for(let i=0;i<4&&dir&&dir!==path.parse(dir).root;i++){
      if(path.basename(dir).endsWith('.app'))return dir;
      dir=path.dirname(dir);
    }
    return null;
  }
  // A .deb installation is removed by the package manager; only an AppImage is a file.
  return/\.AppImage$/i.test(String(execPath))?execPath:null;
}
function stagedCopies(userData,fsApi=fs){
  // The app's own copied source inside its user-data folder (Linux package): app, not data.
  try{return fsApi.readdirSync(userData,{withFileTypes:true}).filter(entry=>entry.isDirectory()&&entry.name.startsWith('native-')).map(entry=>path.join(userData,entry.name));}catch{return[];}
}
function pythonCommand(resources,platform=process.platform,fsApi=fs,directory=null){
  // The bundled verified interpreter on macOS and Windows; the system python3 elsewhere
  // (the helper uses only the standard library).
  if(platform==='darwin'&&resources){
    const bundled=path.join(resources,'runtime','python','bin','python3.12');
    try{fsApi.accessSync(bundled,fsApi.constants.X_OK);return{command:bundled,prefix:[]};}catch{}
  }
  if(platform==='win32'&&resources&&directory){
    // Windows locks a running executable, so an interpreter inside the installation would
    // stop NSIS removing it: the helper runs a private copy beside its other copied files.
    const bundled=path.win32.join(resources,'runtime','python');
    if(fsApi.existsSync(path.win32.join(bundled,'python.exe'))){
      const copy=path.win32.join(directory,'python');
      fsApi.cpSync(bundled,copy,{recursive:true,errorOnExist:true,force:false,dereference:false});
      return{command:path.win32.join(copy,'python.exe'),prefix:['-B']};
    }
  }
  return platform==='win32'?{command:'py.exe',prefix:['-3']}:{command:'python3',prefix:[]};
}
function request({mode,platform=process.platform,execPath=process.execPath,appImage=process.env.APPIMAGE,userData,source,home=os.homedir(),pid=process.pid,fsApi=fs}){
  if(!['app','all'].includes(mode))throw Error('Unknown removal mode.');
  const app=platform==='linux'&&appImage?appRoot(appImage,platform):appRoot(execPath,platform);
  if(platform==='win32'&&!app)throw Error('The running Windows installation could not be identified. Nothing was removed.');
  return{mode,app:app||(platform==='linux'?String(execPath):null),home:String(home),include_vm:false,wait_pid:pid,
    receipt:path.join(home,'haskap-removal-receipt.txt'),
    extra_paths_app:platform==='linux'?stagedCopies(userData,fsApi):[]};
}
function prepare(spec,source,{tmpdir=os.tmpdir(),fsApi=fs,platform=process.platform,resources=process.resourcesPath}={}){
  const directory=fsApi.mkdtempSync(path.join(tmpdir,'haskap-remove-'));
  const helper=path.join(directory,'uninstall.py');
  if(platform==='win32'){
    fsApi.copyFileSync(path.join(source,'desktop','windows','removal_helper.py'),helper);
    fsApi.copyFileSync(path.join(source,'desktop','uninstall.py'),path.join(directory,'removal_safety.py'));
    for(const name of ['install_inventory.py','uninstall_identity.py'])fsApi.copyFileSync(path.join(source,'desktop','windows',name),path.join(directory,name));
  }else if(platform==='linux'&&spec.app&&!/\.AppImage$/i.test(spec.app)){
    fsApi.copyFileSync(path.join(source,'desktop','linux','removal_helper.py'),helper);
    fsApi.copyFileSync(path.join(source,'desktop','uninstall.py'),path.join(directory,'removal_safety.py'));
    fsApi.copyFileSync(path.join(source,'desktop','linux','package_removal.py'),path.join(directory,'package_removal.py'));
  }else fsApi.copyFileSync(path.join(source,'desktop','uninstall.py'),helper);
  const specPath=path.join(directory,'request.json');
  fsApi.writeFileSync(specPath,JSON.stringify(spec),{mode:0o600});
  const python=pythonCommand(resources,platform,fsApi,directory);
  return{directory,specPath,argv:[python.command,...python.prefix,'-I',helper,'--from-app',specPath]};
}
function preflight(prepared,{spawnFn=spawn,env=process.env,timeout=30000}={}){
  return new Promise((resolve,reject)=>{
    let child,output='',timer,settled=false;
    const finish=error=>{if(settled)return;settled=true;clearTimeout(timer);if(error)reject(error);else resolve();};
    try{child=spawnFn(prepared.argv[0],[...prepared.argv.slice(1),'--check-only'],{cwd:prepared.directory,env,windowsHide:true,shell:false,stdio:['ignore','pipe','pipe']});}
    catch(error){reject(error);return;}
    const receive=data=>{output=(output+String(data)).slice(-8000);};
    child.stdout.on('data',receive);child.stderr.on('data',receive);
    child.once('error',finish);
    child.once('close',code=>finish(code===0?null:Error(output.trim()||'The removal request could not be validated. Nothing was removed.')));
    timer=setTimeout(()=>{child.kill();finish(Error('Removal validation timed out. Nothing was removed.'));},timeout);
  });
}
function launch(prepared,{spawnFn=spawn,env=process.env}={}){
  return new Promise((resolve,reject)=>{
    let child;
    try{child=spawnFn(prepared.argv[0],prepared.argv.slice(1),{cwd:prepared.directory,env,windowsHide:true,shell:false,detached:true,stdio:'ignore'});}
    catch(error){reject(error);return;}
    child.once('error',reject);
    child.once('spawn',()=>{child.unref();resolve(child);});
  });
}
module.exports={CONFIRM_ALL,appRoot,stagedCopies,pythonCommand,request,prepare,preflight,launch};
