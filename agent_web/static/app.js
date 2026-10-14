/* ==========================================================================
   WAVE TRACKER AGENT DASHBOARD — CLIENT SCRIPT
   ========================================================================== */

function showLoading(text) {
  const overlay = document.getElementById("loadingOverlay");
  const label = document.getElementById("loadingText");
  if (label) label.textContent = text || "Đang xử lý dữ liệu...";
  if (overlay) overlay.classList.add("active");
}

function hideLoading() {
  const overlay = document.getElementById("loadingOverlay");
  if (overlay) overlay.classList.remove("active");
}

function switchTab(tabId) {
  document.querySelectorAll(".tab-pane").forEach(pane => pane.classList.remove("active"));
  document.querySelectorAll(".tab-btn").forEach(btn => btn.classList.remove("active"));
  
  const targetPane = document.getElementById(tabId);
  if (targetPane) targetPane.classList.add("active");

  const matchingBtn = Array.from(document.querySelectorAll(".tab-btn")).find(btn => 
    btn.getAttribute("onclick") && btn.getAttribute("onclick").includes(tabId)
  );
  if (matchingBtn) matchingBtn.classList.add("active");

  if (tabId === "tabErrors") {
    loadErrors();
  } else if (tabId === "tabPositions") {
    loadPnl();
  } else if (tabId === "tabScalp") {
    loadScalpStatus();
  }
}

function addSymbol(sym) {
  const input = document.getElementById("symbolsInput");
  const current = input.value.split(",").map(s => s.trim().toUpperCase()).filter(Boolean);
  if (!current.includes(sym.toUpperCase())) {
    current.push(sym.toUpperCase());
    input.value = current.join(", ");
  }
}

function setPreset(preset) {
  const input = document.getElementById("symbolsInput");
  if (input) input.value = preset;
}

function clearSymbols() {
  const input = document.getElementById("symbolsInput");
  if (input) input.value = "";
}

function setCapital(amount) {
  const input = document.getElementById("capitalInput");
  if (input) {
    if (!Number.isFinite(amount) || amount <= 0) { alert("Vốn phải là số dương hữu hạn"); return; }
    input.value = amount;
    fetch("/api/capital", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ capital: amount })
    }).then(res => res.json()).then(data => {
      if (data.status !== "success") alert(data.message || "Không cập nhật được vốn");
      loadStatus();
      loadPnl();
    }).catch(err => console.error(err));
  }
}

async function loadStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    if (data.version) {
      document.getElementById("appVersion").textContent = `v${data.version}`;
    }
    if (data.capital != null) {
      document.getElementById("capitalInput").value = data.capital;
    }
  } catch (err) {
    console.warn("Không kết nối được server status:", err);
  }
}

async function loadPnl() {
  try {
    const res = await fetch("/api/pnl");
    const data = await res.json();
    if (data.status === "success") {
      updateKpis(data.portfolio);
      renderBoard(data.board);
    }
  } catch (err) {
    console.error("Lỗi tải PnL:", err);
  }
}

function updateKpis(p) {
  if (!p) return;
  const equity = p.equity_usdt ?? p.realized_balance_usdt ?? 0.0;
  const balance = p.realized_balance_usdt ?? 0.0;
  const realized = p.realized_pnl_usdt || 0.0;
  const returnPct = p.total_return_pct || 0.0;
  const unrealized = p.unrealized_pnl_usdt || 0.0;
  const margin = p.reserved_margin_usdt || 0.0;

  const wins = p.winning_positions || 0;
  const losses = p.losing_positions || 0;
  const total = p.closed_positions || (wins + losses);
  const winRate = total > 0 ? 100 * wins / total : 0;
  const dd = p.current_drawdown_pct || 0.0;

  document.getElementById("kpiEquity").textContent = `${equity.toFixed(2)} USDT`;
  document.getElementById("kpiBalance").textContent = `Số dư ví: ${balance.toFixed(2)} USDT`;

  const realEl = document.getElementById("kpiRealized");
  realEl.textContent = `${realized >= 0 ? "+" : ""}${realized.toFixed(2)} USDT`;
  realEl.className = `kpi-value ${realized >= 0 ? "val-green" : "val-red"}`;
  document.getElementById("kpiReturn").textContent = `Tỷ suất lợi nhuận: ${returnPct >= 0 ? "+" : ""}${returnPct.toFixed(2)}%`;

  const unEl = document.getElementById("kpiUnrealized");
  unEl.textContent = `${unrealized >= 0 ? "+" : ""}${unrealized.toFixed(2)} USDT`;
  unEl.className = `kpi-value ${unrealized >= 0 ? "val-green" : "val-red"}`;
  document.getElementById("kpiMargin").textContent = `Ký quỹ đang dùng: ${margin.toFixed(2)} USDT`;

  document.getElementById("kpiWinRate").textContent = `${winRate.toFixed(1)}%`;
  document.getElementById("kpiWinLoss").textContent = `Thắng: ${wins} | Thua: ${losses} | Tổng: ${total}`;

  document.getElementById("kpiDrawdown").textContent = `-${Math.abs(dd).toFixed(2)}%`;
}

