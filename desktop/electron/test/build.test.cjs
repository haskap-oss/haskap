'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');const {windowsBuildConfig}=require('../build.cjs');
test('package configuration validates against pinned electron-builder schema',async()=>{const {validateConfiguration}=require('app-builder-lib/out/util/config/config.js');await validateConfiguration(require('../package.json').build,{isEnabled:false});});
test('the Windows installer configuration is owned by desktop/windows and validates complete',async()=>{const {validateConfiguration}=require('app-builder-lib/out/util/config/config.js');
  const base=require('../package.json').build;
  // The shared package.json no longer carries Windows packaging; desktop/windows/installer.json owns it.
  assert(!Object.hasOwn(base,'win')&&!Object.hasOwn(base,'nsis'));
  const config=windowsBuildConfig();
  assert.deepEqual(config.win.target,['nsis']);
  assert.equal(config.win.icon,path.resolve(__dirname,'..','..','windows','icon.ico'));
  assert.equal(config.nsis.oneClick,false);assert.equal(config.nsis.deleteAppDataOnUninstall,false);
  assert.equal(config.nsis.shortcutName,'Haskap');
  assert(fs.existsSync(config.win.icon),'the Windows icon exists where the installer config points');
  await validateConfiguration(config,{isEnabled:false});
});
test('committed icon formats are usable Windows/macOS/PNG resources',()=>{const folder=path.join(__dirname,'../build'),ico=fs.readFileSync(path.join(__dirname,'..','..','windows','icon.ico')),icns=fs.readFileSync(path.join(folder,'icon.icns')),png=fs.readFileSync(path.join(folder,'icon.png'));assert.equal(ico.readUInt16LE(2),1);assert.equal(ico.readUInt16LE(4),1);assert.equal(ico.readUInt32LE(18),22);assert.equal(ico.subarray(22,30).toString('hex'),'89504e470d0a1a0a');assert.equal(ico.readUInt32BE(22+16),256);assert.equal(ico.readUInt32BE(22+20),256);assert.equal(icns.subarray(0,4).toString(),'icns');assert.equal(icns.readUInt32BE(4),icns.length);assert.equal(png.readUInt32BE(16),512);assert.equal(png.readUInt32BE(20),512);});
