"""Minimal predicted.gg venue client (stdlib only).

Only the documented endpoints are used: GET /v1/account, GET /v1/positions,
POST /v1/orders. The API key is read from the environment by the caller and
passed in; it is never written to disk or logged by this module.
"""

from __future__ import annotations

import json
import math
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class VenueClient:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = (base_url or "https://api.predicted.gg").rstrip("/")
        self._api_key = api_key

    def _json(self, path: str, payload=None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = Request(
            f"{self.base_url}{path}",
            data=data,
            method="GET" if payload is None else "POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self._api_key,
                # Cloudflare 1010 bans the default Python-urllib signature on
                # api.predicted.gg (seen live 2026-12-22); send an explicit UA.
                "User-Agent": "lantern-grid-capital/1.0 (predicted-crypto-race-01)",
            },
        )
        try:
            with urlopen(req, timeout=30) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}") from exc
        return doc if isinstance(doc, dict) else {}

    def equity(self) -> float:
        account = self._json("/v1/account")
        for key in ("equity", "total_equity", "balance", "cash"):
            raw = account.get(key)
            if raw is not None:
                value = float(raw)
                if math.isfinite(value) and value > 0:
                    return value
        raise RuntimeError("account equity unavailable or non-positive")

    def positions(self) -> dict:
        """Return {symbol: {qty, avg_cost, mark_price}} for crypto positions."""
        doc = self._json("/v1/positions")
        items = doc.get("items") or doc.get("positions") or []
        out = {}
        for item in items:
            if not isinstance(item, dict) or "symbol" not in item:
                continue
            def _num(*keys):
                for key in keys:
                    if item.get(key) is not None:
                        try:
                            return float(item[key])
                        except (TypeError, ValueError):
                            return 0.0
                return 0.0
            out[str(item["symbol"])] = {
                "qty": _num("qty", "quantity", "size"),
                "avg_cost": _num("avg_entry_price", "average_entry_price", "avg_cost", "entry_price"),
                "mark_price": _num("mark_price", "mark", "last_price"),
            }
        return out

    def place_order(self, order: dict) -> dict:
        return self._json("/v1/orders", payload=order)
