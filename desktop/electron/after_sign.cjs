'use strict';
// Refresh the final signed Windows payload before NSIS creates its uninstaller.
// afterPack calls this with 'write' as well: afterSign is skipped on unsigned builds.
// This is not permission to uninstall: the host/helper must still validate the
// running installation, the fixed uninstaller and registry identity separately.
const path=require('node:path');const {spawnSync}=require('node:child_process');
const {findPython}=require('./runtime.cjs');
function writeWindowsInventory(context,{python=findPython,run=spawnSync,action='refresh'}={}){
  if(context.electronPlatformName!=='win32')return;
  const interpreter=python();
  const result=run(interpreter.command,[...interpreter.prefix,'-I',path.join(__dirname,'..','windows','install_inventory.py'),action,context.appOutDir],{shell:false,windowsHide:true,encoding:'utf8'});
  if(result.error)throw result.error;
  if(result.status!==0)throw Error('Windows installation inventory failed: '+String(result.stderr||result.stdout||result.status));
}
module.exports=writeWindowsInventory;