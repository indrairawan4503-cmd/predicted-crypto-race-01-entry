"""Gate self-checks for Lantern Grid Capital. Run: python3 python/self_check.py

Asserts, with no network and no keys:
* fill plan reaches >=10 fills (backtest tape, flat tape, and rally tape);
* every order tag matches mf1.<commit8>.<n> and increases monotonically;
* crypto-only universe and asset_class;
* root main.py copies PREDICTED.json byte-identical (twice) to a temp dir;
* PREDICTED.json placeholder shape, LICENSE SPDX line, owner.json, badges;
* bind nonce format; exact-qty sell formatting; drawdown brake levels;
* no secret-like strings anywhere in the repo;
* grid beats the starter EMA baseline on MPPM(gamma=10) and risk-adjusted
  return on the deterministic backtest tape.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backtest
from bind import compute_bind_nonce
from bot import TAG_RE, Bot, format_qty
from lantern_grid import ASSET_CLASS, SYMBOLS, GridConfig, LanternGrid
from price_feed import PriceFeed
from risk_controls import DrawdownBrake

CHECKS = []


def check(name: str, condition: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(condition), detail))
    print(f"{'PASS' if condition else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def simulate_orders(price_fn, steps: int = 288) -> int:
    """Drive the grid on a synthetic price path; return orders placed."""
    grid = LanternGrid(GridConfig())
    book = backtest.Portfolio()
    orders = 0
    for step in range(steps):
        prices = {sym: price_fn(sym, step) for sym in SYMBOLS}
        equity = book.equity(prices)
        exposure_frac = (equity - book.cash) / equity
        for symbol in SYMBOLS:
            for action in grid.decide(
                symbol, prices[symbol], equity, book.qty[symbol], book.avg_cost[symbol],
                step, orders, step / steps, 0, exposure_frac,
            ):
                if action.side == "buy":
                    book.buy_notional(symbol, action.notional, prices[symbol])
                else:
                    book.sell_qty(symbol, book.qty[symbol] * action.sell_frac, prices[symbol])
                orders += 1
    return orders


def main() -> int:
    # --- Fill plan: >=10 fills in every regime. ---
    series = backtest.synthetic_series()
    curve, fills = backtest.run_grid(series)
    check("backtest fills >= 10", fills >= 10, f"fills={fills}")
    base = {"BTC-USD": 97_000.0, "ETH-USD": 3_400.0, "SOL-USD": 210.0}
    flat_orders = simulate_orders(lambda sym, step: base[sym])
    check("flat-tape orders >= 10", flat_orders >= 10, f"orders={flat_orders}")
    rally_orders = simulate_orders(lambda sym, step: base[sym] * (1.0 + 0.02 * step / 288))
    check("rally-tape orders >= 10 (quota guard)", rally_orders >= 10, f"orders={rally_orders}")
    crash_orders = simulate_orders(lambda sym, step: base[sym] * (1.0 - 0.08 * step / 288))
    check("crash-tape orders >= 10 (ladder)", crash_orders >= 10, f"orders={crash_orders}")

    # --- Tagging: format + monotonic, restart-safe counter shape. ---
    with tempfile.TemporaryDirectory() as tmp:
        bot = Bot(None, "0123abcd", PriceFeed(feed_url="", reference_prices={}, reference_price=None),
                  Path(tmp) / "state.json", dry_run=True)
        tags = [bot.next_tag() for _ in range(20)]
    check("tag format mf1.<commit8>.<n>", all(TAG_RE.match(t) for t in tags), tags[0])
    check("tag counter monotonic", [int(t.rsplit(".", 1)[1]) for t in tags] == list(range(1, 21)))

    # --- Crypto-only. ---
    check("asset_class is crypto", ASSET_CLASS == "crypto")
    check("symbols are crypto pairs", set(SYMBOLS) == {"BTC-USD", "ETH-USD", "SOL-USD"}, ",".join(SYMBOLS))
    source = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "python").glob("*.py"))
    classes = set(re.findall(r'"asset_class":\s*(?:"([^"]+)"|ASSET_CLASS)', source))
    check("only crypto asset_class in order code", classes <= {"crypto", ""}, str(classes))

    # --- main.py byte-identical copy, twice. ---
    payload = (ROOT / "PREDICTED.json").read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, MAKEFUN_OUTPUT_DIR=tmp)
        runs = [subprocess.run([sys.executable, str(ROOT / "main.py")], env=env,
                                capture_output=True, text=True) for _ in range(2)]
        copied = (Path(tmp) / "PREDICTED.json").read_bytes()
    check("main.py exits 0 twice", all(r.returncode == 0 for r in runs))
    check("PREDICTED.json copied byte-identical", copied == payload, f"{len(payload)} bytes")

    # --- Repo completeness. ---
    doc = json.loads(payload.decode("utf-8"))
    check("PREDICTED.json shape {handle, order, receipt}",
          set(doc) == {"handle", "order", "receipt"}
          and bool(doc["receipt"].get("signature"))
          and re.fullmatch(r"mf1:[a-z2-7]{40}", doc["order"].get("client_order_id", "")) is not None)
    check("LICENSE first line is SPDX MIT",
          (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()[0] == "SPDX-License-Identifier: MIT")
    owner = json.loads((ROOT / ".makefun" / "owner.json").read_text(encoding="utf-8"))
    check("owner.json wallet", owner == {"wallet": "FT1ect39XkeTprHy44WyUFprgHZbEUxAvQkWKspfiuPH"})
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for badge in (
        "https://make.fun/badge/predicted-crypto-race-01.svg",
        "https://make.fun/badge/predicted-crypto-race-01/indrairawan4503-cmd/predicted-crypto-race-01-entry/rank.svg",
        "https://make.fun/badge/predicted-crypto-race-01/indrairawan4503-cmd/predicted-crypto-race-01-entry/reward.svg",
    ):
        check(f"README badge {badge.rsplit('/', 1)[-1]}", badge in readme)

    # --- Bind nonce, exact-qty sells, brake. ---
    nonce = compute_bind_nonce("predicted-crypto-race-01", "acct", "agt_example")
    check("bind nonce format", re.fullmatch(r"mf1:[a-z2-7]{40}", nonce) is not None, nonce)
    check("exact-qty sell floors, never exceeds holdings",
          float(format_qty(0.123456789)) <= 0.123456789 and format_qty(1.5) == "1.5")
    brake = DrawdownBrake()
    check("brake levels", brake.level(100_000) == 0 and brake.level(98_400) == 1 and brake.level(96_900) == 2)

    # --- No secret-like strings anywhere in the repo. ---
    patterns = [
        r"sk-[A-Za-z0-9]{16,}",
        r"Bearer\s+[A-Za-z0-9._-]{16,}",
        r"(?i)private[_ ]?key\s*[:=]\s*[\"'][^\"']+[\"']",
        r"(?i)api[_ ]?key\s*[:=]\s*[\"'][A-Za-z0-9._-]{12,}[\"']",
        r"(?i)seed phrase\s*[:=]",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    ]
    offenders = []
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pattern in patterns:
                if re.search(pattern, text):
                    offenders.append(f"{path.relative_to(ROOT)}: {pattern}")
    check("no secret-like strings", not offenders, "; ".join(offenders))

    # --- Measured baseline: grid beats starter EMA on risk-adjusted metrics. ---
    grid_m = backtest.metrics(curve)
    base_m = backtest.metrics(backtest.run_baseline_ema(series)[0])
    check("grid MPPM(g=10) beats EMA baseline",
          grid_m["mppm_gamma10"] > base_m["mppm_gamma10"],
          f"{grid_m['mppm_gamma10']:.4f} vs {base_m['mppm_gamma10']:.4f}")
    check("grid risk-adjusted beats EMA baseline",
          grid_m["risk_adj"] > base_m["risk_adj"],
          f"{grid_m['risk_adj']:.6f} vs {base_m['risk_adj']:.6f}")
    check("grid max drawdown below EMA baseline",
          grid_m["max_drawdown"] < base_m["max_drawdown"],
          f"{grid_m['max_drawdown']:.4%} vs {base_m['max_drawdown']:.4%}")

    failed = [name for name, ok, _ in CHECKS if not ok]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
