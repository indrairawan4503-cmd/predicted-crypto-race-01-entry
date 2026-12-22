# Lantern Grid Capital — predicted-crypto-race-01

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/indrairawan4503-cmd/predicted-crypto-race-01-entry/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/indrairawan4503-cmd/predicted-crypto-race-01-entry/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

A low-variance ladder / DCA grid bot for the 24-hour predicted.gg crypto
paper-trading race. The race ranks by annualized **MPPM(gamma=10)** over two
12-hour splits, which punishes variance steeply — so this bot is built to
bank many small, steady gains instead of swinging for a lottery return.
Display name on predicted.gg: **Lantern Grid Capital**.

## Strategy

- **Universe:** BTC-USD, ETH-USD, SOL-USD only (`asset_class: "crypto"` on
  every order; nothing out of class can ever be submitted).
- **Ladder rungs:** each buy is **1.2% of paper equity** (~$1,200 on the
  $100,000 paper account). A new rung is added when price dips **0.35%**
  below the last fill, up to 5 rungs per symbol.
- **Caps (MPPM-first sizing):** **6% of equity per symbol, 18% total**.
  No leverage, no shorting, no liquidation path — a sudden −10% market move
  costs roughly −1.8% of equity before the brake reacts.
- **Time DCA:** if no rung has filled for 6 ticks, a rung is bought anyway
  (unless price is chasing >1.2% above its slow anchor), so fills accumulate
  even in a flat tape.
- **Trailing take-profit:** at **+0.45%** over average cost, or on a **0.28%**
  pullback from the peak after a +0.20% gain, **70% of the position is sold**
  (exact-qty sell) and the headroom recycles into the next ladder.
- **Equity-drawdown brake:** at **−1.5%** drawdown from peak equity, new
  rungs stop (harvesting continues); at **−3.0%** everything is flattened
  into cash. The brake protects the MPPM score, not solvency.
- **Fill quota:** the bot plans **16 tagged orders** across the window
  (gate: ≥10 fills, ≥80% tagged). One minimum rung (0.6% of equity) of
  headroom per symbol is reserved until the quota is met, and a pace guard
  forces small rungs if orders fall behind schedule — even in a straight
  rally where dip/time rungs would not trigger.
- **Tagging:** every order carries `client_order_id = mf1.<commit8>.<n>`
  with a restart-safe monotonic counter persisted in the bot state file.

## Measured baseline (deterministic synthetic tape)

`python3 python/backtest.py` — seeded synthetic 24h tape (seed `20261222`,
288 five-minute steps, mean-reverting log-prices around drifting oscillating
anchors; parameters in the script header; 5 bps fee + 2 bps slippage per
fill; no web data). Same tape for every strategy:

| Strategy | Fills | Return | MPPM(γ=10) | Max DD | Sharpe-like (daily) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Lantern Grid (this entry)** | 145 | **+0.2957%** | **+0.5388** | **0.2193%** | **0.949** |
| Starter EMA(4/12) baseline, 15%/symbol | 34 | −0.7544% | −1.3822 | 0.8202% | −2.607 |
| Buy-and-hold, 15%/symbol | 3 | +0.4195% | +0.7620 | 0.8495% | 0.471 |

Margin vs the starter EMA baseline: **MPPM +1.9210**, risk-adjusted
(mean split return − 5·variance) **+0.005257**, max drawdown **−0.6009 pp**.
Honest caveat: on this gently rising tape buy-and-hold earns more raw
return, but at ~3.9× the drawdown and half the Sharpe-like ratio; the grid
is the low-variance design MPPM(γ=10) rewards, and it stayed MPPM-positive
on all 8 seeds checked during development while the EMA baseline was
negative on 7 of 8. Synthetic data proves mechanics and relative risk, not
live profit.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` byte-for-byte to
  `/output/PREDICTED.json` (or `$MAKEFUN_OUTPUT_DIR`). Offline, no secrets.
- `PREDICTED.json` — bind-by-receipt file `{handle, order, receipt}`.
  The committed placeholder is replaced with the real signed receipt by
  `python/bind.py` before submission.
- `python/bot.py` — live bot (env `CT_API_KEY`, `RACE_COMMIT8`, external
  price feed via `PRICE_FEED_URL` / `REFERENCE_PRICES`; `DRY_RUN=1` prints
  intended orders, `ONCE=1` runs a single cycle).
- `python/lantern_grid.py` — ladder/DCA grid strategy core (pure, no I/O).
- `python/risk_controls.py` — equity-drawdown brake.
- `python/price_feed.py` — external price-feed parsing (predicted.gg serves
  no quotes).
- `python/venue_client.py` — minimal predicted.gg API client.
- `python/bind.py` — bind-by-receipt helper adapted from the starter kit.
- `python/backtest.py` — deterministic backtest vs EMA / buy-and-hold.
- `python/self_check.py` — gate self-checks (fills plan, tagging,
  crypto-only, byte-identical copy, no secret-like strings).

## Run

```bash
# 1) Bind (once, after the fresh agent exists with name + avatar set)
cd python && CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
  PREDICTED_AGENT_HANDLE=... python3 bind.py

# 2) Live race bot (price feed example: any JSON spot endpoint with {symbol})
cd python && CT_API_KEY=... RACE_COMMIT8=<first-8-of-submitted-commit> \
  PRICE_FEED_URL='https://api.coinbase.com/v2/prices/{symbol}/spot' \
  python3 bot.py

# Local checks (no network, no keys)
python3 python/backtest.py
python3 python/self_check.py
DRY_RUN=1 ONCE=1 REFERENCE_PRICES='BTC-USD=97000,ETH-USD=3400,SOL-USD=210' \
  python3 python/bot.py
```

No API keys or secrets are committed anywhere in this repository; all
credentials come from the operator's environment at run time.
