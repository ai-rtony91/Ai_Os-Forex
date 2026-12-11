# AIOS Forex Builder Stress and Out-of-Sample Validation

This layer makes paper-forward evidence harder to fool. It does not try to make the number larger. It tests whether local simulated performance survives deterministic stress and heldout fixture checks.

## Scope

- Local simulation only.
- Deterministic local Python fixtures only.
- No broker integration.
- No broker paper trading.
- No live trading.
- No credentials, secrets, environment reads, webhooks, scheduler, daemon, network market data, API ingestion, or real orders.

## Stress Tests

The stress runner applies deterministic scenarios to the paper-forward evidence:

- base
- double_spread
- double_slippage
- double_spread_double_slippage
- half_capture_rate
- minus_best_regime
- plus_drawdown_penalty
- conservative_extreme
- disaster_case

Each scenario reports stressed paper PnL, stressed return percent, drawdown penalty, classification, blockers, and protected-gate status. The disaster case is allowed to fail; it exists to show the edge boundary instead of hiding it.

## Out-of-Sample Checks

The OOS validator splits local fixtures into train-like and heldout groups, then runs:

- heldout fixture validation
- leave-one-regime-out validation
- leave-one-symbol-out validation
- leave-one-timeframe-out validation

The result reports heldout PnL, heldout return percent, heldout consistency, weakest holdout, strongest holdout, degradation percent, blockers, and classification.

## Interpretation

PAPER_FORWARD_READY means the local simulation evidence survived the current deterministic stress and OOS gates. It is not LIVE_READY. It is not broker-paper approval. Good local PnL is not real money, and simulated spreads, slippage, exits, fills, and data coverage are still approximations.

If stress or OOS fails, AIOS must improve the blocker named in the result before advancing. If both pass, the next safe step is a broker-paper sandbox readiness contract, not broker integration.

## Demo

```powershell
python -m automation.forex_engine.run_stress_and_oos_demo
```

Expected fields include fixtures, stress scenarios, stress survival percent, heldout consistency, worst stress PnL, degradation percent, combined classification, live ready false, protected gate required true, and the next safe action.


## Before scaling historical replay

This is a checklist for future offline research using historical quotes, not a change to the local fixture test scope above. Run nothing without the existing approval and data-use gates.

1. Prove one EUR/USD replay first. Pin the input data, evaluator version, dates, and cost assumptions. Use bid and ask quotes, reconcile each recorded fill to its input, and have a separate reviewer confirm the saved result after spread, fees, and assumed slippage.
2. Scale the verified evaluator, not the number of untracked guesses. Give candidate strategies distinct hypotheses, compare them at the same risk and cost assumptions, and log every completed, rejected, or failed attempt. Keep net results, drawdown, and the reason each candidate advanced or stopped.
3. Keep a later date range out of tuning. Freeze the finalists and their rules before opening it. If the team tunes a strategy after seeing that result, treat the period as used and reserve a fresh test period.
4. A strong offline result earns review for broker paper testing, not permission to start paper or live trading. Keep historical replay, broker paper, and live evidence separate.

**Why:** Trying many variations makes it easier to find a historical winner by chance. AI should propose hypotheses and schedule offline comparisons, but it must not choose the final test after seeing results, change the judging rules, or review its own claims. A fixed evaluator measures results; an independent reviewer verifies the evidence. Historical replay screens candidates quickly. Broker paper testing is still needed to observe the strategy and order handling on new market data without risking money. It is not live-trading approval.

Reference: [The Probability of Backtest Overfitting](https://escholarship.org/uc/item/4w1110bb).
