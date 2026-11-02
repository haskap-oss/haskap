'use strict';
// Packaging is native to each target runner. It never starts Haskap's backend.
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');const {findPython}=require('./runtime.cjs');
const TARGETS=['stage','pack','macos','windows','linux'],ARCHES=['x64','arm64'];
// Windows/Linux packages are built per architecture (x64 or arm64; default: this machine's).
// The macOS package keeps electron-builder's own configuration and takes no architecture.
function options(argv=process.argv.slice(2),platform=process.platform,hostArch=process.arch){const target=argv[0]||({darwin:'macos',win32:'windows',linux:'linux'})[platform];if(!TARGETS.includes(target))throw Error('Use stage, pack, macos, windows or linux.');if(target==='macos'&&argv[1])throw Error('The macOS package keeps its configured architecture; do not pass one.');const arch=argv[1]||(ARCHES.includes(hostArch)?hostArch:'x64');if(!ARCHES.includes(arch))throw Error('Use x64 or arm64 as the package architecture.');const expected={macos:'darwin',windows:'win32',linux:'linux'}[target];if(expected&&expected!==platform)throw Error('Build this installer on its target OS. Cross-OS builds are not validated by this project.');return{target,arch};}
function builderFlags(target,arch){return target==='pack'?['--dir']:target==='macos'?['--mac']:target==='windows'?['--win','--'+arch]:['--linux','--'+arch];}
function run(command,args){const result=spawnSync(command,args,{cwd:__dirname,stdio:'inherit',shell:false});if(result.error)throw result.error;if(result.status!==0)process.exit(result.status||1);}
function main(){const {target,arch}=options();const py=findPython();const staged=path.join(__dirname,'staged');if(fs.existsSync(staged))fs.rmSync(staged,{recursive:true,force:true});run(py.command,[...py.prefix,'-I',path.join(__dirname,'stage_runtime.py')]);
if(target!=='stage'){const packageFile=require.resolve('electron-builder/package.json');const metadata=JSON.parse(fs.readFileSync(packageFile,'utf8'));const binary=path.resolve(path.dirname(packageFile),typeof metadata.bin==='string'?metadata.bin:metadata.bin['electron-builder']);run(process.execPath,[binary,...builderFlags(target,arch),'--publish','never']);}}
if(require.main===module)main();
module.exports={options,builderFlags};
