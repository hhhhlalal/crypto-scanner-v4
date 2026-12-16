$ErrorActionPreference = "Stop"

# File nay nam trong scripts\, con .env nam o thu muc goc du an.
$projectRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $projectRoot ".env"
$examplePath = Join-Path $projectRoot ".env.example"

if (-not (Test-Path $envPath)) {
    Copy-Item $examplePath $envPath
    Write-Host "Da tao .env tu .env.example. Hay dien lai NTFY_TOPIC neu can."
    exit 0
}

# Chi sua cac khoa lien quan den nhip quet/setup; API key, secret va topic
# hien co duoc giu nguyen.
$updates = [ordered]@{
    "SCAN_INTERVAL_SECONDS" = "60"
    "UNIVERSE_REFRESH_SECONDS" = "600"
    "TICKER_CACHE_SECONDS" = "20"
    "DERIVATIVES_CACHE_SECONDS" = "300"
    "DERIVATIVES_MAX_CANDIDATES" = "50"
    "DIRECTION_RESERVE_RATIO" = "0.35"
    "FUNDING_REFRESH_SECONDS" = "60"
    "FUNDING_HISTORY_LIMIT" = "6"
    "FUNDING_DEFAULT_INTERVAL_HOURS" = "8"
    "FUNDING_EXPECTED_HOLD_HOURS" = "12"
    "FUNDING_EXTREME_RATE_PCT" = "0.30"
    "FUNDING_BASIS_EXTREME_PCT" = "0.20"
    "FUNDING_MAX_ENTRY_ADJUSTMENT_ATR" = "0.15"
    "FUNDING_SETUP_SCORE_CAP" = "6"
    "QUALIFIED_VOLUME_BULLISH_SCORE" = "60"
    "QUALIFIED_VOLUME_BEARISH_SCORE" = "40"
    "QUALIFIED_MIN_RELATIVE_VOLUME" = "1.00"
    "QUALIFIED_MIN_VOLUME_ALIGNMENT" = "0.50"
    "QUALIFIED_MIN_CONFLUENCE_RATIO" = "0.58"
    "QUALIFIED_BULLISH_THRESHOLD" = "64"
    "QUALIFIED_BEARISH_THRESHOLD" = "36"
    "QUALIFIED_BULLISH_TREND" = "53"
    "QUALIFIED_BEARISH_TREND" = "47"
    "LIQUIDITY_MAX_CANDIDATES" = "24"
    "MIN_QUALIFIED_SETUP_SCORE" = "62"
    "MIN_QUALIFIED_RR" = "1.20"
    "TOP_SETUPS_COUNT" = "10"
    "SETUP_NOTIFY_SCORE_DELTA" = "5"
    "SETUP_NOTIFY_PRICE_DELTA_ATR" = "0.25"
    "SETUP_NOTIFY_FUNDING_DELTA_BPS" = "5"
    "DATA_CANDLE_CLOSE_GRACE_MS" = "2000"
    "DATA_STALE_AFTER_INTERVALS" = "3"
    "DATA_MAX_MISSING_RATIO" = "0"
    "DATA_MAX_GAP_INTERVALS" = "0"
    "DATA_ALIGNMENT_TOLERANCE_MS" = "1"
    "DATA_SERVER_TIME_REFRESH_SECONDS" = "300"
    "DATA_CLOCK_SKEW_WARN_MS" = "2000"
    "PLAN_POLICY_VERSION" = "confirmed-partial-v1"
    "PLAN_REQUIRE_RETEST_CONFIRMATION" = "true"
    "PLAN_ENTRY_EXPIRY_BARS" = "8"
    "PLAN_CONFIRMATION_MAX_BARS" = "2"
    "PLAN_PARTIAL_TP_R" = "0.8"
    "PLAN_PARTIAL_TP_FRACTION" = "0.5"
    "PLAN_BREAK_EVEN_TRIGGER_R" = "1.0"
    "PLAN_TIME_STOP_BARS" = "12"
    "PLAN_TIME_STOP_MIN_MFE_R" = "0.3"
    "OUTCOME_MINIMUM_SAMPLE" = "100"
    "META_LABEL_MIN_SAMPLES" = "300"
    "META_LABEL_AUTO_TRAIN" = "true"
    "META_LABEL_THRESHOLD" = "0.60"
    "PAPER_TRACKER_ENABLED" = "true"
    "PAPER_TRACKER_TIMEFRAME" = "15m"
    "PAPER_TRACKER_HORIZON_BARS" = "48"
    "PAPER_TRACKER_MAX_ACTIVE_PER_SYMBOL" = "1"
}

[string]$content = Get-Content $envPath -Raw
foreach ($entry in $updates.GetEnumerator()) {
    $pattern = "(?m)^" + [regex]::Escape($entry.Key) + "=.*$"
    $line = $entry.Key + "=" + $entry.Value
    if ([regex]::IsMatch($content, $pattern)) {
        $content = [regex]::Replace($content, $pattern, $line)
    }
    else {
        if ($content.Length -gt 0 -and -not $content.EndsWith("`n")) {
            $content += "`r`n"
        }
        $content += $line + "`r`n"
    }
}

Set-Content -Path $envPath -Value $content -Encoding UTF8
Write-Host "Da cap nhat cau hinh v3.4 + paper trade tracker; API key/secret/NTFY_TOPIC duoc giu nguyen."
