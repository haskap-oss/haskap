'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {verify,inspect}=require('../verify_startup.cjs');
const ready=()=>({origin:'haskap://startup',title:'Haskap OSS',start:'Start Haskap OSS',disabled:false,
  buttonFill:'linear-gradient(rgb(94, 99, 174), color(srgb 0.327216 0.33302 0.601255))',brand:'Haskap',subtitleAbsent:true,
  logo:true,fonts:true,requirementsCollapsed:true,emptyLogs:true,nodeExposed:false,overflow:false});
test('installed startup evidence requires decoded assets, controls and isolated renderer',()=>{
  assert.deepEqual(verify(ready()),ready());
  for(const [key,value] of Object.entries(ready())){
    const broken={...ready(),[key]:typeof value==='boolean'?!value:'wrong'};
    assert.throws(()=>verify(broken),undefined,key);
  }
});
test('the Start button under the pointer is its hover gradient; a flat or other fill is refused',()=>{
  const shade='color(srgb 0.327216 0.33302 0.601255)';
  assert.doesNotThrow(()=>verify({...ready(),buttonFill:`linear-gradient(${shade}, ${shade})`}));
  for(const buttonFill of ['rgb(94, 99, 174)',`linear-gradient(${shade}, rgb(0, 0, 0))`,'linear-gradient(rgb(1, 2, 3), rgb(1, 2, 3))'])
    assert.throws(()=>verify({...ready(),buttonFill}),undefined,buttonFill);
});
test('installed startup inspection refuses non-loopback debugger endpoints',async()=>{
  await assert.rejects(inspect('http://example.com:9222'),/127\.0\.0\.1/);
  await assert.rejects(inspect('https://127.0.0.1:9222'),/http:/);
});
test('macOS install smoke quits and waits for the whole app before removal',()=>{
  const fs=require('node:fs'),path=require('node:path');
  const workflow=fs.readFileSync(path.resolve(__dirname,'../../../.github/workflows/desktop-build.yml'),'utf8');
  assert.match(workflow,/osascript -e 'tell application "Haskap OSS" to quit'/);
  assert.match(workflow,/pgrep -f '\^\/Applications\/Haskap OSS\[\.\]app\/Contents\/'/);
  assert.doesNotMatch(workflow,/pkill -f 'Haskap\.app\/Contents\/MacOS'/);
});
test('Windows and Linux native jobs inspect real packages and require clean shutdown',()=>{
  const fs=require('node:fs'),path=require('node:path');
  const workflow=fs.readFileSync(path.resolve(__dirname,'../../../.github/workflows/desktop-build.yml'),'utf8');
  assert.match(workflow,/Start-Process \$installer\[0\]\.FullName/);
  assert.match(workflow,/windows-installed-startup\.json/);
  assert.match(workflow,/xvfb-run -a node desktop\/electron\/smoke_installed\.cjs/);
  assert.match(workflow,/linux-packaged-startup\.json/);
  assert.doesNotMatch(workflow,/--no-sandbox/);
});