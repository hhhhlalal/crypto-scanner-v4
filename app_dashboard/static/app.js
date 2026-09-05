"use strict";

const state = {
  refreshMs: 5000,
  timer: null,
  loading: false,
  auto: true,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function number(value, digits = 2) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "--";
  return new Intl.NumberFormat("vi-VN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(parsed);
}

function integer(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? new Intl.NumberFormat("vi-VN").format(parsed) : "--";
}

function money(value, signed = false) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "--";
  const prefix = signed && parsed > 0 ? "+" : "";
  return `${prefix}${number(parsed, 2)} USDT`;
}

function percent(value, digits = 2, signed = false) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "--";
  const prefix = signed && parsed > 0 ? "+" : "";
  return `${prefix}${number(parsed, digits)}%`;
}

function rMultiple(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "--";
  return `${parsed > 0 ? "+" : ""}${number(parsed, 2)}R`;
}

function price(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "--";
  if (Math.abs(parsed) >= 1000) return number(parsed, 2);
  if (Math.abs(parsed) >= 1) return number(parsed, 4).replace(/([,.]\d*?)0+$/, "$1").replace(/[,.]$/, "");
  if (Math.abs(parsed) >= 0.01) return number(parsed, 6).replace(/([,.]\d*?)0+$/, "$1").replace(/[,.]$/, "");
  return number(parsed, 8).replace(/([,.]\d*?)0+$/, "$1").replace(/[,.]$/, "");
}

function tone(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed === 0) return "muted";
  return parsed > 0 ? "positive" : "negative";
}

function localTime(value) {
  if (!value) return "--";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "--";
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit", month: "2-digit", year: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).format(date);
}

function relativeTime(milliseconds) {
  const parsed = Number(milliseconds);
  if (!Number.isFinite(parsed)) return "--";
  const seconds = Math.max(0, Math.round((Date.now() - parsed) / 1000));
  if (seconds < 60) return `${seconds} giây trước`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} phút trước`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} giờ trước`;
  return `${Math.floor(seconds / 86400)} ngày trước`;
}

function symbolName(value) {
  return String(value || "--").split(":", 1)[0];
}

function setText(selector, value, className = "") {
  const node = $(selector);
  if (!node) return;
  node.textContent = value;
  node.classList.remove("positive", "negative", "warning", "muted");
  if (className) node.classList.add(className);
}

function emptyRow(columns, message) {
  return `<tr><td class="empty-cell" colspan="${columns}">${escapeHtml(message)}</td></tr>`;
}

function renderMetrics(data) {
  const account = data.account || {};
  const board = data.board || {};
  const equity = Number(account.equity_usdt);
  const totalPnl = Number(account.total_pnl_usdt);
  const drawdown = Number(account.current_drawdown_pct);
  const waiting = board.waiting || [];

  setText("#metric-equity", money(equity));
  setText("#metric-equity-note", `Vốn đầu ${money(account.initial_balance_usdt)}`);
  setText("#metric-pnl", money(totalPnl, true), tone(totalPnl));
  setText("#metric-return", percent(account.total_return_pct, 2, true), tone(account.total_return_pct));
  setText("#metric-open", integer(Number(board.long_open_total || 0) + Number(board.short_open_total || 0)));
  setText("#metric-open-note", `Long ${integer(board.long_open_total || 0)} · Short ${integer(board.short_open_total || 0)}`);
  setText("#metric-waiting", integer(board.waiting_total || 0));
  setText("#metric-waiting-note", `Đang trong vùng entry: ${waiting.filter((item) => item.entry_zone_position === "IN_ZONE").length}`);
  setText("#metric-drawdown", percent(drawdown), drawdown < 0 ? "negative" : "muted");
  setText("#metric-margin", `Margin dùng ${money(account.reserved_margin_usdt)}`);
}

