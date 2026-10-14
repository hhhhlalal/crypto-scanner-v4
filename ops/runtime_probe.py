"""Process-owned runtime receipts. Source snapshots are not loaded-source proof.

The probe never opens a database or contacts an exchange. Hashing is confined to
startup/status; its single heartbeat writer is awaited before shutdown.
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
from dataclasses import asdict
import hashlib
import inspect
import json
import marshal
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 'scanner-runtime-v1'
_active = None


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def process_identity(pid: int) -> dict | None:
    """Read birth time and boot identity independently of the receipt's author."""
    try:
        if sys.platform == 'win32':
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
            kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                creation, exit_time, system, user = (wintypes.FILETIME() for _ in range(4))
                status = wintypes.DWORD()
                if (not kernel.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                                               ctypes.byref(system), ctypes.byref(user)) or
                        not kernel.GetExitCodeProcess(handle, ctypes.byref(status)) or status.value != 259):
                    return None
                birth = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
            finally:
                kernel.CloseHandle(handle)
            # SystemTimeOfDayInformation starts with the boot FILETIME (100 ns).
            info = ctypes.create_string_buffer(48)
            ntdll = ctypes.WinDLL('ntdll')
            if ntdll.NtQuerySystemInformation(3, info, len(info), None) != 0:
                return None
            boot = int.from_bytes(info.raw[:8], 'little')
            return {'pid': pid, 'birth': str(birth), 'boot': str(boot), 'platform': 'win32'}
        if sys.platform.startswith('linux'):
            stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
            if stat[0] == 'Z':
                return None
            return {'pid': pid, 'birth': stat[19], 'platform': 'linux',
                    'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, ValueError, IndexError):
        pass
    return None


def source_snapshot(root: Path = ROOT) -> dict:
    """Hash application Python sources, including new files, excluding artifacts."""
    files = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and
                         name not in {'tests', '__pycache__', 'data', 'models', 'node_modules', 'logs'})
        for name in sorted(names):
            if name.endswith('.py'):
                path = Path(folder) / name
                files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'files': files, 'hash': digest(files)}


def _repo_modules(root: Path):
    for name, module in tuple(sys.modules.items()):
        filename = getattr(module, '__file__', None)
        if filename and Path(filename).resolve().is_relative_to(root):
            relative = Path(filename).resolve().relative_to(root).as_posix()
            if not any(part.startswith('.') for part in Path(relative).parts):
                yield name, module, relative


def loaded_callable_fingerprint(root: Path = ROOT) -> dict:
    """Diagnostic hash of loaded function code, not module constants/import proof.

    marshal is interpreter-specific, so the interpreter version is bound too.
    No code/constants or credentials are emitted in the receipt.
    """
    codes = {}
    for name, module, _ in _repo_modules(root):
        for attribute, value in tuple(vars(module).items()):
            values = {attribute: value}
            if inspect.isclass(value) and value.__module__ == name:
                values = {f'{attribute}.{key}': item for key, item in vars(value).items()}
            for label, item in values.items():
                if isinstance(item, (staticmethod, classmethod)):
                    item = item.__func__
                if inspect.isfunction(item) and item.__module__ == name:
                    codes[f'{name}.{label}'] = hashlib.sha256(marshal.dumps(item.__code__)).hexdigest()
    return {'hash': digest({'python': sys.version, 'codes': codes}), 'count': len(codes),
            'scope': 'loaded_functions_only_not_full_module_state', 'python': sys.version}


def effective_config() -> dict:
    # Explicit non-secret selection. Never serialize EXCHANGE or environment.
    from config import PAPER_PORTFOLIO, SCALP, SCANNER
    from config.execution import EXECUTION
    return {'scalp': asdict(SCALP), 'portfolio': asdict(PAPER_PORTFOLIO),
            'execution': asdict(EXECUTION), 'scanner': asdict(SCANNER)}


