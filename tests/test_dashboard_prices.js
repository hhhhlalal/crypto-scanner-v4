// Exercise response ordering and freshness with the actual dashboard functions.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {test} = require('node:test');

function harness() {
  const nodes = new Map();
  const ages = [];
  const node = key => {
    if (!nodes.has(key)) nodes.set(key, {textContent:'',classList:{remove(){},add(){},toggle(){}},dataset:{}});
    return nodes.get(key);
  };
  const context = vm.createContext({Date,Intl,Number,String,Array,Math,Boolean,Set,AbortController,
    document:{hidden:false,querySelector:node,querySelectorAll:() => ages},
    setTimeout:() => 1,clearTimeout(){},fetch:async () => {throw new Error('offline');}});
  const source = fs.readFileSync('app_dashboard/static/app.js','utf8').split('document.addEventListener("click", (event) => {')[0];
  vm.runInContext(source,context);
  context.draws = [];
  for (const name of ['renderMetrics','renderAccount','renderLearning','renderPositions','renderWaiting',
    'renderPerformance','renderOutcomeFactory','renderRegimeEvaluation','renderFeedback','renderExecutionLab',
    'renderPolicyGovernance','renderEntryPolicyLab','renderPolicyLab','renderAutomation','renderEvents','renderHistory']) {
    context[name] = data => context.draws.push(data.board?.generated_at_ms);
  }
  return {context,node,ages,state:vm.runInContext('state',context)};
}

test('late full and price responses cannot rewind the displayed board', async () => {
  const {context,state} = harness();
  const data = ms => ({board:{generated_at_ms:ms,waiting:[],positions:[]},account:{}});
  context.fetch = async () => ({ok:true,json:async () => data(200)});
  await context.loadPrices();
  context.render(data(100));
  assert.equal(context.draws.at(-1),200);
  context.render(data(300));
  assert.equal(state.boardTime,300);
  const count = context.draws.length;
  context.fetch = async () => ({ok:true,json:async () => data(250)});
  await context.loadPrices();
  assert.equal(context.draws.length,count);
  context.render(data(150));
  assert.equal(context.draws.at(-1),300);
});

test('age and stale warning advance even with no successful HTTP response', async () => {
  const {context,ages,node,state} = harness();
  ages.push({dataset:{priceAge:'3',priceSeen:String(Date.now()-20000),staleAfter:'15',priceSource:'Mark · WebSocket'},
    textContent:'',classList:{toggle(_name,stale){this.stale=stale;}}});
  state.priceReceived = Date.now()-20000;
  await context.loadPrices();
  context.agePrices();
  assert.match(ages[0].textContent,/GIÁ CŨ/);
  assert.equal(ages[0].classList.stale,true);
  assert.match(node('#price-feed-state').textContent,/Mất kết nối/);
});

test('pause and hidden tab stop price requests', async () => {
  const {context,state} = harness();
  let requests=0;
  context.fetch = async () => {requests++; throw new Error('unexpected request');};
  state.auto = false;
  await context.loadPrices();
  state.auto = true;
  context.document.hidden = true;
  await context.loadPrices();
  assert.equal(requests,0);
});

test('training diagnostics separate loaded models, real scores and governance errors', () => {
  const {context} = harness();
  const evidence = context.trainingEvidence({
    prediction_sources: {loaded: true, model_scores: 2, rule_only_scores: 4},
    policy_governance: {status: 'error', reason: 'ValueError'},
    training_inputs: {labeled: 17, minimum_samples: 50, auto_promote: false}
  });
  assert.match(evidence, /ML 2 \/ 6/);
  assert.match(evidence, /Nhãn 17 \/ 50/);
  assert.match(evidence, /quản trị ValueError/);
  assert.doesNotMatch(evidence, /Chưa nạp/);
  assert.equal(context.trainingEvidence(null), '');
});
