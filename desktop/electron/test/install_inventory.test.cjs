'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),path=require('node:path');
const hook=require('../after_sign.cjs');
test('Windows inventory runs after signing with a fixed script and argument array',()=>{
  const calls=[];
  hook({electronPlatformName:'win32',appOutDir:'C:\\disposable Haskap'},{python:()=>({command:'py.exe',prefix:['-3']}),run:(...args)=>{calls.push(args);return{status:0};}});
  assert.equal(calls.length,1);const[command,args,options]=calls[0];
  assert.equal(command,'py.exe');assert.deepEqual(args.slice(0,2),['-3','-I']);
  assert.equal(args[2],path.resolve(__dirname,'../../windows/install_inventory.py'));
  assert.deepEqual(args.slice(3),['refresh','C:\\disposable Haskap']);assert.equal(options.shell,false);
  assert.equal(require('../package.json').build.afterSign,'./after_sign.cjs');
});
test('inventory failure fails the Windows build and other platforms do not invoke it',()=>{
  const python=()=>({command:'python',prefix:[]});
  assert.throws(()=>hook({electronPlatformName:'win32',appOutDir:'fixture'},{python,run:()=>({status:1,stderr:'bad payload'})}),/bad payload/);
  assert.throws(()=>hook({electronPlatformName:'win32',appOutDir:'fixture'},{python,run:()=>({error:Error('spawn failed')})}),/spawn failed/);
  for(const platform of ['linux','darwin'])hook({electronPlatformName:platform},{python:()=>{throw Error('must not run');}});
});