function renderBoard(board) {
  const posTbody = document.getElementById("openPositionsTbody");
  const waitTbody = document.getElementById("waitingOrdersTbody");

  // Open Positions
  const longs = (board && board.long_positions) || [];
  const shorts = (board && board.short_positions) || [];
  const allPos = [...longs, ...shorts];

  if (!allPos.length) {
    posTbody.innerHTML = `<tr><td colspan="8" class="empty-box">Chưa có vị thế nào đang mở. Bấm "Tự Động Vào Lệnh Paper" để kiểm tra.</td></tr>`;
  } else {
    posTbody.innerHTML = allPos.map(pos => {
      const isLong = (pos.side || "").toUpperCase() === "LONG";
      const pnlPct = pos.pnl_pct || 0.0;
      const pnlUsdt = pos.account_unrealized_pnl_usdt ?? null;
      const pnlClass = pnlPct >= 0 ? "val-green" : "val-red";
      return `
        <tr>
          <td><strong>${pos.symbol}</strong></td>
          <td><span class="badge ${isLong ? "badge-long" : "badge-short"}">${pos.side}</span></td>
          <td>${pos.actual_entry_price || pos.entry_price || "—"}</td>
          <td>${pos.mark_price || "—"}</td>
          <td class="${pnlClass}">${pnlPct >= 0 ? "+" : ""}${pnlPct.toFixed(2)}%</td>
          <td class="${pnlClass}">${pnlUsdt == null ? "—" : (pnlUsdt >= 0 ? "+" : "") + pnlUsdt.toFixed(2) + " USDT"}</td>
          <td>${pos.stop_loss || "—"}</td>
          <td>${pos.take_profit_1 || "—"}</td>
        </tr>
      `;
    }).join("");
  }

  // Waiting setups
  const waiting = (board && board.waiting) || [];
  if (!waiting.length) {
    waitTbody.innerHTML = `<tr><td colspan="7" class="empty-box">Không có lệnh nào đang chờ retest.</td></tr>`;
  } else {
    waitTbody.innerHTML = waiting.map(item => {
      const isLong = (item.side || "").toUpperCase() === "LONG";
      return `
        <tr>
          <td><strong>${item.symbol}</strong></td>
          <td><span class="badge ${isLong ? "badge-long" : "badge-short"}">${item.side}</span></td>
          <td><span class="badge badge-neutral">${item.status}</span></td>
          <td>${item.entry_low} — ${item.entry_high}</td>
          <td>${item.mark_price || "—"}</td>
          <td>${item.entry_distance_pct != null ? item.entry_distance_pct.toFixed(2) + "%" : "—"}</td>
          <td>${item.entry_bars_remaining != null ? item.entry_bars_remaining + " nến" : "—"}</td>
        </tr>
      `;
    }).join("");
  }
}

async function triggerScan() {
  const symbolsInput = document.getElementById("symbolsInput").value;

  showLoading("🌊 Đang theo dõi sóng & tính toán điểm Vào / SL / TP...");
  try {
    const res = await fetch("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols: symbolsInput })
    });
    const data = await res.json();
    hideLoading();

    if (data.status === "success") {
      renderSetups(data.results, data.capital, data.rejection_funnel);
      switchTab("tabSetups");
      loadPnl();
    } else {
      alert("Lỗi khi quét sóng: " + (data.message || "Unknown error"));
    }
  } catch (err) {
    hideLoading();
    alert("Lỗi kết nối máy chủ: " + err);
  }
}

function renderRejectionFunnel(funnel) {
  if (!funnel || typeof funnel !== "object" || !funnel.universe) return "";
  return `
    <div class="funnel-container" style="background: var(--bg-card, #1e222d); border: 1px solid var(--border-color, #2a2e39); border-radius: 8px; padding: 12px 16px; margin-bottom: 16px;">
      <div style="font-weight: 600; font-size: 13px; margin-bottom: 8px; color: var(--text-bright, #fff); display: flex; align-items: center; justify-content: space-between;">
        <span>🎯 Phễu Lọc Tín Hiệu (Setup Rejection Funnel)</span>
        <span style="font-size: 11px; color: var(--text-dim, #848e9c);">Single-Entry P8 Governance</span>
      </div>
      <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center; justify-content: space-between;">
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">1. Universe</div>
          <div style="font-size: 14px; font-weight: bold; color: #2962ff;">${funnel.universe || 0}</div>
        </div>
        <div style="color: var(--text-dim, #848e9c); font-size: 11px;">➔</div>
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">2. Nến Đóng</div>
          <div style="font-size: 14px; font-weight: bold; color: #00bcd4;">${funnel.valid_candles || 0}</div>
        </div>
        <div style="color: var(--text-dim, #848e9c); font-size: 11px;">➔</div>
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">3. Trend/Vol</div>
          <div style="font-size: 14px; font-weight: bold; color: #ff9800;">${funnel.trend_volume_passed || 0}</div>
        </div>
        <div style="color: var(--text-dim, #848e9c); font-size: 11px;">➔</div>
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">4. T.Khoản</div>
          <div style="font-size: 14px; font-weight: bold; color: #ab47bc;">${funnel.liquidity_shortlist || 0}</div>
        </div>
        <div style="color: var(--text-dim, #848e9c); font-size: 11px;">➔</div>
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">5. Vào Setup</div>
          <div style="font-size: 14px; font-weight: bold; color: #26a69a;">${funnel.trade_setups || 0}</div>
        </div>
        <div style="color: var(--text-dim, #848e9c); font-size: 11px;">➔</div>
        <div style="text-align: center; flex: 1; min-width: 75px; padding: 4px; background: rgba(255,255,255,0.03); border-radius: 4px;">
          <div style="font-size: 10px; color: var(--text-dim, #848e9c);">6. Khớp Lệnh</div>
          <div style="font-size: 14px; font-weight: bold; color: #4caf50;">${funnel.executed_or_registered || 0}</div>
        </div>
      </div>
    </div>
  `;
}

