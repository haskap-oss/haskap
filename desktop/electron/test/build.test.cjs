'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');const {windowsBuildConfig}=require('../build.cjs');
test('package configuration validates against pinned electron-builder schema',async()=>{const {validateConfiguration}=require('app-builder-lib/out/util/config/config.js');await validateConfiguration(require('../package.json').build,{isEnabled:false});});
test('all OS display names use OSS while release and persistent identities remain Haskap',()=>{
  const pkg=require('../package.json');
  assert.equal(pkg.version,'0.6.0-alpha.1');
  assert.equal(pkg.productName,'Haskap OSS');
  assert.equal(pkg.build.productName,'Haskap OSS');
  assert.equal(pkg.build.linux.desktop.entry.Name,'Haskap OSS');
  assert.equal(pkg.build.linux.executableName,'haskap-desktop');
  assert.equal(pkg.build.mac.executableName,undefined,'Mac bundle inherits Haskap OSS');
  assert.equal(pkg.build.appId,'org.haskap.desktop');
  assert.equal(pkg.build.artifactName,'Haskap-${version}-${os}-${arch}.${ext}');
  assert.equal(require('../package-lock.json').version,pkg.version);
});
test('the Windows installer configuration is owned by desktop/windows and validates complete',async()=>{const {validateConfiguration}=require('app-builder-lib/out/util/config/config.js');
  const base=require('../package.json').build;
  // The shared package.json no longer carries Windows packaging; desktop/windows/installer.json owns it.
  assert(!Object.hasOwn(base,'win')&&!Object.hasOwn(base,'nsis'));
  const config=windowsBuildConfig();
  assert.deepEqual(config.win.target,['nsis']);
  assert.equal(config.win.icon,path.resolve(__dirname,'..','..','windows','icon.ico'));
  assert.equal(config.nsis.oneClick,false);assert.equal(config.nsis.deleteAppDataOnUninstall,false);
  assert.equal(config.nsis.shortcutName,'Haskap OSS');
  assert.equal(config.nsis.uninstallDisplayName,'Haskap ${version}');
  assert.equal(config.win.executableName,'Haskap');
  // The Windows icon is made there at build time from the logo's SVG (build.cjs, brandIcons).
  await validateConfiguration(config,{isEnabled:false});
});
// The icons build.cjs makes from harness/ui/assets/haskap-oss.svg (none is kept in the
// repository): a 512 px PNG, an ICNS and a Windows ICO whose largest image is a 256 px PNG.
test('icons made from the logo SVG are usable Windows/macOS/PNG resources',()=>{const {madeIcons}=require('./brand_icons.cjs');const {electron,windows}=madeIcons();const ico=fs.readFileSync(path.join(windows,'icon.ico')),icns=fs.readFileSync(path.join(electron,'build/icon.icns')),png=fs.readFileSync(path.join(electron,'build/icon.png'));
  assert.equal(ico.readUInt16LE(2),1);const count=ico.readUInt16LE(4);assert(count>=4,'several sizes');
  const entries=Array.from({length:count},(_,k)=>({w:ico[6+16*k]||256,offset:ico.readUInt32LE(6+16*k+12)}));const big=entries.find(e=>e.w===256);assert(big,'a 256 px image');assert.equal(ico.subarray(big.offset,big.offset+8).toString('hex'),'89504e470d0a1a0a');assert.equal(ico.readUInt32BE(big.offset+16),256);
  assert.equal(icns.subarray(0,4).toString(),'icns');assert.equal(icns.readUInt32BE(4),icns.length);
  assert.equal(png.subarray(0,8).toString('hex'),'89504e470d0a1a0a');assert.equal(png.readUInt32BE(16),512);assert.equal(png.readUInt32BE(20),512);
  for(const kept of ['../build/icon.png','../build/icon.icns','../../windows/icon.ico'])assert(require('node:child_process').spawnSync('git',['ls-files','--error-unmatch',path.join(__dirname,kept)],{cwd:__dirname}).status!==0,'not kept in the repository: '+kept);});
