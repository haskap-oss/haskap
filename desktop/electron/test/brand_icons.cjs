'use strict';
// desktop/electron/test/brand_icons.cjs
// Purpose: The desktop tests' shared helper that makes the desktop icons from the logo SVG.
// Used by: test/startup.ui.test.cjs, test/build.test.cjs.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
// Runs Haskap's own icon step (python -m harness.desktop_icons desktop, as build.cjs does) into a
// fresh folder. Returns: {electron, windows}, the folders it wrote.
function madeIcons(){
  const os=require('node:os'),{spawnSync}=require('node:child_process'),{brandPython}=require('../build.cjs');
  const root=path.resolve(__dirname,'../../..'),out=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-brand-'));
  const electron=path.join(out,'electron'),windows=path.join(out,'windows');
  const done=spawnSync(brandPython(root),['-m','harness.desktop_icons','desktop','--electron',electron,'--windows',windows],{cwd:root,encoding:'utf8',shell:false});
  assert.equal(done.status,0,done.stderr);
  return{electron,windows};
}
module.exports={madeIcons};
