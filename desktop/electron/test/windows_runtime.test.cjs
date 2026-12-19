'use strict';
// desktop/electron/test/windows_runtime.test.cjs
// Purpose: The Windows installer carries its own Python and Haskap's locked packages: the native
//   local API (Windows' default backend), the opt-in Docker launcher and the removal helper run
//   on it, so a person never installs Python, Docker, WSL or a VM before using Haskap. Its
//   interpreter must match the manifest stage_runtime.py wrote; the packing hook checks the whole
//   runtime and compiles Haskap's source before the removal inventory is written.
// Used by: npm test (node --test test/*.test.cjs).
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const windows=require('../backends/windows.cjs'),removal=require('../removal.cjs'),build=require('../build.cjs');
const manifest=require('../runtime_manifest.cjs'),afterPack=require('../after_pack.cjs'),{windowsPythonFor,refusalMessage}=require('../local_backend.cjs');

// Makes a small Windows runtime folder with a manifest as stage_windows_python writes it.
function fakeWindowsRuntime(root=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-winrt-'))){
  const put=(rel,data)=>{fs.mkdirSync(path.dirname(path.join(root,rel)),{recursive:true});fs.writeFileSync(path.join(root,rel),data);};
  put('python/python.exe','MZ interpreter');put('python/python312.dll','MZ library');put('python/Lib/site-packages/yaml/__init__.py','x=1\n');
  const {files,symlinks}=manifest.walk(root);
  fs.writeFileSync(path.join(root,manifest.MANIFEST),JSON.stringify({format:1,platform:'win32-arm64',python:{version:'3.12.16',binary:'python/python.exe'},files,symlinks,digest:manifest.treeDigest(files,symlinks)}));
  return root;
}

test('the bundled interpreter is preferred and always runs with -B',()=>{
  const resources='C:\\Program Files\\Haskap\\resources';
  const bundled=windows.bundledWindowsPython(resources,p=>p===path.win32.join(resources,'runtime','python','python.exe'));
  assert.deepEqual(bundled,{command:path.win32.join(resources,'runtime','python','python.exe'),prefix:['-B'],bundled:true});
  let probed=false;
  assert.equal(windows.findWindowsPython(()=>{probed=true;return{status:1,stdout:''};},bundled),bundled);
  assert.equal(probed,false,'no system Python lookup when the bundled one exists');
});

test('without a bundled interpreter (a source checkout) the system Python is still used',()=>{
  assert.equal(windows.bundledWindowsPython(undefined),null);
  assert.equal(windows.bundledWindowsPython('C:\\nowhere',()=>false),null);
  const run=(command,args)=>command==='where.exe'?{stdout:args[0]==='python3.exe'?'C:\\Python312\\python3.exe\r\n':''}:{status:0};
  assert.deepEqual(windows.findWindowsPython(run,null),{command:'C:\\Python312\\python3.exe',prefix:[]});
});

test('the launcher command keeps -B before -I for the bundled interpreter',()=>{
  const spec=windows.dockerCommand('C:\\pkg','run',{command:'C:\\pkg\\python.exe',prefix:['-B']});
  assert.deepEqual(spec.args.slice(0,2),['-B','-I']);
});

test('removal runs a private copy of the bundled interpreter, never one inside the installation',()=>{
  const resources=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-res-'));const helper=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-helper-'));
  try{
    fs.mkdirSync(path.join(resources,'runtime','python','Lib'),{recursive:true});
    fs.writeFileSync(path.join(resources,'runtime','python','python.exe'),'MZ');fs.writeFileSync(path.join(resources,'runtime','python','Lib','os.py'),'');
    // The code joins Windows paths (path.win32); on another system the test's folders are
    // POSIX ones, so its file calls see them with forward slashes again.
    const posix=p=>path.sep==='\\'?p:p.replace(/\\/g,'/');
    const winFs={...fs,existsSync:p=>fs.existsSync(posix(p)),cpSync:(a,b,o)=>fs.cpSync(posix(a),posix(b),o)};
    const python=removal.pythonCommand(resources,'win32',winFs,helper);
    assert.equal(python.command,path.win32.join(helper,'python','python.exe'));assert.deepEqual(python.prefix,['-B']);
    assert(fs.existsSync(path.join(helper,'python','Lib','os.py')));
    assert.deepEqual(removal.pythonCommand(null,'win32'),{command:'py.exe',prefix:['-3']});
  }finally{fs.rmSync(resources,{recursive:true,force:true});fs.rmSync(helper,{recursive:true,force:true});}
});

