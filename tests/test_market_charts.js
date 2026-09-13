const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {test} = require('node:test');

function harness() {
  const nodes = new Map();
  const make = tag => ({tag,children:[],attributes:{},textContent:'',value:'',hidden:false,
    classList:{toggle(){}},setAttribute(k,v){this.attributes[k]=v;},
    appendChild(n){this.children.push(n);},replaceChildren(){this.children=[];},addEventListener(){}});
  const node = selector => {if(!nodes.has(selector))nodes.set(selector,make(selector));return nodes.get(selector);};
  const context = vm.createContext({Date,Number,String,Math,Array,Object,Boolean,Set,AbortController,
    encodeURIComponent,state:{auto:true},document:{hidden:false,querySelector:node,
      createElementNS:(_,tag)=>make(tag),createElement:make},
    setTimeout:()=>1,clearTimeout(){},setInterval(){},fetch:async()=>{throw new Error('offline');}});
  const source = fs.readFileSync('app_dashboard/static/market_charts.js','utf8');
  const definitions = source.split("  q('#chart-setup').addEventListener")[0];
  vm.runInContext(definitions+'globalThis.ct={chart,drawCandles,drawBenchmark,refreshChart,freshness};})();',context);
  return {context,node,ct:context.ct};
}
const setup = id => ({paper_trade_id:id,symbol:'BTC/USDT',timeframe:'1h',side:'LONG'});
const payload = (id,time) => ({setups:[setup(id)],selected:setup(id),generated_at_ms:time,
  candle_age_seconds:2,interval_ms:3600000,
  candles:[{event_time_ms:1788782400000,open:100,high:103,low:99,close:102,closed:false}],
  levels:[{label:'Entry',price:100},{label:'SL',price:98},{label:'TP1',price:104}]});

test('SVG shows actual candle body and entry/SL/TP on one price scale',()=>{
  const {ct,node}=harness();
  ct.drawCandles(payload('one',1));
  const elements=node('#candle-chart').children;
  assert.equal(elements.filter(n=>n.tag==='rect').length,1);
  assert.equal(elements.filter(n=>n.tag==='circle').length,3);
  const labels=elements.filter(n=>n.tag==='text').map(n=>n.textContent);
  assert.ok(labels.includes('SL 98'));
  assert.ok(labels.includes('TP1 104'));
  assert.equal(node('#candle-empty').hidden,true);
});

test('late chart response cannot overwrite a newly selected setup',async()=>{
  const {ct,context,node}=harness();
  let resolve;
  context.fetch=()=>new Promise(r=>{resolve=r;});
  ct.chart.selected='old';
  const first=ct.refreshChart();
  ct.chart.selected='new';ct.chart.generation++;
  resolve({ok:true,json:async()=>payload('old',100)});
  await first;
  assert.equal(ct.chart.selected,'new');
  assert.equal(node('#candle-chart').children.length,0);
  context.fetch=async()=>({ok:true,json:async()=>payload('new',200)});
  await ct.refreshChart();
  assert.equal(ct.chart.selected,'new');
  assert.equal(ct.chart.rendered,200);
  context.fetch=async()=>({ok:true,json:async()=>payload('old',150)});
  await ct.refreshChart();
  assert.equal(ct.chart.selected,'new');
});

test('price age grows offline and paused/hidden tabs make no chart requests',async()=>{
  const {ct,context,node}=harness();
  ct.chart.received=Date.now()-20000;ct.chart.age=2;
  ct.freshness();
  assert.match(node('#candle-state').textContent,/Nến cũ/);
  let calls=0;context.fetch=async()=>{calls++;throw new Error('offline');};
  context.state.auto=false;await ct.refreshChart();ct.freshness();
  assert.equal(node('#candle-state').textContent,'Đã tạm dừng');
  context.state.auto=true;context.document.hidden=true;await ct.refreshChart();
  assert.equal(calls,0);
});

test('closed setup clears the old overlay and benchmark labels realized history honestly',()=>{
  const {ct,node}=harness();
  ct.drawCandles(payload('one',1));
  ct.drawCandles({setups:[],candles:[],candle_age_seconds:null});
  assert.equal(node('#candle-chart').children.length,0);
  assert.equal(ct.chart.selected,'');
  ct.drawBenchmark({system_kind:'realized_balance',btc_exchange:'binance',btc_timeframe:'1h',
    excess_percentage_points:-15,points:[{time_ms:1000,system_pct:0,btc_pct:0},{time_ms:2000,system_pct:5,btc_pct:20}]});
  assert.match(node('#benchmark-note').textContent,/Balance đã chốt/);
  assert.match(node('#benchmark-note').textContent,/-15.00 điểm %/);
  assert.equal(node('#benchmark-chart').children.filter(n=>n.tag==='path').length,2);
});
