'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
test('desktop actions use a native target-blank anchor, never the workspace global open router',()=>{
  const calls=[];let link;
  const context={window:{open(){throw Error('The workspace router must not be called');}},document:{createElement:tag=>{assert.equal(tag,'a');link={click(){calls.push(this.href);},remove(){calls.push('removed');}};return link;},body:{append:entry=>assert.equal(entry,link)}}};
  vm.createContext(context);vm.runInContext(fs.readFileSync(path.join(__dirname,'../../../harness/ui/page/system_settings.js'),'utf8'),context);
  vm.runInContext("requestDesktopAction('haskap://app/open-browser')",context);
  assert.deepEqual(calls,['haskap://app/open-browser','removed']);assert.equal(link.target,'_blank');assert.equal(link.rel,'noopener');
});