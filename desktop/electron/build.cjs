'use strict';
// Packaging is native to each target runner. It never starts Haskap's backend.
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');const {findPython}=require('./runtime.cjs');
const target=process.argv[2]||({darwin:'macos',win32:'windows',linux:'linux'})[process.platform];
if(!['stage','pack','macos','windows','linux'].includes(target))throw Error('Use stage, pack, macos, windows or linux.');
const expected={macos:'darwin',windows:'win32',linux:'linux'}[target];if(expected&&expected!==process.platform)throw Error('Build this installer on its target OS. Cross-OS builds are not validated by this project.');
function run(command,args){const result=spawnSync(command,args,{cwd:__dirname,stdio:'inherit',shell:false});if(result.error)throw result.error;if(result.status!==0)process.exit(result.status||1);}
const py=findPython();const staged=path.join(__dirname,'staged');if(fs.existsSync(staged))fs.rmSync(staged,{recursive:true,force:true});run(py.command,[...py.prefix,'-I',path.join(__dirname,'stage_runtime.py')]);
if(target!=='stage'){const packageFile=require.resolve('electron-builder/package.json');const metadata=JSON.parse(fs.readFileSync(packageFile,'utf8'));const binary=path.resolve(path.dirname(packageFile),typeof metadata.bin==='string'?metadata.bin:metadata.bin['electron-builder']);const flags=target==='pack'?['--dir']:target==='macos'?['--mac']:target==='windows'?['--win','--x64']:['--linux','--x64'];run(process.execPath,[binary,...flags,'--publish','never']);}
