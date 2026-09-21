# Alpha.12 — Prospective shadow policy governance

Entry/exit candidates can now be registered with a frozen policy, execution
scenario, source strategy and engine fingerprint. The registry starts with the
current lifecycle as champion. Only one challenger is active at a time.

The new pointer selects the **primary shadow evaluation policy**. It does not
change scanner signals, rerank setups, change live configuration, move paper
capital, alter open positions or manage the existing ML model checkpoints.

## Workflow

```powershell
python learning_cli.py execution-lab
python learning_cli.py policy-status
python learning_cli.py policy-register --lab entry --candidate directional_zone
python learning_cli.py policy-evaluate
python learning_cli.py policy-status
```

Registration starts a new prospective cohort. It does not import a lab's old
holdout results and does not claim a candidate has passed those tests. Fixed
entry candidates: `directional_zone`, `patient_midpoint`. Fixed exit candidates:
`balanced_protect`, `early_protect`, `patient_runner`. The touch-only upper bound
cannot be registered. Lab reports help choose a hypothesis; future paired
outcomes determine whether it progresses.

After sufficient evidence, request each transition explicitly:

```powershell
python learning_cli.py policy-promote --stage canary
# Collect NEW outcomes after this transition.
python learning_cli.py policy-promote --stage champion
# Monitor the promoted champion against its previous version on NEW outcomes.
python learning_cli.py policy-promote --stage complete
```

All commands recheck the database inside a write transaction. There is no force
switch. Canary assigns a deterministic 10% of new setups to the candidate's
primary shadow stream; both policies replay the same setups for comparison.
Only that assigned subset counts toward canary promotion. This is a paper
simulation canary, not an allocation of account capital.

## Gates and rollback

Default gates are frozen on registry initialization: 60 matched shadow pairs,
30 canary pairs, 20 filled candidate outcomes, 20 unique signal timestamps,
7 days of signal span, 95% coverage, at least +0.02R mean paired improvement,
a positive conservative dispersion buffer, positive candidate utility, and
at most 5R drawdown on equal-weight signal-time buckets. Regime coverage must
reach 80%; supported segments need 10 pairs and cannot degrade by more than
0.10R. This is a research gate, not a guarantee of statistical independence.

Every stage has a new epoch and time cutoff. Only matching strategy/source-policy
paper setups created after that cutoff are enrolled, regardless of their outcome.
Both policies are evaluated after the full stored horizon. Open candles and
historical proxy samples do not enter the comparison. Unenrolled setups and
mature pending rows block promotion. Missing execution/bar data are quarantined,
remain in the coverage denominator, and are not silently replayed after repair.

Daily evaluation automatically rolls back canary/monitoring on a 5R drawdown,
paired degradation beyond 0.15R over the latest up to 60 outcomes (at least 20),
more than 20% quarantined data (at least 20 mature pairs), or 3 days without fresh
forward evidence, or a missing/corrupt execution-policy artifact. Rollback retains artifacts, results and an append-only event
ledger. It changes the registry atomically; open paper positions are untouched.

```powershell
python learning_cli.py policy-rollback --reason "Review candidate after regime change"
```

The manual rollback also works when governance is disabled. During monitoring
it restores the previous champion; during shadow/canary it withdraws the
challenger. After `complete`, the accepted champion becomes the baseline for a
new experiment. A new strategy version is required if the source lifecycle
policy version changes.

## Runtime and compatibility

- SQLite creates four isolated tables and three indexes idempotently.
- Each daily pass enrolls/evaluates at most 200 plans by default, each with at
  most 512 bars. If a batch leaves a backlog, run `policy-evaluate` again.
- Gates inspect at most the latest 5000 pairs per epoch; backlog checks cover
  the entire epoch. Outcomes are immutable after terminal/quarantine resolution.
- Dashboard polling only reads cached metadata; new labs add no exchange API
  calls and no replay work to the live scan cycle.
- Alpha.10 classifiers and reports remain available. New logic is separate in
  `execution_replay.py`, `execution_lab.py`, `policy_registry.py` and
  `policy_governance.py`; the existing store is not expanded further.
