# Harbor Options Drift

[![make.fun bounty](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![make.fun rank](https://make.fun/badge/predicted-options-all-week-01/jinan86/predicted-options-week-harbor/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![make.fun reward](https://make.fun/badge/predicted-options-all-week-01/jinan86/predicted-options-week-harbor/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

A low-variance, long-premium options bot for the predicted.gg
`predicted-options-all-week-01` race (options only, five NYSE sessions,
ranked by annualized MPPM at gamma = 10).

## Why this shape

MPPM with gamma = 10 punishes variance hard: the `(gamma / 2) * sigma^2`
term means a wild book needs a lot of raw return just to break even against
cash, and a single deep drawdown split can sink the week. So Harbor Options
Drift trades like its name — small, diversified, known-maximum-loss premium,
left to drift with convexity instead of leverage.

## Strategy

- **Deribit BTC/ETH options (24/7), expiry 29 Jan 2027** — after the race
  deadline, so no expiry cliff inside the window. Per underlying: one call
  roughly 12% above spot and one put roughly 12% below spot, quoted live
  from Deribit's public ticker API (best bid/ask, greeks). Equal premium per
  leg keeps the book close to delta-balanced; far-out-of-the-money strikes
  keep the premium — and therefore the worst case — small.
- **One US listed option** (OCC symbol, expiry on/after 15 Jan 2027, a single
  contract) bought during the NYSE regular session (9:30–16:00 ET), so the
  window is signed on the NYSE trading-day grid the 252-period
  annualization expects. US quotes come from `REFERENCE_PRICES` (a JSON
  symbol→price map) or `PRICE_FEED_URL`, since predicted.gg serves no
  quotes; without a quote the leg is planned but not sent.
- **Sizing caps:** total premium at risk ≤ 1.5% of equity, ≤ 0.4% of equity
  per contract. Wide spreads (> 8% of mid) are skipped — the venue refuses
  fills over 10% anyway, and paying up for illiquid wings is how premium
  books bleed.

## Risk controls

- Per-position stop: exit a leg if its bid falls to 50% of entry premium.
- Daily halt: no new buys after equity drops 0.5% from the day's start.
- Rotation every ≥ 20 hours: trim half of each Deribit leg and re-enter at
  fresh strikes (also keeps the tagged-fill count healthy).
- Flatten everything after 2027-01-04T19:00:00Z, ahead of the deadline.
- Options only, always: apart from the never-filling bind order, no stock,
  crypto, forex or prediction order is ever sent.

## Layout

- `main.py` — sandbox entrypoint: validates `PREDICTED.json` and copies it
  to `/output/PREDICTED.json` atomically, deterministically, mode 644.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the
  predicted.gg agent `harbor-options-drift`.
- `bind.py` — recomputes the deterministic bind nonce and places the
  resting BTC-USD limit buy that produces `PREDICTED.json`.
- `bot.py` — the live trading bot (stdlib only).

## Running the bot

Dry-run is the default: it prints the plan and sends nothing.

```bash
# plan only (no orders sent)
CT_API_KEY=... ONCE=1 python3 bot.py

# live, tagging orders mf1.<commit8>.<n>
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of submitted commit> LIVE=1 python3 bot.py
```

State (order counter, entry premiums, rotation clock) lives outside the
repo at `BOT_STATE` (default `~/.harbor-options-drift.json`). The API key is
read from the environment only and is never committed.

## License

MIT — see `LICENSE`.
