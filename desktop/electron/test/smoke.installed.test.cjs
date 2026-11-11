'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const {EventEmitter}=require('node:events');
const {waitExit,smoke}=require('../smoke_installed.cjs');
test('installed smoke records a normal exit and does not lose an already exited child',async()=>{
  const child=new EventEmitter();child.exitCode=null;child.signalCode=null;
  const waiting=waitExit(child,1000);child.emit('exit',0,null);
  assert.deepEqual(await waiting,{code:0,signal:null});
  child.exitCode=7;assert.deepEqual(await waitExit(child),{code:7,signal:null});
  child.exitCode=null;child.signalCode='SIGABRT';assert.deepEqual(await waitExit(child),{code:null,signal:'SIGABRT'});
});
test('installed smoke timeout fails without terminating the process',async()=>{
  const child=new EventEmitter();child.exitCode=null;child.signalCode=null;
  child.kill=()=>assert.fail('smoke must not terminate the process');
  await assert.rejects(waitExit(child,10),/no forced termination/);
  assert.equal(child.listenerCount('exit'),0);
});
test('installed smoke refuses occupied debugger ports and malformed ports before launch',async()=>{
  const net=require('node:net');const server=net.createServer();
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try{await assert.rejects(smoke('/must-not-launch','/must-not-write',server.address().port),{code:'EADDRINUSE'});}
  finally{await new Promise(resolve=>server.close(resolve));}
  await assert.rejects(smoke('/must-not-launch','/must-not-write',NaN),/debugger port/);
});