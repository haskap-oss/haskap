'use strict';
// desktop/electron/test/build.native.test.cjs
// Purpose: build.cjs builds every Cargo project in harness/platform/<system>/ for the system it runs on (a
//   project naming its systems is skipped elsewhere) and stages each project's programs, and the
//   library Python loads, at
//   staged/Haskap/harness/platform/bin/, where harness.runtime.execve_guard looks first; the real
//   harness/platform/linux/command-check is Linux's alone.
// Used by: node --test (desktop/electron).
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {cargoProject,nativeProjects,buildNative,stageLinuxLibraries}=require('../build.cjs');

test('a Cargo.toml gives its binaries and systems',()=>{
  const p=cargoProject('[package]\nname = "x-tool"\n\n[package.metadata.haskap]\nplatforms = ["linux", "macos"] # comment\n\n[[bin]]\nname = "x-one"\npath = "a.rs"\n[[bin]]\nname = "x-two"\n[dependencies]\nlibc = "0.2"\n','folder');
  assert.deepEqual(p,{name:'x-tool',platforms:['linux','macos'],bins:['x-one','x-two'],libs:[]});
  assert.deepEqual(cargoProject('[package]\nname = "plain"\n','f'),{name:'plain',platforms:null,bins:['plain'],libs:[]});
  // A library Python loads is staged; one only other Rust uses is not.
  assert.deepEqual(cargoProject('[package]\nname = "a-b"\n[lib]\ncrate-type = ["cdylib", "rlib"]\n','f'),{name:'a-b',platforms:null,bins:[],libs:['a_b']});
  assert.deepEqual(cargoProject('[package]\nname = "h"\n[lib]\nname = "h_lib"\n[[bin]]\nname = "h"\n','f'),{name:'h',platforms:null,bins:['h'],libs:[]});
});

test('the exec check supervisor is built on Linux only',()=>{
  const native=path.resolve(__dirname,'..','..','..','harness','platform');
  const on=platform=>nativeProjects(native,platform).map(p=>p.folder);
  assert(on('linux').includes('linux/command-check'));
  assert(!on('darwin').includes('linux/command-check')&&!on('win32').includes('linux/command-check'));
  assert.deepEqual(nativeProjects(native,'linux').find(p=>p.folder==='linux/command-check').bins,['haskap-exec-guard']);
  assert(on('linux').includes('shared/sandbox-helpers'));
  assert.deepEqual(nativeProjects(native,'linux').find(p=>p.folder==='shared/sandbox-helpers').bins,['haskap-helper']);
  for(const system of ['linux','darwin','win32'])assert.deepEqual(nativeProjects(native,system).find(p=>p.folder==='shared/native').libs,['haskap_native']);
});

test('the library Haskap loads is staged under the name its system gives it',()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-library-'));
  try{
    const project=path.join(root,'harness','platform','shared','native'),made=path.join(project,'target','release');
    fs.mkdirSync(made,{recursive:true});
    fs.writeFileSync(path.join(project,'Cargo.toml'),'[package]\nname = "n"\n[lib]\nname = "n_lib"\ncrate-type = ["cdylib"]\n');
    for(const [system,file] of [['linux','libn_lib.so'],['darwin','libn_lib.dylib'],['win32','n_lib.dll']]){
      fs.writeFileSync(path.join(made,file),system);
      const staged=path.join(root,'staged-'+system);
      assert.deepEqual(buildNative(staged,root,system,()=>({status:0})),[path.join(staged,'harness','platform','bin',file)]);
    }
  }finally{fs.rmSync(root,{recursive:true,force:true});}
});

test('the Windows package carries the library built for Linux on both architectures, or none',()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-linux-libraries-'));
  try{
    const from=path.join(root,'from'),staged=path.join(root,'staged'),file='libhaskap_native.so';
    fs.mkdirSync(path.join(from,'linux-x64'),{recursive:true});fs.writeFileSync(path.join(from,'linux-x64',file),'x64');
    assert.deepEqual(stageLinuxLibraries(staged,''),[]);
    assert.throws(()=>stageLinuxLibraries(staged,from),/no linux-arm64\/libhaskap_native\.so/);
    fs.mkdirSync(path.join(from,'linux-arm64'));fs.writeFileSync(path.join(from,'linux-arm64',file),'arm64');
    const bin=path.join(staged,'harness','platform','bin');
    assert.deepEqual(stageLinuxLibraries(staged,from),[path.join(bin,'linux-x64',file),path.join(bin,'linux-arm64',file)]);
    assert.equal(fs.readFileSync(path.join(bin,'linux-arm64',file),'utf8'),'arm64');
  }finally{fs.rmSync(root,{recursive:true,force:true});}
});

test('every project is built in release mode and its binaries staged',()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-native-'));
  try{
    const platformDir=path.join(root,'harness','platform');
    for(const [folder,toml] of [['linux/one','[package]\nname = "one"\n'],['windows/two','[package]\nname = "two"\n[package.metadata.haskap]\nplatforms = ["windows"]\n'],['shared/notes',null]]){
      const name=folder.split('/')[1];
      fs.mkdirSync(path.join(platformDir,folder,'target','release'),{recursive:true});
      if(toml)fs.writeFileSync(path.join(platformDir,folder,'Cargo.toml'),toml);
      fs.writeFileSync(path.join(platformDir,folder,'target','release',name),'binary of '+name);
    }
    fs.writeFileSync(path.join(platformDir,'README'),'(a file beside the system folders)');
    const calls=[];
    const staged=path.join(root,'staged','Haskap');
    const done=buildNative(staged,root,'linux',(cmd,args,opts)=>{calls.push([cmd,...args,opts.cwd]);assert.equal(opts.env.CARGO_PROFILE_RELEASE_LTO,'true');return{status:0};});
    // (In the project's own folder, so its .cargo/config.toml applies: the helpers' static build.)
    assert.deepEqual(calls,[['cargo','build','--release','--locked','--manifest-path',path.join(platformDir,'linux','one','Cargo.toml'),path.join(platformDir,'linux','one')]]);
    assert.deepEqual(done,[path.join(staged,'harness','platform','bin','one')]);
    assert.equal(fs.readFileSync(done[0],'utf8'),'binary of one');
    if(process.platform!=='win32')assert.equal(fs.statSync(done[0]).mode&0o777,0o755);   // (Windows has no mode bits)
    assert.throws(()=>buildNative(staged,root,'linux',()=>({status:101})),/cargo build failed for harness\/platform\/linux\/one/);
    assert.throws(()=>buildNative(staged,root,'linux',()=>({error:new Error('spawn cargo ENOENT')})),/Install Rust/);
  }finally{fs.rmSync(root,{recursive:true,force:true});}
});
