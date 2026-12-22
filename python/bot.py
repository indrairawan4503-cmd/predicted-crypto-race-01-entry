"""Lantern Grid Capital live bot for predicted-crypto-race-01 (stdlib only).

Runs on the entrant's own machine during the 24-hour race window against
https://api.predicted.gg. Every order is tagged client_order_id
"mf1.<commit8>.<n>" with a restart-safe monotonic counter, asset_class is
always "crypto", sells are exact-qty (never more than the held position),
and sizing follows lantern_grid.GridConfig (1.2% rungs, 6%/symbol cap,
18% total cap on the $100k paper equity -- no leverage, no liquidation).

Required environment (never commit values):
  CT_API_KEY        predicted.gg agent API key
  RACE_COMMIT8      first 8 hex chars of the submitted commit SHA
Price feed (predicted.gg serves no quotes; bring your own):
  PRICE_FEED_URL    JSON endpoint, may contain "{symbol}"
  REFERENCE_PRICES  JSON map or "BTC-USD=97000,ETH-USD=3400,SOL-USD=210"
Optional:
  PREDICTED_API_URL / CT_API_URL   default https://api.predicted.gg
  POLL_INTERVAL_SEC                default 180
  RACE_HOURS                       default 24 (drives the fill-quota pace)
  BOT_STATE_FILE                   default .lantern-grid-state.json
  DRY_RUN=1                        print intended orders, place nothing
  ONCE=1                           one cycle, then exit
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lantern_grid import ASSET_CLASS, SYMBOLS, GridConfig, LanternGrid, SymbolState
from price_feed import PriceFeed
from risk_controls import DrawdownBrake
from venue_client import VenueClient

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
TAG_RE = re.compile(r"^mf1\.[0-9a-f]{8}\.[0-9]+$")


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def format_qty(qty: float) -> str:
    """Exact-qty string: floor to 8 decimals so a sell never exceeds holdings."""
    floored = math.floor(qty * 10**8) / 10**8
    text = f"{floored:.8f}".rstrip("0").rstrip(".")
    return text or "0"


class Bot:
    def __init__(self, client, commit8: str, feed: PriceFeed, state_path: Path, dry_run: bool = False):
        self.client = client
        self.commit8 = commit8.lower()
        self.feed = feed
        self.state_path = state_path
        self.dry_run = dry_run
        self.grid = LanternGrid(GridConfig())
        self.brake = DrawdownBrake()
        self.seq = 0
        self.orders_placed = 0
        self.step = 0
        self.started_at = time.time()
        self.race_hours = float(os.environ.get("RACE_HOURS", "24"))
        self._load_state()

    # -- restart-safe state: seq never reuses a tag after a restart. --
    def _load_state(self) -> None:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.seq = int(raw.get("seq", 0))
        self.orders_placed = int(raw.get("orders_placed", 0))
        self.step = int(raw.get("step", 0))
        self.started_at = float(raw.get("started_at", self.started_at))
        self.brake.peak_equity = float(raw.get("peak_equity", 0.0))
        for symbol, state in (raw.get("symbols") or {}).items():
            self.grid.states[symbol] = SymbolState.from_dict(state)

    def _save_state(self) -> None:
        payload = {
            "seq": self.seq,
            "orders_placed": self.orders_placed,
            "step": self.step,
            "started_at": self.started_at,
            "peak_equity": self.brake.peak_equity,
            "symbols": {sym: st.to_dict() for sym, st in self.grid.states.items()},
        }
        try:
            self.state_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"state save failed: {exc}", file=sys.stderr)

    def next_tag(self) -> str:
        self.seq += 1
        tag = f"mf1.{self.commit8}.{self.seq}"
        assert TAG_RE.match(tag), tag
        return tag

    def elapsed_frac(self) -> float:
        total = max(1.0, self.race_hours * 3600.0)
        return max(0.0, min(1.0, (time.time() - self.started_at) / total))

    def run_step(self) -> None:
        self.step += 1
        if self.dry_run:
            equity = float(os.environ.get("PAPER_EQUITY", "100000"))
            positions = {}
        else:
            equity = self.client.equity()
            positions = self.client.positions()
        brake_level = self.brake.level(equity)

        prices = {}
        for symbol in SYMBOLS:
            pos = positions.get(symbol, {})
            try:
                price = self.feed.price(symbol, mark_price=pos.get("mark_price"))
            except Exception as exc:  # feed hiccup: skip symbol this tick
                print(f"price feed error {symbol}: {exc}", file=sys.stderr)
                price = None
            if price:
                prices[symbol] = price
            else:
                print(f"no external price for {symbol}; set PRICE_FEED_URL or REFERENCE_PRICES", file=sys.stderr)

        total_exposure = sum(
            positions.get(sym, {}).get("qty", 0.0) * prices.get(sym, 0.0) for sym in SYMBOLS
        )
        for symbol in SYMBOLS:
            if symbol not in prices:
                continue
            price = prices[symbol]
            pos = positions.get(symbol, {})
            qty = float(pos.get("qty", 0.0))
            actions = self.grid.decide(
                symbol=symbol,
                price=price,
                equity=equity,
                position_qty=qty,
                avg_cost=float(pos.get("avg_cost", 0.0)),
                step=self.step,
                orders_placed=self.orders_placed,
                elapsed_frac=self.elapsed_frac(),
                brake_level=brake_level,
                total_exposure_frac=(total_exposure / equity if equity > 0 else 0.0),
            )
            for action in actions:
                self._execute(action, price, qty)
        self._save_state()

    def _execute(self, action, price: float, position_qty: float) -> None:
        tag = self.next_tag()
        if action.side == "buy":
            order = {
                "client_order_id": tag,
                "symbol": action.symbol,
                "asset_class": ASSET_CLASS,
                "side": "buy",
                "type": "market",
                "notional": f"{action.notional:.2f}",
                "time_in_force": "gtc",
            }
            desc = f"buy ${order['notional']} {action.symbol}"
        else:
            sell_qty = min(position_qty, position_qty * action.sell_frac)
            qty_text = format_qty(sell_qty)
            if float(qty_text) <= 0:
                return
            order = {
                "client_order_id": tag,
                "symbol": action.symbol,
                "asset_class": ASSET_CLASS,
                "side": "sell",
                "type": "market",
                "qty": qty_text,
                "time_in_force": "gtc",
            }
            desc = f"sell {qty_text} {action.symbol}"
        ts = datetime.now(timezone.utc).isoformat()
        if self.dry_run:
            print(f"[{ts}] DRY_RUN {desc} id={tag} reason={action.reason}")
            self.orders_placed += 1
            return
        accepted = self.client.place_order(order)
        self.orders_placed += 1
        accepted_order = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
        receipt = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
        print(
            f"[{ts}] {desc} id={tag} reason={action.reason} "
            f"order={receipt.get('order_id') or accepted_order.get('id') or ''} "
            f"status={accepted_order.get('status', 'accepted')}"
        )
        self._save_state()


def main() -> int:
    dry_run = os.environ.get("DRY_RUN", "") == "1"
    base_url = (
        os.environ.get("PREDICTED_API_URL", "").strip()
        or os.environ.get("CT_API_URL", "").strip()
        or "https://api.predicted.gg"
    )
    if dry_run:
        commit8 = os.environ.get("RACE_COMMIT8", "00000000").strip().lower()
        client = None
    else:
        commit8 = required_env("RACE_COMMIT8").lower()
        client = VenueClient(base_url, required_env("CT_API_KEY"))
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters from the submitted commit SHA")
    poll_sec = max(30, int(os.environ.get("POLL_INTERVAL_SEC", "180")))
    state_path = Path(os.environ.get("BOT_STATE_FILE", ".lantern-grid-state.json"))
    bot = Bot(client, commit8, PriceFeed(), state_path, dry_run=dry_run)
    print(
        f"Lantern Grid Capital bot: asset_class={ASSET_CLASS} symbols={','.join(SYMBOLS)} "
        f"commit8={commit8} dry_run={dry_run} seq_resumes_at={bot.seq}"
    )
    while True:
        try:
            bot.run_step()
        except Exception as exc:
            ts = datetime.now(timezone.utc).isoformat()
            print(f"[{ts}] cycle error: {exc}", file=sys.stderr)
        if os.environ.get("ONCE", "") == "1":
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
