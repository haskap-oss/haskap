'use strict';
// desktop/electron/private_key.cjs
// Purpose: Takes private keys out of what the startup window shows: whole ones, parts of one, and one that comes in pieces
//   cut anywhere. Where a key begins or ends, its armour says; what is its own between, what a key's lines look like. The
//   same words and rules as harness/platform/shared/native/src/record/private_key.rs, which cleans everything else. Each part
//   of a text is looked at once, however long its lines are and however small the pieces.
// Used by: policy.cjs (redact, redactor), test/policy.test.cjs.

const MARK='[private]';
const SIGNS=/(-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-{4,5}|Private-Lines: ?\d+)|(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-{4,5}|Private-MAC:(?: ?[0-9a-fA-F]+)?)/g;
// Any other armour: nothing after it is the key's.
const ARMOUR=/-----(?:BEGIN|END) /;
// What is said of a key before its lines.
const HEADER=/^[^A-Za-z]*(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset|MessageID):/;
const COLOURS=/\x1b\[[^@-~]*[@-~]/g;
// How much after its first line may still be a key's.
const MOST=262144;
// How many letters a key's lines have, and how many of any other number are sure to be one's.
const WIDTHS=[64,70,72,76],SURE=40;
// How many other lines may come between a key's first line and the next of it.
const FEW=6;
// How much of a line is looked at for what stands before a key, and for a sign that was cut.
const NEAR=200;
// Returns: where in text its keys may begin and end, in order: {from, to, begins}.
const signs=text=>[...text.matchAll(SIGNS)].map(found=>({from:found.index,to:found.index+found[0].length,begins:!!found[1]}));
// A line with its end.
const LINES=/[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+$/g;
const plain=text=>text.replace(COLOURS,'');
const isWord=run=>/^[A-Za-z]?[a-z]*$|^[A-Z]*$/.test(run);
const isOther=run=>/^\d{1,7}$|^[0-9A-F]{16,}$/.test(run);
const isLine=run=>run.length>=16&&/[a-z]/.test(run)&&/[A-Z]/.test(run)&&(run.length>=SURE||/\d/.test(run));
const letters=text=>[...text.matchAll(/[A-Za-z0-9+/]+={0,2}/g)];
const isAlone=text=>!/[^A-Za-z0-9+/=\s\\"'`,[\]|>:\-#*;]/.test(text);
// What the program that passes a key on puts before each line, as a pattern: one number in it is as good as another.
function pattern(own){
  return own.trim()?new RegExp('^'+own.split(/(\d+|[ ]+)/).map(part=>/^\d/.test(part)?'\\d+':/^ /.test(part)?' *':part.replace(/[^A-Za-z0-9]/g,'\\$&')).join('')):/^/;
}
const before=text=>pattern(plain(text.slice(-NEAR)));
// Returns: what line is before a key's last line: 'key', 'last' (shorter), 'empty' (also what is said before a key's lines) or ''
// (none of it). prefix: what stands before each of them.
function judged(line,prefix){
  const own=plain(line).replace(prefix,'').trim();
  if(!own||HEADER.test(own))return 'empty';
  const runs=own.match(/[A-Za-z0-9+/=]+/g)||[];
  // (A long path is letters in a row too, with more slashes than a key has.)
  if(runs.some(run=>run.length>=SURE&&isLine(run)&&run.split('/').length-1<=run.length/12))return 'key';
  const [run]=runs;
  if(runs.length!==1||run.length<2||isWord(run)||isOther(run)||!isAlone(own))return '';
  return isLine(run)?'key':'last';
}
// Returns: the longest letters in a row of line that may be a key's, {from, to}: no checksum that says it is one, and no path,
// which has more slashes than most of a key's lines, unless sure.
function longest(line,sure){
  let best=null;
  for(const found of letters(line)){
    const run=found[0];
    if(best&&run.length<=best.to-best.from||!isLine(run)||!sure&&run.split('/').length-1>run.length/12)continue;
    if(/sha\d+[-:=]$/.test(line.slice(Math.max(0,found.index-9),found.index)))continue;
    best={from:found.index,to:found.index+run.length};
  }
  return best;
}
// A key that began: what of the lines after it is its own. In all of them but the last stand as many letters in a row, whatever
// is put around them.
class Key{
  constructor(prefix){Object.assign(this,{prefix,head:/^/,tail:'',width:0,short:0,others:0,went:false,ended:false,left:MOST,over:false});}
  // Returns: what line is: 'key' (one of its own), 'empty', or '' (another; over: nothing after it is the key's). cut: more of it
  // may come.
  next(line,cut=false){
    if(this.over)return '';
    this.left-=line.length;
    if(this.left<0||ARMOUR.test(line)){this.over=true;return '';}
    line=plain(line).trimEnd();
    const own=line.replace(this.prefix,'');
    if(!own.trim()||HEADER.test(own))return 'empty';
    const first=!this.width&&!this.others;
    // (Nothing else in it but, at most, what stands before the key's first line, too.)
    const alone=(own.length<line.length||/^[A-Za-z0-9+/=]/.test(own))&&isAlone(own)&&letters(own).length===1,run=longest(line,this.width>0||alone),fits=n=>this.width?n===this.width:WIDTHS.includes(n);
    if(run){
      // (A patch's mark of a new line is no letter of it.)
      if(!run.from&&line[0]==='+'&&fits(run.to-1))run.from=1;
      const long=run.to-run.from;
      // (As wide as most keys' lines are; of another width, or all of the key in one line, the very next line alone.)
      if(fits(long)||first&&alone){
        Object.assign(this,{width:long,short:0,went:true,head:pattern(line.slice(0,run.from)),tail:line.slice(run.to)});
        return 'key';
      }
    }
    if(this.isLast(line,run?run.to-run.from:0,cut))return 'key';
    this.went=false;this.short=0;
    if(!this.width&&++this.others>FEW)this.over=true;
    return '';
  }
  // Returns: whether line, whose longest letters in a row are long, is the key's last one, what it is checked by, or a part of one
  // that was cut in two.
  isLast(line,long,cut){
    const first=!this.width&&!this.others,head=first?this.prefix:this.head;
    const rest=head.test(line)?line.replace(head,''):'',run=(/^[A-Za-z0-9+/]+={0,2}/.exec(rest)||[''])[0],after=rest.slice(run.length);
    const alike=after===this.tail||cut&&!after;
    if(this.short&&!this.went){
      const joined=alike&&this.short+run.length===this.width;
      if(joined||/^=[A-Za-z0-9+/]{4}$/.test(rest)){this.went=joined;this.short=0;return true;}
    }
    const isShorter=n=>n>1&&(n<this.width||!this.width),isRun=isShorter(run.length)&&!isWord(run)&&!isOther(run);
    const is=this.went?alike&&isRun||isShorter(long)
      :first?cut&&isRun&&!after
      // (Where another line came between.)
      :!this.ended&&this.width>0&&alike&&isRun&&run.endsWith('=');
    if(is){this.went=false;this.ended=this.width>0;this.short=alike?run.length:long;}
    return is;
  }
}
// How far apart two of a key's letters in a row are where it is written as one line, and the first of them from its first line.
const APART=120;
// Returns: where rest, what follows a key's first line in the same line, ends to be the key's, where the key is written as one
// line, its own line ends as some other sign ("%0A", "&#10;", "\\/" for "/"); 0 where it is not.
function inLine(rest){
  const text=rest.trimEnd(),isSure=to=>{const run=longest(text.slice(0,to),false);return !!run&&run.to-run.from>=SURE;};
  let end=0;
  if(isSure(text.length)){
    for(const run of letters(text))if(isLine(run[0])){if(run.index>end+APART)break;end=run.index+run[0].length;}
    if(!isSure(end))end=0;
    else if(text.length-end<APART&&!/\s/.test(text.slice(end)))end=text.length;
  }
  return Math.max(onward(text),end);
}
// Returns: where what follows a key's first line, in the same line, ends, where its parts have only what stands between lines between
// them; 0 where none do.
function onward(rest){
  let end=0;
  for(const found of rest.matchAll(/([\s\\"'`,[\]|>:\-#*;]*)([A-Za-z0-9+/=]*)/g)){
    const run=found[2];
    if(isLine(run)||end&&run.length>1&&run.endsWith('='))end=found.index+found[0].length;
    else if(!run||!['n','r','Proc','Type','ENCRYPTED','DEK','Info','AES','DES','EDE3','CBC','Version','Comment'].includes(run)&&!isOther(run))break;
  }
  return end;
}
// Returns: where in text, from at to to, the lines of key are, those with nothing between them as one: [from, to] each. What is
// first there is left of the key's first line.
function ahead(text,key,at,to){
  const out=[],rest=/^[^\r\n]*(?:\r\n|\n|\r)?/.exec(text.slice(at,to))[0],end=inLine(rest);
  if(end)out.push([at,at+end]);
  // (Up to where only nothing is after the last one.)
  let near=isAlone(rest.slice(end))?at+rest.length:-1;
  for(const found of text.slice(at+rest.length,to).matchAll(LINES)){
    const line=found[0],from=at+rest.length+found.index,long=line.trimEnd().length,past=from+line.length;
    const is=key.next(line,past===text.length&&long===line.length);
    if(key.over)break;
    if(is==='empty'&&near===from)near=past;
    if(is!=='key')continue;
    if(near===from&&out.length)out[out.length-1][1]=from+long;else out.push([from,from+long]);
    near=past;
  }
  // (With its first line, where nothing is between.)
  if(out.length&&/^[\s\\"'`,[\]|>:\-#*;]*$/.test(text.slice(at,out[0][0])))out[0][0]=at;
  return out;
}
// Returns: where in text, not before floor, the lines of a key begin whose last line is at to; to where none are.
function back(text,floor,to){
  const all=[...text.slice(floor,to).matchAll(LINES)],prefix=before(text.slice(floor,to).split(/[\r\n]/).pop());
  let from=to,own=floor;
  for(let i=all.length-1;i>=0;i--){
    const at=floor+all[i].index,is=judged(all[i][0],prefix);
    // (What is left of the first line, where the text begins in the middle of it.)
    const is_cut=at===0&&from<to&&/^\S{2,}\s*$/.test(all[i][0])&&!isWord(all[i][0].trim());
    if(!is&&!is_cut||is==='last'&&own>floor&&!is_cut)break;
    if(is!=='empty'){from=at;own=at;}
  }
  return from;
}
// Returns: text without its private keys, also without one whose first lines or last lines were cut off.
function without(text){
  const all=signs(text),places=[];let floor=0;
  // (Cut off within its first line: that one's end is all there is of it.)
  const cut=/^-{0,4}([A-Z0-9 ]*)-{1,5}[ \t]*(?=[\r\n])/.exec(text.slice(0,NEAR));
  if(cut&&['PRIVATE KEY','PRIVATE KEY BLOCK'].some(name=>name.endsWith(cut[1])||cut[1].endsWith(name))&&!(all[0]&&all[0].from<cut[0].length)
    &&ahead(text,new Key(/^/),cut[0].length,Math.min(text.length,1024)).length)all.unshift({from:0,to:cut[0].length,begins:true});
  all.forEach((sign,i)=>{
    if(sign.from<floor)return;
    const next=all[i+1];
    if(!sign.begins){
      const from=back(text,floor,sign.from);
      if(from<sign.from)places.push([from,sign.to]);else floor=sign.to;
    }else if(next&&!next.begins&&next.from-sign.to<=MOST)places.push([sign.from,next.to]);
    else{
      const own=ahead(text,new Key(before(text.slice(Math.max(0,sign.from-NEAR),sign.from).split(/[\r\n]/).pop())),sign.to,next?next.from:text.length);
      if(!own.length||own[0][0]>sign.to)places.push([sign.from,sign.to]);else own[0][0]=sign.from;
      places.push(...own);
    }
    if(places.length)floor=Math.max(floor,places[places.length-1][1]);
  });
  let out='',at=0;
  for(const [from,to] of places){out+=text.slice(at,from)+MARK;at=to;}
  return out+text.slice(at);
}
// A text that comes in pieces. Returns: {add(piece): what may be shown now; rest(): what waited, all of it, the line going on;
// end(): the same, and what comes next is another text}. What waits is a word that may be a secret's beginning, until the word or
// a sentence ends, what may be a key's first line, and after that one each line until it ends.
function stream(){
  // line: what of the line at hand waits; seen: how much of it was looked at; word: where its last word begins; begun: the last
  // of it that was shown; within: whether it is what is left of a key's first line. marked: 1 after a mark, 2 after its line.
  let line,seen,word,begun,within,key,marked,out='';
  const reset=()=>{line='';seen=word=0;begun='';within=false;key=null;marked=0;};reset();
  const show=text=>{
    if(text.trim()){out+=text;marked=0;return;}
    if(marked===2&&text)return;
    out+=text;if(marked&&text.endsWith('\n'))marked=2;
  };
  const hide=text=>{if(!marked){out+=MARK;marked=1;}show(/[\r\n]*$/.exec(text)[0]);};
  // Takes the first n characters of line away: they were shown, or a mark was.
  const pass=n=>{begun=(begun+line.slice(0,n)).slice(-NEAR);line=line.slice(n);seen=Math.max(0,seen-n);word=Math.max(0,word-n);};
  // Returns: whether text, which goes on from begun, is the key's. cut: its line goes on, and is looked at whole again then.
  const isIts=(text,cut=false)=>{const was={...key},is=key.next(begun+text,cut)==='key';if(cut)Object.assign(key,was);return is;};
  // Shows what line has up to its end, or all there is of it where it is cut.
  const over=cut=>{
    if(key&&key.over)key=null;
    if(!key)show(line);
    else if(within){const end=inLine(line);if(end)hide('');show(line.slice(end));}
    else if(isIts(line,cut))hide(line);
    else show(line);
    pass(line.length);
  };
  // Goes over line's signs; one at its very end may go on, unless it is flushed.
  const go=flush=>{
    for(;;){
      // (One may have begun in what was shown; those that ended there are done with.)
      const text=begun+line,at=begun.length;SIGNS.lastIndex=Math.max(0,at+seen-NEAR);
      let sign=SIGNS.exec(text);while(sign&&sign.index+sign[0].length<=at)sign=SIGNS.exec(text);
      if(!sign||sign.index+sign[0].length===text.length&&!flush)return;
      const to=sign.index+sign[0].length-at,part=text.slice(at,Math.max(at,sign.index));
      if(sign[1]){
        const prefix=before(text.slice(0,sign.index));
        if(key&&!within&&isIts(part))hide(part);else show(part);
        hide('');key=new Key(prefix);within=true;
      }else if(key){
        if(!within&&!isIts(part)&&!judged(begun+part,key.prefix))show(part);
        hide('');key=null;within=false;
      }else show(line.slice(0,to));
      pass(to);
    }
  };
  const take=()=>{const text=out;out='';return text;};
  const rest=()=>{go(true);if(line)over(true);return take();};
  return{
    add(piece){
      let from=0;
      for(const end of piece.matchAll(/\r\n|\n|\r/g)){
        const to=end.index+end[0].length;
        line+=piece.slice(from,to);from=to;
        go(true);over(false);begun='';within=false;
      }
      const last=piece.slice(from);
      if(!last)return take();
      for(let i=last.length;i>0;i--)if(/\s/.test(last[i-1])){word=line.length+i;break;}
      line+=last;go(false);
      if(line.length>=65536)return rest();
      if(!key||key.over){
        const near=line.slice(-NEAR),begins=/-----BEGIN[A-Z0-9 -]*$/.exec(near);
        const n=begins?line.length-near.length+begins.index:/[.!?\u2026%)]$/.test(near)?line.length:word;
        show(line.slice(0,n));pass(n);
      }
      seen=line.length;
      return take();
    },
    rest,
    end(){const text=rest();reset();return text;},
  };
}
module.exports={MARK,without,stream};
