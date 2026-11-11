'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {nativeCommand}=require('../backends/linux.cjs');
test('only native run receives the browser-suppression flag',()=>{
  assert.deepEqual(nativeCommand('/source with spaces','run'),{command:'/bin/bash',args:['/source with spaces/setup.sh','run','--no-browser']});
  for(const action of ['stop','status','link','recover-owner']){
    assert.deepEqual(nativeCommand('/source with spaces',action),{command:'/bin/bash',args:['/source with spaces/setup.sh',action]});
  }
});