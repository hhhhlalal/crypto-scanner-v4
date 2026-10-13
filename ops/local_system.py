"""Run the Windows scanner and dashboard with one live-price and execution owner."""
from __future__ import annotations

import argparse
import asyncio
import sys
import traceback
from contextlib import ExitStack, redirect_stderr, redirect_stdout, suppress
from pathlib import Path


async def wait_for_stop(control_file: Path) -> None:
    while True:
        try:
            if control_file.read_text(encoding="utf-8-sig").strip().lower() == "stop":
                return
        except FileNotFoundError:
            pass
        await asyncio.sleep(1)


async def run(args: argparse.Namespace) -> None:
    from aiohttp import web

    from agent_wave_tracker import WaveTrackerAgent
    from agent_web.server import create_agent_app
    from app_version import APP_VERSION
    from main import run_forever

    agent = WaveTrackerAgent()
    runner = web.AppRunner(create_agent_app(
        agent, start_live_prices=False, start_auto_scalp=True,
    ), access_log=None)
    scanner_task = stop_task = None
    try:
        await runner.setup()
        await web.TCPSite(runner, host=args.host, port=args.port).start()
        print(f"Crypto Scanner {APP_VERSION}: http://{args.host}:{args.port}/ml", flush=True)
        symbols = [value.strip() for value in getattr(args, 'symbols', '').split(',') if value.strip()] or None
        scanner_task = asyncio.create_task(run_forever(**({'symbols': symbols} if symbols else {})), name="local-scanner")
        stop_task = asyncio.create_task(wait_for_stop(args.control_file))
        completed, _ = await asyncio.wait(
            (scanner_task, stop_task), return_when=asyncio.FIRST_COMPLETED,
        )
        if scanner_task in completed:
            await scanner_task
            raise RuntimeError("Scanner loop stopped unexpectedly")
        await stop_task
    finally:
        active_error = sys.exc_info()[1]
        if stop_task is not None:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
        cleanup_error = None
        try:
            if scanner_task is not None and not scanner_task.done():
                scanner_task.cancel()
                with suppress(asyncio.CancelledError):
                    await scanner_task
        except BaseException as exc:  # noqa: BLE001 -- Finish HTTP cleanup before propagating failure or cancellation.
            cleanup_error = exc
        try:
            await runner.cleanup()
        except BaseException as exc:  # noqa: BLE001 -- Retain the original failure after HTTP cleanup.
            if cleanup_error is None:
                cleanup_error = exc
        if active_error is None and cleanup_error is not None:
            raise cleanup_error
        if cleanup_error is not None:
            traceback.print_exception(type(cleanup_error), cleanup_error, cleanup_error.__traceback__)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=("127.0.0.1", "localhost", "::1"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--control-file", type=Path, required=True)
    parser.add_argument("--stdout-log", type=Path)
    parser.add_argument("--stderr-log", type=Path)
    parser.add_argument("--symbols", default='', help='Optional comma-separated scan scope for validation')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with ExitStack() as stack:
        for path, redirect in ((args.stdout_log, redirect_stdout), (args.stderr_log, redirect_stderr)):
            if path is not None:
                output = stack.enter_context(path.open("w", encoding="utf-8", buffering=1))
                stack.enter_context(redirect(output))
        try:
            asyncio.run(run(args))
        except KeyboardInterrupt:
            pass
        except Exception:  # noqa: BLE001 -- Keep managed crash details in the log and exit nonzero.
            traceback.print_exc()
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
