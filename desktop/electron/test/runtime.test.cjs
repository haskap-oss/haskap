'use strict';
// The Mac app's bundled Python runtime: its manifest check, the packing hook, the Python the
// local API is started with, and (with HASKAP_PACKAGED_APP set to a built Haskap.app) the
// runtime inside a real package, file for file.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const manifest=require('../runtime_manifest.cjs'),afterPack=require('../after_pack.cjs'),{pythonFor,cleanEnvironment}=require('../local_backend.cjs'),{macRuntimeTag,builderFlags}=require('../build.cjs');

function fakeRuntime(){
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-runtime-test-'));
 const put=(rel,data,mode=0o644)=>{fs.mkdirSync(path.dirname(path.join(root,rel)),{recursive:true});fs.writeFileSync(path.join(root,rel),data,{mode});};
 put('python/bin/python3.12','#!/bin/sh\necho fixture\n',0o755);put('python/lib/libpython3.12.dylib','lib');put('python/lib/python3.12/site-packages/yaml/__init__.py','x=1\n');
 fs.symlinkSync('python3.12',path.join(root,'python/bin/python3'));
 const {files,symlinks}=manifest.walk(root);
 fs.writeFileSync(path.join(root,manifest.MANIFEST),JSON.stringify({format:1,platform:'darwin-arm64',python:{version:'3.12.16'},files,symlinks,digest:manifest.treeDigest(files,symlinks)}));
 return root;
}
test('an intact bundled runtime verifies file for file',()=>{
 const root=fakeRuntime();const result=manifest.verifyRuntime(root);
 assert.equal(result.files,3);assert.equal(result.symlinks,1);assert.equal(result.python,'3.12.16');
 assert.equal(manifest.verifyInterpreter(root),path.join(root,'python/bin/python3.12'));
});
test('a changed, added, removed or relinked runtime file is refused',()=>{
 const cases=[root=>fs.appendFileSync(path.join(root,'python/lib/python3.12/site-packages/yaml/__init__.py'),'#'),
  root=>fs.writeFileSync(path.join(root,'python/lib/python3.12/site-packages/injected.pth'),'import os'),
  root=>fs.rmSync(path.join(root,'python/lib/python3.12/site-packages/yaml/__init__.py')),
  root=>{fs.rmSync(path.join(root,'python/bin/python3'));fs.symlinkSync('/usr/bin/python3',path.join(root,'python/bin/python3'));}];
 for(const change of cases){const root=fakeRuntime();change(root);assert.throws(()=>manifest.verifyRuntime(root),/differs/);}
});
test('the local API starts only on an unchanged bundled interpreter, never a Homebrew Python',()=>{
 const root=fakeRuntime();const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-home-'));
 assert.equal(pythonFor({},home,[root]),path.join(root,'python/bin/python3.12'));
 fs.appendFileSync(path.join(root,'python/bin/python3.12'),'tampered');
 assert.throws(()=>pythonFor({},home,[root]),/differs from its manifest/);
 assert.throws(()=>pythonFor({},home,[path.join(home,'none')]),/no bundled Python runtime/);
 const env=cleanEnvironment({PATH:'/opt/homebrew/bin:/usr/bin'});
 assert(!env.PATH.includes('homebrew')&&!env.PATH.includes('/usr/local'));assert.equal(env.PYTHONDONTWRITEBYTECODE,'1');
});
test('the packing hook refuses a Mac package without a verified runtime',async()=>{
 const signing=process.env.HASKAP_ADHOC_SIGN;process.env.HASKAP_ADHOC_SIGN='0';
 const out=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-pack-'));const resources=path.join(out,'Haskap.app','Contents','Resources');fs.mkdirSync(resources,{recursive:true});
 await assert.rejects(afterPack({electronPlatformName:'darwin',appOutDir:out}),/no bundled Python runtime/);
 fs.cpSync(fakeRuntime(),path.join(resources,'runtime'),{recursive:true,verbatimSymlinks:true});
 const compile=afterPack.compileSource,compiled=[];afterPack.compileSource=r=>compiled.push(r);
 try{await afterPack({electronPlatformName:'darwin',appOutDir:out});}finally{afterPack.compileSource=compile;}
 assert.deepEqual(compiled,[path.join(resources,'runtime')]);
 fs.writeFileSync(path.join(resources,'runtime','python','extra.py'),'');
 await assert.rejects(afterPack({electronPlatformName:'darwin',appOutDir:out}),/differs/);
 await afterPack({electronPlatformName:'linux',appOutDir:out});
 if(signing===undefined)delete process.env.HASKAP_ADHOC_SIGN;else process.env.HASKAP_ADHOC_SIGN=signing;
});
test('the Mac build stages and packages the runtime for its own architecture only',()=>{
 assert.equal(macRuntimeTag('darwin','arm64'),'darwin-arm64');assert.equal(macRuntimeTag('darwin','x64'),'darwin-x64');assert.equal(macRuntimeTag('linux','x64'),null);
 assert.throws(()=>macRuntimeTag('darwin','ia32'));
 assert.deepEqual(builderFlags('macos','darwin','arm64'),['--mac','--arm64']);assert.deepEqual(builderFlags('pack','darwin','arm64'),['--dir','--mac','--arm64']);
 assert.deepEqual(builderFlags('pack','linux','x64'),['--dir']);assert.deepEqual(builderFlags('windows','win32','x64'),['--win','--x64']);
 const build=require('../package.json').build;
 assert.equal(build.afterPack,'./after_pack.cjs');assert(build.files.includes('runtime_manifest.cjs'));
 assert.deepEqual(build.mac.extraResources.map(r=>[r.from,r.to]),[['staged/runtime','runtime']]);
});
test('a built Mac package carries the runtime its manifest describes',{skip:!process.env.HASKAP_PACKAGED_APP&&'set HASKAP_PACKAGED_APP to a built Haskap.app'},()=>{
 const runtime=path.join(process.env.HASKAP_PACKAGED_APP,'Contents','Resources','runtime');const result=manifest.verifyRuntime(runtime);
 assert.match(result.platform,/^darwin-(arm64|x64)$/);assert.equal(result.python,'3.12.16');assert(result.files>1000);
 const recorded=manifest.readManifest(runtime);const pins=fs.readFileSync(path.join(__dirname,'..','..','..','config','toolchains.yaml'),'utf8');
 assert(pins.includes(recorded.python.sha256)&&pins.includes(recorded.python.url),'the bundled Python archive is the pinned one');
});
test('the packing hook compiles Haskap\'s source to hash-checked bytecode, stale caches gone',{skip:process.platform==='win32'},()=>{
 const res=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-src-'));const bin=path.join(res,'runtime','python','bin');fs.mkdirSync(bin,{recursive:true});
 const which=require('node:child_process').spawnSync('/bin/sh',['-c','command -v python3'],{encoding:'utf8'}).stdout.trim();fs.symlinkSync(which,path.join(bin,'python3.12'));
 const pkg=path.join(res,'Haskap','harness');fs.mkdirSync(path.join(pkg,'__pycache__'),{recursive:true});fs.writeFileSync(path.join(pkg,'__pycache__','stale.cpython-312.pyc'),'x');fs.writeFileSync(path.join(pkg,'m.py'),'X = 1\n');
 afterPack.compileSource(path.join(res,'runtime'));
 const caches=fs.readdirSync(path.join(pkg,'__pycache__'));assert(!caches.includes('stale.cpython-312.pyc'));
 const pyc=caches.find(n=>n.startsWith('m.')&&n.endsWith('.pyc'));assert(pyc);
 assert.equal(fs.readFileSync(path.join(pkg,'__pycache__',pyc)).readUInt32LE(4),1,'unchecked-hash flags');
 fs.writeFileSync(path.join(pkg,'bad.py'),'def (');afterPack.compileSource(path.join(res,'runtime'));
 fs.unlinkSync(path.join(bin,'python3.12'));assert.throws(()=>afterPack.compileSource(path.join(res,'runtime')),/could not compile/);
});

