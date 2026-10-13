'use strict';
const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const {number,fresh,matchesRow}=require('../app_dashboard/static/research.js');
test('missing numbers stay missing and clocks fail closed',()=>{
  assert.equal(number(null),'—');assert.equal(number(NaN),'—');assert.equal(number(0),'0');
  assert.equal(fresh(100,99),false);assert.equal(fresh(100,26000),false);assert.equal(fresh(null,100),false);assert.equal(fresh(100,101),true);
});
test('evidence filters preserve missing scopes and match locked method sets',()=>{
  assert.equal(matchesRow({scope:{method:['sweep_reclaim','order_flow']},stage:'forward'},{method:'sweep_reclaim',stage:'forward'}),true);
  assert.equal(matchesRow({scope:{},stage:'research'},{method:'sweep_reclaim'}),false);
  assert.equal(matchesRow({stage:'research'},{stage:'forward'}),false);
});
function worker() {
  const handlers={}, deleted=[], stored=[];
  const cache={addAll:async paths=>stored.push(...paths),match:async()=>({offline:true})};
  const context={self:{location:{origin:'https://scanner.test'},addEventListener:(name,fn)=>handlers[name]=fn},URL,AbortController,Response,
    setTimeout,clearTimeout,fetch:async()=>{throw new Error('offline');},caches:{open:async()=>cache,keys:async()=>['unrelated','scanner-research-shell-v30','scanner-research-shell-v31'],delete:async key=>deleted.push(key)}};
  vm.runInNewContext(fs.readFileSync('app_dashboard/static/research-sw.js','utf8'),context);
  return {handlers,deleted,stored};
}
test('service worker caches only shell, preserves other applications, never intercepts APIs',async()=>{
  const {handlers,deleted,stored}=worker();
  let done;handlers.install({waitUntil:p=>done=p});await done;
  assert.equal(stored.includes('/research'),true);assert.equal(stored.some(p=>p.startsWith('/api/')),false);
  handlers.activate({waitUntil:p=>done=p});await done;assert.deepEqual(deleted,['scanner-research-shell-v30','scanner-research-shell-v31']);
  for(const path of ['/api/v1/research','/api/v1/live-board','/api/v1/dashboard','/ml','/assets/app.js']) {
    let intercepted=false;handlers.fetch({request:{url:'https://scanner.test'+path,method:'GET',mode:'cors'},respondWith:()=>intercepted=true});assert.equal(intercepted,false,path);
  }
  handlers.fetch({request:{url:'https://scanner.test/research',method:'GET',mode:'navigate'},respondWith:p=>done=p});
  assert.equal((await done).offline,true);
});
test('polling rejects hidden and out-of-order replies, uses text nodes for untrusted fields',async()=>{
  const elements=new Map(),events={},docEvents={},timeouts=new Map();let id=0,requests=[];
  function element(){return {textContent:'',className:'',hidden:false,children:[],append(v){this.children.push(v);},replaceChildren(...v){this.children=v;},addEventListener(){}};}
  const document={hidden:false,getElementById:key=>{if(!elements.has(key))elements.set(key,element());return elements.get(key);},createElement:()=>element(),addEventListener:(n,f)=>docEvents[n]=f};
  const context={document,navigator:{onLine:true},window:{isSecureContext:false,addEventListener:(n,f)=>events[n]=f},AbortController,
    setTimeout:fn=>{timeouts.set(++id,fn);return id;},clearTimeout:n=>timeouts.delete(n),setInterval:()=>1,clearInterval(){},
    fetch:(_url,options)=>new Promise(resolve=>requests.push({resolve,options})),Date,Number,Object,Error};
  vm.runInNewContext(fs.readFileSync('app_dashboard/static/research.js','utf8'),context);
  const flush=async()=>{for(let i=0;i<8;i++)await Promise.resolve();};
  assert.equal(requests.length,1);assert.equal(requests[0].options.cache,'no-store');
  events.online();assert.equal(requests.length,1,'one in-flight request');
  document.hidden=true;docEvents.visibilitychange();assert.equal(requests[0].options.signal.aborted,true);
  requests[0].resolve({ok:true,json:async()=>({read_only:true,status:'ready',generated_at_ms:Date.now(),version:'hidden'})});await flush();
  assert.notEqual(elements.get('version')?.textContent,'hidden · Chỉ đọc');
  document.hidden=false;docEvents.visibilitychange();assert.equal(requests.length,2);
  const stamp=Date.now();requests[1].resolve({ok:true,json:async()=>({read_only:true,status:'ready',generated_at_ms:stamp,version:'<img onerror=evil()>',governance:{active_run_id:'<script>evil</script>'}})});await flush();
  assert.equal(elements.get('active-model').textContent,'<script>evil</script>');
  events.online();assert.equal(requests.length,3);
  requests[2].resolve({ok:true,json:async()=>({read_only:true,status:'ready',generated_at_ms:stamp-1000,version:'old'})});await flush();
  assert.equal(elements.get('version').textContent,'<img onerror=evil()> · Chỉ đọc');
  assert.equal(elements.get('connection').textContent,'Chưa có snapshot mới');
  events.pagehide();
});
