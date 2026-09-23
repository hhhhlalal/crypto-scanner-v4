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
import os
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO, PAPER_TRACKER, SCANNER
from learning.feedback import FeedbackEngine
from learning.paper_dashboard import format_paper_account_lines, format_paper_board_lines
from learning.paper_portfolio import PaperPortfolio
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from scanner_core import ScannerCore
from utils.logger import get_logger

log = get_logger("agent_wave_tracker")


def normalize_symbol(s: str) -> str:
    """Chuẩn hóa ký hiệu coin thành định dạng chuẩn của sàn (vd: BTC -> BTC/USDT)."""
    clean = s.strip().upper()
    if "/" in clean:
        return clean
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
        self.db_path = database_path or LEARNING.database_path
        self.store = LearningStore(self.db_path)
        self.capital = float(capital) if capital is not None else float(PAPER_PORTFOLIO.initial_balance_usdt)
        self.scanner = ScannerCore()
        self.portfolio = PaperPortfolio(self.store, PAPER_PORTFOLIO)
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER)
        self.feedback_engine = FeedbackEngine(self.store)

    async def initialize_capital(self, capital: float) -> None:
        """Cài đặt hoặc cập nhật mức vốn cố định cho tài khoản kiểm thử."""
        self.capital = float(capital)
        acc_id = self.portfolio.account_id
        try:
            with self.store._connect() as conn:
                conn.execute(
                    "UPDATE paper_accounts SET initial_balance_usdt=?, realized_balance_usdt=? WHERE account_id=?",
                    (self.capital, self.capital, acc_id),
                )
            log.info(f"Đã thiết lập vốn cố định cho Agent Paper Account [{acc_id}]: {self.capital:g} USDT")
        except Exception as e:
            log.warning(f"Lỗi khi cập nhật vốn cố định: {e}")

    def calculate_position_sizing(
        self,
        entry: float,
        stop_loss: float,
        risk_pct: float = 0.01,
        max_leverage: float = 5.0,
    ) -> Dict[str, Any]:
        """Tính toán quản lý vốn: rủi ro 1% tài khoản, khối lượng, ký quỹ và đòn bẩy khuyến nghị."""
        if entry <= 0 or stop_loss <= 0 or entry == stop_loss:
            return {"error": "Invalid price geometry"}

        risk_usdt = self.capital * risk_pct
        stop_dist_pct = abs(entry - stop_loss) / entry

        if stop_dist_pct <= 0:
            return {"error": "Stop loss too close to entry"}

        notional_usdt = risk_usdt / stop_dist_pct
        max_notional = self.capital * max_leverage

        capped = False
        if notional_usdt > max_notional:
            notional_usdt = max_notional
            capped = True
            risk_usdt = notional_usdt * stop_dist_pct

        effective_leverage = notional_usdt / self.capital if self.capital > 0 else 1.0
        rec_leverage = round(max(1.0, min(effective_leverage, max_leverage)), 1)
        qty = notional_usdt / entry
        margin_required = notional_usdt / rec_leverage

        return {
            "capital_usdt": self.capital,
            "risk_pct": risk_pct * 100,
            "risk_usdt": round(risk_usdt, 2),
            "stop_distance_pct": round(stop_dist_pct * 100, 2),
            "notional_usdt": round(notional_usdt, 2),
            "quantity": round(qty, 6),
            "recommended_leverage": rec_leverage,
            "margin_required_usdt": round(margin_required, 2),
            "capped_by_max_leverage": capped,
        }

    async def scan_waves(self, symbols: List[str]) -> Tuple[Any, List[Dict[str, Any]]]:
        """Quét sóng thị trường, đánh giá cấu trúc đa khung và thiết lập điểm vào lệnh/SL/TP."""
        print(f"\n🌊 ĐANG THEO DÕI SÓNG CHO {len(symbols)} COIN: {', '.join(symbols)}...")
        cycle = await self.scanner.run_cycle(symbols=symbols)
        results = []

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

            if score and score.trade_plan:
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
                entry_data["sizing"] = self.calculate_position_sizing(plan.entry, plan.stop_loss)

            results.append(entry_data)

        return cycle, results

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
                print(f"   📦 ĐỊNH CỠ LỆNH THEO VỐN {self.capital:g} USDT (Rủi ro 1% = {sizing['risk_usdt']} USDT):")
                print(f"      - Khối lượng vị thế: {sizing['notional_usdt']} USDT ({sizing['quantity']} {sym.split('/')[0]})")
                print(f"      - Đòn bẩy khuyến nghị: {sizing['recommended_leverage']}x | Ký quỹ yêu cầu: {sizing['margin_required_usdt']} USDT")
        print("\n" + "=" * 95)

    def print_pnl_report(self) -> None:
        """Báo cáo PnL, số dư, tỷ lệ thắng, các vị thế mở và lệnh đang chờ."""
        self.portfolio.sync()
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

            # Chẩn đoán nguyên nhân và nhận xét chuyên sâu
            diagnosis = ""
            recommendation = ""
            is_win = status in ("TP1", "TP2") or net_r > 0

            if is_win:
                verdict = "✅ THẮNG (WIN)"
                if mae_pct < 1.0:
                    diagnosis = "ĐIỂM VÀO HOÀN HẢO (Sniping Retest): Giá phản ứng ngay tại vùng entry, hầu như không bị drawdown (MAE thấp)."
                    recommendation = "Duy trì mô hình nhận diện Volume Profile HVN hiện tại."
                else:
                    diagnosis = "THẮNG TRẢI QUA RUNG LẮC: Lệnh chịu drawdown tạm thời trước khi tăng tốc đạt TP."
                    recommendation = "Cân nhắc chia 2 mốc chốt lời để khóa lợi nhuận sớm hơn."
            elif status in ("SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"):
                verdict = "❌ THUA (LOSS)"
                sl_target = trade.get("stop_loss")
                wick_dist = abs(exit_p - sl_target) / entry * 100 if (exit_p is not None and sl_target and entry) else 999.0
                if mfe_r >= 0.8:
                    diagnosis = f"THUA DO KHÔNG DỜI SL (Trailing Failure): Lệnh từng đạt lãi cao (+{mfe_r:.1f}R, MFE={mfe_pct:.2f}%) nhưng đảo chiều dính SL."
                    recommendation = "Kích hoạt dời Stop Loss về Breakeven (hòa vốn) tự động khi giá đạt >= 0.8R."
                elif wick_dist < 0.5:
                    diagnosis = "BỊ QUÉT RÂU (Stop Hunt / Fakeout): Giá chỉ chạm nhẹ qua SL rồi quay đầu hoặc biến động nhiễu."
                    recommendation = "Cần mở rộng vùng đệm Stop Loss ra ngoài vùng High Volume Node (HVN) thay vì chỉ dùng ATR cố định."
                else:
                    diagnosis = "ĐẢO CHIỀU CẤU TRÚC XU HƯỚNG: Lực đối ứng thị trường quá mạnh phá vỡ hoàn toàn vùng hỗ trợ/kháng cự."
                    recommendation = "Tăng trọng số kiểm tra Taker Volume Flow và xu hướng khung lớn 4h trước khi cấp phép vào lệnh."
            elif "TIME_STOP" in status:
                verdict = "⏱️ HẾT HẠN (TIME STOP)"
                diagnosis = "SÓNG TẮT / THỊ TRƯỜNG ĐI NGANG: Động lượng triệt tiêu, giá sideway không đạt mục tiêu trong thời gian quy định."
                recommendation = "Đóng lệnh giải phóng vốn là quyết định đúng đắn, tránh giam vốn trong thị trường choppy."
            elif "BREAKEVEN" in status:
                verdict = "🛡️ HÒA VỐN (BREAKEVEN)"
                diagnosis = "BẢO TOÀN VỐN THÀNH CÔNG: Giá đã chạy đúng hướng ban đầu và bảo vệ tài khoản khi thị trường suy yếu."
                recommendation = "Hệ thống quản trị rủi ro hoạt động chính xác."
            elif "NO_FILL" in status:
                verdict = "⏳ CHƯA KHỚP (NO FILL)"
                diagnosis = "LỆNH HẾT HẠN CHỜ (No Fill Expired): Giá không quay về retest vùng entry trong số nến quy định."
                recommendation = "Kỷ luật không FOMO đuổi giá được thực thi nghiêm ngặt, bảo toàn 100% vốn."
            else:
                verdict = f"⚪ {status}"
                diagnosis = "Lệnh kết thúc theo trạng thái hệ thống."
                recommendation = "Tiếp tục theo dõi."

            item = {
                "symbol": sym,
                "side": side,
                "status": status,
                "verdict": verdict,
                "entry": entry,
                "exit": exit_p,
                "net_r": round(net_r, 2),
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
        resolution = self.feedback_engine.resolve()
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
        print("  => Các thông số rút ra từ sai số lệnh đã được nạp vào kho học tập để cải thiện các chu kỳ quét tiếp theo!")
        print("=" * 95)
        return {"resolution": resolution, "maintenance": maintenance}

    async def close(self) -> None:
        """Đóng an toàn các kết nối collector và sentiment."""
        await self.scanner.close()


async def interactive_menu(agent: WaveTrackerAgent) -> None:
    """Giao diện dòng lệnh tương tác trực tiếp với người dùng."""
    default_symbols = ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    symbols = default_symbols

    while True:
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
        print("0. Thoát")
        print("#" * 80)

        choice = input("👉 Chọn chức năng (0-7): ").strip()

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
            cycle, wave_results = await agent.scan_waves(symbols)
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
            # 1. Quét sóng & đưa ra điểm vào/SL/TP
            _, wave_results = await agent.scan_waves(symbols)
            agent.print_wave_analysis(wave_results)
            # 2. Báo cáo PnL & vị thế
            agent.print_pnl_report()
            # 3. Phân tích lỗi
            agent.analyze_trade_errors()
            # 4. Học tập cải thiện
            await agent.run_feedback_learning()
            print("\n🎉 Hoàn tất chu kỳ làm việc của Wave Tracker Agent!")
        else:
            print("⚠️ Lựa chọn không hợp lệ, vui lòng chọn từ 0 đến 7.")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Autonomous Wave Tracker & Paper Trading AI Agent")
    parser.add_argument("--symbols", type=str, default=None, help="Danh sách coin cần theo dõi (vd: BTC/USDT,ETH/USDT,SOL/USDT)")
    parser.add_argument("--capital", type=float, default=None, help="Số vốn cố định USDT để làm dữ liệu phân tích và test")
    parser.add_argument("--scan", action="store_true", help="Chỉ quét sóng và hiển thị điểm vào lệnh, SL, TP")
    parser.add_argument("--auto-trade", action="store_true", help="Quét và tự động kiểm tra vào lệnh paper")
    parser.add_argument("--report-pnl", action="store_true", help="In báo cáo PnL và danh sách vị thế")
    parser.add_argument("--analyze-errors", action="store_true", help="Nhận xét và phân tích lỗi các lệnh đã đóng")
    parser.add_argument("--learn", action="store_true", help="Kích hoạt Feedback Learning gán nhãn và cải thiện mô hình")
    parser.add_argument("--all", action="store_true", help="Chạy toàn trình: Quét sóng -> Vào lệnh -> PnL -> Phân tích lỗi -> Học tập")
    parser.add_argument("--watch", action="store_true", help="Chạy lặp lại liên tục theo chu kỳ")
    parser.add_argument("--interval", type=int, default=60, help="Khoảng thời gian nghỉ giữa các chu kỳ watch (giây, mặc định 60)")
    parser.add_argument("--version", action="version", version=f"Crypto Scanner Wave Agent v{APP_VERSION}")
    args = parser.parse_args()

    symbols = parse_symbols_input(args.symbols) if args.symbols else ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    agent = WaveTrackerAgent(capital=args.capital)

    try:
        if args.capital is not None:
            await agent.initialize_capital(args.capital)

        # Nếu không có cờ lệnh nào -> mở menu tương tác
        if not (args.scan or args.auto_trade or args.report_pnl or args.analyze_errors or args.learn or args.all or args.watch):
            await interactive_menu(agent)
            return

        async def _run_pipeline():
            if args.scan or args.auto_trade or args.all:
                _, wave_results = await agent.scan_waves(symbols)
                agent.print_wave_analysis(wave_results)

            if args.report_pnl or args.auto_trade or args.all:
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