function renderEquityChart(data) {
  const account = data.account || {};
  const history = Array.from(data.history || []).reverse();
  const values = [Number(account.initial_balance_usdt), ...history.map((row) => Number(row.balance_after_usdt))]
    .filter(Number.isFinite);
  const svg = $("#equity-chart");
  const line = svg.querySelector(".chart-line");
  const area = svg.querySelector(".chart-area");
  const empty = $("#equity-chart-empty");
  if (values.length < 2) {
    line.setAttribute("d", "");
    area.setAttribute("d", "");
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  const width = 640;
  const height = 120;
  const pad = 8;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = max - min || 1;
  const points = values.map((value, index) => {
    const x = pad + (index / Math.max(1, values.length - 1)) * (width - pad * 2);
    const y = height - pad - ((value - min) / range) * (height - pad * 2);
    return [x, y];
  });
  const path = points.map(([x, y], index) => `${index ? "L" : "M"}${x.toFixed(2)},${y.toFixed(2)}`).join(" ");
  line.setAttribute("d", path);
  area.setAttribute("d", `${path} L${points.at(-1)[0].toFixed(2)},${height} L${points[0][0].toFixed(2)},${height} Z`);
}

function renderAccount(data) {
  const account = data.account || {};
  setText("#account-id", account.account_id || "paper account");
  setText("#account-balance", money(account.realized_balance_usdt));
  setText("#account-unrealized", money(account.unrealized_pnl_usdt, true), tone(account.unrealized_pnl_usdt));
  setText("#account-free", money(account.free_balance_usdt));
  setText(
    "#account-discipline",
    `Risk tại SL ≤ ${percent(account.risk_per_trade_pct)} balance · Margin/lệnh ≤ ${percent(account.max_margin_per_trade_pct)} balance · Thắng/Thua ${integer(account.winning_positions || 0)}/${integer(account.losing_positions || 0)}`,
  );
  renderEquityChart(data);
}

function renderLearning(data) {
  const learning = data.learning || {};
  const model = learning.last_model_run;
  setText("#health-bars", integer(learning.bars));
  setText("#health-labeled", `${integer(learning.labeled)} / ${integer(learning.samples)}`);
  setText("#health-pending", integer(learning.pending));
  setText("#health-funding", percent(learning.funding_coverage_pct));
  setText("#health-days", learning.training_days == null ? "--" : `${number(learning.training_days, 1)} ngày`);
  setText("#health-auc", model?.auc == null ? "--" : number(model.auc, 4));
  if (!model) {
    setText("#model-state", "Chưa train", "warning");
    setText("#model-note", "Chưa có lần train nào được ghi nhận.");
    return;
  }
  const promoted = Boolean(model.promoted);
  setText("#model-state", promoted ? "Đã promote" : "Candidate", promoted ? "positive" : "warning");
  const metrics = [
    `Run ${String(model.run_id || "--").slice(0, 8)}`,
    `${integer(model.sample_count)} samples`,
    `AUC ${model.auc == null ? "--" : number(model.auc, 4)}`,
    `PF ${model.portfolio_profit_factor == null ? "--" : number(model.portfolio_profit_factor, 3)}`,
    model.decision_reason || "chưa có quyết định",
  ];
  setText("#model-note", metrics.join(" · "));
}

function positionRows(items, side) {
  if (!items.length) return emptyRow(5, `Chưa có vị thế ${side.toLowerCase()} đang mở.`);
  return items.map((item) => {
    const pnl = Number(item.pnl_pct);
    const accountPnl = Number(item.account_unrealized_pnl_usdt);
    const stale = item.mark_stale ? " · giá cũ" : "";
    return `<tr data-trade-id="${escapeHtml(item.paper_trade_id)}" tabindex="0" aria-label="Xem timeline ${escapeHtml(symbolName(item.symbol))}">
      <td><strong>${escapeHtml(symbolName(item.symbol))}</strong><small><span class="tag ${side === "LONG" ? "tag-long" : "tag-short"}">${side}</span> · ${escapeHtml(item.status || "OPEN")}</small></td>
      <td class="number"><strong>${price(item.entry_price)} → ${price(item.mark_price)}</strong><small>${escapeHtml(item.mark_source || "mark")}${escapeHtml(stale)}</small></td>
      <td><strong class="${tone(pnl)}">${percent(pnl, 2, true)}</strong><small>${rMultiple(item.net_r_estimate)} net~</small></td>
      <td class="number"><strong>${price(item.take_profit_1)} / ${price(item.active_stop)}</strong><small>TP còn ${percent(item.distance_to_tp1_pct, 2, true)} · SL ${percent(item.distance_to_stop_pct, 2, true)}</small></td>
      <td><strong class="${tone(accountPnl)}">${money(accountPnl, true)}</strong><small>${money(item.account_margin_usdt)} @${number(item.account_max_leverage, 1)}x</small></td>
    </tr>`;
  }).join("");
}

function renderPositions(data) {
  const board = data.board || {};
  const longs = board.long_positions || [];
  const shorts = board.short_positions || [];
  $("#long-positions").innerHTML = positionRows(longs, "LONG");
  $("#short-positions").innerHTML = positionRows(shorts, "SHORT");
  setText("#long-count", `${integer(board.long_open_total || 0)} lệnh`);
  setText("#short-count", `${integer(board.short_open_total || 0)} lệnh`);
}

function renderWaiting(data) {
  const board = data.board || {};
  const items = board.waiting || [];
  setText("#waiting-count", `${integer(board.waiting_total || 0)} setup`);
  if (!items.length) {
    $("#waiting-setups").innerHTML = emptyRow(7, "Chưa có setup đang chờ entry.");
    return;
  }
  $("#waiting-setups").innerHTML = items.map((item) => {
    const inZone = item.entry_zone_position === "IN_ZONE";
    const side = item.side === "SHORT" ? "SHORT" : "LONG";
    return `<tr data-trade-id="${escapeHtml(item.paper_trade_id)}" tabindex="0" aria-label="Xem timeline ${escapeHtml(symbolName(item.symbol))}">
      <td><strong>${escapeHtml(symbolName(item.symbol))}</strong><small><span class="tag ${side === "LONG" ? "tag-long" : "tag-short"}">${side}</span> · hạng ${escapeHtml(item.setup_grade || "--")}</small></td>
      <td><span class="tag ${inZone ? "tag-zone" : "tag-wait"}">${inZone ? "TRONG VÙNG" : escapeHtml(item.status || "WAIT")}</span></td>
      <td class="number"><strong>${price(item.mark_price)}</strong><small>${escapeHtml(item.mark_source || "mark")}${item.mark_stale ? " · giá cũ" : ""}</small></td>
      <td class="number"><strong>${price(item.entry_low)} – ${price(item.entry_high)}</strong><small>kế hoạch ${price(item.planned_entry)}</small></td>
      <td class="number ${inZone ? "positive" : "warning"}">${percent(item.entry_distance_pct)}</td>
      <td>${integer(item.entry_bars_remaining)} nến</td>
      <td class="number">${item.funding_rate == null ? "--" : percent(Number(item.funding_rate) * 100, 4, true)}</td>
    </tr>`;
  }).join("");
}

function eventLabel(type) {
  const labels = {
    SIGNAL_CREATED: "Setup được ghi nhận",
    ENTRY_TOUCHED: "Đã chạm vùng entry",
    ENTRY_FILLED: "Entry đã khớp",
    PARTIAL_TP: "Đã chốt một phần",
    TP1: "Đã đạt TP1",
    SL: "Đã chạm SL",
    SL_CONSERVATIVE: "Đóng SL bảo thủ",
    SL_AFTER_PARTIAL: "SL sau chốt một phần",
    BREAKEVEN: "Đóng hòa vốn",
    BREAKEVEN_AFTER_PARTIAL: "Hòa vốn sau chốt một phần",
    NO_FILL_EXPIRED: "Hết hạn, không khớp",
    NO_CONFIRMATION_EXPIRED: "Hết hạn xác nhận",
    TIME_STOP: "Đóng do hết thời gian",
    TIME_STOP_AFTER_PARTIAL: "Time-stop sau chốt một phần",
  };
  return labels[String(type || "").toUpperCase()] || String(type || "Sự kiện").replaceAll("_", " ");
}

function eventItems(events) {
  if (!events.length) return `<li><strong>Chưa có sự kiện</strong><p>Lifecycle mới sẽ xuất hiện tại đây.</p></li>`;
  return events.map((event) => {
    const detail = [
      event.symbol ? `${symbolName(event.symbol)} ${event.side || ""}` : "",
      event.price != null ? `giá ${price(event.price)}` : "",
      event.r_multiple != null ? rMultiple(event.r_multiple) : "",
      event.account_net_pnl_usdt != null ? money(event.account_net_pnl_usdt, true) : "",
      relativeTime(event.event_time_ms),
    ].filter(Boolean).join(" · ");
    return `<li><strong>${escapeHtml(eventLabel(event.event_type))}</strong><p>${escapeHtml(detail)}</p></li>`;
  }).join("");
}

function renderEvents(data) {
  $("#recent-events").innerHTML = eventItems(data.board?.recent_events || []);
}

function renderPerformance(data) {
  const tracker = data.tracker || {};
  setText("#rate-fill", percent(tracker.fill_rate_pct));
  setText("#rate-tp", percent(tracker.tp_rate_after_fill_pct), Number(tracker.tp_rate_after_fill_pct) >= 50 ? "positive" : "warning");
  setText("#rate-sl", percent(tracker.sl_rate_after_fill_pct), Number(tracker.sl_rate_after_fill_pct) > 50 ? "negative" : "muted");
  const infinitePf = tracker.profit_factor_net_r === "inf";
  setText("#rate-pf", infinitePf ? "∞" : number(tracker.profit_factor_net_r, 3), infinitePf || Number(tracker.profit_factor_net_r) >= 1 ? "positive" : "negative");
  const long = tracker.by_side?.LONG || {};
  const short = tracker.by_side?.SHORT || {};
  setText("#long-performance", `${integer(long.filled)} khớp · TP ${integer(long.tp)} · SL ${integer(long.sl)} · hit ${percent(long.tp_rate_after_fill_pct)}`);
  setText("#short-performance", `${integer(short.filled)} khớp · TP ${integer(short.tp)} · SL ${integer(short.sl)} · hit ${percent(short.tp_rate_after_fill_pct)}`);
}

function renderHistory(data) {
  const rows = data.history || [];
  setText("#history-count", `${integer(rows.length)} lệnh`);
  if (!rows.length) {
    $("#trade-history").innerHTML = emptyRow(8, "Chưa có lệnh paper nào được đóng trong tài khoản này.");
    return;
  }
  $("#trade-history").innerHTML = rows.map((row) => {
    const pnl = Number(row.net_pnl_usdt);
    const side = row.side === "SHORT" ? "SHORT" : "LONG";
    return `<tr data-trade-id="${escapeHtml(row.paper_trade_id)}" tabindex="0" aria-label="Xem timeline ${escapeHtml(symbolName(row.symbol))}">
      <td><strong>${escapeHtml(localTime(row.closed_at_utc || row.closed_at_ms))}</strong><small>${escapeHtml(relativeTime(row.closed_at_ms))}</small></td>
      <td><strong>${escapeHtml(symbolName(row.symbol))}</strong></td>
      <td><span class="tag ${side === "LONG" ? "tag-long" : "tag-short"}">${side}</span></td>
      <td>${escapeHtml(row.tracker_exit_status || "--")}</td>
      <td class="number">${price(row.entry_price)} → ${price(row.exit_price)}</td>
      <td class="number ${tone(row.net_r)}">${rMultiple(row.net_r)}</td>
      <td class="number ${tone(pnl)}"><strong>${money(pnl, true)}</strong></td>
      <td class="number">${money(row.balance_after_usdt)}</td>
    </tr>`;
  }).join("");
}

function render(data) {
  renderMetrics(data);
  renderAccount(data);
  renderLearning(data);
  renderPositions(data);
  renderWaiting(data);
  renderPerformance(data);
  renderEvents(data);
  renderHistory(data);
  setText("#last-updated", localTime(data.generated_at_utc || data.generated_at_ms));
  if (Number(data.refresh_seconds) >= 1) state.refreshMs = Number(data.refresh_seconds) * 1000;
}

function setConnection(mode, text) {
  const pill = $("#connection-pill");
  pill.classList.remove("is-live", "is-error", "is-loading");
  pill.classList.add(`is-${mode}`);
  pill.querySelector("span").textContent = text;
}

function schedule() {
  clearTimeout(state.timer);
  if (state.auto) state.timer = setTimeout(() => loadDashboard(false), state.refreshMs);
}

async function loadDashboard(fresh = false) {
  if (state.loading) return;
  state.loading = true;
  setConnection("loading", "Đang cập nhật");
  $("#refresh-button").disabled = true;
  try {
    const response = await fetch(`/api/v1/dashboard${fresh ? "?fresh=1" : ""}`, {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
    const data = await response.json();
    render(data);
    $("#error-banner").hidden = true;
    setConnection("live", "Đang hoạt động");
    $("#live-region").textContent = "Dashboard đã cập nhật";
  } catch (error) {
    const banner = $("#error-banner");
    banner.textContent = `Không thể cập nhật dashboard: ${error.message}`;
    banner.hidden = false;
    setConnection("error", "Mất kết nối");
  } finally {
    state.loading = false;
    $("#refresh-button").disabled = false;
    schedule();
  }
}

async function showTradeEvents(tradeId) {
  if (!tradeId) return;
  const dialog = $("#event-dialog");
  setText("#dialog-title", `Timeline ${tradeId.slice(0, 8)}`);
  $("#dialog-events").innerHTML = `<li><strong>Đang tải…</strong></li>`;
  if (!dialog.open) dialog.showModal();
  try {
    const response = await fetch(`/api/v1/trades/${encodeURIComponent(tradeId)}/events`, { cache: "no-store" });
    if (!response.ok) throw new Error(await response.text());
    const data = await response.json();
    $("#dialog-events").innerHTML = eventItems(data.events || []);
  } catch (error) {
    $("#dialog-events").innerHTML = `<li><strong>Không tải được timeline</strong><p>${escapeHtml(error.message)}</p></li>`;
  }
}

document.addEventListener("click", (event) => {
  const row = event.target.closest("[data-trade-id]");
  if (row) showTradeEvents(row.dataset.tradeId);
});

document.addEventListener("keydown", (event) => {
  const row = event.target.closest?.("[data-trade-id]");
  if (row && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    showTradeEvents(row.dataset.tradeId);
  }
});

$("#refresh-button").addEventListener("click", () => loadDashboard(true));
$("#auto-refresh").addEventListener("change", (event) => {
  state.auto = event.target.checked;
  schedule();
});
$("#dialog-close").addEventListener("click", () => $("#event-dialog").close());
$("#event-dialog").addEventListener("click", (event) => {
  if (event.target === event.currentTarget) event.currentTarget.close();
});

loadDashboard(true);
