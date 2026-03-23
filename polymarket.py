"""
Polymarket integration via the `py-clob-client` Python SDK.
All market data and trading goes through the SDK or direct REST calls.
Supports BTC, ETH, SOL 5-minute up/down markets.
"""
import json
import os
import time
from typing import Any

import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType, Side
from py_clob_client.constants import POLYGON

from config import ASSETS

CLOB_HOST = "https://clob.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"

_CLOB_SESSION = requests.Session()
_CLOB_SESSION.headers.update({"Accept": "application/json"})

# Read-only client (no credentials needed for public data)
_read_client = ClobClient(host=CLOB_HOST, chain_id=POLYGON)


def _get_trading_client(private_key: str | None = None) -> ClobClient:
    """Return an authenticated ClobClient for trading operations."""
    pk = private_key or os.getenv("PRIVATE_KEY")
    if not pk:
        raise RuntimeError(
            "PRIVATE_KEY env var not set — cannot place orders"
        )
    client = ClobClient(host=CLOB_HOST, chain_id=POLYGON, key=pk)
    try:
        creds = client.derive_api_key()
        return ClobClient(host=CLOB_HOST, chain_id=POLYGON, key=pk, creds=creds)
    except Exception:
        return client


def _token_id_decimal(token_id: str) -> str:
    """Convert hex token ID (0x…) to decimal string if needed."""
    if str(token_id).startswith("0x"):
        return str(int(token_id, 16))
    return str(token_id)


# ──────────────────────────────────────────────────────────
# Timestamp helpers
# ──────────────────────────────────────────────────────────

