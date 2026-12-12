'use strict';
// Linux native backend adapter: Haskap's existing installer and CLI (setup.sh)
// with POSIX paths, and the installed venv's preflight. The shared host delegates
// here; nothing about the installer, sandbox or its checks changes.
// 'check' runs only setup.sh's checks of this computer (JSON, nothing installed, no sudo);
// 'run' with an install size (light, medium or full: the first start's choice) installs exactly
// that size; without one it runs as before.
const path=require('node:path');
const SIZES=['light','medium','full'];
function nativeCommand(root,action,{size=null,experiments=false}={}){
  if(action==='build')throw Error('Native Linux uses its existing installer, not a container build.');
  if(action==='doctor')return{command:path.posix.join(root,'.venv','bin','harness'),args:['preflight']};
  if(action==='check')return{command:'/bin/bash',args:[path.posix.join(root,'setup.sh'),'check','--json']};
  if(size!==null&&(action!=='run'||!SIZES.includes(size)))throw Error('Unknown install size.');
  return{command:'/bin/bash',args:[path.posix.join(root,'setup.sh'),action,...(action==='run'?['--no-browser']:[]),...(size?['--size',size]:[]),...(size&&experiments===true?['--experiments']:[])]};
}
module.exports={nativeCommand,SIZES};
