"""External price feed parsing (predicted.gg serves no market quotes).

Prices come only from the operator's environment, never from committed code
or credentials:

* PRICE_FEED_URL -- JSON endpoint, may contain a "{symbol}" placeholder,
  e.g. a public spot-price API shaped like {"data": {"amount": "97000.00"}}
  or {"BTC-USD": 97000} or {"price": 97000};
* REFERENCE_PRICES -- JSON map or "BTC-USD=97000,ETH-USD=3400" pairs;
* REFERENCE_PRICE -- single-symbol fallback.
"""

from __future__ import annotations

import json
import math
import os
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

_PRICE_KEYS = ("price", "last", "mid", "amount", "bid", "close", "value")


def parse_reference_prices(raw: str = "") -> dict:
    out = {}
    raw = (raw or os.environ.get("REFERENCE_PRICES", "")).strip()
    if not raw:
        return out
    if raw.startswith("{"):
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for key, val in parsed.items():
                num = float(val)
                if math.isfinite(num) and num > 0:
                    out[str(key).strip()] = num
        return out
    for pair in raw.split(","):
        if "=" not in pair:
            continue
        sym, val = pair.split("=", 1)
        num = float(val.strip())
        if sym.strip() and math.isfinite(num) and num > 0:
            out[sym.strip()] = num
    return out


def extract_price(doc, symbol: str):
    """Pull a positive price for `symbol` out of a nested JSON document."""
    if isinstance(doc, (int, float)):
        return float(doc) if doc > 0 else None
    if not isinstance(doc, dict):
        return None
    for key in (symbol, symbol.replace("-", ""), symbol.split("-")[0]):
        if key in doc:
            price = extract_price(doc[key], symbol)
            if price:
                return price
    for key in _PRICE_KEYS:
        if key in doc:
            try:
                price = float(doc[key])
            except (TypeError, ValueError):
                continue
            if math.isfinite(price) and price > 0:
                return price
    for value in doc.values():
        if isinstance(value, dict):
            price = extract_price(value, symbol)
            if price:
                return price
    return None


def fetch_feed_price(feed_url: str, symbol: str):
    url = feed_url.replace("{symbol}", quote(symbol, safe="")) if "{symbol}" in feed_url else feed_url
    req = Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=15) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"price feed HTTP {exc.code}: {body[:200]}") from exc
    return extract_price(doc, symbol)


class PriceFeed:
    def __init__(self, feed_url: str = "", reference_prices=None, reference_price=None):
        self.feed_url = feed_url or os.environ.get("PRICE_FEED_URL", "").strip()
        self.reference_prices = reference_prices if reference_prices is not None else parse_reference_prices()
        if reference_price is None:
            raw = os.environ.get("REFERENCE_PRICE", "").strip()
            reference_price = float(raw) if raw else None
        if reference_price is not None and (not math.isfinite(reference_price) or reference_price <= 0):
            raise RuntimeError("REFERENCE_PRICE must be a positive number")
        self.reference_price = reference_price

    def price(self, symbol: str, mark_price=None):
        if self.feed_url:
            price = fetch_feed_price(self.feed_url, symbol)
            if price:
                return price
        if symbol in self.reference_prices:
            return self.reference_prices[symbol]
        if self.reference_price:
            return self.reference_price
        if mark_price and mark_price > 0:
            return float(mark_price)
        return None
