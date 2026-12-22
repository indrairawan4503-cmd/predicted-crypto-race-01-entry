"""Equity-drawdown brake for Lantern Grid Capital.

MPPM(gamma=10) punishes a deep left tail far more than it rewards upside, so
the brake is deliberately early relative to the small book size (max 18% of
equity exposed):

* soft brake at -1.5% equity drawdown from the running peak: stop adding
  rungs, keep harvesting take-profits;
* hard brake at -3.0%: flatten every position (exact-qty sells) and sit in
  cash. With no leverage there is no liquidation path; the brake exists to
  protect the MPPM score, not solvency.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DrawdownBrake:
    soft_frac: float = 0.015
    hard_frac: float = 0.03
    peak_equity: float = 0.0

    def level(self, equity: float) -> int:
        """0 = trade, 1 = soft brake (no buys), 2 = hard brake (flatten)."""
        if equity <= 0:
            return 2
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = (self.peak_equity - equity) / self.peak_equity
        if drawdown >= self.hard_frac:
            return 2
        if drawdown >= self.soft_frac:
            return 1
        return 0

    def drawdown(self, equity: float) -> float:
        if self.peak_equity <= 0 or equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - equity) / self.peak_equity)
