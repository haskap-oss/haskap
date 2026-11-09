'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const removal=require('../removal.cjs');

test('the app root is derived from the running binary: .app bundle, AppImage file, or none for .deb',()=>{
  assert.equal(removal.appRoot('/Applications/Haskap.app/Contents/MacOS/Haskap','darwin'),'/Applications/Haskap.app');
  assert.equal(removal.appRoot('/opt/homebrew/bin/node','darwin'),null);
  assert.equal(removal.appRoot('/home/me/Applications/Haskap-0.2.0.AppImage','linux'),'/home/me/Applications/Haskap-0.2.0.AppImage');
  assert.equal(removal.appRoot('/opt/Haskap/haskap-desktop','linux'),null,'a .deb install is the package manager\'s to remove');
});

test('only the app\'s own staged source copies inside user data are named, on Linux',()=>{
  const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-removal-test-'));
  try{
    fs.mkdirSync(path.join(home,'native-abc'));fs.mkdirSync(path.join(home,'native-def'));
    fs.mkdirSync(path.join(home,'other'));fs.writeFileSync(path.join(home,'native-file'),'x');
    assert.deepEqual(removal.stagedCopies(home).sort(),[path.join(home,'native-abc'),path.join(home,'native-def')].sort());
    assert.deepEqual(removal.stagedCopies(path.join(home,'missing')),[],'a missing folder names nothing');
  }finally{fs.rmSync(home,{recursive:true,force:true});}
});

test('the helper runs on the bundled verified interpreter on macOS, else the system python',()=>{
  const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-removal-test-'));
  try{
    const bundled=path.join(home,'runtime','python','bin');fs.mkdirSync(bundled,{recursive:true});
    const python=path.join(bundled,'python3.12');fs.writeFileSync(python,'x',{mode:0o755});
    assert.equal(removal.pythonCommand(home,'darwin').command,python);
    assert.deepEqual(removal.pythonCommand(path.join(home,'none'),'darwin'),{command:'python3',prefix:[]});
    assert.deepEqual(removal.pythonCommand(null,'win32'),{command:'py.exe',prefix:['-3']});
  }finally{fs.rmSync(home,{recursive:true,force:true});}
});

test('the request carries the mode, the derived app, the wait pid and a home receipt - nothing else',()=>{
  const home=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-removal-test-'));
  try{
    const mac=removal.request({mode:'app',platform:'darwin',execPath:'/Applications/Haskap.app/Contents/MacOS/Haskap',userData:home,home,pid:4711});
    assert.deepEqual([mac.mode,mac.app,mac.home,mac.include_vm,mac.wait_pid],['app','/Applications/Haskap.app',home,false,4711]);
    assert.deepEqual(mac.extra_paths_app,[]);assert(mac.receipt.endsWith('haskap-removal-receipt.txt'));
    fs.mkdirSync(path.join(home,'native-abc'));
    const linux=removal.request({mode:'all',platform:'linux',execPath:'/opt/Haskap/haskap',userData:home,home,pid:4711});
    assert.equal(linux.app,null);assert.deepEqual(linux.extra_paths_app,[path.join(home,'native-abc')]);
    assert.throws(()=>removal.request({mode:'everything',userData:home,home}));
  }finally{fs.rmSync(home,{recursive:true,force:true});}
});

test('prepare copies the bundled helper and writes the 0600 request beside it; launch is detached and quiet',()=>{
  const source=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-removal-src-'));
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-removal-out-'));
  try{
    fs.mkdirSync(path.join(source,'desktop'),{recursive:true});
    fs.writeFileSync(path.join(source,'desktop','uninstall.py'),'#!/usr/bin/env python3\n');
    const spec=removal.request({mode:'app',platform:'linux',execPath:'/x/Haskap.AppImage',userData:tmp,home:tmp,pid:4711});
    const prepared=removal.prepare(spec,source,{tmpdir:tmp,platform:'linux',resources:null});
    assert.equal(fs.readFileSync(path.join(prepared.directory,'uninstall.py'),'utf8'),'#!/usr/bin/env python3\n');
    const written=JSON.parse(fs.readFileSync(prepared.specPath,'utf8'));
    assert.equal(written.mode,'app');
    // POSIX systems get a private 0600 request file; Windows has no POSIX mode bits
    // (Node reports 0666 whatever was asked), so privacy there is the per-user temp
    // folder's own ACLs, which os.tmpdir() already guarantees.
    if(process.platform!=='win32')assert.equal(fs.statSync(prepared.specPath).mode&0o777,0o600);
    assert.deepEqual(prepared.argv.slice(-2),['--from-app',prepared.specPath]);
    assert.equal(prepared.argv[0],'python3');assert(prepared.argv.includes('-I'));
    const spawned=[];let unrefed=0;
    removal.launch(prepared,{spawnFn:(command,args,options)=>{spawned.push({command,args,options});return{unref(){unrefed++;}};},env:{PATH:'/usr/bin'}});
    assert.equal(spawned.length,1);assert.equal(spawned[0].command,'python3');
    assert.equal(spawned[0].options.detached,true);assert.equal(spawned[0].options.stdio,'ignore');assert.equal(spawned[0].options.shell,false);
    assert.equal(unrefed,1);
  }finally{fs.rmSync(source,{recursive:true,force:true});fs.rmSync(tmp,{recursive:true,force:true});}
});
