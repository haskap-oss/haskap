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
function pythonCommand(resources,platform=process.platform,fsApi=fs){
  // The bundled verified interpreter on macOS; the system python3 elsewhere (the
  // helper uses only the standard library).
  if(platform==='darwin'&&resources){
    const bundled=path.join(resources,'runtime','python','bin','python3.12');
    try{fsApi.accessSync(bundled,fsApi.constants.X_OK);return{command:bundled,prefix:[]};}catch{}
  }
  return platform==='win32'?{command:'py.exe',prefix:['-3']}:{command:'python3',prefix:[]};
}
function request({mode,platform=process.platform,execPath=process.execPath,userData,source,home=os.homedir(),pid=process.pid,fsApi=fs}){
  if(!['app','all'].includes(mode))throw Error('Unknown removal mode.');
  return{mode,app:appRoot(execPath,platform)||null,home:String(home),include_vm:false,wait_pid:pid,
    receipt:path.join(home,'haskap-removal-receipt.txt'),
    extra_paths_app:platform==='linux'?stagedCopies(userData,fsApi):[]};
}
function prepare(spec,source,{tmpdir=os.tmpdir(),fsApi=fs,platform=process.platform,resources=process.resourcesPath}={}){
  const directory=fsApi.mkdtempSync(path.join(tmpdir,'haskap-remove-'));
  const helper=path.join(directory,'uninstall.py');
  fsApi.copyFileSync(path.join(source,'desktop','uninstall.py'),helper);
  const specPath=path.join(directory,'request.json');
  fsApi.writeFileSync(specPath,JSON.stringify(spec),{mode:0o600});
  const python=pythonCommand(resources,platform,fsApi);
  return{directory,specPath,argv:[python.command,...python.prefix,'-I',helper,'--from-app',specPath]};
}
function launch(prepared,{spawnFn=spawn,env=process.env}={}){
  const child=spawnFn(prepared.argv[0],prepared.argv.slice(1),{cwd:prepared.directory,env,windowsHide:true,shell:false,detached:true,stdio:'ignore'});
  child.unref?.();
  return child;
}
module.exports={CONFIRM_ALL,appRoot,stagedCopies,pythonCommand,request,prepare,launch};
