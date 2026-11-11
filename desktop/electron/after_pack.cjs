'use strict';
// electron-builder afterPack hook: before any signing or archive, the packed Mac app's
// bundled runtime must match the manifest stage_runtime.py wrote, file for file. A Mac
// package without the runtime is refused (the app must not fall back to another Python).
// Without a Developer ID it is then ad-hoc signed (adhoc_sign.cjs) and the runtime re-checked.
const path=require('node:path'),fs=require('node:fs');const {verifyRuntime}=require('./runtime_manifest.cjs');const adhoc=require('./adhoc_sign.cjs');
function runtimeFolder(context){const app=fs.readdirSync(context.appOutDir).find(name=>name.endsWith('.app'));if(!app)throw Error('Packed Mac application not found in '+context.appOutDir);return path.join(context.appOutDir,app,'Contents','Resources','runtime');}
module.exports=async function afterPack(context){if(context.electronPlatformName==='win32'){require('./after_sign.cjs')(context,{action:'write'});return;}if(context.electronPlatformName!=='darwin')return;const runtime=runtimeFolder(context);if(!fs.existsSync(path.join(runtime,'RUNTIME-MANIFEST.json')))throw Error('The Mac package has no bundled Python runtime (stage it with build.cjs).');const result=verifyRuntime(runtime);console.log('  bundled Python '+result.python+' ('+result.platform+'): '+result.files+' files and '+result.symlinks+' links match manifest '+result.digest);if(adhoc.wanted()){adhoc.sign(path.dirname(path.dirname(path.dirname(runtime))));verifyRuntime(runtime);}};
module.exports.runtimeFolder=runtimeFolder;
