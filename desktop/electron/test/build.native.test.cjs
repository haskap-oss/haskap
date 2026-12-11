'use strict';
// desktop/electron/test/build.native.test.cjs
// Purpose: build.cjs builds every Cargo project under native/ for the system it runs on (a
//   project naming its systems is skipped elsewhere) and stages each project's binaries at
//   staged/Haskap/native/bin/, where harness.runtime.execve_guard looks first; the real
//   native/exec_guard is Linux's alone.
// Used by: node --test (desktop/electron).
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {cargoProject,nativeProjects,buildNative}=require('../build.cjs');

test('a Cargo.toml gives its binaries and systems',()=>{
  const p=cargoProject('[package]\nname = "x-tool"\n\n[package.metadata.haskap]\nplatforms = ["linux", "macos"] # comment\n\n[[bin]]\nname = "x-one"\npath = "a.rs"\n[[bin]]\nname = "x-two"\n[dependencies]\nlibc = "0.2"\n','folder');
  assert.deepEqual(p,{name:'x-tool',platforms:['linux','macos'],bins:['x-one','x-two']});
  assert.deepEqual(cargoProject('[package]\nname = "plain"\n','f'),{name:'plain',platforms:null,bins:['plain']});
});

test('the exec check supervisor is built on Linux only',()=>{
  const native=path.resolve(__dirname,'..','..','..','native');
  const on=platform=>nativeProjects(native,platform).map(p=>p.folder);
  assert(on('linux').includes('exec_guard'));
  assert(!on('darwin').includes('exec_guard')&&!on('win32').includes('exec_guard'));
  assert.deepEqual(nativeProjects(native,'linux').find(p=>p.folder==='exec_guard').bins,['haskap-exec-guard']);
});

test('every project is built in release mode and its binaries staged',()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-native-'));
  try{
    for(const [folder,toml] of [['one','[package]\nname = "one"\n'],['two','[package]\nname = "two"\n[package.metadata.haskap]\nplatforms = ["windows"]\n'],['notes',null]]){
      fs.mkdirSync(path.join(root,'native',folder,'target','release'),{recursive:true});
      if(toml)fs.writeFileSync(path.join(root,'native',folder,'Cargo.toml'),toml);
      fs.writeFileSync(path.join(root,'native',folder,'target','release',folder),'binary of '+folder);
    }
    const calls=[];
    const staged=path.join(root,'staged','Haskap');
    const done=buildNative(staged,root,'linux',(cmd,args,opts)=>{calls.push([cmd,...args,opts.cwd]);return{status:0};});
    // (In the project's own folder, so its .cargo/config.toml applies: the helpers' static build.)
    assert.deepEqual(calls,[['cargo','build','--release','--locked','--manifest-path',path.join(root,'native','one','Cargo.toml'),path.join(root,'native','one')]]);
    assert.deepEqual(done,[path.join(staged,'native','bin','one')]);
    assert.equal(fs.readFileSync(done[0],'utf8'),'binary of one');
    if(process.platform!=='win32')assert.equal(fs.statSync(done[0]).mode&0o777,0o755);   // (Windows has no mode bits)
    assert.throws(()=>buildNative(staged,root,'linux',()=>({status:101})),/cargo build failed for native\/one/);
    assert.throws(()=>buildNative(staged,root,'linux',()=>({error:new Error('spawn cargo ENOENT')})),/Install Rust/);
  }finally{fs.rmSync(root,{recursive:true,force:true});}
});
