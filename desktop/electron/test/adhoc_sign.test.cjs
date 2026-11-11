'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const adhoc=require('../adhoc_sign.cjs');
function fixture(){
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-adhoc-'));const app=path.join(root,'Haskap OSS.app');
 const fw=path.join(app,'Contents','Frameworks');const macho=Buffer.from('cffaedfe00000000','hex');
 const write=(rel,data)=>{const f=path.join(app,rel);fs.mkdirSync(path.dirname(f),{recursive:true});fs.writeFileSync(f,data);return f;};
 const lib=write('Contents/Frameworks/Electron Framework.framework/Versions/A/Libraries/libffmpeg.dylib',macho);
 const bin=write('Contents/Frameworks/Electron Framework.framework/Versions/A/Electron Framework',macho);
 write('Contents/Frameworks/Electron Framework.framework/Versions/A/Resources/Info.plist','<plist/>');
 write('Contents/Frameworks/Electron Framework.framework/Versions/A/_CodeSignature/CodeResources',macho);
 write('Contents/Frameworks/Haskap OSS Helper.app/Contents/MacOS/Haskap OSS Helper',macho);
 const py=write('Contents/Resources/runtime/python/bin/python3.12',macho);
 fs.symlinkSync('Versions/A/Electron Framework',path.join(fw,'Electron Framework.framework','Electron Framework'));
 return{root,app,fw,lib,bin,py};
}
test('Mach-O detection reads magic bytes only',()=>{
 const f=fixture();assert.equal(adhoc.isMachO(f.bin),true);assert.equal(adhoc.isMachO(path.join(f.fw,'Electron Framework.framework/Versions/A/Resources/Info.plist')),false);fs.rmSync(f.root,{recursive:true});
});
test('signs inside-out, never --deep, never the bundled runtime',()=>{
 const f=fixture();
 assert.deepEqual(adhoc.frameworkBinaries(f.fw),[f.lib,f.bin]);
 const steps=adhoc.plan(f.app,{ent:'/ent.plist'});
 assert.deepEqual(steps[0],['xattr',['-cr',f.app]]);
 const signed=steps.filter(([c,a])=>c==='codesign'&&a.includes('--sign')).map(([,a])=>a[a.length-1]);
 assert.deepEqual(signed,[f.lib,f.bin,path.join(f.fw,'Electron Framework.framework'),path.join(f.fw,'Haskap OSS Helper.app'),f.app]);
 for(const [,args] of steps)assert(!args.includes('--deep')||args.includes('--verify'));
 assert(!steps.some(([,a])=>a.some(x=>x.includes(path.join('Contents','Resources')))));
 const outer=steps[steps.length-2][1];assert.deepEqual(outer.slice(-5),['--options','runtime','--entitlements','/ent.plist',f.app]);
 assert.deepEqual(steps[steps.length-1],['codesign',['--verify','--deep','--strict',f.app]]);
 fs.rmSync(f.root,{recursive:true});
});
test('a Developer ID build or an explicit opt-out skips ad-hoc signing',()=>{
 assert.equal(adhoc.wanted({},'darwin'),true);assert.equal(adhoc.wanted({CSC_LINK:'cert.p12'},'darwin'),false);assert.equal(adhoc.wanted({HASKAP_ADHOC_SIGN:'0'},'darwin'),false);assert.equal(adhoc.wanted({},'linux'),false);
});
test('a failing step stops the build with its output',()=>{
 const f=fixture();
 assert.throws(()=>adhoc.sign(f.app,{run:(c)=>c==='codesign'?{status:1,stderr:'detritus not allowed'}:{status:0},log:()=>{}}),/detritus not allowed/);
 const calls=[];adhoc.sign(f.app,{run:(c,a)=>{calls.push(c);return{status:0};},log:()=>{}});assert.equal(calls.length,7);
 fs.rmSync(f.root,{recursive:true});
});
test('entitlements come from electron-builder',()=>{assert(fs.existsSync(require.resolve('app-builder-lib/templates/entitlements.mac.plist')));});