function renderSetups(results, capital, funnel) {
  const container = document.getElementById("setupsContainer");
  if (!results || !results.length) {
    container.innerHTML = `${renderRejectionFunnel(funnel)}<div class="empty-box">Không có kết quả phân tích sóng.</div>`;
    return;
  }

  const funnelHtml = renderRejectionFunnel(funnel);
  const cardsHtml = results.map(r => {
    const sym = r.symbol;
    const price = r.current_price || 0.0;
    const wave = r.wave_signal || "TÍCH LŨY / CHƯA RÕ SÓNG";
    const shortS = (r.short_term_score || 50).toFixed(1);
    const medS = (r.medium_term_score || 50).toFixed(1);
    const conf = ((r.confluence_ratio || 0) * 100).toFixed(0);
    const crowd = r.crowd_hypothesis;
    const crowdHtml = crowd ? `<div style="margin-top:4px; font-size:12px; color: var(--accent-cyan, #00bcd4);">👁️ <strong>Shadow Crowd:</strong> ${crowd.market_regime_hypothesis || "NEUTRAL"} (${Math.round((crowd.evidence_strength || 0.5) * 100)}%)</div>` : "";

    if (!r.has_setup) {
      return `
        <div class="setup-card neutral">
          <div class="card-header-row">
            <div>
              <div class="coin-title">${sym}</div>
              <div class="coin-price">${price.toLocaleString()} USDT</div>
            </div>
            <span class="badge badge-neutral">CHỜ SÓNG</span>
          </div>
          <div class="wave-info-box">
            <div>🌊 <strong>Tín hiệu:</strong> ${wave}</div>
            <div style="margin-top:4px;">📊 <strong>Ngắn hạn:</strong> ${shortS}/100 | <strong>Trung hạn:</strong> ${medS}/100 | <strong>Đồng thuận:</strong> ${conf}%</div>
            ${crowdHtml}
          </div>
          <div style="color: var(--text-dim); font-size: 13px; text-align: center; padding: 12px 0;">
            ⏳ Chưa đủ điều kiện retest an toàn. Hệ thống tiếp tục quan sát nến đóng.
          </div>
        </div>
      `;
    }

    const side = r.side;
    const isLong = side === "LONG";
    const entry = r.entry;
    const entryLow = r.entry_low;
    const entryHigh = r.entry_high;
    const sl = r.stop_loss;
    const tp1 = r.take_profit_1;
    const tp2 = r.take_profit_2;
    const rr1 = (r.risk_reward_1 || 0).toFixed(2);
    const rr2 = r.risk_reward_2 ? r.risk_reward_2.toFixed(2) : null;
    const adjRr1 = r.funding_adjusted_rr1 ? r.funding_adjusted_rr1.toFixed(2) : null;
    const grade = r.grade || "B";
    const score = (r.score || 0).toFixed(1);
    const sizing = r.sizing || {};

    const slDist = entry ? (Math.abs(entry - sl) / entry * 100).toFixed(2) : "0.00";
    const tp1Dist = entry ? (Math.abs(tp1 - entry) / entry * 100).toFixed(2) : "0.00";
    const tp2Dist = (entry && tp2) ? (Math.abs(tp2 - entry) / entry * 100).toFixed(2) : "0.00";

    return `
      <div class="setup-card ${isLong ? "long" : "short"}">
        <div class="card-header-row">
          <div>
            <div class="coin-title">${sym}</div>
            <div class="coin-price">${price.toLocaleString()} USDT</div>
          </div>
          <div style="display:flex; gap:6px;">
            <span class="badge badge-grade">HẠNG ${grade} · ${score}đ</span>
            <span class="badge ${isLong ? "badge-long" : "badge-short"}">${isLong ? "🟢 LONG" : "🔴 SHORT"}</span>
          </div>
        </div>

        <div class="wave-info-box">
          <div>🌊 <strong>Sóng:</strong> ${wave}</div>
          <div style="margin-top:4px;">📊 <strong>Ngắn hạn:</strong> ${shortS}/100 | <strong>Trung hạn:</strong> ${medS}/100 | <strong>Đồng thuận:</strong> ${conf}%</div>
        </div>

        <div class="levels-grid">
          <div class="level-item" style="grid-column: span 2;">
            <div class="label">📍 VÙNG VÀO LỆNH (RETEST ZONE)</div>
            <div class="value" style="color: var(--accent-cyan);">${entryLow} — ${entryHigh} (Điểm chuẩn: ${entry})</div>
          </div>
          <div class="level-item">
            <div class="label">🛑 CẮT LỖ (SL) -${slDist}%</div>
            <div class="value val-red">${sl} <small style="font-size:10px; color:var(--text-dim);">[${(r.sl_basis || "ATR").toUpperCase()}]</small></div>
          </div>
          <div class="level-item">
            <div class="label">🎯 CHỐT LỜI 1 (TP1) +${tp1Dist}%</div>
            <div class="value val-green">${tp1} <small style="font-size:10px; color:var(--text-dim);">[R:R 1:${rr1}]</small></div>
          </div>
          ${tp2 ? `
          <div class="level-item" style="grid-column: span 2;">
            <div class="label">🎯 CHỐT LỜI 2 (TP2) +${tp2Dist}% ${adjRr1 ? `· R:R Funding: 1:${adjRr1}` : ""}</div>
            <div class="value val-green">${tp2} <small style="font-size:10px; color:var(--text-dim);">[R:R 1:${rr2}]</small></div>
          </div>` : ""}
        </div>

        ${sizing && sizing.notional_usdt ? `
        <div class="sizing-box">
          <div style="font-weight:600; color:var(--text-muted); margin-bottom:6px;">📦 ƯỚC TÍNH VỊ THẾ — CHƯA QUA GATE THỰC THI — VỐN ${capital} USDT (RỦI RO ƯỚC TÍNH: ${sizing.risk_usdt} USDT):</div>
          <div class="sizing-row">
            <span>Khối lượng Notional:</span>
            <span style="color:var(--text-main); font-weight:600;">${sizing.notional_usdt} USDT (${sizing.quantity} ${sym.split('/')[0]})</span>
          </div>
          <div class="sizing-row">
            <span>Đòn bẩy / Ký quỹ Margin:</span>
            <span style="color:var(--accent-cyan); font-weight:600;">${sizing.recommended_leverage}x / ${sizing.margin_required_usdt} USDT</span>
          </div>
        </div>` : ""}
      </div>
    `;
  }).join("");
}