def current_5m_window_ts() -> int:
    now = int(time.time())
    return (now // 300) * 300


def next_5m_window_ts() -> int:
    return current_5m_window_ts() + 300


def build_market_slug(asset: str = "BTC", ts: int | None = None) -> str:
    if ts is None:
        ts = next_5m_window_ts()
    prefix = ASSETS[asset]["market_prefix"]
    return f"{prefix}-updown-5m-{ts}"


# ──────────────────────────────────────────────────────────
# Market discovery (Gamma API — event/market metadata)
# ──────────────────────────────────────────────────────────

def _gamma_get_event(slug: str) -> dict | None:
    """Fetch event data from the Gamma API by slug."""
    try:
        resp = _CLOB_SESSION.get(
            f"{GAMMA_API}/events", params={"slug": slug}, timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and data:
            return data[0]
        if isinstance(data, dict) and data:
            return data
        return None
    except Exception:
        return None


def find_market(asset: str = "BTC", ts: int | None = None) -> dict | None:
    """
    Find the active 5m Up/Down market for the given asset (BTC/ETH/SOL).
    Tries next window, current, and one ahead.
    Returns a parsed market dict or None.
    """
    now = int(time.time())
    candidates = [
        current_5m_window_ts(),
        next_5m_window_ts(),
        next_5m_window_ts() + 300,
    ]
    if ts is not None:
        candidates = [ts] + candidates

    # Skip markets whose resolution time (slug_ts + 300) is already in the past.
    candidates = [c for c in candidates if c + 300 > now]

    for candidate_ts in candidates:
        slug = build_market_slug(asset, candidate_ts)
        data = _gamma_get_event(slug)
        if data and data.get("active"):
            return _parse_event(data, slug, candidate_ts)

    return None


# Backward-compat alias
def find_btc5m_market(ts: int | None = None) -> dict | None:
    return find_market("BTC", ts)


def _parse_event(event: dict, slug: str, ts: int | None) -> dict:
    """Extract useful fields from a Gamma API event response."""
    markets = event.get("markets", [])
    if not markets:
        return {"slug": slug, "resolution_ts": ts, "active": False}

    market = markets[0]

    outcomes = market.get("outcomes", [])
    prices = market.get("outcomePrices", [])
    if isinstance(outcomes, str):
        outcomes = json.loads(outcomes)
    if isinstance(prices, str):
        prices = json.loads(prices)

    price_map = {label.lower(): float(p) for label, p in zip(outcomes, prices)}
    up_price = price_map.get("up") or price_map.get("higher")
    down_price = price_map.get("down") or price_map.get("lower")

    clob_ids = market.get("clobTokenIds", [])
    if isinstance(clob_ids, str):
        clob_ids = json.loads(clob_ids)

    up_token_id = None
    down_token_id = None
    for i, label in enumerate(outcomes):
        if i >= len(clob_ids):
            break
        l = label.lower()
        if l in ("up", "higher"):
            up_token_id = clob_ids[i]
        elif l in ("down", "lower"):
            down_token_id = clob_ids[i]
    if up_token_id is None and len(clob_ids) > 0:
        up_token_id = clob_ids[0]
    if down_token_id is None and len(clob_ids) > 1:
        down_token_id = clob_ids[1]

    return {
        "slug": slug,
        "resolution_ts": ts + 300 if ts is not None else None,
        "event_id": event.get("id"),
        "market_id": market.get("id"),
        "title": event.get("title", slug),
        "active": event.get("active", True),
        "end_date": market.get("endDate"),
        "liquidity": float(event.get("liquidityClob") or event.get("liquidity") or 0),
        "volume": float(event.get("volume") or 0),
        "up_yes_price": up_price,
        "down_yes_price": down_price,
        "up_token_id": up_token_id,
        "down_token_id": down_token_id,
        "best_bid": market.get("bestBid"),
        "best_ask": market.get("bestAsk"),
        "spread": market.get("spread"),
        "last_trade_price": market.get("lastTradePrice"),
        "outcomes": outcomes,
        "prices": prices,
    }


# ──────────────────────────────────────────────────────────
# Live CLOB price enrichment
# ──────────────────────────────────────────────────────────

def enrich_market_with_clob_prices(market_info: dict) -> dict:
    """
    Overwrite up_yes_price / down_yes_price with live CLOB mid prices
    fetched via the SDK.
    """
    up_token = market_info.get("up_token_id")
    down_token = market_info.get("down_token_id")

    updated = dict(market_info)

    for side_key, token_id in [("up", up_token), ("down", down_token)]:
        if not token_id:
            continue
        try:
            tid = _token_id_decimal(token_id)
            mid_data = _read_client.get_midpoint(tid)
            bid_data = _read_client.get_price(tid, Side.BUY)
            ask_data = _read_client.get_price(tid, Side.SELL)

            mid = float(mid_data["mid"])
            bid_f = float(bid_data["price"])
            ask_f = float(ask_data["price"])

            updated[f"{side_key}_yes_price"] = round(mid, 4)
            updated[f"{side_key}_best_bid"] = bid_f
            updated[f"{side_key}_best_ask"] = ask_f
            if side_key == "up":
                updated["best_bid"] = bid_f
                updated["best_ask"] = ask_f
                updated["spread"] = round(ask_f - bid_f, 4)
        except Exception:
            pass

    return updated


# ──────────────────────────────────────────────────────────
# CLOB data
# ──────────────────────────────────────────────────────────

def get_clob_price(token_id: str, side: str = "buy") -> float | None:
    """
    Get the current buy or sell price for a token via the SDK.
    side: "buy" or "sell"
    """
    try:
        tid = _token_id_decimal(token_id)
        sdk_side = Side.BUY if side.lower() == "buy" else Side.SELL
        data = _read_client.get_price(tid, sdk_side)
        return float(data["price"]) if data and "price" in data else None
    except Exception:
        return None


def get_orderbook(token_id: str) -> dict | None:
    """Fetch the CLOB order book for a token via the SDK."""
    try:
        tid = _token_id_decimal(token_id)
        ob = _read_client.get_order_book(tid)
        # Convert OrderBookSummary to the dict format expected by signals.py
        return {
            "bids": [{"price": lvl.price, "size": lvl.size} for lvl in (ob.bids or [])],
            "asks": [{"price": lvl.price, "size": lvl.size} for lvl in (ob.asks or [])],
        }
    except Exception:
        return None


def get_clob_spread(token_id: str) -> dict | None:
    """Get bid-ask spread for a token via the SDK."""
    try:
        tid = _token_id_decimal(token_id)
        return _read_client.get_spread(tid)
    except Exception:
        return None


# ──────────────────────────────────────────────────────────
# Trading
# ──────────────────────────────────────────────────────────

def place_order(
    token_id: str,
    side: str,          # "buy" or "sell"
    price: float,       # limit price (0.01–0.99)
    size: float,        # number of shares
    order_type: str = "GTC",
    dry_run: bool = True,
    private_key: str | None = None,
) -> dict:
    """
    Place a limit order via the py-clob-client SDK.
    Always dry-run unless dry_run=False is explicitly passed.
    """
    result = {
        "dry_run": dry_run,
        "token_id": token_id,
        "side": side,
        "price": price,
        "size": size,
        "order_type": order_type,
    }

    if dry_run:
        result["status"] = "DRY_RUN"
        result["message"] = (
            f"Would call: ClobClient.post_order("
            f"token_id={token_id}, side={side}, price={price}, size={size}, type={order_type})"
        )
        return result

    try:
        client = _get_trading_client(private_key)
        sdk_side = Side.BUY if side.lower() == "buy" else Side.SELL
        sdk_order_type = OrderType.GTC if order_type.upper() == "GTC" else OrderType.FOK
        tid = _token_id_decimal(token_id)

        order_args = OrderArgs(
            token_id=tid,
            price=price,
            size=size,
            side=sdk_side,
        )
        signed_order = client.create_order(order_args)
        response = client.post_order(signed_order, sdk_order_type)

        result["status"] = "SUBMITTED"
        result["order"] = response
    except Exception as e:
        result["status"] = f"ERROR: {e}"

    return result


def bet_direction(
    market_info: dict,
    direction: str,         # "UP" or "DOWN"
    amount_usdc: float = 1.0,
    dry_run: bool = True,
    private_key: str | None = None,
) -> dict:
    """
    Buy YES shares on the UP or DOWN token.
    direction: "UP" or "DOWN"
    amount_usdc: USDC to spend (converted to shares at current ask price)
    """
    if direction == "UP":
        token_id = market_info.get("up_token_id")
        implied_price = market_info.get("up_yes_price") or 0.5
    else:
        token_id = market_info.get("down_token_id")
        implied_price = market_info.get("down_yes_price") or 0.5

    if not token_id:
        return {"status": f"No token ID for {direction}", "dry_run": dry_run}

    # Fetch live ask price from CLOB for accurate fill
    live_ask = get_clob_price(token_id, side="buy")
    price = live_ask if live_ask else round(float(implied_price) + 0.01, 2)
    price = round(min(price, 0.97), 2)

    # Convert USDC budget → number of shares
    shares = round(amount_usdc / price, 1)
    shares = max(shares, 5.0)  # Polymarket minimum order size

    return place_order(
        token_id=token_id,
        side="buy",
        price=price,
        size=shares,
        dry_run=dry_run,
        private_key=private_key,
    )


# ──────────────────────────────────────────────────────────
# Formatting
# ──────────────────────────────────────────────────────────

def format_market_info(market_info: dict | None) -> str:
    if not market_info:
        return "No active BTC 5m market found."

    def pct(p):
        if p is None:
            return "N/A"
        try:
            return f"{float(p)*100:.1f}%"
        except (ValueError, TypeError):
            return str(p)

    return "\n".join([
        f"Market:    {market_info.get('title', 'N/A')}",
        f"Slug:      {market_info.get('slug', 'N/A')}",
        f"Resolves:  {market_info.get('end_date', 'N/A')}",
        f"UP   YES:  {pct(market_info.get('up_yes_price'))}",
        f"DOWN YES:  {pct(market_info.get('down_yes_price'))}",
        f"Best Bid:  {market_info.get('best_bid', 'N/A')}",
        f"Best Ask:  {market_info.get('best_ask', 'N/A')}",
        f"Spread:    {market_info.get('spread', 'N/A')}",
        f"Liquidity: ${market_info.get('liquidity', 0):,.0f} USDC",
        f"Volume:    ${market_info.get('volume', 0):,.0f} USDC",
    ])
