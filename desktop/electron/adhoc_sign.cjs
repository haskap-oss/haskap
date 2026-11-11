'use strict';
// Ad-hoc signs a packed Mac app when no signing identity is configured.
//
// Without it, electron-builder skips signing and the bundle is left with only the linker's
// signature on the main executable and broken seals on the renamed helpers. A downloaded copy
// is then rejected as "damaged" with no way past it. An ad-hoc signature over the whole bundle
// makes it a valid (if unidentified) app, so macOS offers Privacy & Security → Open Anyway.
//
// Inside-out, never --deep: Contents/Resources (and its pinned Python runtime) is sealed as
// resources but never re-signed, so the interpreter bytes still match RUNTIME-MANIFEST.json.
// A real Developer ID build (CSC_LINK set) skips this; electron-builder signs it instead.
const fs=require('node:fs'),path=require('node:path');const {spawnSync}=require('node:child_process');

const MACHO=new Set(['feedfacf','cffaedfe','feedface','cefaedfe','cafebabe','bebafeca']);
function isMachO(file){let fd;try{fd=fs.openSync(file,'r');const b=Buffer.alloc(4);return fs.readSync(fd,b,0,4,0)===4&&MACHO.has(b.toString('hex'));}catch{return false;}finally{if(fd!==undefined)fs.closeSync(fd);}}
// Mach-O files inside the frameworks, deepest first, skipping symlinks and signature folders.
function frameworkBinaries(frameworks){
  const found=[];
  const visit=dir=>{for(const name of fs.readdirSync(dir).sort()){const full=path.join(dir,name),stat=fs.lstatSync(full);if(stat.isSymbolicLink()||name==='_CodeSignature')continue;if(stat.isDirectory())visit(full);else if(stat.isFile()&&full.includes('.framework'+path.sep)&&isMachO(full))found.push(full);}};
  if(fs.existsSync(frameworks))visit(frameworks);
  return found.sort((a,b)=>b.split(path.sep).length-a.split(path.sep).length||a.localeCompare(b));
}
function wanted(env=process.env,platform=process.platform){return platform==='darwin'&&!env.CSC_LINK&&env.HASKAP_ADHOC_SIGN!=='0';}
function entitlements(){return require.resolve('app-builder-lib/templates/entitlements.mac.plist');}
// The command list, in order. Pure so it can be tested off a Mac.
function plan(app,{ent=entitlements(),binaries=null}={}){
  const frameworks=path.join(app,'Contents','Frameworks');
  const base=['--force','--sign','-','--timestamp=none'];
  const hardened=['--options','runtime','--entitlements',ent];
  const list=fs.existsSync(frameworks)?fs.readdirSync(frameworks).sort():[];
  return [
    ['xattr',['-cr',app]],
    ...(binaries||frameworkBinaries(frameworks)).map(file=>['codesign',[...base,file]]),
    ...list.filter(name=>name.endsWith('.framework')).map(name=>['codesign',[...base,path.join(frameworks,name)]]),
    ...list.filter(name=>name.endsWith('.app')).map(name=>['codesign',[...base,...hardened,path.join(frameworks,name)]]),
    ['codesign',[...base,...hardened,app]],
    ['codesign',['--verify','--deep','--strict',app]],
  ];
}
function sign(app,{run=spawnSync,log=console.log}={}){
  for(const [command,args] of plan(app)){
    const result=run(command,args,{shell:false,encoding:'utf8'});
    if(result.error)throw result.error;
    if(result.status!==0)throw Error('Ad-hoc signing failed: '+command+' '+args.join(' ')+'\n'+String(result.stderr||result.stdout||''));
  }
  log('  ad-hoc signed '+path.basename(app)+' (no Developer ID configured; bundled runtime left untouched)');
}
module.exports={isMachO,frameworkBinaries,wanted,plan,sign};
