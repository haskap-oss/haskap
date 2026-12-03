'use strict';
// Purpose: Verify the installed startup renderer, not merely a surviving process.
// Used by: desktop-build CI after installing the macOS bundle; unit tests.
const assert=require('node:assert/strict'),fs=require('node:fs');
function verify(value){
  assert.equal(value.origin,'haskap://startup');
  assert.equal(value.title,'Haskap OSS');
  assert.equal(value.start,'Start Haskap OSS');
  assert.equal(value.disabled,false);
  // The Start button is filled with Haskap's berry gradient (startup.css .start-button), from
  // the berry of the light or the dark scheme toward its shade; no flat background colour.
  // Under the pointer (a runner's pointer can rest where the window opens) it is :hover's,
  // the shade to itself.
  assert.match(value.buttonFill,/^linear-gradient\((rgb\((94, 99, 174|140, 147, 224)\), |(color\(srgb [0-9. ]+\)), \3\)$)/);
  assert.equal(value.brand,'Haskap');
  assert.equal(value.subtitleAbsent,true);
  assert.equal(value.logo,true,'bundled logo must decode');
  assert.equal(value.fonts,true,'bundled fonts must load');
  assert.equal(value.requirementsCollapsed,true);
  assert.equal(value.emptyLogs,true);
  assert.equal(value.nodeExposed,false);
  assert.equal(value.overflow,false);
  return value;
}
async function inspect(endpoint){
  const address=new URL(endpoint);
  assert.equal(address.protocol,'http:');
  assert.equal(address.hostname,'127.0.0.1');
  const targets=await(await fetch(new URL('/json',address),{signal:AbortSignal.timeout(3000)})).json();
  const target=targets.find(x=>x.type==='page'&&x.url.startsWith('haskap://startup/'));
  assert.ok(target,'installed startup page must be available');
  const socket=new URL(target.webSocketDebuggerUrl);
  assert.equal(socket.hostname,'127.0.0.1');
  assert.equal(socket.port,address.port);
  const ws=new WebSocket(socket);
  try{
    return await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('startup renderer inspection timed out')),10000);
      const fail=error=>{clearTimeout(timer);reject(error);};
      ws.onerror=()=>fail(Error('startup debugger connection failed'));
      ws.onopen=()=>ws.send(JSON.stringify({id:1,method:'Runtime.evaluate',params:{awaitPromise:true,returnByValue:true,expression:`(async()=>{
        await document.fonts.ready;
        await Promise.all([document.fonts.load('14px Geist'),document.fonts.load('italic 20px "Instrument Serif"')]);
        const logo=document.querySelector('.brand-mark'),start=document.getElementById('start');
        return {origin:location.origin,title:document.title,start:start?.textContent,disabled:start?.disabled,
          buttonFill:start&&getComputedStyle(start).backgroundImage,
          brand:document.querySelector('.brand span')?.textContent,
          subtitleAbsent:!document.querySelector('.intro'),
          logo:!!logo&&logo.complete&&logo.naturalWidth>0,
          fonts:document.fonts.check('14px Geist')&&document.fonts.check('italic 20px "Instrument Serif"'),
          requirementsCollapsed:document.getElementById('requirements-panel')?.hidden===true,
          emptyLogs:document.getElementById('log')?.hidden===true&&document.getElementById('log-empty')?.hidden===false,
          nodeExposed:typeof require!=='undefined'||typeof process!=='undefined',
          overflow:document.documentElement.scrollWidth>innerWidth};
      })()`}}));
      ws.onmessage=event=>{
        try{const result=JSON.parse(event.data);if(result.id!==1)return;
          if(result.result?.exceptionDetails)throw Error('startup renderer evaluation failed');
          const value=verify(result.result?.result?.value);clearTimeout(timer);resolve(value);
        }catch(error){fail(error);}
      };
    });
  }finally{ws.close();}
}
async function main(){
  const endpoint=process.argv[2],output=process.argv[3];
  assert.ok(endpoint&&output,'usage: node verify_startup.cjs LOOPBACK_ENDPOINT OUTPUT_JSON');
  let last;
  for(let attempt=0;attempt<30;attempt++){
    try{const value=await inspect(endpoint);fs.writeFileSync(output,JSON.stringify({passed:true,...value},null,2)+'\n');return;}
    catch(error){last=error;await new Promise(resolve=>setTimeout(resolve,1000));}
  }
  throw last;
}
module.exports={verify,inspect};
if(require.main===module)main().catch(error=>{console.error(error.message);process.exitCode=1;});