async function triggerTrade() {
  const symbolsInput = document.getElementById("symbolsInput").value;

  showLoading("⚡ Đang quét sóng & kiểm tra điều kiện vào lệnh Paper tự động...");
  try {
    const res = await fetch("/api/trade", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols: symbolsInput })
    });
    const data = await res.json();
    hideLoading();

    if (data.status === "success") {
      renderSetups(data.wave_results, data.capital, data.rejection_funnel);
      updateKpis(data.portfolio);
      renderBoard(data.board);
      switchTab("tabPositions");
    } else {
      alert("Lỗi khi vào lệnh: " + (data.message || "Unknown error"));
    }
  } catch (err) {
    hideLoading();
    alert("Lỗi kết nối máy chủ: " + err);
  }
}

async function loadErrors() {
  const container = document.getElementById("errorsContainer");
  container.innerHTML = `<div class="empty-box">Đang tải lịch sử phân tích lỗi lệnh...</div>`;

  try {
    const res = await fetch("/api/errors?limit=15");
    const data = await res.json();

    if (!data.trades || !data.trades.length) {
      container.innerHTML = `<div class="empty-box">Chưa có lệnh nào đã đóng trong lịch sử để phân tích lỗi.</div>`;
      return;
    }

    container.innerHTML = data.trades.map(t => {
      const isWin = t.verdict && t.verdict.includes("THẮNG");
      const isLoss = t.verdict && t.verdict.includes("THUA");
      const netR = t.net_r ?? null;
      const netClass = netR >= 0 ? "val-green" : "val-red";
      const entryStr = t.entry != null ? Number(t.entry).toLocaleString() : "N/A";
      const exitStr = t.exit != null ? Number(t.exit).toLocaleString() : "N/A";

      return `
        <div class="error-card">
          <div class="error-header">
            <div>
              <strong style="font-size:16px;">${t.symbol}</strong> 
              <span class="badge ${t.side === "LONG" ? "badge-long" : "badge-short"}">${t.side}</span>
              <span style="margin-left:8px; font-size:12px; color:var(--text-dim); font-family:var(--font-mono);">Trạng thái: ${t.status}</span>
            </div>
            <div style="font-size:14px; font-weight:700;">${t.verdict}</div>
          </div>

          <div style="display:flex; flex-wrap:wrap; gap:16px; font-family:var(--font-mono); font-size:13px; margin-bottom:12px; background:rgba(0,0,0,0.2); padding:10px 14px; border-radius:8px;">
            <div>Entry: <strong>${entryStr}</strong></div>
            <div>Exit: <strong>${exitStr}</strong></div>
            <div>Net R: <strong class="${netClass}">${netR == null ? "N/A" : (netR >= 0 ? "+" : "") + netR.toFixed(2) + "R"}</strong></div>
            <div>Drawdown tối đa (MAE): <strong class="val-red">${t.mae_pct}%</strong></div>
            <div>Lãi tối đa từng đạt (MFE): <strong class="val-green">${t.mfe_pct}%</strong></div>
            <div>Thời gian giữ: <strong>${t.holding_bars} nến</strong></div>
          </div>

          <div class="diagnosis-box">
            <strong>💡 Nhận xét nguyên nhân:</strong> ${t.diagnosis}
          </div>

          <div class="recommend-box">
            <strong>🎯 Khuyến nghị cải thiện:</strong> ${t.recommendation}
          </div>
        </div>
      `;
    }).join("");
  } catch (err) {
    container.innerHTML = `<div class="empty-box" style="color:var(--accent-red)">Lỗi khi tải phân tích: ${err}</div>`;
  }
}

