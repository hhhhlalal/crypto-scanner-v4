# Strategies Package

This directory contains quantitative and algorithmic strategies integrated into `crypto_scanner`.

## Directory Structure

```text
strategies/
├── __init__.py                # Package exports
├── freqtrade_adapter.py       # Zero-dependency Pandas adapter for top Freqtrade strategies
├── README.md                  # This documentation
└── external/                  # Raw reference strategies fetched from upstream GitHub repositories
    ├── CombinedBinHAndCluc.py # Upstream: berlinguyinca/CombinedBinHAndCluc (BinHV45 + ClucMay72018)
    ├── SmoothScalp.py         # Upstream: berlinguyinca/SmoothScalp (EMA ribbon + fast stochastic)
    ├── Supertrend.py          # Upstream: juankysoriano/Supertrend (Multi-ATR trend filter)
    ├── VolatilitySystem.py    # Upstream: futures/VolatilitySystem (Welles Wilder volatility stop)
    ├── BreakEven.py           # Upstream: lenik/BreakEven (Dynamic break-even profit protection)
    └── FixedRiskRewardLoss.py # Upstream: FixedRiskRewardLoss (Dynamic ATR risk-reward management)
```

## Architecture & Compatibility

- **Upstream References (`strategies/external/`)**: Kept as untouched, raw reference files directly downloaded from `https://github.com/freqtrade/freqtrade-strategies`.
- **Native Engine Adapter (`strategies/freqtrade_adapter.py`)**: Translates the proprietary indicators and signals into pure, vectorized Pandas / NumPy calculations compatible with `crypto_scanner`'s `SymbolMarketData.ohlcv` and `ta_engine.py` without requiring the external `freqtrade` or `TA-Lib` C library.
