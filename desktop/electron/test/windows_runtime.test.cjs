'use strict';
// The Windows installer carries its own Python: the launcher and the removal helper use it
// first, so a person never has to install Python before using Haskap.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const windows=require('../backends/windows.cjs'),removal=require('../removal.cjs'),build=require('../build.cjs');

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

test('Windows builds stage the pinned runtime for their architecture',()=>{
  assert.deepEqual(build.windowsRuntimeFlags('windows','x64','x64'),['--windows-runtime','win32-x64']);
  assert.deepEqual(build.windowsRuntimeFlags('windows','arm64','x64'),['--windows-runtime','win32-arm64','--no-run-check']);
  assert.deepEqual(build.windowsRuntimeFlags('linux','x64','x64'),[]);
  const config=build.windowsBuildConfig();
  assert(config.win.extraResources.some(entry=>entry.from==='staged/runtime'&&entry.to==='runtime'));
});
