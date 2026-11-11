'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const legacy=require('../legacy.cjs');
const plist=(id,version)=>`<?xml version="1.0"?><plist><dict><key>CFBundleIdentifier</key>\n\t<string>${id}</string><key>CFBundleShortVersionString</key><string>${version}</string></dict></plist>`;
test('finds an older Haskap bundle with the same ID, never this app or another app',()=>{
 const files={'/Applications/Haskap.app/Contents/Info.plist':plist('org.haskap.desktop','0.2.0-alpha.1'),'/Users/me/Applications/Haskap.app/Contents/Info.plist':plist('com.other.app','1.0')};
 const read=file=>{if(!(file in files))throw Error('missing');return files[file];};
 const paths=['/Applications/Haskap.app','/Users/me/Applications/Haskap.app','/Applications/Missing.app'];
 assert.deepEqual(legacy.findLegacy({paths,own:'/Applications/Haskap OSS.app',read}),[{path:'/Applications/Haskap.app',version:'0.2.0-alpha.1'}]);
 assert.deepEqual(legacy.findLegacy({paths,own:'/Applications/Haskap.app',read}),[]);
 assert.equal(legacy.ownBundle('/Applications/Haskap OSS.app/Contents/MacOS/Haskap OSS'),'/Applications/Haskap OSS.app');
 assert.equal(legacy.ownBundle('/usr/bin/node'),null);
});
test('offers once: Move to Trash trashes it, Keep Both is remembered, other platforms skip',async()=>{
 const profile=fs.mkdtempSync(path.join(os.tmpdir(),'haskap-legacy-'));const trashed=[];
 const find=()=>[{path:'/Applications/Haskap.app',version:'0.2.0'}];
 const dialog=answer=>({showMessageBox:async(owner,options)=>{assert.match(options.detail,/keeps your workspace|Trash yourself/);return{response:answer};}});
 const shell={trashItem:async item=>{trashed.push(item);}};
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell,owner:null,profile,platform:'linux',find}),'skipped');
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell,owner:null,profile,packaged:false,platform:'darwin',find}),'skipped');
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell,owner:null,profile,platform:'darwin',find}),'trashed');
 assert.deepEqual(trashed,['/Applications/Haskap.app']);
 assert.equal(await legacy.offerRemoval({dialog:dialog(1),shell,owner:null,profile,platform:'darwin',find}),'kept');
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell,owner:null,profile,platform:'darwin',find}),'skipped');
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell,owner:null,profile:fs.mkdtempSync(path.join(os.tmpdir(),'haskap-legacy-')),platform:'darwin',find:()=>[]}),'none');
 const failing={trashItem:async()=>{throw Error('denied');}};
 assert.equal(await legacy.offerRemoval({dialog:dialog(0),shell:failing,owner:null,profile:fs.mkdtempSync(path.join(os.tmpdir(),'haskap-legacy-')),platform:'darwin',find}),'failed');
});