// A copy an earlier version's backend still runs from (busy when this version started, so the app
// reconnected to it) is kept until nothing runs from it; then it goes like the others.
test('a copy a process still runs from is kept, and removed once nothing does',{skip:process.platform!=='linux'&&'reads /proc'},async()=>{
 const {removeOldCopies,inUse}=require('../runtime.cjs');const {spawn}=require('node:child_process');
 const data=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-copies-test-'));
 const keep=path.join(data,'native-1111111111111111'),old=path.join(data,'native-2222222222222222');
 for(const d of [keep,old])fs.mkdirSync(d,{recursive:true});
 const child=spawn('/bin/sleep',['30'],{cwd:old,stdio:'ignore'});
 try{
  await new Promise(r=>child.once('spawn',r));
  assert.ok(inUse(fs.realpathSync(old)));assert.ok(!inUse(fs.realpathSync(keep)));
  assert.deepEqual(await removeOldCopies(fs.realpathSync(data),fs.realpathSync(keep)),[]);
  assert.ok(fs.existsSync(old));
 }finally{child.kill();await new Promise(r=>child.once('exit',r));}
 assert.deepEqual((await removeOldCopies(fs.realpathSync(data),fs.realpathSync(keep))).map(p=>path.basename(p)),['native-2222222222222222']);
 fs.rmSync(data,{recursive:true,force:true});
});

test('once the backend runs from the new copy, earlier versions\' copies are removed, nothing else',async()=>{
 const {removeOldCopies}=require('../runtime.cjs');
 const data=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-copies-test-'));
 const make=rel=>{fs.mkdirSync(path.join(data,rel),{recursive:true});fs.writeFileSync(path.join(data,rel,'setup.sh'),'x');};
 const keep=path.join(data,'native-1111111111111111');
 make('native-1111111111111111');make('native-2222222222222222');make('native-3333333333333333.abcdefabcdef');
 make('backend-data');make('native-notacopy');fs.writeFileSync(path.join(data,'native-4444444444444444'),'a file');
 fs.symlinkSync(path.join(data,'backend-data'),path.join(data,'native-5555555555555555'));
 const removed=await removeOldCopies(data,keep,fs,()=>false);
 assert.deepEqual(removed.map(p=>path.basename(p)).sort(),['native-2222222222222222','native-3333333333333333.abcdefabcdef']);
 assert.deepEqual(fs.readdirSync(data).sort(),['backend-data','native-1111111111111111','native-4444444444444444','native-5555555555555555','native-notacopy']);
 assert.ok(fs.existsSync(path.join(data,'backend-data','setup.sh')));
 assert.deepEqual(await removeOldCopies(path.join(data,'missing'),keep),[]);
 fs.rmSync(data,{recursive:true,force:true});
});
