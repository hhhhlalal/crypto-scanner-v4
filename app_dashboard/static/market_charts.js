/* Dependency-free SVG charts. The server owns candles, levels and benchmark math. */
(() => {
  'use strict';
  const q = selector => document.querySelector(selector);
  const chart = {selected:'', generation:0, rendered:0, busy:false, received:0, age:null, timer:null};
  const ns = 'http://www.w3.org/2000/svg';
  const fmt = value => Number(value).toLocaleString('vi-VN',{maximumFractionDigits:8});
  const stamp = ms => new Date(ms).toLocaleString('vi-VN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
  function el(parent, tag, attrs, text) {
    const node = document.createElementNS(ns,tag);
    Object.entries(attrs).forEach(([key,value]) => node.setAttribute(key,String(value)));
    if (text !== undefined) node.textContent = text;
    parent.appendChild(node);
    return node;
  }
  function drawCandles(data) {
    const picker = q('#chart-setup');
    const available = data.setups || [];
    picker.replaceChildren();
    for (const s of available) {
      const option = document.createElement('option');
      option.value = s.paper_trade_id;
      option.textContent = `${s.symbol} · ${s.timeframe} · ${s.side} · ${s.paper_trade_id.slice(0,8)}`;
      picker.appendChild(option);
    }
    const selected = data.selected;
    chart.selected = selected?.paper_trade_id || '';
    picker.value = chart.selected;
    const svg = q('#candle-chart');
    svg.replaceChildren();
    const rows = data.candles || [];
    q('#candle-empty').hidden = rows.length>0;
    q('#candle-empty').textContent = available.length ? 'Chờ nến từ DataCollector…' : 'Chưa có setup đang mở.';
    chart.age = data.candle_age_seconds;
    if (!rows.length) return;
    const levels = (data.levels || []).filter(l => Number.isFinite(l.price) && l.price>0);
    const lo = Math.min(...rows.map(r=>r.low),...levels.map(l=>l.price));
    const hi = Math.max(...rows.map(r=>r.high),...levels.map(l=>l.price));
    const spread = (hi-lo || hi*.01)*1.12;
    const bottom = lo-(spread-(hi-lo))/2;
    const y = p => 274-(p-bottom)/spread*250;
    const first = rows[0].event_time_ms;
    const duration = Math.max(data.interval_ms,rows.at(-1).event_time_ms-first+data.interval_ms);
    const x = t => 12+(t-first+data.interval_ms/2)/duration*590;
    const width = Math.max(.8,Math.min(16,590*data.interval_ms/duration*.65));
    for (let i=0;i<=4;i++) {
      const value = bottom+spread*i/4;
      el(svg,'line',{x1:10,x2:603,y1:y(value),y2:y(value),class:'chart-grid'});
      el(svg,'text',{x:608,y:y(value)+4,class:'chart-axis'},fmt(value));
    }
    for (const r of rows) {
      const css = `${r.close>=r.open?'candle-up':'candle-down'}${r.closed?'':' candle-forming'}`;
      el(svg,'line',{x1:x(r.event_time_ms),x2:x(r.event_time_ms),y1:y(r.high),y2:y(r.low),class:css});
      const body = el(svg,'rect',{x:x(r.event_time_ms)-width/2,y:Math.min(y(r.open),y(r.close)),
        width,height:Math.max(1,Math.abs(y(r.close)-y(r.open))),class:css});
      el(body,'title',{},`${stamp(r.event_time_ms)} · O ${fmt(r.open)} H ${fmt(r.high)} L ${fmt(r.low)} C ${fmt(r.close)}${r.closed?'':' · đang chạy'}`);
    }
    const labels = [];
    for (const l of levels) {
      const css = l.label==='SL'?'level-sl':l.label==='Entry'?'level-entry':'level-tp';
      el(svg,'line',{x1:10,x2:603,y1:y(l.price),y2:y(l.price),class:`price-level ${css}`});
      let labelY = y(l.price)-4;
      while (labels.some(v=>Math.abs(v-labelY)<12)) labelY+=12;
      labels.push(labelY);
      el(svg,'text',{x:16,y:labelY,class:`level-label ${css}`},`${l.label} ${fmt(l.price)}`);
      el(svg,'circle',{cx:600,cy:y(l.price),r:3,class:css});
    }
    el(svg,'text',{x:12,y:303,class:'chart-axis'},stamp(first));
    el(svg,'text',{x:602,y:303,class:'chart-axis','text-anchor':'end'},stamp(rows.at(-1).event_time_ms));
    q('#candle-note').textContent = `${selected.symbol} · ${selected.timeframe} · Giá khớp OHLCV (khác giá mark PnL) · nến mờ đang chạy · Entry / SL / TP của setup đã chọn`;
  }
  function freshness() {
    const age = chart.age===null ? null : chart.age+(Date.now()-chart.received)/1000;
    const stopped = !state.auto || document.hidden;
    q('#candle-state').textContent = stopped ? 'Đã tạm dừng' : !chart.received || age===null ? 'Chờ nến mới' :
      `${age>15?'Nến cũ':'Nến live'} · ${Math.max(0,Math.floor(age))}s`;
    q('#candle-state').classList.toggle('warning',stopped || age===null || age>15);
  }
  async function refreshChart() {
    clearTimeout(chart.timer);
    if (chart.busy || !state.auto || document.hidden) return;
    chart.busy = true;
    const generation = chart.generation;
    const controller = new AbortController();
    const timeout = setTimeout(()=>controller.abort(),4000);
    try {
      const response = await fetch(`/api/v1/market-chart?trade_id=${encodeURIComponent(chart.selected)}`,
        {cache:'no-store',signal:controller.signal});
      if (!response.ok) throw new Error('chart unavailable');
      const data = await response.json();
      if (generation!==chart.generation || data.generated_at_ms<chart.rendered || !state.auto || document.hidden) return;
      chart.rendered = data.generated_at_ms;
      chart.received = Date.now();
      drawCandles(data);
    } catch (_) {
      // Keep the last candle snapshot visible while its displayed age increases.
    } finally {
      clearTimeout(timeout);
      chart.busy = false;
      freshness();
      if (state.auto && !document.hidden) chart.timer = setTimeout(refreshChart,generation===chart.generation?1000:0);
    }
  }
  function drawBenchmark(data) {
    const svg = q('#benchmark-chart');
    svg.replaceChildren();
    const rows = data.points || [];
    if (rows.length<2) {
      q('#benchmark-note').textContent = 'Chưa đủ mốc chung với BTC trong learning.db. Equity được ghi từ lúc bật phiên bản này khi giá còn mới.';
      return;
    }
    const vals = rows.flatMap(r=>[r.system_pct,r.btc_pct]);
    const min = Math.min(0,...vals), range = Math.max(0,...vals)-min || 1;
    const x = t => 12+(t-rows[0].time_ms)/(rows.at(-1).time_ms-rows[0].time_ms || 1)*550;
    const y = value => 116-(value-min)/range*95;
    el(svg,'line',{x1:12,x2:562,y1:y(0),y2:y(0),class:'chart-grid'});
    for (const [key,css] of [['system_pct','benchmark-system'],['btc_pct','benchmark-btc']]) {
      const path = rows.map((r,i)=>`${!i || (data.system_kind==='observed_equity' && r.time_ms-rows[i-1].time_ms>180000)?'M':'L'}${x(r.time_ms)},${y(r[key])}`).join(' ');
      el(svg,'path',{d:path,class:css});
      el(svg,'text',{x:570,y:y(rows.at(-1)[key])+3,class:'chart-axis'},`${rows.at(-1)[key].toFixed(2)}%`);
    }
    el(svg,'text',{x:12,y:143,class:'chart-axis'},stamp(rows[0].time_ms));
    el(svg,'text',{x:562,y:143,class:'chart-axis','text-anchor':'end'},stamp(rows.at(-1).time_ms));
    const name = data.system_kind==='observed_equity'?'Equity quan sát':'Balance đã chốt (chưa có lịch sử equity)';
    q('#benchmark-note').textContent = `Xanh: ${name} · Vàng: BTC giữ nguyên lượng, cùng vốn đầu kỳ · Chênh ${data.excess_percentage_points.toFixed(2)} điểm % · BTC ${data.btc_exchange} ${data.btc_timeframe}, nến đóng gần nhất ≤ 1h · proxy giá sàn, chưa trừ phí BTC.`;
  }
  let benchmarkBusy = false;
  async function refreshBenchmark() {
    if (benchmarkBusy || !state.auto || document.hidden) return;
    benchmarkBusy = true;
    const controller = new AbortController();
    const timeout = setTimeout(()=>controller.abort(),8000);
    try {
      const response = await fetch('/api/v1/market-benchmark',{cache:'no-store',signal:controller.signal});
      if (response.ok && state.auto && !document.hidden) drawBenchmark(await response.json());
    } catch (_) { q('#benchmark-note').textContent = 'Chưa cập nhật được benchmark · đang thử lại.'; }
    finally { clearTimeout(timeout); benchmarkBusy = false; }
  }
  q('#chart-setup').addEventListener('change',event=>{
    chart.selected = event.target.value;
    chart.generation++;
    chart.rendered = 0;
    chart.received = 0;
    chart.age = null;
    q('#candle-chart').replaceChildren();
    q('#candle-empty').hidden = false;
    q('#candle-empty').textContent = 'Đang tải nến của setup đã chọn…';
    refreshChart();
  });
  document.addEventListener('visibilitychange',()=>{refreshChart();refreshBenchmark();freshness();});
  // One coordinator also resumes after the existing global auto-refresh toggle.
  setInterval(()=>{freshness();if (!chart.busy) refreshChart();},1000);
  setInterval(refreshBenchmark,30000);
  refreshChart();
  refreshBenchmark();
})();