class RuntimeProbe:
    def __init__(self, receipt: Path, *, root: Path = ROOT):
        self.path, self.root = Path(receipt), Path(root).resolve()
        self.task = None
        self.write_error = None
        allowed = {'ops/runtime_probe.py', 'ops/local_system.py', 'ops/__init__.py'}
        preloaded = sorted(name for name, _, relative in _repo_modules(self.root) if relative not in allowed)
        try:
            before = source_snapshot(self.root)
        except OSError:
            before = None
        commit = subprocess.run(['git', '-C', str(self.root), 'rev-parse', 'HEAD'],
                                capture_output=True, text=True, check=False).stdout.strip() or None
        self.receipt = {'format': FORMAT, 'run_id': str(uuid.uuid4()),
                        'identity': process_identity(os.getpid()), 'started_at_ms': self.now(),
                        'state': 'starting', 'startup_git_commit': commit,
                        'startup_source_before': before, 'preloaded_modules': preloaded,
                        'loaded_source_verified': False, 'last_cycle_at_ms': None,
                        'provenance_limit': 'source_snapshots_do_not_certify_loaded_bytecode'}

    @staticmethod
    def now() -> int:
        return int(time.time() * 1000)

    def initialize(self, database: str | Path, *, config: dict, engine_hash: str, version: str) -> None:
        if self.receipt['state'] != 'starting':
            raise RuntimeError('Runtime receipt already has a scanner owner')
        try:
            after = source_snapshot(self.root)
        except OSError:
            after = None
        self.receipt.update(database=str(Path(database).resolve()), config_hash=digest(config),
                            effective_config=config, startup_engine_hash=engine_hash, version=version,
                            startup_source_after=after,
                            source_stable=bool(after and after == self.receipt['startup_source_before']),
                            loaded_callables=loaded_callable_fingerprint(self.root), state='initialized')
        self.write()
        self.task = asyncio.create_task(self._heartbeat(), name='runtime-receipt')

    def write(self) -> None:
        self.receipt['updated_at_ms'] = self.now()
        temporary = self.path.with_name(self.path.name + '.' + self.receipt['run_id'] + '.tmp')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(self.receipt, sort_keys=True, allow_nan=False), encoding='utf-8')
            temporary.replace(self.path)
            self.write_error = None
        except OSError as exc:
            self.write_error = type(exc).__name__
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(5)
            writer = asyncio.create_task(asyncio.to_thread(self.write))
            try:
                await asyncio.shield(writer)
            except asyncio.CancelledError:
                await writer
                raise

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.receipt['state'] = 'stopped'
        self.write()


def attach_scanner(store) -> RuntimeProbe | None:
    if _active is None or store is None:
        return None
    from app_version import APP_VERSION
    from learning.research_cohort import engine_fingerprint
    _active.initialize(store.database_path, config=effective_config(),
                       engine_hash=engine_fingerprint(), version=APP_VERSION)
    return _active


def runtime_status(receipt: str | Path, *, database: str | Path, config_hash: str,
                   root: Path = ROOT, now_ms: int | None = None, max_age_ms: int = 15000) -> dict:
    """Read-only independent status. A caller's ``running=True`` is never proof."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    result = {'running': False, 'ready': False, 'blocking_reasons': []}
    blockers = result['blocking_reasons']
    try:
        data = json.loads(Path(receipt).read_text(encoding='utf-8'))
        if data['format'] != FORMAT or not isinstance(data['run_id'], str):
            raise ValueError('format')
        uuid.UUID(data['run_id'])
        identity = data['identity']
        if not isinstance(identity['pid'], int) or isinstance(identity['pid'], bool):
            raise ValueError('pid')
        for name in ('started_at_ms', 'updated_at_ms'):
            if type(data[name]) is not int or data[name] <= 0:
                raise ValueError(name)
        if data['updated_at_ms'] < data['started_at_ms']:
            raise ValueError('time ordering')
        result['receipt'] = data
        result['running'] = process_identity(identity['pid']) == identity
        if not result['running']:
            blockers.append('runtime_process_identity_not_alive')
        if data['updated_at_ms'] > now or data['started_at_ms'] > now:
            blockers.append('runtime_future_receipt')
        elif now - data['updated_at_ms'] > max_age_ms:
            blockers.append('runtime_stale_receipt')
        if data['state'] != 'initialized':
            blockers.append('runtime_not_initialized')
        if Path(data['database']).resolve() != Path(database).resolve():
            blockers.append('runtime_database_mismatch')
        if data['config_hash'] != config_hash or digest(data['effective_config']) != data['config_hash']:
            blockers.append('runtime_config_mismatch')
        current = source_snapshot(Path(root))
        result['current_disk_source_hash'] = current['hash']
        if not data.get('source_stable') or data.get('startup_source_after') != current:
            blockers.append('runtime_source_changed')
        if data.get('preloaded_modules'):
            blockers.append('runtime_preloaded_modules')
        # v1 records loaded callable hashes but cannot certify full loaded source.
        blockers.append('runtime_loaded_source_not_verified')
        if not data.get('last_cycle_at_ms'):
            blockers.append('runtime_scan_progress_not_observed')
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        blockers.append('runtime_receipt_unavailable_or_malformed')
        result['running'] = False
    result['ready'] = not blockers
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--database', type=Path)
    args = parser.parse_args()
    from config import LEARNING
    print(json.dumps(runtime_status(args.receipt, database=args.database or LEARNING.database_path,
                                    config_hash=digest(effective_config())), ensure_ascii=True))


if __name__ == '__main__':
    main()
