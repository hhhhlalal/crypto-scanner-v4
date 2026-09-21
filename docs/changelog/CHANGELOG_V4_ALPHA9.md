# Changelog v4.0.0-alpha.9 — Outcome Factory

## Mục tiêu

Tạo thêm outcome hữu ích từ OHLCV lịch sử để nghiên cứu sớm hơn, đồng thời
không để backfill/replay làm chậm scanner live hoặc biến dữ liệu proxy thành
bằng chứng forward giả.

## Đã triển khai

- `learning/outcome_factory.py`: daily/manual replay theo cursor từng symbol.
- Ngân sách cứng theo số symbol, sample/symbol và thời gian chạy.
- Rule-only historical scorer; model active bị vô hiệu khi dựng tín hiệu cũ.
- Provenance `sample_source` và cờ `research_only` trong `signal_samples`.
- Migration tự nhận diện sample `HISTORICAL_BOOTSTRAP` cũ.
- Queue resolver live/research tách biệt; live có batch limit riêng.
- `resolve_pending()` dùng một SQLite connection cho cả batch thay vì mở lại
  theo từng sample.
- `replay_plan_policy()` chỉ đọc row cache-miss qua `LEFT JOIN`, không còn tải
  toàn bộ lịch sử và set ID vào RAM.
- Cursor/counter bền qua restart trong `outcome_factory_cursors`.
- Hết runtime budget thì resolver/replay còn lại được hoãn sang lượt sau;
  maintenance không bị kéo dài vô hạn bởi research workload.
- Replay ba Entry Policy Lab candidate ở chế độ research-only.
- Daily job ghi `SUCCEEDED` khi factory thực sự tạo dữ liệu dù model chưa đủ
  promotion gate.
- CLI `outcome-factory`, `outcome-factory-status`, cùng bộ lọc `--source` và
  `--limit` cho resolve/replay.
- Training App hiển thị tiến độ, sample/plan và workload budget của factory.
- Import adapter mạng của historical collector được chuyển sang lazy import,
  giúp status/offline research không cần khởi tạo `aiohttp/ccxt`.

## Ranh giới an toàn

- Không gọi API sàn trong Outcome Factory.
- Không dùng nến chưa đóng hoặc feature từ tương lai.
- Không dùng historical proxy để tự đổi policy live.
- Không lọc/rerank setup và không tác động paper capital.
- Paper forward test và holdout OOS vẫn là bằng chứng quyết định cuối.

## Lệnh kiểm tra

```powershell
python learning_cli.py --version
python learning_cli.py outcome-factory-status
python learning_cli.py outcome-factory
python -m unittest discover -s tests -v
```
