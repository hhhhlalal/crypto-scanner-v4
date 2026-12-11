# Optional Kronos forecast features

Off by default. With `KRONOS_FEATURES_ENABLED=false` (the default) the scanner,
the stored samples, the feature order and the trained model are exactly as
before, and neither torch nor Kronos is imported.

When enabled, the scanner asks [Kronos](https://github.com/shiyu-coder/Kronos),
a pretrained K-line forecasting model, for a short forecast on closed 1h candles
and adds three features to the LightGBM/XGBoost direction model:

| Feature | Meaning |
|---|---|
| `kronos_pred_return_pct` | forecast close at the horizon vs the last closed close, % |
| `kronos_pred_high_pct` | highest forecast high over the horizon vs last close, % |
| `kronos_pred_low_pct` | lowest forecast low over the horizon vs last close, % |

They only feed the ML vector (20% of the total score) and the stored samples.
The rule-based score, regime, verdict gates and trade plans do not read them.
This is paper research only: nothing here places orders or uses exchange keys.

## Turning it on

1. Install the optional dependencies on top of `requirements.txt`:
   `pip install -r requirements-kronos.txt`
2. Clone Kronos at the pinned commit (it is not on PyPI). Do not run any
   install or fine-tuning scripts from that repository; only its `model/`
   package is imported.
   ```
   git clone https://github.com/shiyu-coder/Kronos /opt/kronos
   git -C /opt/kronos checkout 67b630e67f6a18c9e9be918d9b4337c960db1e9a
   ```
3. Look up the Hugging Face commit hashes of the weights you want
   (default `NeoQuasar/Kronos-small` and `NeoQuasar/Kronos-Tokenizer-base`)
   on each model page's "Files and versions" history.
4. Set in `.env`:
   ```
   KRONOS_FEATURES_ENABLED=true
   KRONOS_SOURCE_DIR=/opt/kronos
   KRONOS_MODEL_REVISION=<40-char commit hash>
   KRONOS_TOKENIZER_REVISION=<40-char commit hash>
   ```
5. Rebuild samples (historical backfill and live scans now store the three
   features), then retrain. A model trained with the flag on lists the Kronos
   features in its metadata; if the flag is later turned off they arrive as
   missing (NaN), so retrain after switching.

Weights are downloaded by Hugging Face's own cache on the first forecast, not
at import. The loader refuses to start, and the scanner carries on without the
features (logged once), when: the source directory is missing, its git HEAD is
not the pinned commit, a weight revision is empty or a branch name like
`main`, or torch is not installed.

## Leakage guards

- **Closed candles only.** The context for a signal at time T is the last
  `KRONOS_LOOKBACK_BARS` 1h candles whose close time is at or before T. The
  forming candle is never used, live or in backfill.
- **Pretraining overlap.** Kronos was pretrained on market data up to about its
  release (paper 2025-08-02). On older candles its forecasts may be partly
  memorised. So:
  - no forecast is computed for signals before `KRONOS_KNOWLEDGE_CUTOFF`
    (default and minimum `2025-08-02`);
  - the trainer blanks Kronos features (NaN) on every training and test row
    before the cutoff, whatever is stored;
  - each training run's metrics and model metadata carry a `kronos` block with
    the pinned versions, rows masked, test rows after the cutoff, and a status:
    `test_after_cutoff`, `test_partly_before_cutoff` or
    `no_test_rows_after_cutoff`, with a warning in the log for the last two.
- Judge whether the features help only on test rows after the cutoff, or on
  forward paper results. Gains measured on pre-cutoff history say nothing
  about Kronos, because the features are absent there. Passing tests does not
  show the features are profitable.

## Cost

Kronos runs on CPU by default. Forecasts are cached per symbol and closed bar,
and live scans run at most `KRONOS_LIVE_MAX_NEW_PER_CYCLE` new forecasts per
cycle (default 10); symbols over the cap get missing values that cycle.
Historical backfill forecasts every post-cutoff event, which is slow on CPU.

## Attribution

Kronos is by ShiYu and contributors, MIT License, Copyright (c) 2025 ShiYu.
This repository does not copy Kronos source; `learning/kronos_features.py`
calls its public `KronosTokenizer`, `Kronos` and `KronosPredictor` API from a
local checkout. The Kronos license is reproduced in
`third_party/kronos/LICENSE`. Paper: Shi et al., "Kronos: A Foundation Model
for the Language of Financial Markets", arXiv:2508.02739.
