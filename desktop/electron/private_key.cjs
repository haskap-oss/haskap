'use strict';
// desktop/electron/private_key.cjs
// Purpose: Takes private keys out of what the startup window shows: whole ones, parts of one, and one that comes in pieces
//   cut anywhere. Where a key begins or ends, its armour says; what is its own between, what a key's lines look like. The
//   same words and rules as harness/platform/shared/native/src/record/private_key.rs, which cleans everything else.
// Used by: policy.cjs (redact, redactor), test/policy.test.cjs.

const MARK='[private]';
const BEGINS=/-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-{4,5}|Private-Lines: ?\d+/;
const ENDS=/-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-{4,5}|Private-MAC:(?: ?[0-9a-fA-F]+)?/;
// What is said of a key before its lines.
const HEADER=/^[^A-Za-z]*(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset|MessageID):/;
const COLOURS=/\x1b\[[^@-~]*[@-~]/g;
// How much after its first line may still be a key's.
const MOST=262144;
const plain=text=>text.replace(COLOURS,'');
const isWord=run=>/^[A-Za-z]?[a-z]*$|^[A-Z]*$/.test(run);
const isOther=run=>/^\d{1,7}$|^[0-9A-F]{16,}$/.test(run);
const isLine=run=>run.length>=16&&/[a-z]/.test(run)&&/[A-Z]/.test(run)&&(run.length>=40||/\d/.test(run));
// (A long path is letters in a row too, with more slashes than a key has.)
const isWide=run=>run.length>=40&&isLine(run)&&run.split('/').length-1<=run.length/12;
// What the program that passes a key on puts before each line, as a pattern: one number in it is as good as another.
function before(text){
  const own=plain(text).slice(-200);
  return own.trim()?new RegExp('^'+own.split(/(\d+|[ ]+)/).map(part=>/^\d/.test(part)?'\\d+':/^ /.test(part)?' *':part.replace(/[^A-Za-z0-9]/g,'\\$&')).join('')):null;
}
// Returns: What line is where a key's may stand: 'key', 'last' (its last one, shorter, or what it is checked by), 'empty' (also
// what is said before its lines) or '' (none of it). prefix: what the others have before them (before); went: whether one of
// them was there already.
function judged(line,prefix,went){
  const own=plain(line).replace(prefix||'','').trim();
  if(!own||HEADER.test(own))return 'empty';
  const runs=own.match(/[A-Za-z0-9+/=]+/g)||[];
  if(runs.some(isWide))return 'key';
  const [run]=runs;
  if(runs.length!==1||run.length<2||isWord(run)||isOther(run)||/[^A-Za-z0-9+/=\s\\"'`,[\]|>:\-#*;]/.test(own))return '';
  return isLine(run)?'key':went?'last':'';
}
const CLOSED={open:false};
// Goes over line, where what was before it left state. tail: whether more of this line may come.
// Returns: {parts: what is shown of it in order ({from, to, text}, a mark's from being where its key's part begins), state}.
function looked(line,state,tail=false){
  const parts=[];let at=0,now={...state};
  const hide=(from,to)=>{if(!now.marked)parts.push({from,to,text:(now.gap?'\n':'')+MARK,mark:true});now.marked=true;now.gap=/[\r\n]$/.test(line.slice(from,to));};
  const show=(from,to)=>{if(from===to)return;parts.push({from,to,text:(now.gap?'\n':'')+line.slice(from,to)});now.gap=now.marked=false;};
  for(;;){
    const rest=line.slice(at);
    if(now.open){
      const end=ENDS.exec(rest);
      if(end){
        const own=at+end.index;
        if(now.foreign&&!judged(line.slice(at,own),now.prefix,true))show(at,own);
        hide(at,own+end[0].length);at=own+end[0].length;now={...CLOSED,marked:true};
        continue;
      }
      let is=judged(rest,at?null:now.prefix,now.went&&!now.foreign);
      // (What there is of a line may be the beginning of a key's.)
      if(tail&&!is&&!now.foreign&&/^\S{2,}$/.test(rest)&&judged(rest,at?null:now.prefix,true))is='last';
      if(is==='empty'&&now.foreign)is='';
      now.left-=rest.length;
      if(/-----(?:BEGIN|END) /.test(rest)||now.left<0)now={...now,open:false};
      else if(is){hide(at,line.length);if(is!=='empty')now.went=true;if(is==='last')now.foreign=true;return{parts,state:now};}
      else{
        // (Another line; of what comes after it only what is surely a key's is taken out.)
        show(at,line.length);return{parts,state:{...now,foreign:true}};
      }
    }
    const begin=BEGINS.exec(line.slice(at));
    if(!begin){show(at,line.length);return{parts,state:{...CLOSED,gap:now.gap,marked:now.marked}};}
    const from=at+begin.index;
    show(at,from);now={...now,open:true,prefix:before(line.slice(at,from)),went:false,foreign:false,left:MOST,marked:false};
    at=from+begin[0].length;hide(from,at);
  }
}
// Returns: text with MARK for each key that is there whole, whatever is in it.
function whole(text){
  let out='',at=0;
  for(;;){
    const begin=BEGINS.exec(text.slice(at));
    if(!begin)return out+text.slice(at);
    const from=at+begin.index,first=from+begin[0].length,end=ENDS.exec(text.slice(first,first+MOST)),next=BEGINS.exec(text.slice(first,first+MOST));
    const is=end&&!(next&&next.index<end.index);
    out+=text.slice(at,from)+(is?MARK:begin[0]);at=is?first+end.index+end[0].length:first;
  }
}
const lines=text=>text.match(/[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+$/g)||[];
// Returns: text without its private keys, also without one whose first lines or last lines were cut off.
function without(text){
  const all=lines(whole(text));let state=CLOSED;
  // (Cut off within its first line: that one's end is all there is of it.)
  const first=/^-{0,4}([A-Z0-9 ]*)-{1,5}[ \t]*[\r\n]+$/.exec(all[0]||'');
  if(first&&['PRIVATE KEY','PRIVATE KEY BLOCK'].some(name=>name.endsWith(first[1])||first[1].endsWith(name))&&judged(all[1]||'',null,false)==='key')
    state={open:true,prefix:null,went:false,foreign:false,left:MOST,start:true};
  const shown=[];
  all.forEach((line,i)=>{
    if(i===0&&state.start){state={...state,start:false,marked:true,gap:true};shown.push(MARK);return;}
    const end=state.open?null:ENDS.exec(line),begin=end&&BEGINS.exec(line);
    if(end&&!(begin&&begin.index<end.index)){
      // Its first line is not here: back to the first that is its own.
      const prefix=before(line.slice(0,end.index)),own=judged(line.slice(0,end.index),null,true);let from=i;
      for(let k=i-1;k>=0;k--){const is=judged(all[k],prefix,true);if(!is&&!(k===0&&/^\S{2,}\s*$/.test(all[k])&&from===1&&!isWord(all[k].trim())))break;if(is!=='empty')from=k;if(is==='last'&&k<i-1&&k>0)break;}
      if(from<i||own==='key'){
        for(let k=from;k<i;k++)shown[k]='';
        shown.push((own==='key'||from<i?'':line.slice(0,end.index))+MARK+without(line.slice(end.index+end[0].length)));state=CLOSED;return;
      }
    }
    const got=looked(line,state);state=got.state;shown.push(got.parts.map(part=>part.text).join(''));
  });
  return shown.join('');
}
// What of an unfinished line waits for its rest, so that a key's first line, or another secret, is known though it was cut: its
// last word, unless a sentence ends with it, or what may be that first line.
const WAITS=/-----BEGIN[A-Z0-9 -]*$|\S*[^\s.!?\u2026%)]$/;
// A text that comes in pieces. Returns: {add(piece): what may be shown now; rest(): what waited, all of it, the line going on;
// end(): the same, and what comes next is another text}.
function stream(){
  let line='',shown=0,marks=[],state=CLOSED;
  // Returns: What of parts is before to and was not shown yet.
  const beyond=(parts,to)=>parts.filter(part=>part.from<to&&(part.mark?!marks.includes(part.from):part.to>shown)).map(part=>{
    if(part.mark){marks.push(part.from);return part.text;}
    const first=part.from>=shown?part.text.slice(0,part.text.length-(part.to-part.from)):'';
    return first+line.slice(Math.max(part.from,shown),Math.min(part.to,to));
  }).join('');
  const next=()=>{line='';shown=0;marks=[];};
  // Shows of the unfinished line what is before to.
  const upTo=to=>{const got=looked(line,state,true);const out=beyond(got.parts,to);shown=Math.max(shown,to);return out;};
  const add=piece=>{
    let out='';
    const all=lines(line+(line||state.open?piece:whole(piece)));line='';
    for(const one of all){
      line=one;
      if(!/[\r\n]$/.test(one)&&one.length<65536)break;
      const got=looked(one,state);out+=beyond(got.parts,one.length);state=got.state;next();
    }
    if(!line)return out;
    const waits=WAITS.exec(line);
    if(!looked(line,state,true).state.open)out+=upTo(waits?waits.index:line.length);
    return out;
  };
  const rest=()=>line?upTo(line.length):'';
  return{add,rest,end(){const out=rest();next();state=CLOSED;return out;}};
}
module.exports={MARK,without,stream};