async function triggerLearn() {
  showLoading("🧠 Đang gán nhãn thực tế & cập nhật trọng số mô hình...");
  try {
    const res = await fetch("/api/learn", { method: "POST" });
    const data = await res.json();
    hideLoading();

    const output = document.getElementById("learnOutput");
    if (data.status === "success" && data.learning) {
      const resData = data.learning.resolution || {};
      const maint = data.learning.maintenance || {};
      const job = maint.job || {};
      const jobRes = job.result || {};

      output.className = "";
      output.style.textAlign = "left";
      output.style.padding = "16px";
      output.style.background = "rgba(0,0,0,0.25)";
      output.style.borderRadius = "8px";
      output.style.fontFamily = "var(--font-mono)";
      output.style.fontSize = "13px";

      output.innerHTML = `
        <div style="color:var(--accent-cyan); font-weight:700; margin-bottom:8px;">✅ HOÀN TẤT CHU KỲ HỌC TẬP TỰ THÍCH ỨNG:</div>
        <div>- Nhãn mới được phân giải (New Labels): <strong>${resData.new_labels || 0}</strong></div>
        <div>- Mẫu kiểm tra (Inspected): <strong>${resData.inspected || 0}</strong> (Shadow rejected: ${resData.rejected_inspected || 0})</div>
        <div>- Quarantined: <strong>${resData.quarantined || 0}</strong></div>
        <div>- Shadow Model Governance: <strong>${maint.status === "disabled" ? "disabled" : (jobRes.status || "idle")}</strong> (Promoted: ${jobRes.promoted || false})</div>
        ${jobRes.decision_reason ? `<div>- Lý do đánh giá: <em>${jobRes.decision_reason}</em></div>` : ""}
        <div style="margin-top:10px; color:var(--accent-green);">Chỉ kết quả phân giải và trạng thái tác vụ đã được xác nhận; chưa thể kết luận hiệu quả giao dịch được cải thiện.</div>
      `;
      switchTab("tabLearn");
    } else {
      alert("Lỗi kích hoạt học tập: " + (data.message || "Unknown"));
    }
  } catch (err) {
    hideLoading();
    alert("Lỗi kết nối máy chủ: " + err);
  }
}

/* ==========================================================================
   LIVE REAL-TIME PRICE STREAMING & MATCHING
   ========================================================================== */
let lastLiveQuotes = {};

async function loadLivePrices() {
  try {
    const res = await fetch("/api/live_prices");
    if (!res.ok) return;
    const data = await res.json();
    if (data.status !== "success" || !data.prices) return;

    const prices = data.prices;
    const container = document.getElementById("liveTickerGrid");
    const statusInfo = document.getElementById("liveStreamStatus");
    if (statusInfo) {
      statusInfo.textContent = `🟢 Luồng Giá Live: Kết nối OK (${new Date().toLocaleTimeString()})`;
    }

    const focusList = data.focus_symbols || ["BTC/USDT", "ETH/USDT", "SOL/USDT", "PAXG/USDT"];

    let html = "";
    for (const sym of focusList) {
      const canonical = sym.toUpperCase();
      const base = canonical.split("/")[0];
      const quote = (
        prices[canonical] ||
        prices[`${base}USDT`] ||
        prices[base] ||
        (base === "XAU" ? (prices["PAXG/USDT"] || prices["PAXGUSDT"]) : null) ||
        (base === "PAXG" ? (prices["PAXG/USDT"] || prices["PAXGUSDT"]) : null)
      );

      const currentPrice = quote ? quote.price : null;
      const lastQuote = lastLiveQuotes[canonical];
      const prevPrice = lastQuote ? lastQuote.price : null;

      let tickClass = "";
      if (currentPrice !== null && prevPrice !== null) {
        if (currentPrice > prevPrice) tickClass = "tick-up";
        else if (currentPrice < prevPrice) tickClass = "tick-down";
      }

      const displayPrice = currentPrice !== null
        ? currentPrice.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })
        : "---";
      const source = quote ? (quote.source || "live") : "connecting...";
      const timeStr = quote ? new Date(quote.event_ms || quote.time_ms).toLocaleTimeString() : "--:--:--";
      const goldBadge = (base === "PAXG" || base === "XAU") ? "🥇 VÀNG" : "";

      html += `
        <div class="live-ticker-card" id="card-${base}">
          <div class="live-ticker-top">
            <span class="live-ticker-sym">${canonical} ${goldBadge ? `<span style="font-size:11px;color:var(--accent-amber)">${goldBadge}</span>` : ""}</span>
            <span class="live-ticker-source">${source}</span>
          </div>
          <div class="live-ticker-price ${tickClass}" id="price-${base}">$${displayPrice}</div>
          <div class="live-ticker-time">Thời điểm tick: ${timeStr}</div>
        </div>
      `;

      if (quote) {
        lastLiveQuotes[canonical] = quote;
      }
    }

    if (container && html) {
      container.innerHTML = html;
    }

    // Nếu có khớp lệnh theo giá live (Entry fill hoặc TP/SL exit), tự động cập nhật PnL
    if (data.matching && (data.matching.filled > 0 || data.matching.exited > 0)) {
      console.log("⚡ Khớp lệnh Live thời gian thực:", data.matching);
      loadPnl();
    }
  } catch (err) {
    console.debug("Lỗi cập nhật giá live:", err);
  }
}

