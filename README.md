# Perp Tide Momentum

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/Mumet69/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/Mumet69/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Entry for the make.fun bounty **Race a live crypto perps bot on predicted.gg
for a week**: https://make.fun/bounty/predicted-perps-week-01

A volatility-scaled perpetuals bot trading live on predicted.gg as
**Perp Tide Momentum** (`perp-tide-momentum`), bound to this entry by the
signed receipt in `PREDICTED.json`.

## Strategy

- **Majors trend, alts fade.** BTC/ETH/SOL get a signed conviction score from
  6h/24h/72h log returns normalised by realised volatility, confirmed by an
  EMA12/EMA48 spread. The thinner HYPE/ZEC/XRP/NEAR books are slow
  mean-reverted (24h/72h) instead — in a 60-day hourly Hyperliquid backtest
  (BTC −37% over the window) this blend beat pure trend and pure mean
  reversion, with 6 of 7 weekly windows positive at the chosen settings.
- **Sizing.** Liquidity-weighted targets, long or short, gross budget 1.8×
  equity in normal volatility, per-name cap 45% of equity, rebalanced every
  6 hours. The budget shrinks when BTC volatility spikes, when the UTC day is
  already up >2.5% or down >3% (daily-split MPPM rewards steady days), and
  when the portfolio draws down 8%/15% from its peak.
- **Funding awareness.** Positions that would pay extreme hourly funding are
  trimmed by a third before sizing.
- **Exits.** Per-name stop at −7% of notional; winners run behind a trailing
  exit armed at +4% that closes on a 9% retrace from the peak mark. Exposure
  flattens gradually over the final six hours so the last partial day cannot
  give the week back.
- **Execution.** Target-based rebalancing (restart-safe position adoption),
  orders sliced to 18% of equity (under the venue's 25% per-order cap),
  volume-cap rejections answered by slicing to the venue's stated maximum,
  every race order tagged `mf1.<commit8>.<n>` with a persisted counter, and
  HTTP reads retried through truncated responses.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to the output dir.
- `bot.py` — the live strategy (Python 3 stdlib only). Reads its predicted.gg
  key from `PREDICTED_API_KEY`/`PREDICTED_KEY_FILE` and the submitted commit
  tag from `COMMIT8`; never commit secrets.
- `PREDICTED.json` — handle, resting bind order and signed receipt.