test('Windows builds, and stages or packs on Windows, stage the pinned runtime for their architecture',()=>{
  assert.deepEqual(build.windowsRuntimeFlags('windows','x64','win32'),['--windows-runtime','win32-x64']);
  assert.deepEqual(build.windowsRuntimeFlags('windows','arm64','win32'),['--windows-runtime','win32-arm64']);
  for(const target of ['stage','pack'])assert.deepEqual(build.windowsRuntimeFlags(target,'x64','win32'),['--windows-runtime','win32-x64']);
  for(const target of ['stage','pack','linux','macos'])assert.deepEqual(build.windowsRuntimeFlags(target,'x64','linux'),[]);
  const config=build.windowsBuildConfig();
  assert(config.win.extraResources.some(entry=>entry.from==='staged/runtime'&&entry.to==='runtime'));
});

test('the native backend starts only on the bundled interpreter its manifest describes',()=>{
  const runtime=fakeWindowsRuntime();
  try{
    assert.deepEqual(manifest.interpreterFiles(manifest.readManifest(runtime)),['python/python.exe','python/python312.dll']);
    assert.deepEqual(windowsPythonFor({},[path.join(runtime,'missing'),runtime]),{command:path.join(runtime,'python','python.exe'),prefix:['-B'],bundled:true});
    assert.equal(manifest.verifyRuntime(runtime).platform,'win32-arm64');
    fs.appendFileSync(path.join(runtime,'python','python312.dll'),'changed');
    assert.throws(()=>windowsPythonFor({},[runtime]),/differs from its manifest \(python\/python312\.dll\)/);
    assert.throws(()=>manifest.interpreterFiles({platform:'linux-x64'}),/another platform/);
  }finally{fs.rmSync(runtime,{recursive:true,force:true});}
});

test('the packing hook checks the Windows runtime and compiles Haskap\'s source before the inventory',async()=>{
  const out=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-winpack-'));const resources=path.join(out,'resources');fs.mkdirSync(resources,{recursive:true});
  const compile=afterPack.compileSource,inventory=afterPack.writeInventory,steps=[];
  afterPack.compileSource=(runtime,platform)=>steps.push(['compile',runtime,platform]);afterPack.writeInventory=(context,options)=>steps.push(['inventory',context.appOutDir,options.action]);
  try{
    await assert.rejects(afterPack({electronPlatformName:'win32',appOutDir:out}),/no bundled Python runtime/);
    assert.deepEqual(steps,[]);
    fakeWindowsRuntime(path.join(resources,'runtime'));
    await afterPack({electronPlatformName:'win32',appOutDir:out});
    assert.deepEqual(steps,[['compile',path.join(resources,'runtime'),'win32'],['inventory',out,'write']]);
    fs.writeFileSync(path.join(resources,'runtime','python','Lib','added.py'),'');steps.length=0;
    await assert.rejects(afterPack({electronPlatformName:'win32',appOutDir:out}),/differs/);
    assert.deepEqual(steps,[]);
  }finally{afterPack.compileSource=compile;afterPack.writeInventory=inventory;fs.rmSync(out,{recursive:true,force:true});}
});

test('a refusal names the data folder of the platform it happened on',()=>{
  assert.match(refusalMessage({ok:false,error_type:'PermissionError'},'win32'),/%APPDATA%\\Haskap/);
  assert.match(refusalMessage({ok:false,error_type:'PermissionError'},'darwin'),/Library\/Application Support/);
});