async function saveFocusSymbols() {
  const input = document.getElementById("symbolsInput");
  if (!input) return;
  const raw = input.value.trim();
  if (!raw) {
    alert("Vui lòng nhập ít nhất một đồng coin.");
    return;
  }
  try {
    const res = await fetch("/api/focus_symbols", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols: raw }),
    });
    const data = await res.json();
    if (data.status === "success") {
      alert(`✅ Đã lưu danh sách coin trọng tâm: ${data.symbols.join(", ")}`);
      loadLivePrices();
    } else {
      alert("Lỗi: " + (data.message || "Không lưu được"));
    }
  } catch (err) {
    alert("Lỗi kết nối máy chủ: " + err);
  }
}

async function loadFocusSymbols() {
  try {
    const res = await fetch("/api/focus_symbols");
    const data = await res.json();
    if (data.status === "success" && data.symbols && data.symbols.length > 0) {
      const input = document.getElementById("symbolsInput");
      if (input && !input.value) {
        input.value = data.symbols.join(", ");
      }
    }
  } catch (err) {
    console.debug("Lỗi tải focus symbols:", err);
  }
}

/* ==========================================================================
   AUTO SCALP CLIENT FUNCTIONS
   ========================================================================== */

async function toggleAutoScalp() {
  const checkbox = document.getElementById("autoScalpToggle");
  const isEnabled = checkbox.checked;
  try {
    const res = await fetch("/api/auto_scalp/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: isEnabled }),
    });
    const data = await res.json();
    if (data.status === "success") {
      updateAutoScalpUI(data.running);
    } else {
      checkbox.checked = !isEnabled;
      alert("Lỗi bật/tắt Auto-Scalp: " + (data.message || "Unknown error"));
    }
  } catch (err) {
    checkbox.checked = !isEnabled;
    console.error("Lỗi toggle auto scalp:", err);
  }
}

function updateAutoScalpUI(running) {
  const checkbox = document.getElementById("autoScalpToggle");
  const label = document.getElementById("autoScalpStateLabel");
  if (checkbox) checkbox.checked = !!running;
  if (label) {
    label.textContent = running ? "RUNNING" : "OFF";
    label.className = "switch-status-text " + (running ? "active" : "inactive");
  }
}

function marketText(value) {
  return String(value ?? "—").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
}

function renderMarketObservations(data) {
  const rows = data.rows || [];
  const body = document.getElementById("marketObservationRows");
  if (body) body.innerHTML = rows.length ? rows.map(row => {
    const q = row.data_quality || {}, t = row.trend_strength || {}, c = row.crowding || {};
    const age = q.data_freshness_seconds == null ? "không rõ tuổi" : `${q.data_freshness_seconds}s`;
    return `<tr><td>${marketText(row.symbol)} / ${marketText(row.timeframe)}</td>` +
      `<td>${marketText(t.trend_direction)} · ${marketText(row.market_regime_hypothesis)}</td>` +
      `<td>${marketText(c.crowding_state)} · ${marketText(t.distance_from_ema20_atr)} ATR</td>` +
      `<td>${q.is_stale ? "CŨ / KHÔNG DÙNG" : "Nến đã đóng"} · ${marketText(age)}<br>Thiếu: ${marketText((q.missing_fields || []).join(", ") || "không")}</td></tr>`;
  }).join("") : '<tr><td colspan="4">Chưa có quan sát hợp lệ. Hãy quét Scalp.</td></tr>';
  const summary = document.getElementById("marketObservationSummary");
  if (summary) summary.textContent = `${rows.length} coin · giả thuyết từ giá/volume. Funding/OI được quan sát riêng bên dưới; chưa điều chỉnh lệnh hoặc dùng để huấn luyện.`;
  renderDerivativeObservations(data.derivatives || {});
}

