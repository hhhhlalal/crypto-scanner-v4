const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function app() {
  const elements = {};
  const document = {addEventListener() {}, getElementById(id) {return elements[id] ??= {};}};
  const context = vm.createContext({document, console});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../agent_web/static/app.js'), 'utf8'), context);
  return {context, elements};
}
test('zero equity stays zero; KPIs use portfolio schema', () => {
  const {context, elements} = app();
  context.updateKpis({equity_usdt: 0, realized_balance_usdt: 0, total_return_pct: -100,
    reserved_margin_usdt: 4, current_drawdown_pct: -100, winning_positions: 2,
    losing_positions: 1, closed_positions: 4});
  assert.equal(elements.kpiEquity.textContent, '0.00 USDT');
  assert.match(elements.kpiBalance.textContent, /0.00 USDT/);
  assert.match(elements.kpiReturn.textContent, /-100.00%/);
  assert.match(elements.kpiMargin.textContent, /4.00 USDT/);
  assert.equal(elements.kpiWinRate.textContent, '50.0%');
  assert.equal(elements.kpiDrawdown.textContent, '-100.00%');
});

test('market observation renders escaped source text and stale/missing data', () => {
  const {context, elements} = app();
  context.renderMarketObservations({rows: [{symbol: '<img onerror="bad()">', timeframe: '5m',
    data_quality: {is_stale: true, data_freshness_seconds: 600, missing_fields: ['funding_rate']},
    trend_strength: {}, crowding: {crowding_state: 'UNKNOWN'}, market_regime_hypothesis: 'DATA_UNAVAILABLE'}]});
  const html = elements.marketObservationRows.innerHTML;
  assert.ok(!html.includes('<img'));
  assert.match(html, /&lt;img/);
  assert.match(html, /CŨ \/ KHÔNG DÙNG/);
  assert.match(html, /UNKNOWN/);
  assert.match(html, /funding_rate/);
});

test('execution metrics mark stale heartbeat and never invent zero latency', () => {
  const {context, elements} = app();
  context.renderExecutionMetrics({recording: {state: 'recording', steps: 3}, recorded_at_ms: 1});
  assert.match(elements.executionRecordingState.textContent, /Trạng thái cũ/);
  assert.match(elements.executionLatencyState.textContent, /chưa có mẫu/);
});
