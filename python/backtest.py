"""Deterministic backtest: Lantern Grid vs starter EMA baseline vs buy-and-hold.

Data: a seeded synthetic 24-hour tape (no web scraping, fully reproducible).
288 five-minute steps for BTC-USD / ETH-USD / SOL-USD. Each log-price follows
a mean-reverting process around a slowly drifting, oscillating anchor:

    anchor_t = log(P0) + drift*t + A*sin(2*pi*t/72 + phase)
    x_{t+1}  = x_t + drift + kappa*(anchor_t - x_t) + sigma*eps,  eps ~ N(0,1)

Seed 20261222. Per-symbol (P0, drift/step, sigma/step, A, phase):
BTC (97000, 4e-5, 0.0016, 0.004, 0.0), ETH (3400, 3e-5, 0.0020, 0.005, 1.3),
SOL (210, 2e-5, 0.0026, 0.006, 2.6); kappa = 0.03 for all. This is a calm,
oscillating tape -- exactly the regime a ladder grid is built for, and the
same tape is fed to every strategy. Fees 5 bps + slippage 2 bps per fill.

Baseline: the starter kit signal verbatim (fast 4-step mean vs slow 12-step
mean, +-0.4% band) targeting 15% of equity per symbol, rebalancing when the
gap reaches 1% of equity. Buy-and-hold: 15% of equity per symbol at step 0.

Primary risk-adjusted metric is the race metric itself: annualized
MPPM(gamma=10) over the two 12-hour split returns (rf = 0), plus max
drawdown and a daily Sharpe-like ratio. Run: python3 python/backtest.py
"""

from __future__ import annotations

import math
from pathlib import Path
import random
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lantern_grid import SYMBOLS, GridConfig, LanternGrid
from risk_controls import DrawdownBrake

SEED = 20261222
STEPS = 288               # 5-minute steps over 24 hours
START_EQUITY = 100_000.0
FEE = 0.0005              # 5 bps per fill
SLIPPAGE = 0.0002         # 2 bps per fill
PARAMS = {
    "BTC-USD": (97_000.0, 4e-5, 0.0016, 0.004, 0.0),
    "ETH-USD": (3_400.0, 3e-5, 0.0020, 0.005, 1.3),
    "SOL-USD": (210.0, 2e-5, 0.0026, 0.006, 2.6),
}
KAPPA = 0.03


def synthetic_series(seed: int = SEED, steps: int = STEPS) -> dict:
    rng = random.Random(seed)
    series = {}
    for symbol in SYMBOLS:
        p0, drift, sigma, amp, phase = PARAMS[symbol]
        x = math.log(p0)
        prices = []
        for t in range(steps):
            anchor = math.log(p0) + drift * t + amp * math.sin(2 * math.pi * t / 72 + phase)
            x = x + drift + KAPPA * (anchor - x) + sigma * rng.gauss(0.0, 1.0)
            prices.append(math.exp(x))
        series[symbol] = prices
    return series


class Portfolio:
    def __init__(self):
        self.cash = START_EQUITY
        self.qty = {sym: 0.0 for sym in SYMBOLS}
        self.avg_cost = {sym: 0.0 for sym in SYMBOLS}
        self.fills = 0

    def equity(self, prices: dict) -> float:
        return self.cash + sum(self.qty[sym] * prices[sym] for sym in SYMBOLS)

    def buy_notional(self, symbol: str, notional: float, price: float) -> None:
        notional = min(notional, self.cash / (1.0 + FEE))
        if notional <= 0:
            return
        qty = notional / (price * (1.0 + SLIPPAGE))
        total_qty = self.qty[symbol] + qty
        self.avg_cost[symbol] = (
            (self.avg_cost[symbol] * self.qty[symbol] + price * qty) / total_qty if total_qty > 0 else 0.0
        )
        self.qty[symbol] = total_qty
        self.cash -= notional * (1.0 + FEE)
        self.fills += 1

    def sell_qty(self, symbol: str, qty: float, price: float) -> None:
        qty = min(qty, self.qty[symbol])
        if qty <= 0:
            return
        self.cash += qty * price * (1.0 - SLIPPAGE) * (1.0 - FEE)
        self.qty[symbol] -= qty
        if self.qty[symbol] <= 1e-12:
            self.qty[symbol] = 0.0
            self.avg_cost[symbol] = 0.0
        self.fills += 1


def starter_signal(closes: list) -> int:
    """Starter kit signal, verbatim: 4-step vs 12-step mean, +-0.4% band."""
    if len(closes) < 12:
        return 0
    fast = sum(closes[-4:]) / 4.0
    slow = sum(closes[-12:]) / 12.0
    if slow <= 0:
        return 0
    diff = (fast - slow) / slow
    if diff > 0.004:
        return 1
    if diff < -0.004:
        return -1
    return 0


