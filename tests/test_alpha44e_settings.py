"""Public, effective capture settings, independent of file location and credentials."""

import json
import os
import subprocess
import sys
from dataclasses import replace

import pytest

import config
from config import execution
from learning.capture import paper_observer
from learning.paper_lab import aa
from tests.test_alpha44a import cycle, write


def sealed(path, extra=None):
    row = cycle(10, True, recording=True, cycle_seq=1)
    write(path, row)
    run = row["aa_run"]
    paper_observer.write(
        path,
        "cycle_end",
        run,
        10,
        {
            "aa_run": run,
            "recording": True,
            "attempted": 1,
            "first_ms": 10,
            "last_ms": 10,
            "losses": {},
            "settings": {**aa.setting_hashes(), **(extra or {})},
        },
    )


@pytest.mark.parametrize(
    ("group", "key"),
    [
        ("LIQUIDITY", "max_entry_distance_atr"),
        ("LIQUIDITY", "rank_price_direction"),
        ("SCANNER", "min_quote_volume_usdt"),
        ("SCANNER", "top_n_symbols"),
        ("TRADE_LIFECYCLE", "require_retest_confirmation"),
        ("DATA_QUALITY", "candle_close_grace_ms"),
        ("EXECUTION", "hybrid_registers_scalp"),
        ("ROUTER", "enabled"),
        ("SCALP", "entry_quality_enabled"),
        ("FUNDING", "expected_holding_hours"),
        ("LEARNING", "fee_bps_per_side"),
        ("PAPER_PORTFOLIO", "correlation_limit_enabled"),
        ("PAPER_TRACKER", "horizon_bars"),
        ("EXCHANGE", "testnet"),
    ],
)
def test_effective_drift_reports_only_expected_name(tmp_path, monkeypatch, group, key):
    path = tmp_path / "on.db"
    sealed(path)
    original = aa.read_cycles(path, True, 11)
    assert original["issues"] == []
    module = execution if group == "EXECUTION" else config
    settings = getattr(module, group)
    old = getattr(settings, key)
    new = not old if type(old) is bool else (10 if old is None else old + 1)
    monkeypatch.setattr(module, group, replace(settings, **{key: new}))
    arm = aa.read_cycles(path, True, 11)
    assert arm["capture_configuration"] != aa.identity()["configuration"]
    assert arm["issues"] == ["source_or_mode_mismatch"]
    assert arm["different_settings"] == [f"{group}.{key}"]


def test_untrusted_extra_key_does_not_leak(tmp_path):
    path = tmp_path / "on.db"
    sealed(path, {"untrusted_name": "private_value"})
    arm = aa.read_cycles(path, True, 11)
    assert "invalid_settings_manifest" in arm["issues"]
    assert "untrusted_name" not in json.dumps(
        arm
    ) and "private_value" not in json.dumps(arm)


def test_secrets_and_process_specific_paths_excluded(monkeypatch):
    before = aa.setting_hashes()
    secret = "secret-sentinel-44e"
    monkeypatch.setattr(
        config, "EXCHANGE", replace(config.EXCHANGE, api_key=secret, api_secret=secret)
    )
    monkeypatch.setattr(
        config,
        "LEARNING",
        replace(
            config.LEARNING,
            database_path=secret,
            candidate_dir=secret,
            active_model_path=secret,
        ),
    )
    for key in (
        "PAPER_METRICS_PATH",
        "PAPER_OBSERVATION_PATH",
        "PAPER_REVIEW_REGISTRY",
    ):
        monkeypatch.setenv(key, secret)
    assert aa.setting_hashes() == before
    assert secret not in json.dumps(aa.identity())
    assert not any(
        k.endswith(("api_key", "api_secret", "_url", "_path", "_dir")) for k in before
    )


def test_two_scanner_processes_and_lock_terms(tmp_path):
    script = """
import json
from learning.paper_lab import aa,trial,g0
s=trial.configuration()
# Construct terms in memory only. No registry or period is opened.
terms=g0.terms(2*aa.DAY,30,aa.DAY,"0"*64)
assert terms["identity"]==aa.identity()
assert terms["source"]["capture_configuration"]==s["capture_configuration"]==aa.identity()["configuration"]
assert "capture_configuration" not in trial.legacy_configuration()
print(json.dumps([aa.identity(),s,aa.legacy_identity()]))
"""

    def read(distance, volume, sha="a"):
        env = dict(
            os.environ,
            SCANNER_SKIP_DOTENV="1",
            SCANNER_COMMIT_SHA=sha * 40,
            LEARNING_DB_PATH=str(tmp_path / "temp.db"),
            LEARNING_AUTO_PROMOTE="false",
            PLAN_POLICY_VERSION="rr-adaptive-exit-v1",
            PLAN_PARTIAL_TP_R="0.8",
            PLAN_PARTIAL_TP_FRACTION="0.5",
            MIN_NET_RR="1.2",
            WAVE_MIN_ZONE_ATR="0.10",
            SCALP_CAPITAL_PREFLIGHT="true",
            POLICY_GOVERNANCE_AUTO_DAILY="false",
            MAX_ENTRY_DISTANCE_ATR=distance,
            MIN_QUOTE_VOLUME_USDT=volume,
        )
        return json.loads(
            subprocess.check_output([sys.executable, "-c", script], env=env, timeout=90)
        )

    first = read("2", "300000")
    assert first == read("2.00", "300000", "A")
    for changed in (read("3", "300000"), read("2", "1000000")):
        assert changed[0] != first[0] and changed[1] != first[1]
        assert changed[2] == first[2]
    assert first[0] != read("2", "300000", "b")[0]
