'use strict';
// Windows/Linux packages ship for x64 and arm64 with the same targets; macOS is unchanged.
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {options,builderFlags,windowsBuildConfig,releaseFlags}=require('../build.cjs');const pkg=require('../package.json');
test('notarization is requested only for a macOS release build with the flag set',()=>{
  assert.deepEqual(releaseFlags('macos',{}),[]);
  assert.deepEqual(releaseFlags('macos',{HASKAP_NOTARIZE:'0'}),[]);
  assert.deepEqual(releaseFlags('linux',{HASKAP_NOTARIZE:'1'}),[]);
  assert.deepEqual(releaseFlags('windows',{HASKAP_NOTARIZE:'1'}),[]);
  assert.deepEqual(releaseFlags('macos',{HASKAP_NOTARIZE:'1'}),['--config.mac.notarize=true']);
});
test('Windows/Linux targets leave the architecture to the per-runner flag; macOS keeps its targets',()=>{
  // A config arch list would make every runner build every architecture (cross-built).
  // Windows packaging lives in desktop/windows/installer.json; the merged config carries it.
  assert.deepEqual(windowsBuildConfig().win.target,['nsis']);
  assert.equal(windowsBuildConfig().nsis.perMachine,false);
  assert.equal(windowsBuildConfig().nsis.packElevateHelper,false,'per-user app does not ship an untracked elevation helper');
  assert.deepEqual(pkg.build.linux.target,['AppImage','deb']);
  assert.equal(pkg.desktopName,'Haskap.desktop');
  assert.equal(pkg.build.linux.syncDesktopName,true);
  assert.equal(pkg.build.linux.desktop.entry.StartupWMClass,'Haskap');
  assert.deepEqual(pkg.build.mac.target,['dmg','zip']);
  assert(pkg.build.artifactName.includes('${arch}'),'artifact names must differ per architecture');
});
test('packaging flags follow the requested architecture and default to the host',()=>{
  assert.deepEqual(builderFlags('linux','linux','arm64'),['--linux','--arm64']);
  assert.deepEqual(builderFlags('windows','win32','arm64'),['--win','--arm64']);
  assert.deepEqual(builderFlags('windows','win32','x64'),['--win','--x64']);
  assert.deepEqual(builderFlags('linux','linux','x64'),['--linux','--x64']);
  assert.deepEqual(options(['linux'],'linux','arm64'),{target:'linux',arch:'arm64'});
  assert.deepEqual(options(['windows'],'win32','x64'),{target:'windows',arch:'x64'});
  assert.deepEqual(options(['linux','x64'],'linux','arm64'),{target:'linux',arch:'x64'});
  assert.equal(options(['linux'],'linux','ia32').arch,'x64');
  assert.throws(()=>options(['linux','ia32'],'linux','x64'),/x64 or arm64/);
  assert.throws(()=>options(['macos','arm64'],'darwin','arm64'),/macOS/);
  assert.throws(()=>options(['windows','arm64'],'linux','arm64'),/target OS/);
});
test('CI builds Windows and Linux on native x64 and arm64 runners; macOS job unchanged',()=>{
  const yaml=require('js-yaml');const workflow=yaml.load(fs.readFileSync(path.join(__dirname,'../../../.github/workflows/desktop-build.yml'),'utf8'));
  const include=workflow.jobs.desktop.strategy.matrix.include;
  const key=e=>e.target+'/'+(e.arch||'');
  assert.deepEqual(include.map(key).sort(),['linux/arm64','linux/x64','macos/','windows/arm64','windows/x64']);
  const runner=Object.fromEntries(include.map(e=>[key(e),e.runner]));
  assert.equal(runner['macos/'],'macos-latest');
  assert.match(runner['linux/arm64'],/arm/);assert.match(runner['windows/arm64'],/arm/);
  assert.doesNotMatch(runner['linux/x64'],/arm/);assert.doesNotMatch(runner['windows/x64'],/arm/);
  const dist=workflow.jobs.desktop.steps.find(s=>String(s.run||'').startsWith('npm run dist:'));
  assert.equal(dist.run,'npm run dist:${{ matrix.target }} -- ${{ matrix.arch }}');
});