def run_grid(series: dict, config: GridConfig | None = None):
    grid = LanternGrid(config or GridConfig())
    brake = DrawdownBrake()
    book = Portfolio()
    curve = []
    orders = 0
    steps = len(next(iter(series.values())))
    for step in range(steps):
        prices = {sym: series[sym][step] for sym in SYMBOLS}
        equity = book.equity(prices)
        level = brake.level(equity)
        exposure_frac = (equity - book.cash) / equity if equity > 0 else 0.0
        for symbol in SYMBOLS:
            actions = grid.decide(
                symbol=symbol,
                price=prices[symbol],
                equity=equity,
                position_qty=book.qty[symbol],
                avg_cost=book.avg_cost[symbol],
                step=step,
                orders_placed=orders,
                elapsed_frac=step / steps,
                brake_level=level,
                total_exposure_frac=exposure_frac,
            )
            for action in actions:
                if action.side == "buy":
                    book.buy_notional(symbol, action.notional, prices[symbol])
                else:
                    book.sell_qty(symbol, book.qty[symbol] * action.sell_frac, prices[symbol])
                orders += 1
        curve.append(book.equity(prices))
    return curve, book.fills


def run_baseline_ema(series: dict):
    book = Portfolio()
    curve = []
    steps = len(next(iter(series.values())))
    for step in range(steps):
        prices = {sym: series[sym][step] for sym in SYMBOLS}
        equity = book.equity(prices)
        for symbol in SYMBOLS:
            signal = starter_signal(series[symbol][: step + 1])
            target = equity * 0.15 if signal > 0 else 0.0
            current = book.qty[symbol] * prices[symbol]
            delta = target - current
            if abs(delta) < equity * 0.01:
                continue
            if delta > 0:
                book.buy_notional(symbol, delta, prices[symbol])
            else:
                book.sell_qty(symbol, min(book.qty[symbol], abs(delta) / prices[symbol]), prices[symbol])
        curve.append(book.equity(prices))
    return curve, book.fills


def run_buy_and_hold(series: dict):
    book = Portfolio()
    curve = []
    steps = len(next(iter(series.values())))
    for step in range(steps):
        prices = {sym: series[sym][step] for sym in SYMBOLS}
        if step == 0:
            for symbol in SYMBOLS:
                book.buy_notional(symbol, START_EQUITY * 0.15, prices[symbol])
        curve.append(book.equity(prices))
    return curve, book.fills


def metrics(curve: list) -> dict:
    steps = len(curve)
    half = steps // 2
    r1 = curve[half - 1] / START_EQUITY - 1.0
    r2 = curve[-1] / curve[half - 1] - 1.0
    splits = [r1, r2]
    if any(1.0 + r <= 0 for r in splits):
        mppm = -100.0
    else:
        gamma = 10.0
        mean_g = statistics.fmean((1.0 + r) ** (1.0 - gamma) for r in splits)
        mppm = (365.0 / (1.0 - gamma)) * math.log(mean_g)
    peak = curve[0]
    max_dd = 0.0
    for value in curve:
        peak = max(peak, value)
        max_dd = max(max_dd, (peak - value) / peak)
    step_returns = [curve[i] / curve[i - 1] - 1.0 for i in range(1, steps)]
    sd = statistics.pstdev(step_returns) if len(step_returns) > 1 else 0.0
    sharpe_daily = (statistics.fmean(step_returns) / sd * math.sqrt(STEPS)) if sd > 0 else 0.0
    return {
        "total_return": curve[-1] / START_EQUITY - 1.0,
        "split_returns": splits,
        "mppm_gamma10": mppm,
        "risk_adj": statistics.fmean(splits) - 5.0 * statistics.pvariance(splits),
        "max_drawdown": max_dd,
        "sharpe_daily": sharpe_daily,
        "end_equity": curve[-1],
    }


def main() -> int:
    series = synthetic_series()
    print(f"Synthetic tape: seed={SEED} steps={STEPS} (5-min, 24h) fee={FEE} slippage={SLIPPAGE}")
    for symbol in SYMBOLS:
        prices = series[symbol]
        print(f"  {symbol}: start {prices[0]:.2f} end {prices[-1]:.2f} ({prices[-1] / prices[0] - 1:+.2%})")
    rows = []
    for name, runner in (
        ("Lantern Grid (variant C)", run_grid),
        ("Starter EMA(4/12) baseline", run_baseline_ema),
        ("Buy-and-hold 15%/symbol", run_buy_and_hold),
    ):
        curve, fills = runner(series)
        m = metrics(curve)
        rows.append((name, fills, m))
        print(
            f"{name}: fills={fills} end=${m['end_equity']:,.2f} return={m['total_return']:+.4%} "
            f"splits=[{m['split_returns'][0]:+.4%}, {m['split_returns'][1]:+.4%}] "
            f"MPPM(g=10)={m['mppm_gamma10']:.4f} risk_adj={m['risk_adj']:.6f} "
            f"max_dd={m['max_drawdown']:.4%} sharpe_daily={m['sharpe_daily']:.3f}"
        )
    grid_m, base_m = rows[0][2], rows[1][2]
    print(
        f"Margin vs EMA baseline: MPPM {grid_m['mppm_gamma10'] - base_m['mppm_gamma10']:+.4f}, "
        f"risk_adj {grid_m['risk_adj'] - base_m['risk_adj']:+.6f}, "
        f"max_dd {grid_m['max_drawdown'] - base_m['max_drawdown']:+.4%}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
