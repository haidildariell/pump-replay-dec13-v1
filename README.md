# Pump Replay Dec 13 — Selective Young-Curve Momentum

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/haidildariell/pump-replay-dec13-v1/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/haidildariell/pump-replay-dec13-v1/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

Bounty: https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750

A deterministic paper-trading bot for the make.fun pump.fun 6-hour replay
(10 SOL paper capital, ranked by net PnL after fees). Built for the bounty
above on make.fun.

## Strategy

Overtrading dies to fees (95bps protocol + 30bps creator per side plus a
priority fee per transaction), so this bot trades rarely and only where
the order-size cap (1% of real reserves) still allows a meaningful stake:

- **Main entries** — young coins (age <= 600 slots) whose curve already
  holds 16–20 SOL of real reserves, with at least 16 distinct buyers
  (12 in the last 300 slots), price up at least 10% over 120 slots on at
  least 1.5 SOL of fresh inflow, and no more than 25% below peak.
  Stake is min(0.30 SOL, cap), max 5 open positions, max 2 entries per
  coin with a cooldown.
- **Exits** — stop-loss -7%, take-profit +35%, trailing exit after a +25%
  peak value if price falls 15% from that peak, 900-slot time stop, and
  a stale exit after 300 slots below +2%.
- **Minimum-bar filler** — if completed round trips fall behind the pace
  needed for 20+ coins in the 6-hour window, tiny 0.011 SOL trades on
  cheaper momentum coins (4–10 SOL real reserves, below the main band)
  with tight exits keep the guardrail satisfied at minimal cost.

No randomness, no wall clock, sorted iteration: two executions produce
identical action logs.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bot.py` — the make.fun replay protocol shim from the kit SDK
