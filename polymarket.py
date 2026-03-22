"""
Polymarket integration via the `polymarket` CLI (Rust binary).
All market data and trading goes through subprocess calls to the CLI.
Supports BTC, ETH, SOL 5-minute up/down markets.
"""
import json
import subprocess
import time
from typing import Any
import requests
from config import ASSETS

CLOB_API = "https://clob.polymarket.com"
_CLOB_SESSION = requests.Session()
_CLOB_SESSION.headers.update({"Accept": "application/json"})


# ──────────────────────────────────────────────────────────
# CLI runner
# ──────────────────────────────────────────────────────────

def _cli(*args: str, private_key: str | None = None) -> Any:
    """
    Run: polymarket -o json <args>
    Returns parsed JSON or raises RuntimeError on failure.
    """
    cmd = ["polymarket", "-o", "json"]
    if private_key:
        cmd += ["--private-key", private_key]
    cmd += list(args)

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)

    if result.returncode != 0:
        err = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"`polymarket {' '.join(args)}` failed: {err}")

    output = result.stdout.strip()
    if not output:
        return None
    return json.loads(output)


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
# Market discovery
# ──────────────────────────────────────────────────────────

def find_market(asset: str = "BTC", ts: int | None = None) -> dict | None:
    """
    Find the active 5m Up/Down market for the given asset (BTC/ETH/SOL) via CLI.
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
    # Slug timestamp is the START of the 5-min window; resolution is 300s later.
    candidates = [c for c in candidates if c + 300 > now]

    for candidate_ts in candidates:
        slug = build_market_slug(asset, candidate_ts)
        try:
            data = _cli("events", "get", slug)
            if data and data.get("active"):
                return _parse_event(data, slug, candidate_ts)
        except RuntimeError:
            continue

    return None


# Backward-compat alias
def find_btc5m_market(ts: int | None = None) -> dict | None:
    return find_market("BTC", ts)


def _parse_event(event: dict, slug: str, ts: int | None) -> dict:
    """Extract useful fields from a CLI event JSON response."""
    markets = event.get("markets", [])
    if not markets:
        return {"slug": slug, "resolution_ts": ts, "active": False}

    market = markets[0]

    # outcomes and prices are JSON arrays (already parsed by the CLI)
    outcomes = market.get("outcomes", [])
    prices = market.get("outcomePrices", [])
    if isinstance(outcomes, str):
        outcomes = json.loads(outcomes)
    if isinstance(prices, str):
        prices = json.loads(prices)

    price_map = {label.lower(): float(p) for label, p in zip(outcomes, prices)}
    up_price = price_map.get("up") or price_map.get("higher")
    down_price = price_map.get("down") or price_map.get("lower")

    # clobTokenIds — hex token IDs used for CLOB operations
    clob_ids = market.get("clobTokenIds", [])
    if isinstance(clob_ids, str):
        clob_ids = json.loads(clob_ids)

    # Match token IDs to UP/DOWN by outcome label order (don't assume index 0 = UP)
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
    # Fallback if labels didn't match
    if up_token_id is None and len(clob_ids) > 0:
        up_token_id = clob_ids[0]
    if down_token_id is None and len(clob_ids) > 1:
        down_token_id = clob_ids[1]

    return {
        "slug": slug,
        "resolution_ts": ts + 300 if ts is not None else None,  # slug_ts = window start; resolution = start + 300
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
    fetched directly from the Polymarket CLOB REST API.

    Uses /midpoint for the mid price and /price?side=buy/sell for bid/ask.
    This is real-time and authoritative — no CLI interpretation issues.
    """
    up_token = market_info.get("up_token_id")
    down_token = market_info.get("down_token_id")

    updated = dict(market_info)

    for side_key, token_id in [("up", up_token), ("down", down_token)]:
        if not token_id:
            continue
        try:
            # CLOB REST API expects decimal token IDs; CLI returns hex with 0x prefix
            tid = str(int(token_id, 16)) if str(token_id).startswith("0x") else str(token_id)
            mid_resp = _CLOB_SESSION.get(
                f"{CLOB_API}/midpoint", params={"token_id": tid}, timeout=5
            )
            bid_resp = _CLOB_SESSION.get(
                f"{CLOB_API}/price", params={"token_id": tid, "side": "buy"}, timeout=5
            )
            ask_resp = _CLOB_SESSION.get(
                f"{CLOB_API}/price", params={"token_id": tid, "side": "sell"}, timeout=5
            )
            mid = float(mid_resp.json()["mid"])
            bid_f = float(bid_resp.json()["price"])
            ask_f = float(ask_resp.json()["price"])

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
    Get the current buy or sell price for a token via CLI.
    side: "buy" or "sell"
    """
    try:
        data = _cli("clob", "price", "--side", side, token_id)
        return float(data["price"]) if data and "price" in data else None
    except Exception:
        return None


def get_orderbook(token_id: str) -> dict | None:
    """Fetch the CLOB order book for a token via CLI."""
    try:
        return _cli("clob", "book", token_id)
    except Exception:
        return None


def get_clob_spread(token_id: str) -> dict | None:
    """Get bid-ask spread for a token via CLI."""
    try:
        return _cli("clob", "spread", token_id)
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
    Place a limit order via: polymarket clob create-order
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
            f"Would run: polymarket clob create-order "
            f"--token {token_id} --side {side} --price {price} --size {size} --order-type {order_type}"
        )
        return result

    try:
        data = _cli(
            "clob", "create-order",
            "--token", token_id,
            "--side", side,
            "--price", str(price),
            "--size", str(size),
            "--order-type", order_type,
            private_key=private_key,
        )
        result["status"] = "SUBMITTED"
        result["order"] = data
    except RuntimeError as e:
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
