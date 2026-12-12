"""Public config imports, legacy pickle addresses and fail-fast startup."""
import ast
import dataclasses
import importlib
import os
from pathlib import Path
import pickle
import subprocess
import sys

import config
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_all_existing_from_config_names_remain_available():
    names = set()
    for path in ROOT.rglob('*.py'):
        rel_parts = path.relative_to(ROOT).parts
        if any(part.startswith('.') or part in {'config', 'build', 'dist', '__pycache__', 'venv'} for part in rel_parts):
            continue
        try:
            content = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        for node in ast.walk(ast.parse(content)):
            if isinstance(node, ast.ImportFrom) and node.module == 'config':
                names.update(alias.name for alias in node.names if alias.name != '*')
    assert len(names) > 40
    for name in names:
        assert hasattr(config, name), name


def test_submodules_reexport_same_classes_and_legacy_pickle_address():
    for module_name in ('base', 'labs', 'governance'):
        module = importlib.import_module('config.'+module_name)
        for name, cls in vars(module).items():
            if isinstance(cls, type) and dataclasses.is_dataclass(cls):
                assert getattr(config, name) is cls
                assert cls.__module__ == 'config'
                assert pickle.loads(pickle.dumps(cls)) is cls
    instances = [v for v in vars(config).values() if dataclasses.is_dataclass(v) and not isinstance(v, type)]
    legacy = [value for value in instances if type(value).__module__ == 'config']
    assert len(legacy) == 39
    router = importlib.import_module('config.router')
    assert config.ROUTER is router.ROUTER
    assert config.RouterConfig is router.RouterConfig
    kronos = importlib.import_module('config.kronos')
    assert config.KronosFeatureConfig is kronos.KronosFeatureConfig
    assert config.KRONOS_FEATURES.enabled is False or 'KRONOS_FEATURES_ENABLED' in os.environ
    dvol = importlib.import_module('config.dvol')
    assert config.DeribitDvolConfig is dvol.DeribitDvolConfig
    derivatives = importlib.import_module('config.derivatives_features')
    assert config.DerivativesFeatureConfig is derivatives.DerivativesFeatureConfig
    assert config.DERIVATIVES_FEATURES.enabled is False or 'DERIVATIVES_FEATURES_ENABLED' in os.environ
    assert len(instances) == len(legacy) + 4
    for value in instances:
        restored = pickle.loads(pickle.dumps(value))
        assert type(restored) is type(value)
        assert dataclasses.asdict(restored) == dataclasses.asdict(value)


def test_paper_tracker_validation_reads_public_singletons(monkeypatch):
    monkeypatch.setattr(config, 'TIMEFRAMES', dataclasses.replace(config.TIMEFRAMES, timeframes=['1d']))
    with pytest.raises(ValueError, match='TIMEFRAMES'):
        config.PAPER_TRACKER.validate()


@pytest.mark.parametrize('variables, message', [
    ({'LEARNING_MODE': 'invalid'}, 'LEARNING_MODE'),
    ({'MACRO_CORRELATION_ASSETS': 'BAD'}, 'MACRO_CORRELATION_ASSETS'),
    ({'SCANNER_HEALTH_MAX_CONSECUTIVE_FAILURES': '0'}, 'SCANNER_HEALTH_MAX_CONSECUTIVE_FAILURES'),
])
def test_invalid_environment_still_fails_at_import(tmp_path, variables, message):
    env = dict(os.environ, **variables, PYTHONPATH=str(ROOT), PYTHONUTF8='1')
    result = subprocess.run([sys.executable, '-c', 'import config'], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert message in result.stderr


def test_valid_environment_reaches_each_module_and_real_cli(tmp_path):
    env = dict(os.environ, EXCHANGE_ID='bybit', MACRO_CORRELATION_ASSETS='DXY',
               ECONOMIC_LEARNING_MODE='shadow', PYTHONPATH=str(ROOT), PYTHONUTF8='1',
               LEARNING_DB_PATH=str(tmp_path/'learning.db'), NTFY_ENABLED='false')
    script = "import config; assert config.EXCHANGE.exchange_id == 'bybit'; assert config.MACRO_CORRELATION.assets == ('DXY',); assert config.ECONOMIC_LEARNING.mode == 'shadow'"
    result = subprocess.run([sys.executable, '-c', script], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    result = subprocess.run([sys.executable, str(ROOT/'learning_cli.py'), 'overview', '--json'],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    import json
    assert not any(r['status'] == 'error' for r in json.loads(result.stdout)['rows'])