function renderDerivativeObservations(data) {
  const el = document.getElementById("derivativeObserverState");
  if (el) el.textContent = (data.configured_enabled === false ? "OFF · snapshot lưu trước đó · " : "") + `Observer: ${data.state || "chưa bật"}` +
    (data.heartbeat_stale ? " · heartbeat cũ / chưa có" : "") +
    (data.error ? ` · lỗi ${data.error}` : "");
  const body = document.getElementById("derivativeObservationRows");
  if (!body) return;
  const fmt = (v, digits=2) => typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "—";
  const qualityText = q => `${q?.status || "missing"} · ${q?.age_seconds == null ? "không rõ tuổi" : q.age_seconds + "s"}`;
  body.innerHTML = (data.rows || []).map(row => {
    const f = row.funding || {}, oi = row.open_interest || {};
    const window = oi.window_ms == null ? "—" : `${fmt(oi.window_ms/60000)} phút`;
    return `<tr><td>${marketText(row.symbol)}</td>` +
      `<td>${f.rate == null ? "—" : fmt(f.rate*100, 4) + "%"} / ${fmt(f.interval_hours)}h (${marketText(f.interval_source)})</td>` +
      `<td>${fmt(oi.oi)} ${marketText(oi.unit)}</td>` +
      `<td>${oi.change_usable ? fmt(oi.oi_change_pct) + "%" : "không dùng"} / ${marketText(window)}</td>` +
      `<td>Funding: ${marketText(qualityText(f.data_quality))}<br>OI: ${marketText(qualityText(oi.data_quality))} · ${marketText(oi.quality)}</td></tr>`;
  }).join("") || '<tr><td colspan="5">Chưa có dữ liệu phái sinh. Observer mặc định tắt.</td></tr>';
}

function renderExecutionMetrics(metrics) {
  const recording = metrics.recording || {};
  const el = document.getElementById("executionRecordingState");
  const old = !metrics.recorded_at_ms || Date.now() - metrics.recorded_at_ms > 10000;
  if (el) el.textContent = (old ? "Trạng thái cũ / chưa có heartbeat · " : "") + `Ghi replay: ${recording.state || "chưa có worker"} · ${recording.steps || 0} bước` +
    (recording.session ? ` · phiên ${recording.session}` : "") +
    (recording.error ? ` · ${recording.error} · đang chặn lệnh mới` : "");
  const timing = (metrics.timings || {}).event_to_commit_ms || {};
  const latency = document.getElementById("executionLatencyState");
  if (latency) latency.textContent = timing.count ?
    `Event → commit: p50 ${timing.p50} ms · p95 ${timing.p95} ms · p99 ${timing.p99} ms (${timing.count} mẫu). Lần quote: ${new Date(metrics.last_quote_ms).toLocaleString()}` : "Độ trễ: chưa có mẫu đo.";
}

async function loadMarketObservations() {
  try {
    const res = await fetch("/api/market_observations");
    if (!res.ok) throw new Error("Observation unavailable");
    renderMarketObservations(await res.json());
  } catch (_) {
    const el = document.getElementById("marketObservationSummary");
    if (el) el.textContent = "Không tải được quan sát; bảng trước đó có thể đã cũ.";
  }
}

async function loadScalpStatus() {
  try {
    const res = await fetch("/api/scalp_status");
    const data = await res.json();
    if (data.status === "success") {
      const state = data.auto_scalp || {};
      updateAutoScalpUI(state.running);

      const cyclesEl = document.getElementById("scalpCyclesText");
      if (cyclesEl) {
        cyclesEl.textContent = `Chu kỳ: ${state.cycles_completed || 0} vòng`;
      }
      const lastRunEl = document.getElementById("scalpLastRunText");
      if (lastRunEl) {
        const lastRunTime = state.last_run ? new Date(state.last_run).toLocaleTimeString() : "Chưa chạy";
        lastRunEl.textContent = `Lần quét: ${lastRunTime}`;
      }

      renderScalpPositions(data.scalp_open_positions || []);
      renderExecutionMetrics(data.execution_metrics || {});
      await loadMarketObservations();
    }
  } catch (err) {
    console.debug("Lỗi tải scalp status:", err);
  }
}

async function triggerScanScalp(execute) {
  const symbolsInput = document.getElementById("symbolsInput").value;
  showLoading(execute ? "⚡ Đang quét & Tự động vào lệnh Scalp 5m/1m..." : "⚡ Đang phân tích sóng ngắn Scalp, FVG & VWAP...");
  try {
    const res = await fetch("/api/scan_scalp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols: symbolsInput, execute: execute }),
    });
    const data = await res.json();
    hideLoading();

    if (data.status === "success") {
      renderScalpSetups(data.scalp_results || []);
      if (execute) {
        if (data.portfolio) updateKpis(data.portfolio);
        if (data.board) renderBoard(data.board);
        loadScalpStatus();
      }
      switchTab("tabScalp");
    } else {
      alert("Lỗi phân tích Scalp: " + (data.message || "Unknown error"));
    }
  } catch (err) {
    hideLoading();
    alert("Lỗi kết nối máy chủ: " + err);
  }
}

