'use strict';
(() => {
  const labels = {not_started:'Chưa bắt đầu', report_unavailable:'Chưa có báo cáo', not_validated:'Chưa đạt',
    review_candidate:'Đạt holdout · cần forward', registered:'Đã khóa cửa sổ', collecting:'Đang quan sát',
    forward_validated:'Đạt paper forward', insufficient_evidence:'Chưa đủ bằng chứng', evaluated:'Đã đánh giá',
    calibration_blocked:'Calibration chưa đạt', trial:'Đang thử ứng viên', monitoring:'Đang giám sát',
    promoted_shadow:'Đã duyệt shadow', rolled_back:'Đã rollback', stopped:'Đã dừng',
    blocked_data_health:'Dữ liệu chưa đạt', blocked_manual_stop:'Đang dừng thủ công',
    blocked_auto_train_disabled:'Auto train chưa bật', no_new_resolved_data:'Chưa có kết quả mới',
    challenger_started:'Đã đăng ký ứng viên', no_candidate:'Chưa có ứng viên', running:'Đang chạy',
    scope_mismatch:'Registry thuộc cấu hình khác', blocked:'Bị chặn', disabled:'Chưa bật', registry_error:'Lỗi registry', incomplete_capture:'Thiếu snapshot',
    awaiting_outcomes:'Chờ lệnh kết thúc', budget_exceeded:'Vượt ngân sách mẫu', passed:'Đạt', missing:'Chưa có dữ liệu'};
  const methods = {breakout_retest:'Breakout · retest', sweep_reclaim:'Sweep · reclaim', order_flow:'Order flow'};
  const number = (v, digits=2) => typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString('vi-VN', {maximumFractionDigits:digits}) : '—';
  const label = v => labels[v] || v || 'Chưa có dữ liệu';
  const date = v => typeof v === 'number' && Number.isFinite(v) ? new Date(v).toLocaleString('vi-VN') : '—';
  const fresh = (stamp, now=Date.now(), limit=25000) => typeof stamp === 'number' && Number.isFinite(stamp) && now-stamp >= 0 && now-stamp <= limit;
  const matchesRow = (item, filters) => Object.entries(filters).every(([key,value]) => {
    if (!value) return true;
    const actual=item[key] ?? item.scope?.[key];
    return Array.isArray(actual) ? actual.includes(value) : actual === value ||
      (key === 'regime' && typeof actual === 'string' && actual.startsWith(value+'__'));
  });
  if (typeof module !== 'undefined' && module.exports) module.exports = {number, fresh, label, matchesRow};
  if (typeof document === 'undefined') return;
  const el = id => document.getElementById(id);
  const text = (id, value) => { el(id).textContent = value; };
  const badge = (id, value, kind='') => {text(id,value); el(id).className = `badge ${kind}`;};
  const row = values => {const tr=document.createElement('tr'); for(const value of values){const td=document.createElement('td');td.textContent=value;tr.append(td);}return tr;};
  let snapshot=null, connected=false, controller=null, timer=null, sequence=0, disposed=false;
  function renderEconomic(data) {
    const filters=Object.fromEntries(['method','regime','stage'].map(key=>[key,el(`economic-${key}`).value || '']));
    const rows=(data?.matrix?.rows || []).filter(item=>matchesRow(item,filters));
    badge('economic-status',data?.status === 'stored_reports' ? `${number(rows.length,0)} báo cáo đã lưu` : label(data?.status));
    el('economic-matrix').replaceChildren(...(rows.length ? rows.map(item => row([
      `${item.candidate_id || '—'} / ${item.stage || '—'}`,number(item.delta_net_pnl_usdt,4),
      number(item.ci?.delta_lower_usdt ?? item.confidence_interval?.delta_lower_usdt,4),
      `${number(item.max_drawdown_pct)}% / ${number(item.cvar_95_pct)}%`,
      item.economic_evidence_passed === true ? 'Đạt gate kinh tế · cần forward' :
        (item.blocking_reasons || []).join(', ') || label(item.status)])) : [row(['Chưa có báo cáo trong phạm vi này.','—','—','—','Chưa đủ bằng chứng'])]));
    text('economic-evidence',`${number(rows.length,0)} báo cáo trong bộ lọc. Gate xác suất và gate kinh tế được kiểm tra riêng; report hash/cohort hash có trong API xuất báo cáo.`);
  }
  function freshness() {
    const now=Date.now(), current=connected && navigator.onLine && snapshot && fresh(snapshot.generated_at_ms, now);
    badge('connection', current ? 'Đã kết nối · snapshot mới' : (navigator.onLine ? 'Chưa có snapshot mới' : 'Offline · chỉ có giao diện'), current ? 'good' : 'warn');
    text('updated', snapshot ? `Snapshot: ${date(snapshot.generated_at_ms)}` : 'Chưa nhận được snapshot');
    text('notice', current ? 'Chỉ đọc báo cáo đã lưu · tự cập nhật mỗi 10 giây. Nghiên cứu không tự kích hoạt giao dịch.' : 'Không có dữ liệu mới. Các kết quả còn hiển thị là snapshot cũ; không dùng để xác nhận giá hoặc trạng thái thực thi hiện tại.');
    const t=snapshot?.telemetry;
    const live=current && t?.status === 'fresh' && fresh(t.recorded_at_ms,now,15000) && fresh(t.last_quote_ms,now,15000);
    text('telemetry-status', live ? 'Telemetry mới · thống kê paper' : 'Telemetry thiếu hoặc cũ · không phải đo live');
  }
  function render(data) {
    snapshot=data;
    text('version', `${data.version} · Chỉ đọc`);
    const t=data.telemetry || {}, timings=t.timings || {}, total=timings.event_to_commit_ms || {};
    for(const p of ['p50','p95','p99']) text(`latency-${p}`, `${number(total[p])}${typeof total[p] === 'number' ? ' ms' : ''}`);
    text('queue', `${number(t.queue_size,0)} / ${number(t.queue_capacity,0)}`);
    text('db-wait', `Chờ DB · p95: ${number(timings.db_wait_ms?.p95)} ms`);
    const s=data.scalp || {};
    badge('scalp-status', label(s.status));
    el('hypotheses').replaceChildren(...Object.entries(methods).map(([key,name]) => {
      const r=s.research?.[key] || {};
      return row([name, typeof r.coverage === 'number' ? `${number(r.coverage*100,1)}%` : '—', number(r.delta_net_r,4), r.passed === true ? 'Đạt research' : label(r.status)]);
    }));
    text('selected', methods[s.selected] || 'Chưa chọn ứng viên');
    text('holdout', s.holdout_opened ? `${s.holdout?.passed === true ? 'Đạt gate' : 'Chưa đạt gate'} · ${number(s.holdout?.paired,0)} mẫu ghép · Δ R ${number(s.holdout?.delta_net_r,4)}` : 'Holdout chưa mở. Chỉ mở cho một ứng viên đã qua research.');
    const f=s.forward || {}, w=f.window || {};
    text('forward-status',label(f.status));
    text('forward-window', w.start_ms ? `${date(w.start_ms)} → ${date(w.end_ms)}. Báo cáo chỉ thay đổi khi backend lưu kết quả.` : 'Chưa đăng ký cửa sổ paper forward.');
    const g=data.governance || {}, a=data.adaptive || {};
    badge('governance-status',label(g.status));
    text('active-model',g.active_run_id || 'Chưa có mô hình được quản lý');
    text('candidate-model',g.candidate_run_id || '—');
    text('adaptive-status',`${label(a.status)}${a.started_at_ms ? ' · '+date(a.started_at_ms) : ''}`);
    text('health-status', g.health?.checked_at_ms ? `${g.health.healthy === true ? 'Đạt tại lần kiểm tra' : 'Chưa đạt'} · ${date(g.health.checked_at_ms)}` : 'Chưa có kiểm tra được lưu');
    const c=g.calibration || {}, groups=Object.entries(c.groups || {});
    badge('calibration-status',label(c.status),c.passed === true ? 'good' : '');
    el('regimes').replaceChildren(...(groups.length ? groups.map(([name,r]) => row([name,`${number(r.samples,0)} / ${number(r.filled,0)}`,
      `${number(r.fill?.candidate?.ece,3)} / ${number(r.fill?.control?.ece,3)}`,
      `${number(r.profit?.candidate?.brier,3)} / ${number(r.profit?.control?.brier,3)}`,r.passed === true ? 'Đạt' : 'Chưa đạt / thiếu mẫu'])) : [row(['Chưa có đánh giá prospective được lưu.','—','—','—','—'])]));
    text('archive',data.archive?.status === 'recorded' ? `Bản sao lưu retention ghi nhận: ${date(data.archive.recorded_at_ms)}. Chưa kiểm tra lại tệp tại thời điểm này.` : 'Chưa ghi nhận bản sao lưu retention.');
    renderEconomic(data.portfolio_research);
    freshness();
  }
  function cancel() {sequence++; clearTimeout(timer); controller?.abort();}
  async function poll() {
    if (disposed || document.hidden || !navigator.onLine || controller) return;
    const ticket=++sequence, own=new AbortController();controller=own;
    const deadline=setTimeout(()=>own.abort(),8000);
    try {
      const response=await fetch('/api/v1/research',{signal:own.signal,cache:'no-store',credentials:'same-origin'});
      if(!response.ok) throw new Error('unavailable');
      const data=await response.json();
      if(ticket!==sequence || disposed || document.hidden) return;
      if(data.read_only !== true || !Number.isFinite(data.generated_at_ms)) throw new Error('invalid snapshot');
      if(snapshot && data.generated_at_ms < snapshot.generated_at_ms) throw new Error('old response');
      connected=data.status === 'ready';render(data);
    } catch (_) {if(ticket===sequence){connected=false;freshness();}}
    finally {
      clearTimeout(deadline);if(controller===own) controller=null;
      if(!disposed && !document.hidden && navigator.onLine) {clearTimeout(timer);timer=setTimeout(poll,10000);}
    }
  }
  document.addEventListener('visibilitychange',()=>{cancel();if(!document.hidden) poll();});
  for (const key of ['method','regime','stage']) el(`economic-${key}`).addEventListener('change',()=>renderEconomic(snapshot?.portfolio_research));
  window.addEventListener('offline',()=>{connected=false;cancel();freshness();});
  window.addEventListener('online',()=>{clearTimeout(timer);poll();});
  const clock=setInterval(freshness,1000);
  window.addEventListener('pagehide',()=>{disposed=true;cancel();clearInterval(clock);});
  window.addEventListener('pageshow',event=>{if(event.persisted) location.reload();});
  let installPrompt=null;
  window.addEventListener('beforeinstallprompt',event=>{event.preventDefault();installPrompt=event;el('install').hidden=false;});
  el('install').addEventListener('click',async()=>{if(!installPrompt)return;await installPrompt.prompt();await installPrompt.userChoice;installPrompt=null;el('install').hidden=true;});
  if('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/research-sw.js',{scope:'/research',updateViaCache:'none'}).catch(()=>{});
  poll();
})();
