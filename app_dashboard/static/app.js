"use strict";

const state = {
  refreshMs: 5000,
  timer: null,
  loading: false,
  auto: true,
  eventTradeId: null,
  eventRequest: 0,
  priceTimer: null,
  priceLoading: false,
  liveBoard: null,
  boardTime: 0,
  priceReceived: 0,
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

  setText("#metric-equity", money(equity));
  setText("#metric-equity-note", `Vốn đầu ${money(account.initial_balance_usdt)}`);
  setText("#metric-pnl", money(totalPnl, true), tone(totalPnl));
  setText("#metric-return", percent(account.total_return_pct, 2, true), tone(account.total_return_pct));
  setText("#metric-open", integer(Number(board.long_open_total || 0) + Number(board.short_open_total || 0)));
  setText("#metric-open-note", `Long ${integer(board.long_open_total || 0)} · Short ${integer(board.short_open_total || 0)}`);
  setText("#metric-waiting", integer(board.waiting_total || 0));
  setText(
    "#metric-waiting-note",
    `Live chạm (chưa khớp) ${integer(board.waiting_live_touch_total || 0)} · Chờ xác nhận ${integer(board.waiting_confirmation_total || 0)}`,
  );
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

function renderAccount(data, includeChart = true) {
  const account = data.account || {};
  setText("#account-id", account.account_id || "paper account");
  setText("#account-balance", money(account.realized_balance_usdt));
  setText("#account-unrealized", money(account.unrealized_pnl_usdt, true), tone(account.unrealized_pnl_usdt));
  setText("#account-risk-equity", money(account.risk_equity_usdt));
  setText("#account-free", money(account.free_balance_usdt));
  setText(
    "#account-open-risk",
    `${money(account.open_risk_usdt)} / ${money(account.max_total_open_risk_usdt)}`,
    Number(account.open_risk_usdt) >= Number(account.max_total_open_risk_usdt) ? "warning" : "muted",
  );
  setText(
    "#account-discipline",
    `Sizing dùng min(balance đã chốt, equity live) · Risk/lệnh ≤ ${percent(account.risk_per_trade_pct)} · Tổng risk mở ≤ ${percent(account.max_total_open_risk_pct)} · Cùng hướng ≤ ${percent(account.max_same_side_open_risk_pct)} · Cụm corr ≤ ${integer(account.max_correlated_positions || 0)} vị thế · Thu nhỏ ${integer(account.portfolio_risk_scaled_positions || 0)} · Chặn risk/corr ${integer(account.portfolio_risk_blocked_positions || 0)}/${integer(account.correlation_blocked_positions || 0)}`,
  );
  const breaker = account.circuit_breaker || {};
  const breakerAllowed = breaker.allowed !== false;
  setText(
    "#account-circuit",
    breakerAllowed
      ? `Circuit breaker: SẴN SÀNG · lỗ ngày ${percent(breaker.daily_realized_loss_pct || 0)} · drawdown ${percent(breaker.drawdown_pct || 0)} · chuỗi thua ${integer(breaker.consecutive_losses || 0)}`
      : `Circuit breaker: ĐANG CHẶN CẤP VỐN · ${(breaker.reasons || []).join(", ")}`,
    breakerAllowed ? "positive" : "negative",
  );
  if (includeChart) renderEquityChart(data);
}

function renderLearning(data) {
  const learning = data.learning || {};
  const model = learning.last_model_run;
  const economic = learning.economic_shadow || {};
  setText("#health-bars", integer(learning.bars));
  setText("#health-labeled", `${integer(learning.labeled)} / ${integer(learning.samples)}`);
  setText("#health-pending", integer(learning.pending));
  setText("#health-funding", percent(learning.funding_coverage_pct));
  setText("#health-days", learning.training_days == null ? "--" : `${number(learning.training_days, 1)} ngày`);
  setText("#health-auc", model?.auc == null ? "--" : number(model.auc, 4));
  const activeShadow = economic.active_shadow || null;
  setText(
    "#health-economic",
    activeShadow ? "SHADOW ACTIVE" : economic.ready ? "SẴN SÀNG TRAIN" : "ĐANG THU THẬP",
    activeShadow ? "positive" : "warning",
  );
  setText(
    "#health-economic-samples",
    `${integer(economic.terminal_outcomes || 0)} terminal · ${integer(economic.filled_outcomes || 0)} filled`,
  );
  setText(
    "#economic-note",
    activeShadow
      ? `Run ${String(activeShadow.run_id || "--").slice(0, 8)} · payoff ${economic.payoff?.active_mode || "legacy_global"}. P(fill), P(lãi|fill), EV-R chỉ dùng quan sát. Khoảng dự báo: ${economic.payoff?.interval?.status === "calibrated" ? percent(economic.payoff.interval.level * 100, 0) + " mục tiêu kiểm định paper" : "chưa đủ dữ liệu"}.`
      : `Cần tối thiểu ${integer(economic.minimum_terminal_samples || 0)} terminal và ${integer(economic.minimum_filled_samples || 0)} filled. Model vẫn chỉ quan sát, không tác động lệnh.`,
  );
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

function intrabarAlertView(alert) {
  if (!alert) return { label: "Chưa chạm", detail: "Theo dõi mỗi 30–60 giây", className: "tag-muted" };
  const labels = {
    TP1_TOUCH: "TP1 CHẠM SỚM",
    STOP_TOUCH: "STOP CHẠM SỚM",
    BOTH_TOUCH: "TP + STOP CÙNG CHẠM",
  };
  const state = String(alert.state || "PROVISIONAL").toUpperCase();
  const stateLabel = state === "PROVISIONAL" ? "TẠM THỜI" : state === "CONFIRMED" ? "ĐÃ XÁC NHẬN" : "ĐÃ VÔ HIỆU";
  return {
    label: labels[String(alert.alert_type || "").toUpperCase()] || "INTRABAR TOUCH",
    detail: `${stateLabel} · ${relativeTime(alert.observed_at_ms || alert.event_time_ms)}`,
    className: String(alert.alert_type || "").toUpperCase() === "TP1_TOUCH" ? "tag-success" : "tag-failed",
  };
}

function economicShadowCell(item) {
  if (item.economic_prediction_mode !== "shadow" || item.economic_fill_probability == null) {
    return `<span class="tag tag-muted">CHƯA CÓ MODEL</span><small>Không ảnh hưởng setup</small>`;
  }
  const fill = Number(item.economic_fill_probability) * 100;
  const profit = Number(item.economic_profit_probability) * 100;
  const expected = Number(item.economic_expected_net_r);
  return `<span class="tag tag-observe">SHADOW</span><strong class="${tone(expected)}">EV ${rMultiple(expected)}</strong><small>Fill ${percent(fill, 1)} · Lãi|fill ${percent(profit, 1)}</small>`;
}

function markLabel(item) {
  const age = Number(item.mark_age_seconds);
  const source = ({mark_ws: "Mark · WebSocket", mark_rest: "Mark · REST dự phòng"})[item.mark_source]
    || `Giá tham khảo · ${item.mark_source || "chưa có nguồn"}`;
  return `<small class="price-age ${item.mark_stale ? "warning" : "muted"}" data-price-time="${Number(item.mark_time_ms) || 0}" data-price-age="${Number.isFinite(age) ? age : 999999}" data-price-seen="${Date.now()}" data-stale-after="${Number(item.mark_stale_after_seconds) || 15}" data-price-source="${escapeHtml(source)}">${escapeHtml(source)} · ${number(age, 0)}s${item.mark_stale ? " · GIÁ CŨ" : ""}</small>`;
}

function positionRows(items) {
  if (!items.length) return emptyRow(8, "Chưa có vị thế paper nào đã được nến đóng xác nhận entry.");
  return items.map((item) => {
    const side = item.side === "SHORT" ? "SHORT" : "LONG";
    const pnl = Number(item.pnl_pct);
    const accountPnl = Number(item.account_unrealized_pnl_usdt);
    const funded = Boolean(item.account_funded);
    const gate = item.account_correlation_gate || {};
    const portfolioGate = item.account_portfolio_risk_gate || {};
    const clusterSize = Number(item.account_correlation_cluster_size);
    const clusterLimit = Number(gate.max_positions);
    const clusterNote = Number.isFinite(clusterSize) && Number.isFinite(clusterLimit)
      ? `Cụm ${integer(clusterSize)}/${integer(clusterLimit)}`
      : String(item.account_risk_gate_status || "đang đồng bộ");
    const riskNote = item.account_portfolio_risk_status === "SCALED_PORTFOLIO_RISK"
      ? `ĐÃ THU NHỎ · risk ${money(item.account_risk_usdt)}`
      : portfolioGate.status === "BLOCKED_PORTFOLIO_RISK"
        ? "HẾT NGÂN SÁCH RỦI RO"
        : `risk ${money(item.account_risk_usdt)}`;
    const alert = intrabarAlertView(item.latest_intrabar_alert);
    const repairing = item.data_integrity_status === "DATA_REPAIR_PENDING";
    const lifecycle = repairing
      ? "ĐÃ KHỚP · TẠM DỪNG KẾT LUẬN (THIẾU NẾN)"
      : item.status === "PARTIAL_OPEN" ? "PAPER ĐÃ KHỚP · CÒN MỘT PHẦN" : "PAPER ĐÃ KHỚP · ĐANG CHẠY";
    const executionNote = item.account_execution_status
      ? `execution ${item.account_execution_status} ${percent((item.account_execution_fill_fraction || 0) * 100, 1)}`
      : "execution legacy";
    return `<tr data-trade-id="${escapeHtml(item.paper_trade_id)}" tabindex="0" aria-label="Xem timeline ${escapeHtml(symbolName(item.symbol))}">
      <td><strong>${escapeHtml(symbolName(item.symbol))}</strong><small>${integer(item.holding_bars || 0)} nến · ${escapeHtml(item.timeframe || "--")}</small></td>
      <td><span class="tag ${side === "LONG" ? "tag-long" : "tag-short"}">${side}</span><small class="position-confirmed">${escapeHtml(lifecycle)}</small></td>
      <td class="number"><strong>${price(item.entry_price)} → ${price(item.mark_price)}</strong>${markLabel(item)}</td>
      <td><strong class="${tone(pnl)}">${percent(pnl, 2, true)}</strong><small>${rMultiple(item.net_r_estimate)} net~ trước outcome</small></td>
      <td class="number"><strong>${price(item.take_profit_1)} / ${price(item.active_stop)}</strong><small>TP còn ${percent(item.distance_to_tp1_pct, 2, true)} · Stop cách ${percent(item.distance_to_stop_pct, 2, true)}</small></td>
      <td>${funded
        ? `<span class="tag tag-funded">ĐÃ CẤP VỐN</span><strong class="${tone(accountPnl)}">PnL account ${money(accountPnl, true)}</strong><small>margin ${money(item.account_margin_usdt)} @${number(item.account_max_leverage, 1)}x · ${escapeHtml(riskNote)} · ${escapeHtml(clusterNote)} · ${escapeHtml(executionNote)}</small>`
        : `<span class="tag tag-observe">KHÔNG CẤP VỐN</span><strong>${escapeHtml(item.account_allocation_label || "Chỉ theo dõi outcome")}</strong><small>${escapeHtml(riskNote)} · ${escapeHtml(clusterNote)} · không tính vào equity/PnL account</small>`}
      </td>
      <td>${economicShadowCell(item)}<small>Fill audit: ${escapeHtml(item.fill_audit_status || "đang chờ")}${item.fill_audit_latency_ms == null ? "" : ` · trễ ${number(Number(item.fill_audit_latency_ms) / 1000, 1)}s`}${item.fill_audit_spread_bps == null ? "" : ` · spread ${number(item.fill_audit_spread_bps, 2)} bps`}</small></td>
      <td><span class="tag ${alert.className}">${escapeHtml(alert.label)}</span><small>${escapeHtml(alert.detail)}</small></td>
    </tr>`;
  }).join("");
}

function renderPositions(data) {
  const board = data.board || {};
  const items = board.positions || [
    ...(board.long_positions || []),
    ...(board.short_positions || []),
  ];
  $("#open-positions").innerHTML = positionRows(items);
  setText("#open-side-summary", `Long ${integer(board.long_open_total || 0)} · Short ${integer(board.short_open_total || 0)}`);
  setText(
    "#open-funded-summary",
    `Tài khoản: cấp vốn ${integer(board.portfolio_allocated_open || 0)} · chỉ theo dõi ${integer(board.portfolio_observation_only_open || 0)} · sửa data ${integer(board.data_repair_open_total || 0)}`,
  );
}

function renderWaiting(data) {
  const board = data.board || {};
  const items = board.waiting || [];
  setText("#waiting-count", `${integer(board.waiting_total || 0)} setup`);
  setText(
    "#waiting-stage-summary",
    `Live chạm ${integer(board.waiting_live_touch_total || 0)} · Chờ xác nhận ${integer(board.waiting_confirmation_total || 0)} · Sửa data ${integer(board.data_repair_waiting_total || 0)} · Giá cũ ${integer(board.waiting_stale_in_zone_total || 0)}`,
  );
  if (!items.length) {
    $("#waiting-setups").innerHTML = emptyRow(8, "Chưa có setup đang chờ entry.");
    return;
  }
  $("#waiting-setups").innerHTML = items.map((item) => {
    const inZone = Boolean(item.live_in_entry_zone ?? item.entry_zone_position === "IN_ZONE");
    const stage = String(item.entry_stage || (inZone ? "LIVE_TOUCH_PENDING_CLOSE" : "WAIT_ENTRY"));
    const stageClass = stage === "WAIT_CONFIRMATION"
      ? "tag-confirm"
      : stage === "DATA_REPAIR_PENDING"
        ? "tag-failed"
      : stage === "LIVE_TOUCH_PENDING_CLOSE"
        ? "tag-zone"
        : stage === "STALE_MARK_IN_ZONE"
          ? "tag-stale"
          : "tag-wait";
    const stageLabel = item.entry_stage_label || (inZone ? "LIVE CHẠM · CHỜ NẾN ĐÓNG" : "CHỜ ENTRY");
    const stageDetail = item.entry_stage_detail || "Chưa có fill paper.";
    const side = item.side === "SHORT" ? "SHORT" : "LONG";
    return `<tr data-trade-id="${escapeHtml(item.paper_trade_id)}" tabindex="0" aria-label="Xem timeline ${escapeHtml(symbolName(item.symbol))}">
      <td><strong>${escapeHtml(symbolName(item.symbol))}</strong><small><span class="tag ${side === "LONG" ? "tag-long" : "tag-short"}">${side}</span> · hạng ${escapeHtml(item.setup_grade || "--")}</small></td>
      <td><span class="tag ${stageClass}">${escapeHtml(stageLabel)}</span><small>${escapeHtml(stageDetail)}</small></td>
      <td class="number"><strong>${price(item.mark_price)}</strong>${markLabel(item)}</td>
      <td class="number"><strong>${price(item.entry_low)} – ${price(item.entry_high)}</strong><small>kế hoạch ${price(item.planned_entry)}</small></td>
      <td class="number ${inZone && !item.mark_stale ? "positive" : "warning"}">${percent(item.entry_distance_pct)}</td>
      <td>${integer(item.entry_bars_remaining)} nến</td>
      <td class="number">${item.funding_rate == null ? "--" : percent(Number(item.funding_rate) * 100, 4, true)}</td>
      <td>${economicShadowCell(item)}</td>
    </tr>`;
  }).join("");
}

function jobStatusLabel(status) {
  return ({
    RUNNING: "ĐANG CHẠY",
    SUCCEEDED: "HOÀN TẤT",
    SKIPPED: "CHƯA ĐỦ GATE",
    FAILED: "THẤT BẠI",
  })[String(status || "").toUpperCase()] || String(status || "--");
}

function reasonLabel(reason) {
  return ({
    not_enough_samples: "chưa đủ sample",
    not_enough_market_history: "chưa đủ ngày dữ liệu",
    not_enough_new_labels: "chưa đủ nhãn mới",
    retrain_cooldown: "đang trong cooldown",
    auto_train_disabled: "auto-train đang tắt",
    negative_oos_expectancy: "expectancy OOS âm",
    all_promotion_gates_passed: "đã vượt mọi promotion gate",
    not_enough_filled_outcomes: "chưa đủ lệnh đã khớp",
    all_oos_gates_passed: "vượt toàn bộ gate holdout",
    economic_dataset_not_ready: "economic chưa đủ terminal/filled outcome",
    not_enough_new_economic_outcomes: "economic chưa đủ outcome mới",
    economic_retrain_cooldown: "economic đang trong cooldown",
    all_shadow_promotion_gates_passed: "economic đã vượt gate shadow",
    not_enough_terminal_entry_outcomes: "entry lab chưa đủ outcome terminal",
    not_enough_entry_observation_days: "entry lab chưa đủ 30 ngày quan sát",
    early_shadow_hypothesis_available: "đã có giả thuyết sớm trên research",
    early_preview_no_candidate_with_enough_fills: "preview chưa có candidate đủ fill",
    early_preview_split_unavailable: "preview chưa tạo được lát cắt thời gian",
    early_preview_research_too_small_after_purge: "preview thiếu mẫu research sau purge",
    entry_split_too_small_after_purge: "entry lab chưa đủ mẫu sau purge",
    not_enough_research_entry_fills: "entry lab chưa đủ fill ở research",
    all_entry_oos_gates_passed: "entry candidate vượt mọi gate holdout",
  })[String(reason || "")] || String(reason || "--").replaceAll("_", " ");
}

function renderOutcomeFactory(data) {
  const factory = data.learning?.outcome_factory || {};
  const dataset = factory.dataset || {};
  const cursors = factory.cursor_totals || {};
  const budget = factory.budget || {};
  const latest = factory.latest_run || null;
  const enabled = factory.status === "enabled";
  setText(
    "#factory-state",
    enabled ? (latest ? "ĐÃ CHẠY" : "SẴN SÀNG") : "ĐÃ TẮT",
    enabled ? (latest ? "positive" : "warning") : "muted",
  );
  setText(
    "#factory-symbols",
    `${integer(factory.eligible_symbols || 0)} / ${integer(factory.cursor_symbols || 0)}`,
  );
  setText(
    "#factory-samples",
    `${integer(dataset.samples || 0)} / ${integer(dataset.plans || 0)}`,
  );
  setText(
    "#factory-labels",
    `${integer(dataset.labeled || 0)} / ${integer(dataset.pending || 0)}`,
  );
  setText(
    "#factory-budget",
    `${integer(budget.max_symbols_per_run || 0)} coin · ${integer(budget.samples_per_symbol || 0)} mẫu/coin · ≤ ${integer(budget.max_runtime_seconds || 0)}s`,
  );
  const lastNote = latest
    ? `Lần gần nhất +${integer(latest.generated_samples || 0)} sample, +${integer(latest.generated_plans || 0)} plan trong ${number(latest.elapsed_seconds || 0, 1)}s.`
    : "Chưa có daily run; có thể chạy thủ công bằng python learning_cli.py outcome-factory.";
  setText(
    "#factory-note",
    `${lastNote} Đã duyệt ${integer(cursors.examined_events || 0)} mốc. Nguồn OHLCV proxy chỉ dùng research/shadow; không tác động lệnh live hoặc vốn paper.`,
  );
}

function renderFeedback(data) {
  renderDrift(data);
  renderActiveLearning(data);
  const report = data.learning?.feedback;
  const paper = report?.sources?.paper_forward;
  const rejected = report?.sources?.rejected_shadow;
  const latest = Object.entries(paper?.models || {}).sort((a, b) => b[1].latest_capture_ms - a[1].latest_capture_ms)[0];
  const model = latest?.[1];
  setText("#feedback-state", report ? (report.status === "no_data" ? "CHƯA CÓ DỮ LIỆU" : "PAPER") : "CHƯA CHẠY");
  setText("#feedback-paper", paper ? `${integer(paper.window_predictions)} · chờ ${integer(paper.status_counts.pending || 0)}` : "--");
  setText("#feedback-rejected", rejected ? `${integer(rejected.window_predictions)} · chờ ${integer(rejected.status_counts.pending || 0)}` : "--");
  setText("#feedback-coverage", model ? `${integer(model.scored_forecasts)} / ${integer(model.mature)} (${percent(model.forecast_coverage * 100, 1)})` : "--");
  setText("#feedback-utility", model ? number(model.utility.mean_observed_r, 3) : "--");
  setText("#payoff-mae", model?.payoff?.samples ? `${number(model.payoff.mae_r, 3)} / ${number(model.payoff.global_baseline_mae_r, 3)}` : "--");
  setText("#payoff-band", model?.payoff?.interval_samples ? `${percent(model.payoff.interval_coverage * 100, 1)} · ${integer(model.payoff.interval_samples)} mẫu` : "Chưa đủ dữ liệu");
  const timestamp = report ? new Date(report.generated_at_ms).toLocaleString("vi-VN") : "--";
  setText("#feedback-note", `Model gần nhất: ${latest?.[0] || "chưa có"}. Cập nhật: ${timestamp}. Chỉ chấm dự báo đã hết thời gian theo dõi; phản hồi sớm còn thiên lệch. Setup bị loại chỉ là mẫu mô phỏng riêng. Chạy feedback-update để làm mới báo cáo.`);
}

function renderActiveLearning(data) {
  renderLearningEfficacy(data);
  renderForwardTrial(data);
  const report = data.learning?.feedback?.active_learning;
  const selected = report?.latest_selection;
  const usage = data.learning?.economic_shadow?.active_learning?.last_training_usage;
  setText("#active-learning-state", report ? (report.enabled ? "SHADOW" : "CHỌN THEO HASH") : "CHƯA CHẠY");
  setText("#active-learning-pool", selected ? `${integer(selected.eligible_candidates)} / ${integer(selected.inspected_candidates)}` : "--");
  setText("#active-learning-captured", selected ? `${integer(selected.captured || 0)} / ${integer(selected.budget || 0)}` : "--");
  setText("#active-learning-pending", report ? integer(report.status_counts?.pending || 0) : "--");
  setText("#active-learning-trained", usage?.run_id ? `${integer(usage.added_samples)} · trọng số ${number(usage.sample_weight, 2)}` : "Chưa có lần train mới");
  const stamp = report ? new Date(report.generated_at_ms).toLocaleString("vi-VN") : "--";
  setText("#active-learning-note", `Cập nhật ${stamp}. Kết hợp mẫu khám phá với độ bất định và độ phủ thị trường. Nhãn mô phỏng chỉ bổ sung phần train xác suất có giới hạn; kiểm định paper giữ nguồn riêng. Dữ liệu chọn mẫu chưa chứng minh hiệu quả giao dịch.`);
}

function renderLearningEfficacy(data) {
  const report = data.learning?.economic_shadow?.learning_efficacy;
  const states = {improved: "CÓ CẢI THIỆN", regressed: "CÓ DẤU HIỆU KÉM HƠN", inconclusive: "CHƯA RÕ CẢI THIỆN",
    insufficient_evidence: "CHƯA ĐỦ DỮ LIỆU", not_applicable: "CHƯA DÙNG NHÃN BỔ SUNG",
    disabled: "ĐÃ TẮT", comparison_error: "SO SÁNH GẶP LỖI", invalid_report: "BÁO CÁO KHÔNG HỢP LỆ",
    comparison_budget_exceeded: "VƯỢT NGÂN SÁCH SO SÁNH"};
  const candidate = report?.metrics?.candidate;
  const control = report?.metrics?.control;
  const paired = report?.paired_joint_brier;
  setText("#efficacy-state", report ? states[report.status] || report.status : "CHƯA CÓ LẦN TRAIN MỚI");
  setText("#efficacy-samples", report?.holdout ? `${integer(report.holdout.samples)} / ${integer(report.holdout.signal_times || 0)}` : "--");
  setText("#efficacy-score", candidate && control ? `${number(candidate.joint_brier, 4)} / ${number(control.joint_brier, 4)}` : "--");
  setText("#efficacy-gain", paired ? `${number(paired.gain_after_deduction, 4)} / ${number(paired.minimum_gain, 4)}` : "--");
  setText("#efficacy-cost", report?.timing ? `${number(report.timing.control_probability_fit_seconds, 1)} giây` : "--");
  setText("#efficacy-note", report ? `Lần train ${String(report.run_id || "--").slice(0, 8)} · ${new Date(report.generated_at_ms).toLocaleString("vi-VN")}. So sánh trên cùng kết quả paper đã lưu; điểm sai số càng thấp càng tốt. Cải thiện ở đây vẫn cần qua các điều kiện thay model hiện có và chưa chứng minh lợi nhuận tương lai.` : "Kết quả sẽ xuất hiện sau lần train economic tiếp theo. Dashboard chỉ đọc báo cáo đã lưu.");
}

function renderForwardTrial(data) {
  renderModelGovernance(data);
  const trial = data.learning?.forward_trial;
  const r = trial?.report;
  const states = {not_started: "CHƯA BẮT ĐẦU", active: "ĐANG THU MẪU", collecting: "ĐANG THU MẪU",
    stopped: "ĐÃ DỪNG", awaiting_horizons: "ĐỢI HẾT THỜI GIAN THEO DÕI", awaiting_labels: "ĐỢI KẾT QUẢ",
    insufficient_evidence: "CHƯA ĐỦ DỮ LIỆU", incomplete_capture: "THIẾU DỰ BÁO", invalid_evidence: "DỮ LIỆU KHÔNG HỢP LỆ",
    budget_exceeded: "VƯỢT GIỚI HẠN MẪU", improved: "CÓ CẢI THIỆN", regressed: "CÓ DẤU HIỆU KÉM HƠN", inconclusive: "CHƯA RÕ CẢI THIỆN"};
  const status = trial?.status === "stopped" ? "stopped" : r?.status || trial?.status || "not_started";
  setText("#trial-state", states[status] || status);
  setText("#trial-samples", r ? `${integer(r.counts?.scored)} / ${integer(r.counts?.eligible)}` : "--");
  setText("#trial-missing", r ? integer(r.counts?.missing_forecasts) : "--");
  setText("#trial-score", r?.metrics ? `${number(r.metrics.candidate.joint_brier, 4)} / ${number(r.metrics.control.joint_brier, 4)}` : "--");
  setText("#trial-note", trial?.trial_id ? `Cặp model ${String(trial.run_id).slice(0, 8)}. Kết thúc nhận mẫu: ${new Date(trial.ends_at_ms).toLocaleString("vi-VN")}. Báo cáo: ${r ? new Date(r.generated_at_ms).toLocaleString("vi-VN") : "chưa có"}. Chờ đủ kỳ và kết quả của mọi setup; kết luận chỉ để review, không tự thay model.` : "Chưa đăng ký thử nghiệm. Dùng forward-trial-start với run-id có đủ model thử nghiệm và đối chứng Alpha.17.");
  const recovery = data.learning?.paper_recovery;
  setText("#repair-pending", integer(recovery?.pending_trades || 0));
  const latest = recovery?.latest;
  setText("#repair-note", latest ? `Lần bù nến ${new Date(latest.generated_at_ms).toLocaleString("vi-VN")}: ${integer(latest.requested)} request, thêm ${integer(latest.new_bars)} nến. Giá live vẫn cập nhật khi đang chờ dữ liệu; TP/SL chính thức cần nến đóng liên tục.` : "Scanner sẽ tự bù nến cho lệnh active, kể cả coin rời danh sách quét. Chạy paper-repair-status để xem chi tiết.");
}

function renderModelGovernance(data) {
  const model = data.learning?.model_governance || {};
  const states = {not_started:'CHƯA BẮT ĐẦU', unmanaged:'CHƯA MỞ THỬ NGHIỆM', trial:'ĐANG THỬ CANDIDATE',
    monitoring:'THEO DÕI SAU THAY MODEL', monitor_complete:'ĐÃ XONG KỲ THEO DÕI', rejected:'GIỮ INCUMBENT',
    stopped:'ĐÃ DỪNG', rolled_back:'ĐÃ KHÔI PHỤC', registry_error:'LỖI MODEL'};
  const health = model.report?.health;
  const reasons = {stale_or_missing_marks:'giá cũ hoặc thiếu', candle_repair_pending:'đang bù nến',
    mature_feedback_pending:'chưa giải quyết hết kết quả đến hạn', price_producer_offline:'nguồn giá chưa hoạt động',
    active_position_budget_exceeded:'vượt giới hạn kiểm tra lệnh'};
  setText('#model-state', model.report?.status === 'error' ? 'TẠM DỪNG KIỂM ĐỊNH' : states[model.status] || model.status || '--');
  for (const key of ['active','candidate','previous']) setText(`#model-${key}`, (model[`${key}_run_id`] || '--').slice(0,12));
  setText('#model-health', health ? health.healthy ? 'ĐỦ ĐIỀU KIỆN' : 'ĐANG CHẶN THAY MODEL' : 'CHƯA KIỂM TRA', health?.healthy ? 'positive' : 'warning');
  const report = model.report?.trial;
  const progress = report ? `Đã chấm ${integer(report.counts?.scored || 0)}/${integer(report.counts?.eligible || 0)} setup; kết thúc nhận mẫu ${localTime(report.enrollment_ends_at_ms)}. ` : '';
  const blocked = (health?.reasons || []).map(reason => reasons[reason] || reason).join('; ');
  setText('#model-note', `${model.report?.status === 'error' ? `Chưa thể kiểm định: ${model.report.detail || model.report.reason}. ` : ''}${progress}${blocked ? `Cần xử lý: ${blocked}. ` : ''}${model.report?.historical_gate?.passed === false ? `Gate model: ${model.report.historical_gate.reason}. ` : ''}So sánh cùng tín hiệu paper mới. Sau khi thay model, theo dõi bằng một kỳ dữ liệu mới để quyết định rollback shadow.`);
}

function renderDrift(data) {
  const report = data.learning?.economic_shadow?.drift;
  const activeRun = data.learning?.economic_shadow?.active_shadow?.run_id;
  const current = report && report.model_run_id === activeRun;
  const states = {stable: "CHƯA THẤY SUY GIẢM", drift_watch: "ĐANG THEO DÕI", drift_confirmed: "SAI SỐ TĂNG",
    input_shift: "ĐẦU VÀO THAY ĐỔI",
    insufficient_evidence: "CHƯA ĐỦ DỮ LIỆU", no_compatible_active_model: "CHƯA CÓ MODEL", disabled: "ĐÃ TẮT"};
  setText("#drift-state", current ? states[report.status] || report.status : report ? "ĐỢI CẬP NHẬT" : "CHƯA CHẠY");
  setText("#drift-samples", current ? `${integer(report.reference?.scored || 0)} / ${integer(report.recent?.scored || 0)}` : "--");
  setText("#drift-mae", current ? `${number(report.reference?.utility_mae_r, 3)} / ${number(report.recent?.utility_mae_r, 3)}` : "--");
  setText("#drift-features", current ? integer(report.shifted_features?.length || 0) : "--");
  setText("#drift-confirmations", current ? `${integer(report.confirmations || 0)} / ${integer(report.required_confirmations || 2)}` : "--");
  setText("#drift-labels", current ? `${integer(report.adaptation?.new_mature_paper_labels || 0)} / ${integer(report.adaptation?.minimum_new_labels || 30)}` : "--");
  const attempt = report?.adaptation?.latest_attempt;
  const attempts = {trained: "Đã huấn luyện", running: "Đã nhận xử lý", skipped: "Chưa qua điều kiện", failed: "Gặp lỗi"};
  setText("#drift-attempt", attempt ? attempts[attempt.status] || attempt.status : "Chưa có");
  const reasons = {auto_refresh_disabled: "Huấn luyện sớm đang tắt.", drift_not_confirmed: "Chưa đủ bằng chứng để học sớm.",
    refresh_cooldown: "Đang chờ hết thời gian nghỉ giữa các lần huấn luyện.",
    not_enough_new_mature_paper_labels: "Đợi thêm kết quả paper mới.", evidence_already_attempted: "Nhóm dữ liệu này đã được xử lý.",
    ready_for_gated_shadow_refresh: "Đủ điều kiện đề nghị học sớm trong đợt bảo trì tiếp theo."};
  const note = current ? reasons[report.adaptation?.reason] || "Đợi thêm dữ liệu hợp lệ." : "Chạy drift-report để cập nhật model hiện tại.";
  setText("#drift-note", `${note} Model ${String(report?.model_run_id || "--").slice(0, 8)} · cập nhật ${report ? new Date(report.generated_at_ms).toLocaleString("vi-VN") : "--"}. Mọi lần thay model shadow vẫn phải qua kiểm định paper. Trạng thái ổn định chưa chứng minh có lợi nhuận.`);
}

function renderExecutionLab(data) {
  const report = data.learning?.execution_lab;
  const base = report?.scenarios?.conservative || {};
  const stress = report?.scenarios?.stress || {};
  setText("#execution-state", report?.status || "CHƯA CHẠY");
  setText("#execution-coverage", `${integer(base.terminal || 0)} / ${integer(base.plans || 0)}`);
  setText("#execution-base", number(base.average_utility_r_per_setup, 3));
  setText("#execution-stress", number(stress.average_utility_r_per_setup, 3));
  setText("#execution-missing", integer(base.missing_execution_data || 0));
}

function renderPolicyGovernance(data) {
  const report = data.learning?.policy_governance;
  const state = report?.state || {};
  const evidence = report?.evidence || {};
  setText("#governance-state", report?.status || "CHƯA KHỞI TẠO");
  setText("#governance-champion", state.champion_id || "--");
  setText("#governance-challenger", state.challenger_id || state.previous_id || "--");
  setText("#governance-pairs", `${integer(evidence.matched_pairs || 0)} / ${integer(evidence.mature_pairs || 0)}`);
  setText("#governance-gates", evidence.promotion_eligible ? "Đủ điều kiện review" : "Chưa đủ bằng chứng");
  const latestEvent = report?.events?.[0];
  setText("#governance-note", `Chỉ đổi policy shadow, không tác động vốn paper. Sự kiện gần nhất: ${latestEvent?.event_type || "--"}. Mỗi stage dùng setup mới; thiếu dữ liệu sẽ chặn promotion.`);
}

function renderRegimeEvaluation(data) {
  const report = data.learning?.regime_evaluation;
  if (!report) {
    setText("#regime-state", "CHƯA CHẠY", "muted");
    setText("#regime-paper", "--");
    setText("#regime-historical", "--");
    setText("#regime-coverage", "--");
    setText("#regime-gates", "--");
    setText("#regime-note", "Chạy tự động trong daily job hoặc dùng: python learning_cli.py regime-evaluation");
    return;
  }
  const datasets = report.datasets || {};
  const paper = datasets.paper_forward || {};
  const historical = datasets.historical_proxy || {};
  const paperBest = paper.robustness?.best_regime?.name;
  const historicalBest = historical.robustness?.best_regime?.name;
  const paperCoverage = Number(paper.classification_coverage?.complete_rate || 0) * 100;
  const historicalCoverage = Number(historical.classification_coverage?.complete_rate || 0) * 100;
  const evaluated = report.status === "evaluated";
  setText(
    "#regime-state",
    evaluated ? "ĐÃ PHÂN TÍCH" : report.status === "disabled" ? "ĐÃ TẮT" : "CHƯA CÓ DATA",
    evaluated ? "positive" : "warning",
  );
  setText(
    "#regime-paper",
    `${integer(paper.terminal_outcomes || 0)} · ${paperBest || "chưa đủ gate"}`,
  );
  setText(
    "#regime-historical",
    `${integer(historical.terminal_outcomes || 0)} · ${historicalBest || "chưa đủ gate"}`,
  );
  setText("#regime-coverage", `${percent(paperCoverage)} / ${percent(historicalCoverage)}`);
  setText(
    "#regime-gates",
    `${integer(paper.minimum_segment_terminal || historical.minimum_segment_terminal || 0)} terminal · ${integer(paper.minimum_segment_filled || historical.minimum_segment_filled || 0)} fill`,
  );
  setText(
    "#regime-note",
    `Classifier ${report.classifier_version || "--"}. Paper-forward và historical proxy không được gộp thành một metric; mọi segment thiếu mẫu chỉ mang tính mô tả và không tự đổi policy.`,
  );
}

function renderEntryPolicyLab(data) {
  const lab = data.learning?.entry_policy_lab;
  if (!lab) {
    setText("#entry-lab-state", "CHƯA CHẠY", "muted");
    setText("#entry-lab-bottleneck", "--");
    setText("#entry-lab-candidate", "--");
    setText("#entry-lab-fill-label", "Δ fill-rate trên holdout");
    setText("#entry-lab-utility-label", "Δ net-R / setup trên holdout");
    setText("#entry-lab-fill-delta", "--");
    setText("#entry-lab-utility-delta", "--");
    setText("#entry-lab-note", "Chạy tự động trong daily job hoặc dùng: python learning_cli.py entry-policy-lab");
    return;
  }
  const status = String(lab.status || "unknown");
  const ready = status === "candidate_ready";
  const preview = status === "research_preview";
  const observed = lab.observed_active || {};
  const selected = ready ? (lab.selected_candidate || {}) : preview ? (lab.preview_leader || {}) : {};
  const noTouch = Number(observed.no_touch_rate || 0) * 100;
  const noConfirm = Number(observed.touched_no_confirmation_rate || 0) * 100;
  const rawFillDelta = preview
    ? lab.preview_research_fill_rate_delta
    : lab.holdout_fill_rate_delta;
  const fillDelta = rawFillDelta == null
    ? null
    : Number(rawFillDelta) * 100;
  const utilityDelta = preview
    ? lab.preview_research_utility_delta_r_per_setup
    : lab.holdout_utility_delta_r_per_setup;
  setText("#entry-lab-fill-label", preview ? "Δ fill-rate trên research" : "Δ fill-rate trên holdout");
  setText("#entry-lab-utility-label", preview ? "Δ net-R / setup trên research" : "Δ net-R / setup trên holdout");
  setText(
    "#entry-lab-state",
    ready
      ? "CANDIDATE ĐẠT OOS"
      : preview
        ? "SHADOW PREVIEW"
        : status === "insufficient_data"
          ? "CHƯA ĐỦ MẪU"
          : "GIỮ ENTRY CŨ",
    ready ? "positive" : preview || status === "insufficient_data" ? "warning" : "muted",
  );
  setText(
    "#entry-lab-bottleneck",
    `${percent(noTouch)} / ${percent(noConfirm)}`,
    noTouch + noConfirm >= 70 ? "warning" : "muted",
  );
  setText(
    "#entry-lab-candidate",
    selected.name ? `${selected.name}${preview ? " · CHƯA OOS" : ""}` : "Chưa chọn",
  );
  setText(
    "#entry-lab-fill-delta",
    fillDelta == null ? "--" : percent(fillDelta, 2, true),
    tone(fillDelta),
  );
  setText(
    "#entry-lab-utility-delta",
    utilityDelta == null
      ? "--"
      : `${Number(utilityDelta) >= 0 ? "+" : ""}${number(utilityDelta, 3)}R/setup`,
    tone(utilityDelta),
  );
  const diagnostics = Array.isArray(lab.diagnostics)
    ? lab.diagnostics.slice(0, 2).join(" ")
    : "";
  setText(
    "#entry-lab-note",
    `${lab.recommendation || reasonLabel(lab.decision_reason)}${diagnostics ? ` ${diagnostics}` : ""} ${preview ? "Holdout đang khóa; " : ""}Lab không tự thay đổi entry live.`,
  );
}

function renderPolicyLab(data) {
  const lab = data.learning?.exit_policy_lab;
  if (!lab) {
    setText("#policy-lab-state", "CHƯA CHẠY", "muted");
    setText("#policy-lab-candidate", "--");
    setText("#policy-lab-delta", "--");
    setText("#policy-lab-samples", "--");
    setText("#policy-lab-decision", "Giữ policy hiện tại");
    setText("#policy-lab-note", "Chạy tự động trong daily job hoặc dùng: python learning_cli.py policy-lab");
    return;
  }
  const status = String(lab.status || "unknown");
  const selected = lab.selected_candidate || {};
  const research = selected.research || lab.baseline?.research || {};
  const holdout = selected.holdout || lab.baseline?.holdout || {};
  const ready = status === "candidate_ready";
  setText(
    "#policy-lab-state",
    ready ? "CANDIDATE ĐẠT OOS" : status === "insufficient_data" ? "CHƯA ĐỦ MẪU" : "GIỮ POLICY CŨ",
    ready ? "positive" : status === "insufficient_data" ? "warning" : "muted",
  );
  setText("#policy-lab-candidate", selected.name || "Chưa chọn");
  setText(
    "#policy-lab-delta",
    lab.holdout_average_net_r_delta == null
      ? "--"
      : `${Number(lab.holdout_average_net_r_delta) >= 0 ? "+" : ""}${number(lab.holdout_average_net_r_delta, 3)}R/lệnh`,
    tone(lab.holdout_average_net_r_delta),
  );
  setText(
    "#policy-lab-samples",
    `${integer(research.filled || 0)} / ${integer(holdout.filled || 0)} lệnh khớp`,
  );
  setText("#policy-lab-decision", ready ? "Đề xuất paper-validate" : "Không áp dụng");
  setText(
    "#policy-lab-note",
    `${lab.recommendation || reasonLabel(lab.decision_reason)} Lab không tự thay đổi TP/SL.`,
  );
}

function trainingEvidence(diagnostics) {
  if (!diagnostics) return "";
  const parts = [];
  const inputs = diagnostics.training_inputs;
  if (inputs?.labeled != null) {
    parts.push(`Nhãn ${integer(inputs.labeled)} / ${integer(inputs.minimum_samples)}`);
    if (inputs.auto_promote === true) parts.push("Đang bật tự thay mô hình");
  }
  const sources = diagnostics.prediction_sources;
  if (sources) {
    parts.push(`Vòng gần nhất dùng ML ${integer(sources.model_scores)} / ${integer(sources.model_scores + sources.rule_only_scores)}`);
    if (sources.loaded === false) parts.push("Chưa nạp mô hình");
  }
  const governance = diagnostics.policy_governance;
  if (governance?.status === "error") parts.push(`Lỗi quản trị ${governance.reason}`);
  if (!parts.length && diagnostics.primary?.reason === "not_recorded") parts.push("Thiếu dữ liệu chẩn đoán");
  return parts.join(" · ");
}

function renderAutomation(data) {
  const automation = data.automation || {};
  const schedule = automation.schedule || {};
  const jobs = automation.jobs || [];
  const latest = schedule.latest_job || jobs[0];

  if (!schedule.enabled) {
    setText("#schedule-state", "ĐÃ TẮT", "muted");
    setText("#health-next-job", "Đã tắt", "muted");
  } else if (schedule.current_job_status === "RUNNING") {
    setText("#schedule-state", "ĐANG CHẠY", "warning");
    setText("#health-next-job", "Đang chạy", "warning");
  } else if (schedule.due_now) {
    setText("#schedule-state", "ĐẾN HẠN", "warning");
    setText("#health-next-job", "Chờ main.py nhận job", "warning");
  } else {
    setText("#schedule-state", "ĐÃ LÊN LỊCH", "positive");
    setText("#health-next-job", localTime(schedule.next_run_utc || schedule.next_run_ms));
  }
  setText(
    "#health-last-job",
    latest ? jobStatusLabel(latest.status) : "Chưa chạy",
    latest?.status === "FAILED" ? "negative" : latest?.status === "RUNNING" ? "warning" : "muted",
  );
  const clock = `${String(schedule.hour_utc ?? 0).padStart(2, "0")}:${String(schedule.minute_utc ?? 0).padStart(2, "0")} UTC`;
  const latestNote = latest
    ? `${jobStatusLabel(latest.status)} · ${reasonLabel(latest.model_reason)} · ${relativeTime(latest.started_at_ms)}`
    : "chưa có job nào trong ledger";
  setText("#automation-note", `Lịch ${clock} mỗi ngày · ${latestNote}. Main.py là tiến trình nhận job; dashboard chỉ đọc.`);

  if (!jobs.length) {
    $("#training-jobs").innerHTML = emptyRow(9, "Chưa có daily learning job. Giữ main.py chạy để nhận slot đầu tiên.");
    return;
  }
  $("#training-jobs").innerHTML = jobs.map((job) => {
    const status = String(job.status || "").toUpperCase();
    const statusClass = status === "SUCCEEDED" ? "tag-success" : status === "FAILED" ? "tag-failed" : status === "RUNNING" ? "tag-confirm" : "tag-wait";
    const model = job.model_status === "trained"
      ? `${job.model_promoted ? "PROMOTED" : "CANDIDATE"} · ${String(job.model_run_id || "").slice(0, 8)}`
      : reasonLabel(job.model_reason || job.model_status);
    const economic = job.economic_status
      ? `${job.economic_promoted ? "SHADOW ACTIVE" : "SHADOW"} · ${reasonLabel(job.economic_reason || job.economic_status)}`
      : "economic chưa chạy";
    const candidate = job.candidate_auc == null
      ? "--"
      : `AUC ${number(job.candidate_auc, 4)} · PF ${job.candidate_profit_factor == null ? "--" : number(job.candidate_profit_factor, 3)}`;
    const active = job.active_backtest_status === "ok"
      ? `${integer(job.active_oos_trades)} lệnh · PF ${job.active_oos_profit_factor == null ? "--" : number(job.active_oos_profit_factor, 3)}`
      : reasonLabel(job.active_backtest_status || "chưa có active model");
    const retest = job.retest_plans == null
      ? "--"
      : `${integer(job.retest_plans)} plan · fill ${percent(job.retest_fill_rate_pct)} · TP ${percent(job.retest_tp_rate_pct)}`;
    const exitLab = job.policy_lab_status
      ? `${String(job.policy_lab_status).replaceAll("_", " ")} · ${job.policy_lab_candidate || "--"}${job.policy_lab_holdout_delta_r == null ? "" : ` · Δ ${number(job.policy_lab_holdout_delta_r, 3)}R`}`
      : "--";
    const entryLab = job.entry_lab_status
      ? `${String(job.entry_lab_status).replaceAll("_", " ")} · ${job.entry_lab_candidate || "--"}${job.entry_lab_evidence_scope === "research_only_holdout_locked" ? " · research/holdout khóa" : ""}${job.entry_lab_fill_delta == null ? "" : ` · fill Δ ${percent(Number(job.entry_lab_fill_delta) * 100, 2, true)}`}${job.entry_lab_utility_delta_r == null ? "" : ` · EV Δ ${number(job.entry_lab_utility_delta_r, 3)}R`}`
      : "--";
    const factory = job.factory_status
      ? `${job.factory_work_performed ? "CÓ DỮ LIỆU MỚI" : String(job.factory_status).replaceAll("_", " ")} · +${integer(job.factory_generated_samples || 0)} sample · +${integer(job.factory_generated_plans || 0)} plan${job.factory_elapsed_seconds == null ? "" : ` · ${number(job.factory_elapsed_seconds, 1)}s`}`
      : "--";
    return `<tr>
      <td><strong>${escapeHtml(localTime(job.scheduled_for_utc || job.scheduled_for_ms))}</strong><small>${escapeHtml(relativeTime(job.scheduled_for_ms))}</small></td>
      <td><span class="tag ${statusClass}">${escapeHtml(jobStatusLabel(status))}</span><small>lần thử ${integer(job.attempt_count || 1)}</small></td>
      <td>${escapeHtml(factory)}</td>
      <td><strong>${escapeHtml(model)}</strong><small>${escapeHtml(reasonLabel(job.model_reason))} · ${escapeHtml(economic)}</small><small>${escapeHtml(trainingEvidence(job.diagnostics))}</small></td>
      <td class="number">${escapeHtml(candidate)}</td>
      <td class="number">${escapeHtml(active)}</td>
      <td class="number">${escapeHtml(retest)}</td>
      <td>${escapeHtml(entryLab)}</td>
      <td>${escapeHtml(exitLab)}</td>
    </tr>`;
  }).join("");
}

function eventLabel(type) {
  const labels = {
    SIGNAL_CREATED: "Setup được ghi nhận",
    ENTRY_TOUCHED: "Đã chạm vùng entry",
    ENTRY_FILLED: "Entry đã khớp",
    FILL_EXECUTION_AUDITED: "Đã chụp thanh khoản sau xác nhận entry",
    INTRABAR_TP1_TOUCH: "TP1 chạm intrabar · tạm thời",
    INTRABAR_STOP_TOUCH: "Stop chạm intrabar · tạm thời",
    INTRABAR_BOTH_TOUCH: "TP1 và stop cùng chạm · chưa rõ thứ tự",
    POSITION_BLOCKED_CORRELATION: "Tài khoản chặn cấp vốn do tương quan",
    POSITION_BLOCKED_PORTFOLIO_RISK: "Tài khoản chặn cấp vốn do hết risk budget",
    POSITION_BLOCKED_CIRCUIT_BREAKER: "Tài khoản chặn cấp vốn do circuit breaker",
    POSITION_REJECTED_EXCHANGE_RULES: "Không cấp vốn vì không đạt rule sàn",
    DATA_REPAIR_PENDING: "Thiếu nến · giữ trạng thái chờ backfill",
    DATA_REPAIR_RECOVERED: "Đã bù đủ nến · tracker tiếp tục",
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
      event.provisional ? "PROVISIONAL — chờ nến đóng" : "",
      event.state && event.state !== "PROVISIONAL" ? String(event.state) : "",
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
  // A slow full report must never rewind a more recent board response.
  if (state.liveBoard && state.boardTime > Number(data.board?.generated_at_ms || 0)) {
    data = {...data, board:state.liveBoard.board, account:state.liveBoard.account};
  }
  state.boardTime = Math.max(state.boardTime, Number(data.board?.generated_at_ms || 0));
  state.liveBoard = {board:data.board, account:data.account};
  renderMetrics(data);
  renderAccount(data);
  renderLearning(data);
  renderPositions(data);
  renderWaiting(data);
  renderPerformance(data);
  renderOutcomeFactory(data);
  renderRegimeEvaluation(data);
  renderFeedback(data);
  renderExecutionLab(data);
  renderPolicyGovernance(data);
  renderEntryPolicyLab(data);
  renderPolicyLab(data);
  renderAutomation(data);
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

function agePrices() {
  $$(".price-age").forEach((node) => {
    // Use server-reported age plus elapsed browser time; tolerate clock skew.
    const age = Number(node.dataset.priceAge) + Math.max(0, Date.now()-Number(node.dataset.priceSeen))/1000;
    const stale = age > Number(node.dataset.staleAfter);
    node.textContent = `${node.dataset.priceSource} · ${number(age, 0)}s${stale ? " · GIÁ CŨ" : ""}`;
    node.classList.toggle("warning", stale);
  });
  if (!state.auto) setText("#price-feed-state", "Đã tạm dừng cập nhật giá", "warning");
  else if (state.priceReceived && Date.now()-state.priceReceived > 5000)
    setText("#price-feed-state", "Mất kết nối bảng giá · đang thử lại", "warning");
}

async function loadPrices() {
  clearTimeout(state.priceTimer);
  if (state.priceLoading || !state.auto || document.hidden) return;
  state.priceLoading = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 4000);
  try {
    const response = await fetch('/api/v1/live-board', {cache:'no-store', signal:controller.signal});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    state.priceReceived = Date.now();
    if (Number(data.board?.generated_at_ms || 0) >= state.boardTime) {
      state.liveBoard = data;
      state.boardTime = Number(data.board.generated_at_ms);
      renderMetrics(data);
      renderAccount(data, false);
      renderPositions(data);
      renderWaiting(data);
    }
    const items = [...(data.board?.waiting || []), ...(data.board?.positions || [])];
    const live = items.filter(item => item.mark_live).length;
    const ws = items.some(item => item.mark_live && item.mark_source === 'mark_ws');
    setText('#price-feed-state', items.length ? `Giá mark: ${live}/${items.length} mới · ${ws ? 'WebSocket' : live ? 'REST dự phòng' : 'chờ nguồn giá'}` : 'Chưa có lệnh cần theo dõi giá', live === items.length ? 'positive' : 'warning');
  } catch (_) {
    setText('#price-feed-state', 'Chưa nhận được giá · đang thử lại', 'warning');
  } finally {
    clearTimeout(timeout);
    state.priceLoading = false;
    if (state.auto && !document.hidden) state.priceTimer = setTimeout(loadPrices, 1000);
  }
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
    if (state.eventTradeId && $("#event-dialog").open) await showTradeEvents(state.eventTradeId, true);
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

async function showTradeEvents(tradeId, refresh = false) {
  if (!tradeId) return;
  const dialog = $("#event-dialog");
  if (refresh && (!dialog.open || state.eventTradeId !== tradeId)) return;
  state.eventTradeId = tradeId;
  const request = ++state.eventRequest;
  if (!refresh) {
    setText("#dialog-title", `Timeline ${tradeId.slice(0, 8)}`);
    $("#dialog-events").innerHTML = `<li><strong>Đang tải…</strong></li>`;
    if (!dialog.open) dialog.showModal();
  }
  try {
    const response = await fetch(`/api/v1/trades/${encodeURIComponent(tradeId)}/events`, { cache: "no-store" });
    if (!response.ok) throw new Error(await response.text());
    const data = await response.json();
    if (request !== state.eventRequest || !dialog.open) return;
    $("#dialog-events").innerHTML = eventItems(data.events || []);
  } catch (error) {
    if (request !== state.eventRequest || !dialog.open) return;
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
  if (state.auto) loadPrices();
  else clearTimeout(state.priceTimer);
});
$("#dialog-close").addEventListener("click", () => $("#event-dialog").close());
$("#event-dialog").addEventListener("close", () => { state.eventTradeId = null; state.eventRequest += 1; });
$("#event-dialog").addEventListener("click", (event) => {
  if (event.target === event.currentTarget) event.currentTarget.close();
});

loadDashboard(true);
loadPrices();
setInterval(agePrices, 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.auto) loadPrices();
  else clearTimeout(state.priceTimer);
});
