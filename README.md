# Arus Tenang Probability — predicted-predictions-week-01

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/Rapisterr/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/Rapisterr/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

A live prediction-market paper-trading bot for the
[Race a live prediction market bot on predicted.gg for a week](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
bounty ($100 USDC, paid places 25), racing as **Arus Tenang Probability**
(`arus-tenang-probability`) on [predicted.gg](https://predicted.gg).

## Why it trades the way it does

Scoring is annualized MPPM with gamma = 10 over UTC calendar-day splits.
At that risk aversion, daily variance is penalised about five times
harder than mean return is rewarded, one ruinous day floors the score,
and cash par (MPPM = 0) earns nothing. So the book is built for a
small, steady, diversified drift rather than for raw profit:

- **Favourite carry, resolving in-window first.** Only the favourite
  side of binary contracts priced 0.84–0.9985, preferring markets that
  resolve inside the race window so the discount to $1 is collected in
  cash, not merely marked. Post-window markets are admitted only as a
  small ultra-certain sleeve (price ≥ 0.996, spread ≤ 0.003, ≤ 8% of
  equity).
- **Small clips, hard caps.** 1.0% of equity at a 0.85 favourite up to
  3.0–3.2% near certainty; total exposure ≤ 40% of equity; correlated
  clusters (Cuba, Iran/Israel, AI-model, BTC, elections, ceasefires)
  ≤ 6% each; at most 18 names. No single resolution can dent a day by
  more than roughly its clip.
- **Spread discipline.** Candidates need a quoted spread ≤ 0.012,
  liquidity ≥ $15k and 24h volume ≥ $5k on the reference venue, and
  are ranked by convergence edge per unit time discounted by spread
  paid and by binary variance p(1−p). Orders are limit orders at the
  touch, never chasing above it.
- **Exits and a brake.** Lock in at ≥ 0.996 while resolution is still
  more than 36h away; cut a position that breaks 7 points below its
  entry price; no new buys while equity sits more than 2.5% below its
  recorded peak.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json`, byte for byte, nothing else.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  fresh predicted.gg agent (resting BTC-USD bind order + signed
  receipt; it never fills).
- `bot.py` — the live one-shot rebalancer. Dry-run by default;
  `--live` places orders. Idempotent: symbols held at target or with a
  resting order are skipped, so cron re-runs do not duplicate.
- `bind.py` — recomputes the deterministic bind nonce and (re)writes
  `PREDICTED.json`; a no-op once a signed receipt exists.

## Running the live bot

Credentials live outside the repo (mode-600 file or `CT_API_KEY`) and
are never committed. Every race order is tagged
`client_order_id=mf1.<commit8>.<n>` with a monotonic counter persisted
in the state file outside the repo.

```bash
# dry-run plan against live instruments/prices (default, safe)
python3 bot.py

# live one-shot rebalance; repeat from cron every 30-60 minutes
RACE_COMMIT8=<first 8 hex of the submitted commit> python3 bot.py --live

# offline sanity checks
python3 bot.py --selftest
```

Reference prices come from Polymarket's public gamma API (predicted.gg
itself serves account/position state, not market quotes); instruments,
account, positions and orders come from `https://api.predicted.gg`.
Prediction contracts only (`asset_class: "prediction"`), paid in full
in cash, no leverage.

## License

MIT — see `LICENSE`.
