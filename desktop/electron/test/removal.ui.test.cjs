'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function fixture(remove){
  const elements=Object.fromEntries(['status','remove-app','remove-all','phrase','cancel'].map(id=>[id,{disabled:false,value:'',textContent:'',focus(){}}]));
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../startup/remove.js'),'utf8'),{document:{getElementById:id=>elements[id]},window:{haskapDesktop:{remove,onRemoveRequest(){},cancelRemove(){}}}});
  return elements;
}
test('removal view prevents duplicate submissions and restores controls on refusal',async()=>{
  let reject,calls=0;const pending=new Promise((_resolve,fail)=>{reject=fail;});
  const elements=fixture(()=>{calls++;return pending;});
  const first=elements['remove-app'].onclick();
  assert(elements.cancel.disabled);assert(elements['remove-app'].disabled);assert(elements['remove-all'].disabled);
  await elements['remove-app'].onclick();assert.equal(calls,1);
  reject(Error('Installation check failed; nothing was removed.'));await first;
  assert.equal(elements.cancel.disabled,false);assert.equal(elements['remove-app'].disabled,false);
  assert.match(elements.status.textContent,/nothing was removed/);
});
test('data removal requires the exact phrase before making any privileged request',async()=>{
  let calls=0;const elements=fixture(async()=>{calls++;});elements.phrase.value='remove haskap data';
  await elements['remove-all'].onclick();assert.equal(calls,0);assert.equal(elements.cancel.disabled,false);
  elements.phrase.value='REMOVE HASKAP DATA';await elements['remove-all'].onclick();assert.equal(calls,1);
});