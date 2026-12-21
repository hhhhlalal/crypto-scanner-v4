"""
agent_wave_tracker.py
=====================
Autonomous Wave Tracker & Paper Trading AI Agent (AG Kit Software Company).

Cung cấp khả năng:
1. Theo dõi sóng (Donchian breakout, Wave momentum, Multi-timeframe trend alignment, 11-vote confluence).
2. Đưa ra điểm cụ thể: Vùng vào lệnh (Entry retest zone), Điểm Cắt Lỗ (SL), Điểm Chốt Lời (TP1, TP2), Tỷ lệ R:R.
3. Quản lý vốn cố định (Fixed Capital) và định cỡ vị thế (Position Sizing) an toàn (1% risk).
4. Tự động kiểm tra & vào lệnh Paper (Causal execution, không lookahead).
5. Báo cáo PnL, vị thế mở và lệnh chờ.
6. Nhận xét, phân tích lỗi (Trade Post-Mortem, MAE/MFE, nguyên nhân stop-hunt/đảo chiều).
7. Học tập cải thiện (Feedback Engine resolve, meta-labeling, cập nhật trọng số dự đoán).

Sử dụng:
  - Tương tác: python agent_wave_tracker.py
  - CLI: python agent_wave_tracker.py --symbols BTC,ETH,SOL --capital 100 --all
  - Quét sóng: python agent_wave_tracker.py --symbols BTC/USDT,SOL/USDT --scan
  - Báo cáo PnL: python agent_wave_tracker.py --report-pnl
  - Phân tích lỗi: python agent_wave_tracker.py --analyze-errors
  - Học tập: python agent_wave_tracker.py --learn
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
from dataclasses import replace
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO, PAPER_TRACKER, SCANNER
from learning.training.feedback import FeedbackEngine
from learning.tracking.dashboard import format_paper_account_lines, format_paper_board_lines
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from scanner.core import ScannerCore
from utils.logger import get_logger

log = get_logger("agent_wave_tracker")


def normalize_symbol(s: str) -> str:
    """Chuẩn hóa ký hiệu coin thành định dạng chuẩn của sàn (vd: BTC -> BTC/USDT)."""
    clean = s.strip().upper()
    # Hỗ trợ quy đổi Vàng sang PAXG/USDT (contract vàng crypto USD-M trên sàn Binance)
    if clean in ("XAU", "GOLD", "XAU/USDT", "GOLD/USDT", "XAUUSDT", "GOLDUSDT"):
        return "PAXG/USDT"
    if clean.startswith("XAU/") or clean.startswith("GOLD/"):
        return "PAXG/USDT"
    if not re.fullmatch(r"[A-Z0-9]+(?:/[A-Z0-9]+)?(?::[A-Z0-9]+)?", clean):
        raise ValueError("Invalid symbol")
    if "/" in clean:
        return clean
    if clean == "USDT":
        raise ValueError("Symbol requires a base asset")
    if clean.endswith("USDT"):
        base = clean[:-4]
        return f"{base}/USDT"
    return f"{clean}/USDT"


def parse_symbols_input(raw: str) -> List[str]:
    """Phân tích chuỗi coin người dùng nhập, loại bỏ khoảng trắng và chuẩn hóa."""
    parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    normalized = [normalize_symbol(p) for p in parts]
    return list(dict.fromkeys(normalized))


class WaveTrackerAgent:
    """Agent chuyên gia theo dõi sóng, phân tích lệnh, quản lý vốn cố định và học tập cải thiện."""

    def __init__(self, capital: Optional[float] = None, database_path: Optional[str] = None):
        if capital is not None and (isinstance(capital, bool) or not math.isfinite(float(capital)) or float(capital) <= 0):
            raise ValueError("Capital must be a finite positive number")
        self.db_path = str(database_path or LEARNING.database_path)
        self.learning_config = replace(LEARNING, database_path=self.db_path)
        self.scanner = ScannerCore(learning_config=self.learning_config)
        coordinator = self.scanner.learning
        self.store = coordinator.store if coordinator is not None else LearningStore(self.db_path)
        self.tracker = coordinator.paper_tracker if coordinator is not None else PaperTradeTracker(self.store, PAPER_TRACKER)
        self.portfolio = self.tracker.portfolio
        self.feedback_engine = coordinator.feedback if coordinator is not None else FeedbackEngine(self.store, self.learning_config)
        if capital is not None:
            self.portfolio.configure_initial_capital(capital)
        with self.store._connect() as conn:
            account = self.portfolio._account(conn)
            self.capital = float(account["initial_balance_usdt"]) if account is not None else float(PAPER_PORTFOLIO.initial_balance_usdt)

    async def initialize_capital(self, capital: float) -> None:
        """Only an unused account can change its initial capital."""
        self.capital = await asyncio.to_thread(self.portfolio.configure_initial_capital, capital)

    def get_focus_symbols(self) -> List[str]:
        """Lấy danh sách các coin trọng tâm hiện tại (từ DB hoặc cấu hình)."""
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT value FROM learning_metadata WHERE key = 'user_focus_symbols'"
            ).fetchone()
            if row and row[0]:
                try:
                    loaded = json.loads(row[0])
                    if isinstance(loaded, list) and loaded:
                        return [str(s) for s in loaded]
                except Exception:
                    pass
        return list(SCANNER.focus_symbols)

    def set_focus_symbols(self, symbols: Sequence[str]) -> List[str]:
        """Cập nhật danh sách coin trọng tâm do người dùng chọn."""
        normalized = [normalize_symbol(s) for s in symbols]
        unique_syms = list(dict.fromkeys(normalized))
        if not 1 <= len(unique_syms) <= 50:
            raise ValueError("Provide between 1 and 50 symbols")
        with self.store._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO learning_metadata(key, value, updated_at_ms) VALUES (?, ?, ?)",
                ("user_focus_symbols", json.dumps(unique_syms), int(time.time() * 1000)),
            )
        return unique_syms

    def update_with_live_prices(
        self, quotes: Dict[str, Dict[str, Any]], *, now_ms: Optional[int] = None
    ) -> Dict[str, Any]:
        """Khớp lệnh theo đúng giá live thời gian thực và cập nhật vị thế (không chờ nến đóng)."""
        return self.tracker.update_with_live_prices(quotes, now_ms=now_ms)

    def calculate_position_sizing(
        self, entry: float, stop_loss: float, risk_pct: float = 0.01,
        max_leverage: Optional[float] = None, *, snapshot: Optional[Dict[str, Any]] = None,
        trade: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Preview uses the allocator's sizing adapter with available signal metadata."""
        from learning.portfolio.sizing import calculate_sizing
        try:
            if (any(isinstance(v, bool) or not math.isfinite(float(v)) for v in (entry, stop_loss, risk_pct))
                    or not 0 < risk_pct <= 0.01):
                raise ValueError("Invalid prices or risk fraction")
            context = dict(trade or {})
            context.setdefault("symbol", "PREVIEW/USDT")
            context.setdefault("side", "LONG" if stop_loss < entry else "SHORT")
            context.update(actual_entry_price=entry, stop_loss=stop_loss)
            account = self.portfolio.snapshot() if snapshot is None else snapshot
            sizing, source = calculate_sizing(self.portfolio.config, self.learning_config,
                context, account, is_preview=True, risk_per_trade_pct=risk_pct*100,
                max_leverage=max_leverage)
        except (TypeError, ValueError, OverflowError):
            return {"error": "Invalid sizing inputs", "preview_only": True}
        payload = {
            "capital_usdt": self.capital, "sizing_equity_usdt": sizing.risk_equity_usdt,
            "risk_pct": min(risk_pct*100, float(self.portfolio.config.risk_per_trade_pct), 1.0),
            "requested_risk_pct": risk_pct*100, "risk_usdt": sizing.total_risk_at_stop_usdt,
            "stop_risk_usdt": sizing.stop_risk_usdt, "estimated_cost_usdt": sizing.estimated_costs_usdt,
            "stop_distance_pct": abs(entry-stop_loss)/entry*100 if entry > 0 else 0,
            "notional_usdt": sizing.notional_usdt, "quantity": sizing.quantity,
            "recommended_leverage": sizing.effective_leverage, "max_leverage": sizing.max_leverage_allowed,
            "leverage_source": source, "margin_required_usdt": sizing.margin_required_usdt,
            "capped_by_max_leverage": "Sizing constrained by margin/leverage cap" in sizing.reasons,
            "preview_only": True, "risk_calculation": sizing.to_dict(),
            "sizing_context_provided": trade is not None,
            "limitations": "Allocation rechecks current quotes, equity, correlation and circuit breakers at fill time",
        }
        if sizing.status != "APPROVED":
            payload["error"] = sizing.execution_reason
        return payload

    async def scan_waves(self, symbols: List[str], *, execute: bool = False) -> Tuple[Any, List[Dict[str, Any]]]:
        """Quét sóng thị trường, đánh giá cấu trúc đa khung và thiết lập điểm vào lệnh/SL/TP."""
        print(f"\n🌊 ĐANG THEO DÕI SÓNG CHO {len(symbols)} COIN: {', '.join(symbols)}...")
        symbols = list(dict.fromkeys(normalize_symbol(s) for s in symbols))
        if not 1 <= len(symbols) <= 50:
            raise ValueError("Provide between 1 and 50 symbols")
        if execute and self.scanner.learning is None:
            raise ValueError("Paper execution requires an initialized learning coordinator")
        cycle = await self.scanner.run_cycle(symbols=symbols, record_learning=execute)
        selected = {score.symbol for score in cycle.trade_setups}
        results = []
        snapshot = await asyncio.to_thread(self.portfolio.snapshot)

        for symbol in symbols:
            score = cycle.scores.get(symbol)
            ta = self.scanner.last_ta_by_symbol.get(symbol)

            entry_data: Dict[str, Any] = {
                "symbol": symbol,
                "current_price": ta.last_close if ta else 0.0,
                "wave_signal": getattr(ta, "wave_signal", None) or "TÍCH LŨY / CHƯA RÕ SÓNG",
                "short_term_score": getattr(ta, "short_term_score", 50.0),
                "medium_term_score": getattr(ta, "medium_term_score", 50.0),
                "confluence_ratio": getattr(ta, "confluence_ratio", 0.0),
                "has_setup": False,
                "plan": None,
                "sizing": None,
            }

            if score and score.trade_plan and score.actionable and symbol in selected:
                plan = score.trade_plan
                entry_data["has_setup"] = True
                entry_data["grade"] = score.setup_grade or "Ungraded"
                entry_data["score"] = score.setup_score
                entry_data["side"] = plan.side
                entry_data["entry"] = plan.entry
                entry_data["entry_low"] = plan.entry_low
                entry_data["entry_high"] = plan.entry_high
                entry_data["entry_status"] = plan.entry_status
                entry_data["stop_loss"] = plan.stop_loss
                entry_data["sl_basis"] = plan.sl_basis
                entry_data["take_profit_1"] = plan.take_profit_1
                entry_data["tp1_basis"] = plan.tp1_basis
                entry_data["take_profit_2"] = plan.take_profit_2
                entry_data["tp2_basis"] = plan.tp2_basis
                entry_data["risk_reward_1"] = plan.risk_reward_1
                entry_data["risk_reward_2"] = plan.risk_reward_2
                entry_data["funding_adjusted_rr1"] = plan.funding_adjusted_rr1
                from learning.portfolio.sizing import signal_context
                context = {**signal_context(self.scanner.last_universe.get(symbol), score),
                    "symbol": symbol, "side": plan.side, "timeframe": self.tracker.config.timeframe,
                    "tracking_horizon_bars": self.tracker.config.horizon_bars,
                    "execution_model": "candle-confirmed"}
                entry_data["sizing"] = self.calculate_position_sizing(plan.entry, plan.stop_loss,
                    snapshot=snapshot, trade=context)

            results.append(entry_data)

        return cycle, results

    async def scan_scalp(
        self, symbols: List[str], *, execute: bool = False
    ) -> Tuple[List[Any], List[Dict[str, Any]]]:
        """Bắt sóng ngắn để đánh Scalp (Triple Screen, FVG, Micro-VWAP)."""
        from config.execution import EXECUTION
        if EXECUTION.trading_mode == "SWING_ONLY":
            return [], []
        symbols = list(dict.fromkeys(normalize_symbol(s) for s in symbols))[:EXECUTION.max_scalp_symbols]
        if not 1 <= len(symbols) <= 50:
            raise ValueError("Provide between 1 and 50 symbols")

        universe = await self.scanner.collector.fetch_universe(symbols, include_derivatives=False)
        ta_by_symbol = await self.scanner._compute_ta_pool(universe)
        self.scanner.last_universe = universe
        self.scanner.last_ta_by_symbol = ta_by_symbol
        from learning.capture.market_observations import capture_observations_safely
        await asyncio.to_thread(capture_observations_safely, self.store, ta_by_symbol)
        signals = await self.scanner._run_scalp_pass(ta_by_symbol, universe)

        registration = None
        if execute and signals:
            registration = self.tracker.register_scalp_setups(
                exchange="binance",
                scalp_signals=signals,
                ta_by_symbol=ta_by_symbol,
                universe=universe,
                flow_snapshots=getattr(self.scanner, '_scalp_flow_snapshots', {}),
                source="agent_wave",
                ranked_out=getattr(self.scanner, 'last_scalp_ranked_out', []),
            )
        elif signals or getattr(self.scanner, 'last_scalp_ranked_out', []):
            # P0.7: xem trước không đăng ký; vẫn ghi để phễu agent-wave đủ.
            log_decisions = getattr(self.tracker, "log_scalp_decisions", None)
            if callable(log_decisions):
                total = len(signals) + len(getattr(self.scanner, 'last_scalp_ranked_out', []))
                log_decisions(exchange="binance",
                              signals=[(rank, total, sig) for rank, sig in enumerate(signals, 1)],
                              ta_by_symbol=ta_by_symbol, outcome="not_registered",
                              reason="agent_wave_preview_without_execute", source="agent_wave")
                log_decisions(exchange="binance",
                              signals=list(getattr(self.scanner, 'last_scalp_ranked_out', [])),
                              ta_by_symbol=ta_by_symbol, outcome="ranked_out",
                              reason="cut_before_registration", source="agent_wave")

        results = []
        snapshot = await asyncio.to_thread(self.portfolio.snapshot)
        for sig in signals:
            sym = sig.symbol
            plan = sig.trade_plan
            data = {
                "symbol": sym,
                "tide": sig.tide,
                "ripple_confirmed": sig.ripple_confirmed,
                "wave_screens": sig.wave_screens_confirmed,
                "fvg_zone": sig.fvg_zone,
                "vwap_deviation": sig.vwap_deviation,
                "confluence": sig.confluence_factors,
                "note": sig.note,
                "plan": None,
                "sizing": None,
            }
            if plan:
                data["plan"] = {
                    "side": plan.side,
                    "entry": plan.entry,
                    "entry_low": plan.entry_low,
                    "entry_high": plan.entry_high,
                    "stop_loss": plan.stop_loss,
                    "take_profit_1": plan.take_profit,
                    "take_profit_2": plan.take_profit_2,
                    "risk_reward": plan.risk_reward,
                    "basis": plan.basis,
                }
                from learning.portfolio.sizing import signal_context
                context = {**signal_context(universe.get(sym)), "symbol": sym, "side": plan.side,
                    "timeframe": "5m", "tracking_horizon_bars": 48,
                    "execution_model": "bid-ask-single-entry-v1"}
                data["sizing"] = self.calculate_position_sizing(
                    plan.entry, plan.stop_loss, snapshot=snapshot, trade=context
                )
            results.append(data)

        return signals, results

    def print_scalp_analysis(self, scalp_results: List[Dict[str, Any]]) -> None:
        """In báo cáo phân tích sóng ngắn Scalping chi tiết."""
        print("\n" + "=" * 95)
        print(f"⚡ BÁO CÁO BẮT SÓNG NGẮN SCALP (VỐN KIỂM THỬ: {self.capital:g} USDT)")
        print("=" * 95)

        if not scalp_results:
            print("⏳ Hiện chưa có setup Scalp nào đạt đủ đồng thuận chuyên gia (Triple Screen / FVG).")
            print("=" * 95)
            return

        for res in scalp_results:
            sym = res["symbol"]
            tide = res["tide"]
            conf = ", ".join(res["confluence"])
            print(f"\n🔹 COIN: {sym} | Con nước chính (1h): {tide}")
            print(f"   🌊 Đồng thuận: {conf}")
            print(f"   📝 Ghi chú: {res['note']}")
            plan = res["plan"]
            if plan:
                side_badge = "🟢 LONG SCALP" if plan["side"] == "LONG" else "🔴 SHORT SCALP"
                print(f"   🎯 THIẾT LẬP: {side_badge} [Căn cứ: {plan['basis'].upper()}]")
                print(f"      📍 Vùng vào lệnh (Sniper Retest): [{plan['entry_low']:g} — {plan['entry_high']:g}] (Entry: {plan['entry']:g})")
                print(f"      🛑 Cắt Lỗ (SL): {plan['stop_loss']:g} | TP1: {plan['take_profit_1']:g} (R:R = 1:{plan['risk_reward']:.2f})")
                if plan.get("take_profit_2"):
                    print(f"      🎯 Chốt Lời 2 (TP2): {plan['take_profit_2']:g}")
        print("\n" + "=" * 95)

    async def run_auto_scalp_cycle(
        self, symbols: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Thực hiện một chu kỳ tự động hóa Scalp: quét sóng ngắn -> khớp live ticks -> kiểm tra TP/SL."""
        syms = symbols or self.get_focus_symbols()
        scalp_signals, scalp_results = await self.scan_scalp(syms, execute=True)
        live_update = {"mode": "independent_book_stream"}
        return {
            "status": "success",
            "timestamp": int(time.time() * 1000),
            "timestamp_ms": int(time.time() * 1000),
            "symbols_scanned": syms,
            "symbols": syms,
            "scalp_signals_count": len(scalp_signals),
            "scalp_signals_found": len(scalp_signals),
            "scalp_results": scalp_results,
            "matching": live_update,
            "live_matching": live_update,
        }

    def print_wave_analysis(self, wave_results: List[Dict[str, Any]]) -> None:
        """In báo cáo phân tích sóng và các điểm Vào / SL / TP chi tiết ra màn hình."""
        print("\n" + "=" * 95)
        print(f"📊 BÁO CÁO PHÂN TÍCH SÓNG & ĐIỂM VÀO LỆNH (VỐN KIỂM THỬ: {self.capital:g} USDT)")
        print("=" * 95)

        for res in wave_results:
            sym = res["symbol"]
            price = res["current_price"]
            wave = res["wave_signal"]
            short_s = res["short_term_score"]
            med_s = res["medium_term_score"]
            conf = res["confluence_ratio"] * 100

            print(f"\n🔹 COIN: {sym} | Giá hiện tại: {price:g} USDT")
            print(f"   🌊 Tín hiệu sóng: {wave}")
            print(f"   📈 Xu hướng ngắn hạn (15m/1h): {short_s:.1f}/100 | Trung hạn (4h/1D): {med_s:.1f}/100 | Đồng thuận: {conf:.0f}%")

            if not res["has_setup"]:
                print("   ⏳ TRẠNG THÁI: CHƯA CÓ ĐIỂM VÀO AN TOÀN (Đang chờ sóng rõ ràng hoặc chưa đạt đủ điều kiện Retest)")
                continue

            side = res["side"]
            entry = res["entry"]
            entry_low = res["entry_low"]
            entry_high = res["entry_high"]
            sl = res["stop_loss"]
            tp1 = res["take_profit_1"]
            tp2 = res["take_profit_2"]
            rr1 = res["risk_reward_1"]
            rr2 = res["risk_reward_2"]
            adj_rr1 = res.get("funding_adjusted_rr1")
            grade = res["grade"]
            score = res["score"]
            sizing = res["sizing"]

            sl_dist = abs(entry - sl) / entry * 100
            tp1_dist = abs(tp1 - entry) / entry * 100
            tp2_dist = abs(tp2 - entry) / entry * 100 if tp2 else 0.0

            side_badge = "🟢 LONG (MUA)" if side == "LONG" else "🔴 SHORT (BÁN)"
            print(f"   🎯 THIẾT LẬP LỆNH: {side_badge} [Hạng {grade} - Điểm {score:.1f}/100]")
            print(f"      📍 Vùng vào lệnh (Retest Zone): [{entry_low:g} — {entry_high:g}] (Điểm chuẩn: {entry:g})")
            print(f"      🛑 Cắt Lỗ (SL): {sl:g} ({sl_dist:.2f}%) [Căn cứ: {res['sl_basis'].upper()}]")
            print(f"      🎯 Chốt Lời 1 (TP1): {tp1:g} (+{tp1_dist:.2f}%) | R:R = 1:{rr1:.2f} [Căn cứ: {res['tp1_basis'].upper()}]")
            if tp2:
                print(f"      🎯 Chốt Lời 2 (TP2): {tp2:g} (+{tp2_dist:.2f}%) | R:R = 1:{rr2:.2f} [Căn cứ: {res['tp2_basis'].upper()}]")
            if adj_rr1:
                print(f"      💰 R:R sau Funding (Horizon): 1:{adj_rr1:.2f}")

            if sizing and "error" not in sizing:
                print(f"   📦 ƯỚC TÍNH (CHƯA QUA GATE THỰC THI) THEO VỐN {self.capital:g} USDT (Rủi ro ước tính: {sizing['risk_usdt']} USDT):")
                print(f"      - Khối lượng vị thế: {sizing['notional_usdt']} USDT ({sizing['quantity']} {sym.split('/')[0]})")
                print(f"      - Đòn bẩy khuyến nghị: {sizing['recommended_leverage']}x | Ký quỹ yêu cầu: {sizing['margin_required_usdt']} USDT")
        print("\n" + "=" * 95)

    def print_pnl_report(self) -> None:
        """Báo cáo PnL, số dư, tỷ lệ thắng, các vị thế mở và lệnh đang chờ."""
        snapshot = self.portfolio.snapshot()
        board = self.tracker.active_board(universe=self.scanner.last_universe or None)

        print("\n" + "=" * 95)
        print(f"💼 BÁO CÁO PNL & TÀI SẢN AGENT (Crypto Scanner v{APP_VERSION})")
        print("=" * 95)
        for line in format_paper_account_lines(snapshot):
            print(f"  {line}")
        print("-" * 95)
        for line in format_paper_board_lines(board):
            print(f"  {line}")
        print("=" * 95)

    def analyze_trade_errors(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Phân tích chi tiết các lệnh đã đóng: MAE, MFE, slippage, nhận xét nguyên nhân và khuyến nghị."""
        query = """
        SELECT paper_trade_id, symbol, side, timeframe, signal_time_ms,
               planned_entry, actual_entry_price, stop_loss, take_profit_1,
               status, exit_price, exit_time_ms, wait_bars, holding_bars,
               mfe_pct, mae_pct, mfe_r, mae_r, gross_r, cost_r, net_r
        FROM paper_trades
        WHERE status NOT IN ('WAIT_ENTRY', 'WAIT_CONFIRMATION', 'OPEN', 'PARTIAL_OPEN', 'DATA_REPAIR_PENDING')
        ORDER BY exit_time_ms DESC
        LIMIT ?
        """
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        analyses = []
        with self.store._connect() as conn:
            rows = conn.execute(query, (limit,)).fetchall()

        if not rows:
            print("\nℹ️ Chưa có lệnh nào đã đóng trong lịch sử để phân tích lỗi.")
            return []

        print("\n" + "=" * 95)
        print(f"🔍 NHẬN XÉT & PHÂN TÍCH LỖI {len(rows)} LỆNH ĐÃ ĐÓNG GẦN NHẤT (POST-MORTEM & ERROR ANALYSIS)")
        print("=" * 95)

        for row in rows:
            trade = dict(row)
            sym = trade["symbol"]
            side = trade["side"]
            status = trade["status"]
            entry = trade["actual_entry_price"] or trade["planned_entry"]
            exit_p = trade["exit_price"]
            net_r = trade["net_r"] or 0.0
            mae_pct = trade["mae_pct"] or 0.0
            mfe_pct = trade["mfe_pct"] or 0.0
            mfe_r = trade["mfe_r"] or 0.0
            holding = trade["holding_bars"] or 0

            # Descriptive evidence only: an exit near SL does not prove a reversal or stop hunt.
            if "NO_FILL" in status:
                verdict = "⏳ CHƯA KHỚP (NO FILL)"
                diagnosis = "Setup kết thúc mà chưa khớp lệnh."
            elif trade["net_r"] is None:
                verdict = "⚪ CHƯA CÓ KẾT QUẢ NET"
                diagnosis = "Chưa đủ dữ liệu chi phí và kết quả ròng để phân loại thắng/thua."
            elif net_r > 0:
                verdict = "✅ THẮNG (NET WIN)"
                diagnosis = "Kết quả ròng dương sau chi phí được mô phỏng."
            elif net_r < 0:
                verdict = "❌ THUA (NET LOSS)"
                diagnosis = "Kết quả ròng âm sau chi phí được mô phỏng."
            else:
                verdict = "🛡️ HÒA VỐN (NET BREAKEVEN)"
                diagnosis = "Kết quả ròng bằng không trong dữ liệu hiện có."
            if status.startswith("SL"):
                diagnosis += f" Lệnh thoát tại SL; MFE ghi nhận {mfe_r:.2f}R. Không đủ bằng chứng kết luận stop hunt hoặc lỗi trailing."
            recommendation = "So sánh chính sách bằng replay point-in-time và tập đánh giá riêng trước khi thay đổi; không tự áp dụng từ một lệnh."

            item = {
                "symbol": sym,
                "side": side,
                "status": status,
                "verdict": verdict,
                "entry": entry,
                "exit": exit_p,
                "net_r": round(net_r, 2) if trade["net_r"] is not None else None,
                "mae_pct": round(mae_pct, 2),
                "mfe_pct": round(mfe_pct, 2),
                "holding_bars": holding,
                "diagnosis": diagnosis,
                "recommendation": recommendation,
            }
            analyses.append(item)

            entry_disp = f"{entry:g}" if entry is not None else "N/A"
            exit_disp = f"{exit_p:g}" if exit_p is not None else "N/A"
            print(f"\n[{verdict}] {sym} ({side}) | Trạng thái: {status}")
            print(f"   Entry: {entry_disp} -> Exit: {exit_disp} | Net R: {net_r:+.2f}R | Giữ: {holding} nến")
            print(f"   📉 Drawdown tối đa (MAE): {mae_pct:.2f}% | 📈 Lãi cao nhất (MFE): {mfe_pct:.2f}% ({mfe_r:.1f}R)")
            print(f"   💡 Nhận xét: {diagnosis}")
            print(f"   🎯 Khuyến nghị cải thiện: {recommendation}")

        print("\n" + "=" * 95)
        return analyses

    async def run_feedback_learning(self) -> Dict[str, Any]:
        """Kích hoạt cơ chế Feedback Learning, gán nhãn thực tế từ các lệnh đã đóng và cập nhật mô hình."""
        print("\n🧠 ĐANG HỌC TẬP TỪ DỮ LIỆU ĐÃ THU ĐƯỢC (FEEDBACK ENGINE & ADAPTIVE LEARNING)...")
        resolution = await asyncio.to_thread(self.feedback_engine.resolve)
        if Path(self.db_path).resolve() != Path(LEARNING.database_path).resolve():
            maintenance = {"status": "disabled", "reason": "Custom DB requires isolated model configuration before training"}
        else:
            maintenance = await self.scanner.run_learning_maintenance()

        print("=" * 95)
        print("🎓 BÁO CÁO HỌC TẬP & CẢI THIỆN MÔ HÌNH:")
        print(f"  - Phân giải nhãn mới (Feedback Resolve): {resolution}")
        if maintenance.get("status") != "disabled":
            job = dict(maintenance.get("job") or {})
            res = dict(job.get("result") or {})
            print(f"  - Shadow Model Governance: {res.get('status', 'idle')} (Promoted: {res.get('promoted', False)})")
            if res.get("decision_reason"):
                print(f"  - Lý do quyết định mô hình: {res.get('decision_reason')}")
        else:
            print("  - Adaptive learning maintenance: Sẵn sàng ghi nhận dữ liệu mới.")
        print("  => Chỉ kết quả resolve/maintenance ở trên đã được xác nhận; không bảo đảm có model mới hoặc hiệu quả tốt hơn.")
        print("=" * 95)
        return {"resolution": resolution, "maintenance": maintenance}

    async def close(self) -> None:
        """Đóng an toàn các kết nối collector và sentiment."""
        await self.scanner.close()


async def interactive_menu(agent: WaveTrackerAgent) -> None:
    """Giao diện dòng lệnh tương tác trực tiếp với người dùng."""
    default_symbols = agent.get_focus_symbols()
    symbols = default_symbols

    from learning.paper_lab.registry import guard
    while True:
        guard()
        print("\n" + "#" * 80)
        print("🚀 AI WAVE TRACKER AGENT (POWERED BY AG KIT SOFTWARE COMPANY)")
        print(f"   Vốn kiểm thử: {agent.capital:g} USDT | Danh sách coin hiện tại: {', '.join(symbols)}")
        print("#" * 80)
        print("1. Nhập danh sách đồng coin mới & Đặt số vốn kiểm thử")
        print("2. Quét sóng & Đưa ra điểm Vào lệnh, SL, TP (Wave Tracker)")
        print("3. Tự động kiểm tra & Vào lệnh Paper (Auto Trade Execution)")
        print("4. Xem Báo cáo PnL & Vị thế hiện tại (PnL Report)")
        print("5. Nhận xét & Phân tích lỗi các lệnh đã đóng (Error Analysis)")
        print("6. Kích hoạt Học tập & Cải thiện mô hình (Feedback Learning)")
        print("7. Chạy TOÀN TRÌNH TỰ ĐỘNG (Quét -> Vào lệnh -> Báo cáo -> Phân tích -> Học tập)")
        print("8. ⚡ Bắt sóng ngắn SCALP chuyên gia (Triple Screen / FVG / Micro-VWAP)")
        print("9. 🤖 Chạy 1 chu kỳ AUTO-SCALP (Quét sóng ngắn -> Khớp live tick)")
        print("0. Thoát")
        print("#" * 80)

        choice = input("👉 Chọn chức năng (0-9): ").strip()

        if choice == "0":
            print("\nCảm ơn bạn đã sử dụng Wave Tracker Agent. Tạm biệt!")
            break
        elif choice == "1":
            raw_syms = input(f"Nhập danh sách coin (cách nhau bởi dấu phẩy, để trống giữ nguyên {', '.join(symbols)}): ").strip()
            if raw_syms:
                symbols = parse_symbols_input(raw_syms)
            raw_cap = input(f"Nhập số vốn cố định USDT (để trống giữ nguyên {agent.capital:g} USDT): ").strip()
            if raw_cap:
                try:
                    new_cap = float(raw_cap)
                    await agent.initialize_capital(new_cap)
                except ValueError:
                    print("⚠️ Số vốn không hợp lệ, giữ nguyên vốn cũ.")
            print(f"✅ Đã cập nhật: {len(symbols)} coin | Vốn: {agent.capital:g} USDT")
        elif choice == "2":
            _, wave_results = await agent.scan_waves(symbols)
            agent.print_wave_analysis(wave_results)
        elif choice == "3":
            print(f"\n⚡ Đang chạy chu kỳ quét & kiểm tra vào lệnh tự động cho {len(symbols)} coin...")
            cycle, wave_results = await agent.scan_waves(symbols, execute=True)
            agent.print_wave_analysis(wave_results)
            agent.print_pnl_report()
        elif choice == "4":
            agent.print_pnl_report()
        elif choice == "5":
            agent.analyze_trade_errors()
        elif choice == "6":
            await agent.run_feedback_learning()
        elif choice == "7":
            print(f"\n🚀 BẮT ĐẦU CHẠY TOÀN TRÌNH TỰ ĐỘNG CHO {', '.join(symbols)}...")
            _, wave_results = await agent.scan_waves(symbols, execute=True)
            agent.print_wave_analysis(wave_results)
            agent.print_pnl_report()
            agent.analyze_trade_errors()
            await agent.run_feedback_learning()
            print("\n🎉 Hoàn tất chu kỳ làm việc của Wave Tracker Agent!")
        elif choice == "8":
            _, scalp_results = await agent.scan_scalp(symbols, execute=False)
            agent.print_scalp_analysis(scalp_results)
        elif choice == "9":
            print(f"\n⚡ Đang chạy chu kỳ Auto-Scalp cho {len(symbols)} coin...")
            auto_res = await agent.run_auto_scalp_cycle(symbols)
            agent.print_scalp_analysis(auto_res.get("scalp_results", []))
            match_res = auto_res.get("live_matching", {})
            print(f"   🎯 Khớp lệnh Live: Filled={match_res.get('filled', 0)}, Exited={match_res.get('exited', 0)}, Transitions={len(match_res.get('transitions', []))}")
            agent.print_pnl_report()
        else:
            print("⚠️ Lựa chọn không hợp lệ, vui lòng chọn từ 0 đến 9.")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Autonomous Wave Tracker & Paper Trading AI Agent")
    parser.add_argument("--symbols", type=str, default=None, help="Danh sách coin cần theo dõi (vd: BTC/USDT,ETH/USDT,SOL/USDT)")
    parser.add_argument("--capital", type=float, default=None, help="Số vốn cố định USDT để làm dữ liệu phân tích và test")
    parser.add_argument("--scan", action="store_true", help="Chỉ quét sóng và hiển thị điểm vào lệnh, SL, TP")
    parser.add_argument("--scalp", action="store_true", help="Bắt sóng ngắn Scalping chuyên gia (Triple Screen, FVG, Micro-VWAP)")
    parser.add_argument("--auto-scalp", action="store_true", help="Tự động hóa hoàn toàn Scalping: quét sóng ngắn, khớp live tick")
    parser.add_argument("--auto-trade", action="store_true", help="Quét và tự động kiểm tra vào lệnh paper")
    parser.add_argument("--report-pnl", action="store_true", help="In báo cáo PnL và danh sách vị thế")
    parser.add_argument("--analyze-errors", action="store_true", help="Nhận xét và phân tích lỗi các lệnh đã đóng")
    parser.add_argument("--learn", action="store_true", help="Kích hoạt Feedback Learning gán nhãn và cải thiện mô hình")
    parser.add_argument("--all", action="store_true", help="Chạy toàn trình: Quét sóng -> Vào lệnh -> PnL -> Phân tích lỗi -> Học tập")
    parser.add_argument("--watch", action="store_true", help="Chạy lặp lại liên tục theo chu kỳ")
    parser.add_argument("--interval", type=int, default=60, help="Khoảng thời gian nghỉ giữa các chu kỳ watch (giây, mặc định 60)")
    parser.add_argument("--version", action="version", version=f"Crypto Scanner Wave Agent v{APP_VERSION}")
    parser.add_argument("--database", default=LEARNING.database_path, help="SQLite database path")
    args = parser.parse_args()
    from learning.paper_lab.registry import guard
    guard()
    if args.interval <= 0:
        parser.error("--interval must be positive")
    if args.watch and not any((args.scan, args.scalp, args.auto_scalp, args.auto_trade, args.report_pnl, args.analyze_errors, args.learn, args.all)):
        args.scan = True

    symbols = parse_symbols_input(args.symbols) if args.symbols else ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    agent = WaveTrackerAgent(capital=args.capital, database_path=args.database)

    try:
        if args.capital is not None:
            await agent.initialize_capital(args.capital)

        # Nếu không có cờ lệnh nào -> mở menu tương tác
        if not (args.scan or args.scalp or args.auto_scalp or args.auto_trade or args.report_pnl or args.analyze_errors or args.learn or args.all or args.watch):
            await interactive_menu(agent)
            return

        async def _run_pipeline():
            guard()
            if args.scalp:
                _, scalp_results = await agent.scan_scalp(symbols, execute=args.auto_trade or args.all)
                agent.print_scalp_analysis(scalp_results)

            if args.auto_scalp:
                auto_res = await agent.run_auto_scalp_cycle(symbols)
                agent.print_scalp_analysis(auto_res.get("scalp_results", []))
                match_res = auto_res.get("live_matching", {})
                print(f"🎯 Khớp lệnh Live: Filled={match_res.get('filled', 0)}, Exited={match_res.get('exited', 0)}, Transitions={len(match_res.get('transitions', []))}")

            if args.scan or args.auto_trade or args.all:
                _, wave_results = await agent.scan_waves(symbols, execute=args.auto_trade or args.all)
                agent.print_wave_analysis(wave_results)

            if args.report_pnl or args.auto_trade or args.all or args.auto_scalp:
                agent.print_pnl_report()

            if args.analyze_errors or args.all:
                agent.analyze_trade_errors()

            if args.learn or args.all:
                await agent.run_feedback_learning()

        if args.watch:
            print(f"🔄 Chế độ Watch kích hoạt: Agent sẽ tự động lặp lại sau mỗi {args.interval} giây. Bấm Ctrl+C để dừng.")
            while True:
                await _run_pipeline()
                await asyncio.sleep(args.interval)
        else:
            await _run_pipeline()

    finally:
        await agent.close()


if __name__ == "__main__":
    asyncio.run(main())
