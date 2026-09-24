# Alpha.22.1 — Linux service foundation

- Bộ cài lần đầu Ubuntu 24.04 x64/ARM64 từ git HEAD; không start bot, không copy
  secrets/dữ liệu local, không ghi đè cài đặt hiện có. Dependency install chạy
  dưới user dịch vụ; lưu versions đã resolve.
- Systemd tự start sau reboot khi operator enable; restart crash có giới hạn,
  SIGTERM shutdown, user riêng, code read-only, persistent data/models.
- Khóa một runner/Linux runtime-dir; status atomic có boot/process identity,
  thời gian thành công monotonic, CLI status và CPU/RSS sampling.
- Hai hook quan sát vào vòng quét; chạy main.py thông thường là no-op.
  Không đổi signal, entry/exit, học, promotion gate hoặc DB schema.
- Preflight offline kiểm tra dependencies/config/storage/SQLite; không thay thế
  test API, model migration, đo tải hoặc backup.
- Service logs dùng journal namespace có retention; file log mặc định cho
  người dùng cũ giữ nguyên. Cấu hình service được nạp từ file tường minh.
- CI deployment x64 và ARM64, real systemd + offline fixture, tests lock,
  stale state, reused PID, SIGKILL và lỗi ghi telemetry.

Hướng dẫn và giới hạn: [LINUX_DEPLOYMENT](../LINUX_DEPLOYMENT.md).

## Logic audit — Wave Tracker and Web Lab

- Fix startup import failure, shared database wiring, and unsafe paper-capital resets.
- Separate preview scans from explicit paper execution; display only final actionable setups.
- Correct portfolio UI field mappings, zero balances, estimated sizing and evidence-based trade diagnostics.
- Serialize API operations, reject invalid requests, keep PNL reads non-mutating and close resources on the server event loop.
- Block custom-DB model maintenance until isolated publication paths are configured.
- Review, compatibility notes and optimization priorities: [Wave Lab audit](../reviews/2026-09-23-wave-lab-audit.md).