function renderScalpSetups(results) {
  const container = document.getElementById("scalpSetupsContainer");
  if (!container) return;

  if (!results || results.length === 0) {
    container.innerHTML = `<div class="empty-box">Không phát hiện tín hiệu Scalp nào đủ tiêu chuẩn phân bổ (FVG, VWAP deviation hoặc Elder screen không thỏa mãn).</div>`;
    return;
  }

  container.innerHTML = results.map(r => {
    const sym = r.symbol;
    const side = r.side;
    const isLong = side === "LONG";
    const price = r.current_price || 0;
    const score = (r.confidence * 100).toFixed(1);
    const grade = r.grade || "B";
    const plan = r.trade_plan || {};
    const entry = plan.entry || price;
    const entryLow = plan.entry_low || entry;
    const entryHigh = plan.entry_high || entry;
    const sl = plan.stop_loss || 0;
    const tp1 = plan.take_profit_1 || 0;
    const tp2 = plan.take_profit_2 || 0;
    const rr1 = plan.risk_reward_1 || 0;
    const rr2 = plan.risk_reward_2 || 0;
    const fvg = r.fvg_zone;
    const vwapDev = r.vwap_deviation != null ? r.vwap_deviation.toFixed(2) : "0.00";
    const confFactors = (r.confluence_factors || []).map(f => `<span class="badge" style="background:rgba(255,255,255,0.06); color:var(--text-muted); font-size:10px;">${f}</span>`).join(" ");

    const slDist = entry ? (Math.abs(entry - sl) / entry * 100).toFixed(2) : "0.00";
    const tp1Dist = entry ? (Math.abs(tp1 - entry) / entry * 100).toFixed(2) : "0.00";

    return `
      <div class="setup-card ${isLong ? "long" : "short"}">
        <div class="card-header-row">
          <div>
            <div class="coin-title">${sym} <span class="badge" style="font-size:10px; background:rgba(0,242,254,0.15); color:var(--accent-cyan);">M5 SCALP</span></div>
            <div class="coin-price">${price.toLocaleString()} USDT</div>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <span class="badge badge-grade">HẠNG ${grade} · ${score}đ</span>
            <span class="badge ${isLong ? "badge-long" : "badge-short"}">${isLong ? "🟢 LONG" : "🔴 SHORT"}</span>
          </div>
        </div>

        <div style="margin: 8px 0; display:flex; gap:6px; flex-wrap:wrap;">
          ${fvg ? `<span class="badge-fvg">📦 FVG: ${fvg.bottom} - ${fvg.top}</span>` : ""}
          <span class="badge-vwap">📈 VWAP Dev: ${vwapDev}σ</span>

        </div>

        <div style="margin-bottom:8px; display:flex; gap:4px; flex-wrap:wrap;">
          ${confFactors}
        </div>

        <div class="levels-grid">
          <div class="level-item" style="grid-column: span 2;">
            <div class="label">📍 VÙNG RETEST M5 (SCALP ENTRY)</div>
            <div class="value" style="color: var(--accent-cyan);">${entryLow} — ${entryHigh} (Chuẩn: ${entry})</div>
          </div>
          <div class="level-item">
            <div class="label">🛑 SL SCALP -${slDist}%</div>
            <div class="value val-red">${sl}</div>
          </div>
          <div class="level-item">
            <div class="label">🎯 TP1 SCALP +${tp1Dist}%</div>
            <div class="value val-green">${tp1} <small style="font-size:10px;">[1:${rr1}]</small></div>
          </div>
          ${tp2 ? `
          <div class="level-item" style="grid-column: span 2;">
            <div class="label">🎯 TP2 RUNNER</div>
            <div class="value val-green">${tp2} <small style="font-size:10px;">[1:${rr2}]</small></div>
          </div>` : ""}
        </div>
      </div>
    `;
  }).join("");
}

function renderScalpPositions(positions) {
  const tbody = document.getElementById("scalpPositionsTbody");
  if (!tbody) return;

  if (!positions || positions.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-box">Chưa có vị thế Scalp nào đang mở.</td></tr>`;
    return;
  }

  tbody.innerHTML = positions.map(p => {
    const isLong = p.side === "LONG";
    const pnlVal = p.unrealized_pnl || 0;
    const pnlPct = p.pnl_pct || 0;
    const pnlClass = pnlVal >= 0 ? "val-green" : "val-red";
    const pnlSign = pnlVal >= 0 ? "+" : "";
    const avgEntry = p.entry_price;

    return `
      <tr>
        <td style="font-weight:700;">${p.symbol}</td>
        <td><span class="badge" style="font-size:10px; background:rgba(0,242,254,0.15); color:var(--accent-cyan);">SCALP M5</span></td>
        <td><span class="badge ${isLong ? "badge-long" : "badge-short"}">${isLong ? "🟢 LONG" : "🔴 SHORT"}</span></td>

        <td style="font-family:var(--font-mono);">${avgEntry.toLocaleString()}</td>
        <td style="font-family:var(--font-mono); font-weight:600;">${(p.mark_price || avgEntry).toLocaleString()}</td>
        <td class="${pnlClass}" style="font-family:var(--font-mono); font-weight:700;">${pnlSign}${pnlPct.toFixed(2)}%</td>
        <td class="val-red" style="font-family:var(--font-mono);">${p.stop_loss}</td>
        <td class="val-green" style="font-family:var(--font-mono);">${p.take_profit_1} ${p.take_profit_2 ? `/ ${p.take_profit_2}` : ""}</td>
      </tr>
    `;
  }).join("");
}

// Khởi chạy khi load trang
document.addEventListener("DOMContentLoaded", () => {
  loadStatus();
  loadFocusSymbols();
  loadPnl();
  loadScalpStatus();
  loadLivePrices();
  // Polling giá live mỗi 1.5 giây để theo dõi realtime
  setInterval(loadLivePrices, 1500);
  // Polling trạng thái auto scalp mỗi 3 giây
  setInterval(loadScalpStatus, 3000);
});
