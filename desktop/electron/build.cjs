'use strict';
// Packaging is native to each target runner. It never starts Haskap's backend.
// On macOS the app also carries its own pinned Python and locked packages (staged/runtime,
// stage_runtime.py --runtime), checked against their manifest after packing (after_pack.cjs).
const path=require('node:path'),fs=require('node:fs'),{spawnSync}=require('node:child_process');const {findPython}=require('./runtime.cjs');
const target=process.argv[2]||({darwin:'macos',win32:'windows',linux:'linux'})[process.platform];
if(!['stage','pack','macos','windows','linux'].includes(target))throw Error('Use stage, pack, macos, windows or linux.');
const expected={macos:'darwin',windows:'win32',linux:'linux'}[target];if(expected&&expected!==process.platform)throw Error('Build this installer on its target OS. Cross-OS builds are not validated by this project.');
// The Mac runtime is staged for the Mac building it; the package is built for that architecture only.
function macRuntimeTag(platform=process.platform,arch=process.arch){if(platform!=='darwin')return null;const tag={arm64:'darwin-arm64',x64:'darwin-x64'}[arch];if(!tag)throw Error('No pinned Python runtime for this Mac architecture: '+arch);return tag;}
function builderFlags(target,platform=process.platform,arch=process.arch){const macArch=platform==='darwin'?['--'+arch]:[];if(target==='pack')return['--dir',...(platform==='darwin'?['--mac',...macArch]:[])];if(target==='macos')return['--mac',...macArch];if(target==='windows')return['--win','--x64'];return['--linux','--x64'];}
function run(command,args){const result=spawnSync(command,args,{cwd:__dirname,stdio:'inherit',shell:false});if(result.error)throw result.error;if(result.status!==0)process.exit(result.status||1);}
function main(){
 const py=findPython();const staged=path.join(__dirname,'staged');if(fs.existsSync(staged))fs.rmSync(staged,{recursive:true,force:true});
 const tag=['stage','pack','macos'].includes(target)?macRuntimeTag():null;
 run(py.command,[...py.prefix,'-I',path.join(__dirname,'stage_runtime.py'),...(tag?['--runtime',tag]:[])]);
 if(target!=='stage'){const packageFile=require.resolve('electron-builder/package.json');const metadata=JSON.parse(fs.readFileSync(packageFile,'utf8'));const binary=path.resolve(path.dirname(packageFile),typeof metadata.bin==='string'?metadata.bin:metadata.bin['electron-builder']);const output=process.env.HASKAP_ELECTRON_OUTPUT?['--config.directories.output='+path.resolve(process.env.HASKAP_ELECTRON_OUTPUT)]:[];run(process.execPath,[binary,...builderFlags(target),...output,'--publish','never']);}
}
if(require.main===module)main();
module.exports={macRuntimeTag,builderFlags};
