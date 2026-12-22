"""Lantern Grid Capital strategy core: a low-variance ladder / DCA grid.

Design target is MPPM(gamma=10) over two 12-hour splits, not raw return.
Gamma 10 punishes variance steeply, so the grid deliberately trades small:

* one rung is 1.2% of paper equity (~$1,200 on the $100k paper account);
* each symbol is capped at 6% of equity and the whole book at 18%, so even a
  sudden -10% crypto move costs roughly -1.8% of equity before the brake --
  there is no leverage and no liquidation path;
* rungs are added on measured dips below the last fill (a ladder), plus a
  slow time-based DCA rung so fills accumulate even in a flat tape;
* profits are harvested early (take-profit / trailing stop sells 70% of the
  position), which converts oscillation into many small, steady gains and
  recycles headroom for the next ladder;
* a fill-quota guard forces small rungs if the order pace would otherwise
  miss the >=10 window-fill gate, using headroom reserved for exactly that.

Pure stdlib, no I/O: the live bot and the backtest drive the same code.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SYMBOLS = ("BTC-USD", "ETH-USD", "SOL-USD")
ASSET_CLASS = "crypto"


@dataclass(frozen=True)
class GridConfig:
    rung_frac: float = 0.012          # 1.2% of equity per ladder rung
    min_rung_frac: float = 0.006      # 0.6% quota / reserve rung
    symbol_cap_frac: float = 0.06     # 6% of equity per symbol
    total_cap_frac: float = 0.18      # 18% of equity across all symbols
    max_rungs: int = 5                # ladder depth per symbol
    dip_spacing: float = 0.0035       # next rung 0.35% below last buy
    take_profit_frac: float = 0.0045  # harvest at +0.45% over avg cost
    trail_arm_frac: float = 0.0020    # trailing stop arms at +0.20% gain
    trail_frac: float = 0.0028        # harvest on 0.28% pullback from peak
    sell_frac: float = 0.7            # harvest 70%, keep 30% riding
    time_rung_steps: int = 6          # DCA rung every 6 ticks without a buy
    chase_guard_frac: float = 0.012   # no time-rung >1.2% above slow anchor
    quota_orders: int = 16            # planned tagged orders (gate is 10 fills)
    anchor_alpha: float = 0.02        # slow anchor EMA weight per tick
    dust_frac: float = 0.002          # position below 0.2% equity is dust


@dataclass
class SymbolState:
    anchor: float = 0.0
    last_buy_price: float = 0.0
    peak_price: float = 0.0
    rungs: int = 0
    last_buy_step: int = -10**9
    last_sell_step: int = -10**9
    tracked_avg_cost: float = 0.0

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, raw: dict) -> "SymbolState":
        state = cls()
        for key, value in (raw or {}).items():
            if hasattr(state, key):
                setattr(state, key, value)
        return state


@dataclass(frozen=True)
class Action:
    side: str                 # "buy" or "sell"
    symbol: str
    reason: str
    notional: float = 0.0     # buys: USD notional to spend
    sell_frac: float = 0.0    # sells: fraction of current position qty


@dataclass
class LanternGrid:
    config: GridConfig = field(default_factory=GridConfig)
    states: dict = field(default_factory=dict)

    def state_for(self, symbol: str) -> SymbolState:
        return self.states.setdefault(symbol, SymbolState())

    def quota_due(self, orders_placed: int, elapsed_frac: float) -> bool:
        """True when order pace is behind the fill-quota schedule."""
        if orders_placed >= self.config.quota_orders:
            return False
        return orders_placed < self.config.quota_orders * max(0.0, min(1.0, elapsed_frac))

    def decide(
        self,
        symbol: str,
        price: float,
        equity: float,
        position_qty: float,
        avg_cost: float,
        step: int,
        orders_placed: int,
        elapsed_frac: float,
        brake_level: int = 0,
        total_exposure_frac: float = 0.0,
    ) -> list:
        """Return at most one action for this symbol on this tick."""
        cfg = self.config
        st = self.state_for(symbol)
        if price <= 0 or equity <= 0:
            return []
        if st.anchor <= 0:
            st.anchor = price
            st.peak_price = price
        else:
            st.anchor += cfg.anchor_alpha * (price - st.anchor)

        exposure = position_qty * price
        exposure_frac = exposure / equity
        if position_qty > 0:
            st.peak_price = max(st.peak_price, price)
        else:
            st.peak_price = price
            st.rungs = 0
            st.tracked_avg_cost = 0.0

        cost = avg_cost if avg_cost > 0 else st.tracked_avg_cost

        # Hard brake: flatten. Soft brake: harvest only, no new rungs.
        if brake_level >= 2 and position_qty > 0:
            st.last_sell_step = step
            return [Action("sell", symbol, "drawdown_brake_flatten", sell_frac=1.0)]

        # --- Harvest: trailing take-profit on 70% of the position. ---
        if position_qty > 0 and cost > 0 and step > st.last_sell_step:
            gain = price / cost - 1.0
            dust = exposure_frac < cfg.dust_frac
            if gain >= cfg.take_profit_frac:
                st.last_sell_step = step
                st.peak_price = price
                frac = 1.0 if dust else cfg.sell_frac
                return [Action("sell", symbol, "take_profit", sell_frac=frac)]
            if gain >= cfg.trail_arm_frac and st.peak_price > 0 and price <= st.peak_price * (1.0 - cfg.trail_frac):
                st.last_sell_step = step
                st.peak_price = price
                frac = 1.0 if dust else cfg.sell_frac
                return [Action("sell", symbol, "trailing_take_profit", sell_frac=frac)]

        if brake_level >= 1:
            return []
        if total_exposure_frac >= cfg.total_cap_frac:
            return []

        # --- Ladder buys. Reserve one min-rung of headroom per symbol until
        # the fill quota is met, so a quota rung always fits under the cap. ---
        quota_met = orders_placed >= cfg.quota_orders
        cap_frac = cfg.symbol_cap_frac if quota_met else cfg.symbol_cap_frac - cfg.min_rung_frac
        headroom = equity * cap_frac - exposure
        quota = self.quota_due(orders_placed, elapsed_frac)

        reason = ""
        if st.rungs == 0 and position_qty <= 0:
            reason = "initial_rung"
        elif (
            st.rungs < cfg.max_rungs
            and st.last_buy_price > 0
            and price <= st.last_buy_price * (1.0 - cfg.dip_spacing)
            and step > st.last_buy_step
        ):
            reason = "dip_rung"
        elif step - st.last_buy_step >= cfg.time_rung_steps and price <= st.anchor * (1.0 + cfg.chase_guard_frac):
            reason = "time_rung"
        elif quota and step > st.last_buy_step:
            reason = "quota_rung"

        # A dip/time rung with no normal headroom must not swallow the quota
        # rung: fall through to the reserved min-rung headroom instead.
        if quota and step > st.last_buy_step and headroom < equity * 0.003:
            reason = "quota_rung"
        if reason == "quota_rung":
            headroom = equity * cfg.symbol_cap_frac - exposure  # use the reserve

        if not reason:
            return []
        rung = equity * (cfg.min_rung_frac if reason == "quota_rung" else cfg.rung_frac)
        notional = min(rung, headroom, equity * (cfg.total_cap_frac - total_exposure_frac))
        if notional < equity * 0.003:  # below 0.3% of equity: not worth a fill slot
            return []
        st.last_buy_price = price
        st.last_buy_step = step
        st.rungs += 1
        # Track a blended cost so harvest logic works even if the venue
        # position payload omits an average-entry field.
        new_qty = notional / price
        if position_qty + new_qty > 0:
            prior = cost if cost > 0 else price
            st.tracked_avg_cost = (prior * position_qty + price * new_qty) / (position_qty + new_qty)
        return [Action("buy", symbol, reason, notional=notional)]
