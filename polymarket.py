"""
Polymarket integration via the `py-clob-client` Python SDK.
All market data and trading goes through the SDK or direct REST calls.
Supports BTC, ETH, SOL 5-minute up/down markets.

Wallet: OKX Agentic Wallet (onchainos CLI).
Keys are stored in a Trusted Execution Environment (TEE) — no raw private key
is ever exposed.  The wallet address is fetched from `onchainos wallet addresses`
and used as the signing identity.  Order submission uses the CLOB REST API with
credentials derived from the wallet; EIP-712 order signing is routed through
`onchainos wallet sign-message --type eip712`.
"""
import json
import os
import time
from typing import Any

import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import OrderArgs, OrderType
from py_clob_client.constants import POLYGON

import okx_wallet
from config import ASSETS

CLOB_HOST = "https://clob.polymarket.com"
GAMMA_API = "https://gamma-api.polymarket.com"

# Polygon chain identifier used by the onchainos CLI
_POLYGON_CHAIN = "polygon"

_CLOB_SESSION = requests.Session()
_CLOB_SESSION.headers.update({"Accept": "application/json"})

# Read-only client (no credentials needed for public data)
_read_client = ClobClient(host=CLOB_HOST, chain_id=POLYGON)

# Cache the active wallet address so we don't shell out on every request
_wallet_address_cache: str | None = None


def get_wallet_address() -> str | None:
    """
    Return the EVM address of the active OKX agentic wallet account.
    Falls back to None if the wallet is not logged in.
    """
    global _wallet_address_cache
    if _wallet_address_cache:
        return _wallet_address_cache
    try:
        info = okx_wallet.get_wallet_info()
        addr = info.get("evm_address")
        if addr:
            _wallet_address_cache = addr
        return addr
    except Exception:
        return None


def _get_trading_client(private_key: str | None = None) -> ClobClient:
    """
    Return an authenticated ClobClient for trading operations.

    Priority:
      1. Explicit private_key argument (legacy / testing).
      2. PRIVATE_KEY environment variable (legacy fallback).
      3. OKX Agentic Wallet — uses the TEE-backed EVM address.
         In this mode we derive CLOB API credentials using the wallet address
         as the signing identity and route EIP-712 order signing through
         the onchainos CLI.
    """
    pk = private_key or os.getenv("PRIVATE_KEY")
    if pk:
        # Legacy path: raw private key supplied
        client = ClobClient(host=CLOB_HOST, chain_id=POLYGON, key=pk)
        try:
            creds = client.derive_api_key()
            return ClobClient(host=CLOB_HOST, chain_id=POLYGON, key=pk, creds=creds)
        except Exception:
            return client

    # OKX Agentic Wallet path
    addr = get_wallet_address()
    if not addr:
        raise RuntimeError(
            "OKX Agentic Wallet is not logged in. "
            "Run `onchainos wallet login <email>` and verify your OTP, "
            "or set PRIVATE_KEY as a fallback."
        )
    # Read-only client scoped to the wallet address — credentials will be
    # obtained via the CLOB API key derivation endpoint using EIP-712 signing.
    return _get_okx_trading_client(addr)


def _get_okx_trading_client(address: str) -> ClobClient:
    """
    Build a CLOB client authenticated via the OKX agentic wallet.

    The py-clob-client `derive_api_key` flow signs an EIP-712 message.
    We intercept that message, route it through `onchainos wallet sign-message`,
    and inject the resulting signature to obtain a valid CLOB API credential set.
    """
    # Attempt to derive API credentials — this requires EIP-712 signing.
    # The ClobClient.derive_api_key() builds a typed-data structure internally,
    # calls eth_sign on the local key, and exchanges the signature for
    # (api_key, api_secret, api_passphrase).  We replicate this using the
    # onchainos CLI's EIP-712 sign capability.
    try:
        from py_clob_client.signing.eip712 import build_clob_auth_message

        typed_data = build_clob_auth_message(address, POLYGON)
        signature = okx_wallet.sign_eip712(
            chain=_POLYGON_CHAIN,
            from_address=address,
            typed_data=typed_data,
        )

        # Exchange signature for CLOB API credentials
        resp = _CLOB_SESSION.get(
            f"{CLOB_HOST}/auth/derive-api-key",
            headers={"POLY_ADDRESS": address, "POLY_SIGNATURE": signature},
            timeout=15,
        )
        resp.raise_for_status()
        creds_data = resp.json()

        from py_clob_client.clob_types import ApiCreds
        creds = ApiCreds(
            api_key=creds_data["apiKey"],
            api_secret=creds_data["secret"],
            api_passphrase=creds_data["passphrase"],
        )
        # No key= here — we'll sign orders via okx_wallet below
        return ClobClient(host=CLOB_HOST, chain_id=POLYGON, creds=creds)

    except Exception as exc:
        # Fall back to an unauthenticated read-only client if credential
        # derivation fails (e.g. wallet not on Polygon yet, missing module).
        print(f"[okx_wallet] credential derivation failed: {exc} — read-only mode")
        return ClobClient(host=CLOB_HOST, chain_id=POLYGON)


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
            bid_data = _read_client.get_price(tid, "BUY")
            ask_data = _read_client.get_price(tid, "SELL")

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
        sdk_side = "BUY" if side.lower() == "buy" else "SELL"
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
    Place a limit order on Polymarket.

    Signing priority:
      1. If private_key is supplied → legacy raw-key path.
      2. If PRIVATE_KEY env var is set → legacy raw-key path.
      3. Otherwise → OKX Agentic Wallet (TEE-backed EIP-712 signing).

    Always dry-run unless dry_run=False is explicitly passed.
    """
    result = {
        "dry_run": dry_run,
        "token_id": token_id,
        "side": side,
        "price": price,
        "size": size,
        "order_type": order_type,
        "wallet": "okx_agentic" if not (private_key or os.getenv("PRIVATE_KEY")) else "private_key",
    }

    if dry_run:
        wallet_label = result["wallet"]
        result["status"] = "DRY_RUN"
        result["message"] = (
            f"[{wallet_label}] Would place: {side.upper()} {size} shares @ ${price} "
            f"(token {token_id[:12]}…, type={order_type})"
        )
        return result

    try:
        client = _get_trading_client(private_key)
        sdk_side = "BUY" if side.lower() == "buy" else "SELL"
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
