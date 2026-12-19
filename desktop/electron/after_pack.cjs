'use strict';
// desktop/electron/after_pack.cjs
// electron-builder afterPack hook: before any signing or archive, the packed Mac app's or
// Windows installer's bundled runtime must match the manifest stage_runtime.py wrote, file for
// file. A package without the runtime is refused (the app must not fall back to another Python).
// Without a Developer ID a Mac app is then ad-hoc signed (adhoc_sign.cjs) and the runtime
// re-checked; a Windows payload then gets its removal inventory (after_sign.cjs).
const path=require('node:path'),fs=require('node:fs');const {spawnSync}=require('node:child_process');const {verifyRuntime,INTERPRETERS}=require('./runtime_manifest.cjs');const adhoc=require('./adhoc_sign.cjs');
// Returns: The packed app's runtime folder (Windows: resources\runtime beside the program).
function runtimeFolder(context){if(context.electronPlatformName==='win32')return path.join(context.appOutDir,'resources','runtime');const app=fs.readdirSync(context.appOutDir).find(name=>name.endsWith('.app'));if(!app)throw Error('Packed Mac application not found in '+context.appOutDir);return path.join(context.appOutDir,app,'Contents','Resources','runtime');}
// Haskap's own source in the bundle, compiled now by the bundled Python, checked by source hash: its
// sandbox helpers start that Python with -I -S (no sitecustomize, which turns writing off for the
// rest), so without this a run would write __pycache__ into the signed app and break its seal (on
// Windows, add files the removal inventory refuses). platform: the package's (darwin or win32).
function compileSource(runtime,platform='darwin'){const source=path.join(path.dirname(runtime),'Haskap');if(!fs.existsSync(source))throw Error('The package has no Haskap source folder at '+source);const python=path.join(runtime,...INTERPRETERS[platform][0].split('/'));for(const cache of listCaches(source))fs.rmSync(cache,{recursive:true,force:true});const done=spawnSync(python,['-I','-B','-m','compileall','-f','-qq','--invalidation-mode','unchecked-hash',source],{encoding:'utf8',timeout:600000,shell:false});if(done.error||done.status===null)throw Error('The bundled Python could not compile Haskap\'s source: '+String(done.error||done.signal||'').slice(-2000));/* A file that does not compile (a deliberately broken test fixture) is never imported either, so it never writes a cache. */console.log('  Haskap source compiled (hash-checked bytecode)'+(done.status?'; some files do not compile and are left as they are':''));}
function listCaches(root){const out=[];for(const e of fs.readdirSync(root,{withFileTypes:true})){const p=path.join(root,e.name);if(e.isDirectory()&&!e.isSymbolicLink()){if(e.name==='__pycache__')out.push(p);else out.push(...listCaches(p));}}return out;}
// Checks the packed runtime against its manifest, then compiles Haskap's source with it.
// Errors: a package without its runtime, or one that differs from its manifest.
function checkRuntime(context){const runtime=runtimeFolder(context);if(!fs.existsSync(path.join(runtime,'RUNTIME-MANIFEST.json')))throw Error('The package has no bundled Python runtime (stage it with build.cjs).');const result=verifyRuntime(runtime);console.log('  bundled Python '+result.python+' ('+result.platform+'): '+result.files+' files and '+result.symlinks+' links match manifest '+result.digest);module.exports.compileSource(runtime,context.electronPlatformName);return runtime;}
module.exports=async function afterPack(context){if(context.electronPlatformName==='win32'){checkRuntime(context);module.exports.writeInventory(context,{action:'write'});return;}if(context.electronPlatformName!=='darwin')return;const runtime=checkRuntime(context);if(adhoc.wanted()){/* electron-builder flips the fuses only after this hook, and with no signing identity signs nothing after them: flip them here first (the same config; its later flip then writes the same bytes), so the ad-hoc signature covers the final Electron Framework. */if(context.packager&&typeof context.packager.doAddElectronFuses==='function')await context.packager.doAddElectronFuses(context);adhoc.sign(path.dirname(path.dirname(path.dirname(runtime))));verifyRuntime(runtime);}};
module.exports.runtimeFolder=runtimeFolder;
module.exports.writeInventory=require('./after_sign.cjs');
module.exports.compileSource=compileSource;
